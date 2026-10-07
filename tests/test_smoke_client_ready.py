"""交付级冒烟测试: 演示模式 / 网络弹性 / 全局异常守护 / 核验台导出 / 路由连通性

这一份是"能不能拿去给甲方演示"的验收清单 —— 每一项都对应一个现场会翻车的点:
- 没 Key / 断网时演示模式必须顶得上
- 机器上没开 7890 代理时请求不能直接报错
- 任何未捕获异常都不能把 Traceback 喷给用户
- 核验报告必须能一键导出成 Markdown / 口播稿
- 所有静态资源与核心 API 必须 200
"""
import http.server
import json
import logging
import os
import socket
import sys
import threading
import urllib.error
from logging.handlers import RotatingFileHandler

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import core.config as core_config  # noqa: E402
import core.db as core_db  # noqa: E402
import core.logger as core_logger  # noqa: E402
import core.server as core_server  # noqa: E402
from adapters.llm import LLMProvider  # noqa: E402
from adapters.net import SmartHttp, proxy_alive, resolve_proxy  # noqa: E402
from core.report import normalize_rating, parse_verdict, to_broadcast, to_markdown  # noqa: E402
from core.server import app  # noqa: E402

client = app.test_client()


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """每个用例都跑在临时配置 + 临时历史库上, 绝不碰用户真实数据。"""
    monkeypatch.setattr(core_config, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg = core_config.ConfigManager(path=str(tmp_path / "config.json"))
    monkeypatch.setattr(core_server, "config", cfg)
    monkeypatch.setattr(core_server, "llm", LLMProvider(cfg))
    monkeypatch.setattr(core_db, "DB_PATH", str(tmp_path / "history.db"))
    return cfg


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# =========================================================================
# 一、演示模式: 载入 → 查询 → 清理 全链路
# =========================================================================
def test_demo_load_then_status_active():
    body = client.post("/api/demo/load").get_json()
    assert body["ok"] is True and body["active"] is True
    assert body["stats"]["radar"] == 5
    assert body["stats"]["verify"] == 2
    assert body["stats"]["chat"] == 3

    st = client.get("/api/demo/status").get_json()
    assert st["active"] is True
    assert st["stats"]["chat_records"] == 3
    assert st["stats"]["verify_records"] == 2


def test_demo_radar_returns_curated_items_without_network():
    client.post("/api/demo/load")
    body = client.get("/api/radar?days=7").get_json()
    assert body["ok"] is True and body["demo"] is True
    assert len(body["items"]) == 5
    names = [it["name"] for it in body["items"]]
    assert any("mistral" in n.lower() for n in names)
    assert any("deepseek" in n.lower() for n in names)


def test_demo_radar_keyword_filter():
    client.post("/api/demo/load")
    body = client.get("/api/radar?q=qwen").get_json()
    assert [it["name"] for it in body["items"]] == ["QwenLM/Qwen2.5"]


def test_demo_models_available_offline():
    client.post("/api/demo/load")
    body = client.get("/api/models").get_json()
    assert body["ok"] is True and body["demo"] is True
    assert len(body["items"]) == 6


def test_demo_verify_yields_structured_report_without_api_key():
    """没配 Key 也必须出报告 —— 走内置报告, 且结构完整。"""
    client.post("/api/demo/load")
    body = client.post("/api/verify",
                       json={"text": "传闻 mistral-large-4 是 1T 参数 MoE, 4090 单卡能跑"}).get_json()
    assert body["ok"] is True and body["demo"] is True
    assert body["rating"]["level"] in ("confirmed", "partial", "rumor", "insufficient")
    assert body["rating"]["badge"].startswith(("✅", "⚠️", "❌", "🔍"))
    assert len(body["key_points"]) >= 3, "核心事实清单不能为空"
    assert len(body["sources"]) >= 2, "证据链溯源卡片不能为空"
    assert all(s.get("url") for s in body["sources"]), "每条证据都要能点开官方来源"
    assert body["inquiry_angles"], "质询建议不能为空"
    assert body["headline"]


def test_demo_chat_history_is_tagged_demo():
    client.post("/api/demo/load")
    items = client.get("/api/history?kind=chat&limit=20").get_json()["items"]
    assert len(items) == 3
    assert all(it["tag"] == "demo" for it in items)


def test_demo_chat_falls_back_when_llm_unavailable():
    client.post("/api/demo/load")
    body = client.post("/api/chat", json={"q": "MoE 和稠密模型差在哪"}).get_json()
    assert body["ok"] is True and body["demo"] is True
    assert "MoE" in body["answer"] or "专家" in body["answer"]


def test_demo_clear_removes_demo_rows_but_keeps_real_history():
    """核心安全边界: 退出演示只删演示数据, 用户真实历史一条都不能少。"""
    core_db.db_add("chat", "我的真实问题", "我的真实回答")          # 用户真实数据(无 tag)
    client.post("/api/demo/load")
    assert len(client.get("/api/history?kind=chat&limit=20").get_json()["items"]) == 4

    body = client.post("/api/demo/clear").get_json()
    assert body["ok"] is True and body["active"] is False
    assert body["stats"]["removed"] == 5, "3 轮问答 + 2 份核验报告都应被清除"

    left = client.get("/api/history?kind=chat&limit=20").get_json()["items"]
    assert [it["query"] for it in left] == ["我的真实问题"]
    assert client.get("/api/history?kind=verify&limit=20").get_json()["items"] == []


def test_demo_clear_is_idempotent():
    client.post("/api/demo/load")
    client.post("/api/demo/clear")
    body = client.post("/api/demo/clear").get_json()
    assert body["ok"] is True and body["stats"]["removed"] == 0


def test_demo_mode_persists_in_config():
    cfg = core_server.config
    client.post("/api/demo/load")
    assert cfg.get("demo_mode") is True
    client.post("/api/demo/clear")
    assert cfg.get("demo_mode") is False


# =========================================================================
# 二、网络弹性: 代理决策链 + 直连平滑回退
# =========================================================================
def test_resolve_proxy_prefers_explicit_config():
    """设置页填了代理, 就优先用它, 环境变量靠边。"""
    got = resolve_proxy("http://127.0.0.1:1080", env={"HTTPS_PROXY": "http://env:8080"}, probe="")
    assert got == "http://127.0.0.1:1080"


def test_resolve_proxy_falls_back_to_env():
    assert resolve_proxy("", env={"HTTPS_PROXY": "http://env:8080"}, probe="") == "http://env:8080"
    assert resolve_proxy("", env={"http_proxy": "http://env:8081"}, probe="") == "http://env:8081"


def test_resolve_proxy_falls_back_to_direct_when_nothing_listening():
    """历史 bug 的核心: 7890 没人监听时必须直连, 而不是拿一个死代理去请求。"""
    dead = f"http://127.0.0.1:{_free_port()}"
    assert resolve_proxy("", env={}, probe=dead) is None


def test_resolve_proxy_explicit_direct_word():
    assert resolve_proxy("direct", env={"HTTPS_PROXY": "http://env:8080"}, probe="") is None
    assert resolve_proxy("none", env={"HTTPS_PROXY": "http://env:8080"}, probe="") is None


def test_proxy_alive_detects_listening_and_dead_ports():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    alive_port = srv.getsockname()[1]
    try:
        assert proxy_alive(f"http://127.0.0.1:{alive_port}") is True
        assert proxy_alive("http://127.0.0.1:1") is False
    finally:
        srv.close()


def test_smart_http_retries_direct_after_proxy_refused():
    """代理抛连接错误 → 去掉代理重试一次, 且对外表现为成功。"""
    seen = []

    http = SmartHttp(proxy_provider=lambda: "http://127.0.0.1:7890", probe="")

    def fake_raw(url, proxy, timeout, data, headers, method):
        seen.append(proxy)
        if proxy:
            raise urllib.error.URLError("connection refused")
        return "OK"

    http._raw_open = fake_raw
    assert http.open("http://example.invalid/x") == "OK"
    assert seen == ["http://127.0.0.1:7890", None], "必须先试代理, 再退直连"
    assert http.last_mode == "direct"


def test_smart_http_does_not_retry_when_already_direct():
    """本来就是直连时失败, 不该无意义重试。"""
    seen = []

    http = SmartHttp(proxy_provider=lambda: "direct", probe="")

    def fake_raw(url, proxy, timeout, data, headers, method):
        seen.append(proxy)
        raise urllib.error.URLError("boom")

    http._raw_open = fake_raw
    with pytest.raises(urllib.error.URLError):
        http.open("http://example.invalid/x")
    assert seen == [None]


def test_smart_http_end_to_end_direct_fallback(monkeypatch):
    """真的起一个本地 HTTP 服务: 死代理下请求依然要成功拿到数据。"""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"ok": true, "mode": "direct"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    # 强制不走 localhost 代理绕过, 确保代理路径真的被尝试过
    monkeypatch.setattr("urllib.request.proxy_bypass", lambda host: False)
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/api"
        smart = SmartHttp(proxy_provider=lambda: f"http://127.0.0.1:{_free_port()}", probe="")
        assert smart.get_json(url) == {"ok": True, "mode": "direct"}
        assert smart.last_mode == "direct"
    finally:
        srv.shutdown()
        srv.server_close()


def test_radar_adapters_default_to_smart_http_not_hardcoded_proxy():
    """回归: 适配器默认构造再也不能硬编码 7890。"""
    from adapters.github_radar import GitHubRadar
    from adapters.model_radar import ModelRadar

    gh, mr = GitHubRadar(), ModelRadar()
    assert not hasattr(gh, "proxy") and not hasattr(mr, "proxy"), "不应再有写死的 proxy 属性"
    assert gh._config_proxy() == "" and mr._config_proxy() == ""


# =========================================================================
# 三、全局异常守护 + error 日志
# =========================================================================
def test_error_log_channel_is_error_level_only():
    """~/.liodesktop/logs/ 下必须有 error.log 专用通道, 且只收 ERROR+。"""
    lg = core_logger.get_logger("pytest-error-channel")
    handlers = [h for h in lg.handlers if isinstance(h, RotatingFileHandler)]
    names = {os.path.basename(h.baseFilename) for h in handlers}
    assert {"app.log", "error.log"} <= names
    err = next(h for h in handlers if h.baseFilename.endswith("error.log"))
    assert err.level == logging.ERROR


def test_error_log_only_receives_errors(tmp_path, monkeypatch):
    """INFO 进 app.log 不进 error.log; ERROR 两边都要有。"""
    saved_handlers = dict(core_logger._HANDLERS)
    saved_loggers = dict(core_logger._LOGGERS)
    core_logger._HANDLERS.clear()
    core_logger._LOGGERS.clear()
    monkeypatch.setattr(core_logger, "LOG_DIR", str(tmp_path / "logs"))
    try:
        lg = core_logger.get_logger("pytest-errlog-content")
        lg.info("pytest-info-line")
        lg.error("pytest-error-line")
        for h in core_logger._HANDLERS.values():
            h.flush()
        err_text = (tmp_path / "logs" / "error.log").read_text(encoding="utf-8")
        app_text = (tmp_path / "logs" / "app.log").read_text(encoding="utf-8")
        assert "pytest-error-line" in err_text
        assert "pytest-info-line" not in err_text, "error.log 不该被 INFO 淹没"
        assert "pytest-info-line" in app_text
    finally:
        for h in core_logger._HANDLERS.values():
            try:
                h.close()
            except Exception:
                pass
        core_logger._HANDLERS.clear()
        core_logger._HANDLERS.update(saved_handlers)
        core_logger._LOGGERS.clear()
        core_logger._LOGGERS.update(saved_loggers)


def test_global_handler_returns_friendly_json_and_logs(monkeypatch):
    """未捕获异常: 对外只给友好提示, 内部细节只进日志。"""
    recorded = []

    class SpyLog:
        def exception(self, *a, **k):
            recorded.append(a)

        def error(self, *a, **k):
            recorded.append(a)

        def info(self, *a, **k):
            pass

    monkeypatch.setattr(core_server, "log", SpyLog())
    with app.test_request_context("/pytest-boom", method="GET"):
        resp, status = core_server.handle_unexpected(ValueError("secret internal traceback"))

    assert status == 500
    body = resp.get_json()
    assert body["ok"] is False
    assert body["code"] == "INTERNAL_ERROR"
    assert "secret" not in json.dumps(body, ensure_ascii=False), "内部细节不得泄漏"
    assert recorded, "异常必须被记录到日志"


def test_global_handler_passes_http_exceptions_through():
    """404/405 是框架正常语义, 不能被兜底成 500。"""
    from werkzeug.exceptions import NotFound

    exc = NotFound()
    with app.test_request_context("/pytest-404"):
        assert core_server.handle_unexpected(exc) is exc


def test_unknown_route_still_404_not_500():
    assert client.get("/api/definitely-not-a-route").status_code == 404


def test_client_error_endpoint_always_ok(monkeypatch):
    recorded = []
    monkeypatch.setattr(core_server.log, "error", lambda *a, **k: recorded.append(a))
    body = client.post("/api/client-error",
                       json={"kind": "unhandledrejection", "detail": "TypeError: x is undefined"}).get_json()
    assert body["ok"] is True
    assert recorded, "前端异常必须落到后端日志"


def test_client_error_endpoint_tolerates_empty_body():
    assert client.post("/api/client-error", json={}).get_json()["ok"] is True


# =========================================================================
# 四、核验台: 评级解析与导出格式化
# =========================================================================
@pytest.mark.parametrize("raw,level", [
    ("confirmed", "confirmed"),
    ("官方证实", "confirmed"),
    ("partial", "partial"),
    ("部分存疑", "partial"),
    ("纯属谣言", "rumor"),
    ("证据不足", "insufficient"),
    ("完全没见过的东西", "insufficient"),
    (None, "insufficient"),
])
def test_normalize_rating_mapping(raw, level):
    got = normalize_rating(raw)
    assert got["level"] == level
    assert got["badge"]
    assert 0 <= got["confidence"] <= 100


def test_normalize_rating_honours_explicit_confidence():
    got = normalize_rating({"level": "partial", "confidence": 41})
    assert got["level"] == "partial"
    assert got["confidence"] == 41


def test_parse_verdict_from_fenced_json():
    raw = """```json
{"verdict": "partial", "confidence": 71, "headline": "主体属实但夸大",
 "key_points": ["1T MoE 可查证", "4090 跑不动"],
 "inquiry_angles": ["评测基准是什么"],
 "report": "详细分析正文"}
```"""
    got = parse_verdict(raw)
    assert got["rating"]["level"] == "partial"
    assert got["rating"]["confidence"] == 71
    assert got["headline"] == "主体属实但夸大"
    assert got["key_points"] == ["1T MoE 可查证", "4090 跑不动"]
    assert got["inquiry_angles"] == ["评测基准是什么"]
    assert got["report"] == "详细分析正文"


def test_parse_verdict_handles_plain_json_without_fence():
    got = parse_verdict('前言 {"verdict":"rumor","confidence":90,"key_points":["查无此物"]} 后记')
    assert got["rating"]["level"] == "rumor"
    assert got["key_points"] == ["查无此物"]
    assert got["inquiry_angles"], "LLM 没给建议时要按评级兜底"


def test_parse_verdict_survives_garbage_output():
    """模型返回乱码时也必须给出一份能看的报告, 绝不抛异常。"""
    got = parse_verdict("这不是 JSON, 只有一坨无结构中文。\n- 第一条事实", fallback_text="HF模型[x]: 未找到")
    assert got["rating"]["level"] == "insufficient"
    assert got["report"]
    assert got["key_points"], "应从 Markdown 列表里兜底提取核心事实"


def test_parse_verdict_extracts_bullets_as_key_points():
    got = parse_verdict("- **下载量** 1,204,880\n- 许可为研究用途\n- 未检索到 V4")
    assert got["rating"]["level"] == "insufficient"
    assert len(got["key_points"]) == 3
    assert "下载量" in got["key_points"][0]


def test_to_markdown_contains_all_sections():
    result = {
        "text": "mistral-large-4 是 1T MoE",
        "models": ["mistral-large-4"],
        "rating": {"level": "partial", "confidence": 68},
        "headline": "主体属实但硬件要求被夸大",
        "key_points": ["1T 总参数可查证"],
        "inquiry_angles": ["评测基准是什么"],
        "sources": [{"label": "HuggingFace · mistralai", "url": "https://huggingface.co/x", "detail": "下载 1"}],
        "report": "详细分析",
    }
    md = to_markdown(result)
    assert "# LioDesktop 情报核验报告" in md
    assert "⚠️ 部分存疑" in md
    assert "mistral-large-4 是 1T MoE" in md
    assert "## 核心事实" in md and "1T 总参数可查证" in md
    assert "https://huggingface.co/x" in md
    assert "## 质询建议" in md
    assert "## 详细分析" in md


def test_to_markdown_falls_back_to_raw_evidence():
    md = to_markdown({"text": "x", "rating": "confirmed", "evidence": ["HF模型[a]: 未找到"]})
    assert "HF模型[a]: 未找到" in md
    assert "✅ 官方证实" in md


def test_to_broadcast_is_short_speakable_script():
    result = {
        "models": ["mistral-large-4"],
        "rating": {"level": "partial", "confidence": 68},
        "headline": "参数属实, 硬件要求被夸大",
        "key_points": ["1T 总参数 / 68B 激活", "4-bit 量化仍需约 500GB 显存"],
        "inquiry_angles": ["「能跑」的口径是什么"],
    }
    script = to_broadcast(result)
    assert "情报速递" in script
    assert "⚠️ 部分存疑" in script
    assert "1T 总参数 / 68B 激活" in script
    assert "「能跑」的口径" in script
    assert len(script) < 900, "口播稿要能 50 秒读完, 不能是长篇报告"


def test_verify_export_route_markdown_and_broadcast():
    result = {"text": "x", "models": ["a"], "rating": {"level": "rumor", "confidence": 88},
              "key_points": ["查无此物"], "report": "正文"}
    md = client.post("/api/verify/export", json={"result": result, "format": "markdown"}).get_json()
    assert md["ok"] is True and md["format"] == "markdown" and "❌ 纯属谣言" in md["content"]

    news = client.post("/api/verify/export", json={"result": result, "format": "broadcast"}).get_json()
    assert news["ok"] is True and news["format"] == "broadcast" and "情报速递" in news["content"]


def test_verify_export_defaults_to_markdown():
    body = client.post("/api/verify/export", json={"result": {}}).get_json()
    assert body["format"] == "markdown" and body["ok"] is True


def test_verify_export_rejects_non_object_result():
    resp = client.post("/api/verify/export", json={"result": "not-an-object", "format": "markdown"})
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "VALIDATION_ERROR"


# =========================================================================
# 五、静态资源与核心 API 连通性
# =========================================================================
def test_index_route_serves_ui():
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "LioDesktop" in html
    assert "toast-box" in html, "Toast 容器必须存在"


def test_static_assets_served():
    for path, marker in (("/style.css", ".toast-box"), ("/app.js", "function toast")):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert marker in resp.get_data(as_text=True), path


def test_health_reports_client_preview_version():
    body = client.get("/health").get_json()
    assert body["ok"] is True
    assert body["version"] == "0.2.0-client-preview"


def test_status_includes_network_mode(monkeypatch):
    """状态接口要告诉前端当前是走代理还是直连(现场排障第一眼要看的东西)。"""
    monkeypatch.setattr(core_server.github, "health", lambda: True)
    monkeypatch.setattr(core_server.models, "health", lambda: True)
    monkeypatch.setattr(core_server.llm, "health", lambda: True)
    body = client.get("/status").get_json()
    assert set(body) >= {"github", "models", "llm", "network"}
    assert body["network"]["mode"] in ("proxy", "direct")
    assert body["github"] == "online"


def test_config_reports_version_proxy_and_demo_flag():
    body = client.get("/api/config").get_json()
    assert body["version"] == "0.2.0-client-preview"
    assert body["proxy"] == ""
    assert body["demo_mode"] is False


def test_config_accepts_proxy_setting():
    assert client.post("/api/config", json={"proxy": "http://127.0.0.1:1080"}).get_json()["ok"] is True
    assert client.get("/api/config").get_json()["proxy"] == "http://127.0.0.1:1080"
    client.post("/api/config", json={"proxy": "  "})
    assert client.get("/api/config").get_json()["proxy"] == ""


def test_providers_endpoint_ok():
    body = client.get("/api/providers").get_json()
    assert body["ok"] is True and "providers" in body


def test_history_endpoint_ok_on_empty_db():
    body = client.get("/api/history?kind=verify").get_json()
    assert body["ok"] is True and body["items"] == []
