"""v0.3.0 升级全覆盖回归与契约测试。

覆盖范围:
- LLMProvider.ask_stream() 走 SmartHttp(代理 + 直连回退)与多轮 history
- Provider upsert 保留原 Key / label、DELETE /api/providers/<name>、预设与免重填 Key 测试连接
- ModelRadar.extract_model_names() 空格写法与主流新模型识别
- GitHubRadar 请求头、可选 GITHUB_TOKEN 与 403/429 限流映射
- History 搜索 / 单条删除 / 按类型清空 / 脱敏诊断接口 /api/diagnostics(绝不泄漏密钥)
- core/tray.py PyObjC selector AST 守护(禁止对 ObjC action 加 @objc.python_method)
- app.py 跨平台 CLI 参数解析(--web / --port / --demo / --version)
- 前端 Modern Web Guidance 契约(color-scheme / light-dark / native dialog closedby / XSS 协议白名单 / GFM 表格 / IME 保护)
"""
from __future__ import annotations

import ast
import io
import json
import os
import sys
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as launcher_app  # noqa: E402
import core.config as core_config  # noqa: E402
import core.db as core_db  # noqa: E402
import core.server as core_server  # noqa: E402
from adapters.github_radar import GitHubRadar  # noqa: E402
from adapters.llm import LLMProvider  # noqa: E402
from adapters.model_radar import ModelRadar  # noqa: E402
from core.server import app  # noqa: E402

client = app.test_client()


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    cfg_path = str(tmp_path / "config.json")
    monkeypatch.setattr(core_config, "CONFIG_PATH", cfg_path)
    cfg = core_config.ConfigManager(path=cfg_path)
    monkeypatch.setattr(core_server, "config", cfg)
    monkeypatch.setattr(core_server, "llm", LLMProvider(cfg, proxy_provider=lambda: cfg.get("proxy", "")))
    monkeypatch.setattr(
        core_server,
        "github",
        GitHubRadar(
            proxy_provider=lambda: cfg.get("proxy", ""),
            token_provider=lambda: cfg.get("github_token", ""),
        ),
    )
    monkeypatch.setattr(core_db, "DB_PATH", str(tmp_path / "history.db"))
    return cfg


# =========================================================================
# 1. ask_stream() 经 SmartHttp 代理回退与多轮上下文
# =========================================================================
def test_ask_stream_uses_smart_http_and_falls_back_to_direct():
    """回归: ask_stream 必须走 SmartHttp, 代理失败时自动回退直连。"""
    cfg = core_server.config
    cfg.set("providers", {"mock": {"base_url": "https://api.example.com", "api_key": "sk-test", "model": "m"}})
    cfg.set("active_provider", "mock")
    llm = LLMProvider(cfg, proxy="http://127.0.0.1:19999")

    seen_proxies = []
    seen_payloads = []

    def fake_raw(url, proxy, timeout, data, headers, method):
        seen_proxies.append(proxy)
        if proxy is not None:
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        seen_payloads.append(json.loads(data.decode("utf-8")))
        lines = [
            b'data: {"choices":[{"delta":{"content":"hello "}}]}\n\n',
            b'data: {"choices":[{"delta":{"content":"world"}}]}\n\n',
            b"data: [DONE]\n\n",
        ]
        resp = MagicMock()
        resp.__enter__.return_value = iter(lines)
        return resp

    llm.http._raw_open = fake_raw
    chunks = list(
        llm.ask_stream(
            "第二问",
            history=[
                {"role": "user", "content": "第一问"},
                {"role": "assistant", "content": "第一答"},
                {"role": "system", "content": "注入系统角色应被忽略"},
            ],
            model="custom-model",
        )
    )
    assert chunks == ["hello ", "world"]
    assert seen_proxies == ["http://127.0.0.1:19999", None]
    assert llm.http.last_mode == "direct"
    assert seen_payloads[0]["model"] == "custom-model"
    assert seen_payloads[0]["stream"] is True
    roles = [m["role"] for m in seen_payloads[0]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


def test_chat_stream_demo_yields_multiple_chunks():
    client.post("/api/demo/load")
    resp = client.post("/api/chat/stream", json={"q": "Qwen2.5-72B 和 DeepSeek-V3 怎么选"})
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    delta_events = [line for line in body.splitlines() if line.startswith("data: {")]
    assert len(delta_events) >= 2, "演示流式应分块推送增量事件"
    assert "data: [DONE]" in body
    assert "Qwen2.5-72B" in body


# =========================================================================
# 2. 供应商编辑保留 Key、label 继承、删除与预设接口
# =========================================================================
def test_provider_upsert_preserves_existing_key_and_label():
    llm = core_server.llm
    llm.upsert("deepseek", "https://api.deepseek.com", "demo-key-original-9999", "deepseek-chat")
    # 编辑模型时不重填 key -> 必须保留原 Key 与预设 label
    llm.upsert("deepseek", "https://api.deepseek.com", "", "deepseek-reasoner")
    stored = core_server.config.get("providers")["deepseek"]
    assert stored["api_key"] == "demo-key-original-9999"
    assert stored["model"] == "deepseek-reasoner"
    assert stored["label"] == "DeepSeek"


def test_provider_delete_and_active_rotation():
    llm = core_server.llm
    llm.upsert("deepseek", "https://api.deepseek.com", "demo-key-1111", "deepseek-chat")
    llm.upsert("ollama", "http://127.0.0.1:11434/v1", "", "qwen2.5:7b")
    llm.set_active("deepseek")

    r = client.delete("/api/providers/deepseek")
    assert r.status_code == 200
    assert r.get_json()["active"] == "ollama"

    r_missing = client.delete("/api/providers/does-not-exist")
    assert r_missing.status_code == 404


def test_providers_presets_endpoint():
    r = client.get("/api/providers/presets")
    assert r.status_code == 200
    presets = r.get_json()["presets"]
    assert presets["deepseek"]["model"] == "deepseek-chat"
    assert "ollama" in presets


def test_provider_test_reuses_saved_key_when_blank():
    core_server.llm.upsert("deepseek", "https://api.example.com", "demo-key-saved-1234", "deepseek-chat")
    captured_headers = {}

    def fake_open(url, timeout=None, data=None, headers=None, method=None):
        captured_headers.update(headers or {})
        m = MagicMock()
        m.read.return_value = b'{"choices":[{"message":{"content":"pong"}}]}'
        m.__enter__.return_value = m
        return m

    core_server.llm.http.open = fake_open
    r = client.post(
        "/api/providers/test",
        json={"name": "deepseek", "base_url": "https://api.example.com", "api_key": "", "model": "deepseek-chat"},
    )
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    assert captured_headers.get("Authorization") == "Bearer demo-key-saved-1234"


# =========================================================================
# 3. ModelRadar 名称提取 & GitHubRadar 限流/认证头
# =========================================================================
@pytest.mark.parametrize("text,expected_sub", [
    ("传闻 Mistral Large 4 是 1T 参数 MoE", "mistral-large-4"),
    ("DeepSeek R1 开源推理模型", "deepseek-r1"),
    ("Qwen 3 32B 发布评测", "qwen-3-32b"),
    ("Claude 4 Sonnet 写代码很强", "claude-4-sonnet"),
    ("Gemini 2.5 Pro 上下文升级", "gemini-2.5-pro"),
    ("OpenAI o3-mini 性价比高", "o3-mini"),
    ("meta 发布了 Llama 4 Scout", "llama-4-scout"),
])
def test_extract_model_names_handles_spaces_and_modern_models(text, expected_sub):
    mr = ModelRadar()
    names = mr.extract_model_names(text)
    assert any(expected_sub in n for n in names), f"expected {expected_sub} in {names}"


def test_github_radar_headers_and_rate_limit_mapping():
    gh_fixture = "fixture-gh-token-001"
    gh = GitHubRadar(token_provider=lambda: gh_fixture)
    headers = gh._headers()
    assert headers["User-Agent"].startswith("LioDesktop/")
    assert headers["Authorization"] == f"Bearer {gh_fixture}"

    def raise_403(*a, **k):
        raise urllib.error.HTTPError(
            "https://api.github.com/search/repositories",
            403,
            "rate limit exceeded",
            {},
            io.BytesIO(b'{"message":"API rate limit exceeded"}'),
        )

    gh.http.get_json = raise_403
    with pytest.raises(RuntimeError, match=r"^limit:"):
        gh.search_repos("qwen")


def test_demo_radar_sort_and_models_search():
    client.post("/api/demo/load")
    r_stars = client.get("/api/radar?sort=stars").get_json()["items"]
    assert r_stars[0]["stars"] >= r_stars[-1]["stars"]

    r_models = client.get("/api/models?q=deepseek").get_json()["items"]
    assert len(r_models) == 1
    assert "deepseek" in r_models[0]["id"].lower()


# =========================================================================
# 4. History 搜索/删除/清空 & /api/diagnostics 密钥零泄漏
# =========================================================================
def test_history_search_delete_and_clear():
    core_db.db_add("verify", "Qwen3 传闻", '{"ok":true}')
    core_db.db_add("verify", "DeepSeek V4 传闻", '{"ok":true}')

    filtered = client.get("/api/history?kind=verify&q=qwen").get_json()["items"]
    assert len(filtered) == 1
    assert filtered[0]["query"] == "Qwen3 传闻"
    row_id = filtered[0]["id"]

    d_del = client.delete(f"/api/history/{row_id}")
    assert d_del.status_code == 200
    assert d_del.get_json()["removed"] == 1
    assert client.delete(f"/api/history/{row_id}").status_code == 404

    d_clr = client.post("/api/history/clear", json={"kind": "verify"})
    assert d_clr.status_code == 200
    assert d_clr.get_json()["removed"] == 1
    assert client.get("/api/history?kind=verify").get_json()["items"] == []

    assert client.post("/api/history/clear", json={"kind": "invalid"}).status_code == 400


def test_diagnostics_never_leaks_secrets():
    api_fixture = "fixture-api-" + "9876543210abcdef"
    gh_fixture = "fixture-gh-" + "1234567890abcdef"
    core_server.llm.upsert("deepseek", "https://api.deepseek.com", api_fixture, "deepseek-chat")
    core_server.llm.set_active("deepseek")
    core_server.config.set("github_token", gh_fixture)

    r = client.get("/api/diagnostics")
    assert r.status_code == 200
    text = r.get_data(as_text=True)
    body = r.get_json()
    assert body["ok"] is True
    assert body["version"] == "0.3.0"
    assert body["active_provider"]["has_key"] is True
    assert body["github_token_configured"] is True
    assert api_fixture not in text
    assert gh_fixture not in text


# =========================================================================
# 5. PyObjC Tray selector 回归 & CLI 参数解析
# =========================================================================
def test_tray_objc_actions_not_hidden_by_python_method():
    """回归: showClicked_ / quitClicked_ 若加 @objc.python_method, ObjC selector 无法触发。"""
    tree = ast.parse((ROOT / "core" / "tray.py").read_text(encoding="utf-8"))
    methods = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in ("showClicked_", "quitClicked_", "setup"):
            methods[node.name] = [ast.unparse(d) for d in node.decorator_list]
    assert "showClicked_" in methods and "quitClicked_" in methods
    assert not any("python_method" in d for d in methods["showClicked_"])
    assert not any("python_method" in d for d in methods["quitClicked_"])


def test_cli_parse_args_and_version(capsys):
    args = launcher_app.parse_args(["--web", "--port", "9012", "--demo"])
    assert args.web is True
    assert args.port == 9012
    assert args.demo is True

    rc = launcher_app.main(["--version"])
    assert rc == 0
    assert "0.3.0" in capsys.readouterr().out
    assert hasattr(launcher_app, "config")


# =========================================================================
# 6. 前端 Modern Web Guidance 与安全契约
# =========================================================================
def test_frontend_modern_web_and_security_contracts():
    html = client.get("/").get_data(as_text=True)
    css = client.get("/style.css").get_data(as_text=True)
    js = client.get("/app.js").get_data(as_text=True)

    # Dark/Light mode via color-scheme meta + light-dark()
    assert '<meta name="color-scheme" content="light dark">' in html
    assert "color-scheme: light dark;" in css
    assert "light-dark(" in css
    assert "prefers-reduced-motion" in css
    assert ":focus-visible" in css

    # Native modal dialogs with light-dismiss + fallback
    assert '<dialog id="pipe-manifest-modal" class="app-dialog" closedby="any"' in html
    assert '<dialog id="shortcuts-modal" class="app-dialog shortcuts-dialog" closedby="any"' in html
    assert "closedBy" in js and "showModal" in js

    # Accessibility & safe rendering
    assert 'aria-live="polite"' in html
    assert "safeUrl" in js and "md-table" in js and "isComposing" in js and "CHAT_ABORT" in js
    assert os.path.isfile(ROOT / "ui" / "app.js")
