"""LioDesktop 内核: Flask 统一入口(health/status/radar/chat/config/demo)

错误统一经 errors.to_error_response 转换: 对外只暴露 code/message,
真实异常进日志,不泄漏内部细节。

桌面级加固: 全局 @app.errorhandler(Exception) 兜底, 任何未捕获异常都不会
把 Traceback 喷到前端, 而是转成友好 JSON + 落盘 ~/.liodesktop/logs/error.log。
"""
import json
import os
import sys
import urllib.error
import urllib.request

from flask import Flask, jsonify, request, send_from_directory

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adapters.github_radar import GitHubRadar
from adapters.llm import LLMProvider
from adapters.model_radar import ModelRadar
from core import demo as demo_data
from core.config import ConfigManager
from core.db import db_add, db_query
from core.errors import (
    AppError,
    AuthError,
    NetworkError,
    ProviderError,
    RateLimitError,
    ValidationError,
    to_error_response,
)
from core.logger import get_logger
from core.report import to_broadcast, to_markdown
from core.service_manager import ServiceManager

log = get_logger("server")
APP_VERSION = "0.2.0-client-preview"
app = Flask(__name__, static_folder=None)

config = ConfigManager()
sm = ServiceManager()
github = GitHubRadar(proxy_provider=lambda: config.get("proxy", ""))
models = ModelRadar(proxy_provider=lambda: config.get("proxy", ""))
llm = LLMProvider(config)

# 注册服务(状态灯探测)
sm.register("github", check=github.health)
sm.register("models", check=models.health)
sm.register("llm", check=llm.health)

UI_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui")

LEGACY_KEY_PATH = ("deepseek", "api_key")


def active_provider_cfg() -> dict:
    """取当前供应商的配置。

    ⚠️ 单一事实源是 config["providers"][<active>] —— LLMProvider.ask() 读的就是这里。
    config["deepseek"]["api_key"] 是历史位置，只作兜底读取（老配置文件可能只写了那边）。
    """
    providers = config.get("providers", {}) or {}
    name = config.get("active_provider") or "deepseek"
    prov = providers.get(name) or {}
    if not prov and "deepseek" in providers:
        prov = providers["deepseek"]
    return prov


def demo_active() -> bool:
    return bool(config.get("demo_mode"))


def _map_error(e):
    """把适配层异常(RuntimeError 前缀 / AppError)映射为统一错误响应。"""
    if isinstance(e, AppError):
        return to_error_response(e)
    msg = str(e)
    if msg.startswith("auth:"):
        return to_error_response(AuthError(msg[5:].strip()))
    if msg.startswith("limit:"):
        return to_error_response(RateLimitError(msg[6:].strip()))
    if msg.startswith("network:"):
        return to_error_response(NetworkError(msg[8:].strip()))
    if msg.startswith("service:"):
        return to_error_response(ProviderError(msg[8:].strip()))
    log.exception("unhandled error")
    return to_error_response(e)


# --- 全局异常兜底 ---------------------------------------------------------
@app.errorhandler(Exception)
def handle_unexpected(e):
    """任何未被路由内部捕获的异常都走这里: 记日志 + 返回友好 JSON。

    HTTPException(404/405 等) 是框架的正常语义, 原样放行。
    """
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        return e
    log.exception("unhandled exception on %s %s", request.method, request.path)
    return jsonify({"ok": False, "code": "INTERNAL_ERROR",
                    "message": "服务内部错误, 已自动记录日志, 请稍后重试"}), 500


@app.route("/health")
def health():
    return jsonify({"ok": True, "app": "liodesktop", "version": APP_VERSION})


@app.route("/status")
def status():
    body = sm.probe_all()
    body["network"] = github.network_mode()
    return jsonify(body)


@app.route("/api/radar")
def radar():
    q = request.args.get("q", "")
    try:
        days = int(request.args.get("days", "7"))
    except ValueError:
        return to_error_response(ValidationError("days 必须是数字"))
    try:
        if demo_active():
            items = demo_data.DEMO_RADAR
            if q:
                low = q.lower()
                items = [it for it in items
                         if low in it["name"].lower() or low in (it["desc"] or "").lower()]
            return jsonify({"ok": True, "items": items, "demo": True})
        if q:
            items = github.search_repos(q)
        else:
            items = github.new_models(days)
        return jsonify({"ok": True, "items": items})
    except Exception as e:
        body, status_code = _map_error(e)
        return jsonify(body), status_code


@app.route("/api/chat", methods=["POST"])
def chat():
    q = (request.json or {}).get("q", "").strip()
    if not q:
        return jsonify({"ok": False, "code": "VALIDATION_ERROR", "message": "请输入问题"}), 400
    demo = demo_active()
    try:
        answer = llm.ask(q)
        db_add("chat", q, answer)
        return jsonify({"ok": True, "answer": answer})
    except Exception as e:
        if demo:
            # 演示模式: 没 Key / 断网也不能报红, 用内置问答顶上
            fallback = _demo_chat_answer(q)
            db_add("chat", q, fallback, tag=demo_data.DEMO_TAG)
            return jsonify({"ok": True, "answer": fallback, "demo": True})
        body, status_code = _map_error(e)
        return jsonify(body), status_code


def _demo_chat_answer(q):
    low = q.lower()
    for kw, idx in (("moe", 0), ("专家", 0), ("选", 1), ("对比", 1), ("qwen", 1),
                    ("deepseek", 1), ("演示", 2), ("离线", 2), ("没网", 2), ("断网", 2)):
        if kw in low:
            return demo_data.DEMO_CHAT[idx][1]
    return demo_data.DEMO_CHAT[0][1]


@app.route("/api/models")
def api_models():
    try:
        if demo_active():
            return jsonify({"ok": True, "items": demo_data.DEMO_MODELS, "demo": True})
        items = models.recent_models()
        return jsonify({"ok": True, "items": items})
    except Exception as e:
        body, status_code = _map_error(e)
        return jsonify(body), status_code


@app.route("/api/verify", methods=["POST"])
def verify():
    text = (request.json or {}).get("text", "").strip()
    if not text:
        return jsonify({"ok": False, "code": "VALIDATION_ERROR", "message": "请输入要核验的内容"}), 400
    demo = demo_active()
    try:
        if demo and not llm.health():
            # 演示模式且没有可用 Key: 直接出内置报告, 连证据收集的网络请求都省掉
            # (现场最忌"点一下等 20 秒"), 保证 0 延迟 0 失败。
            result = _demo_verify_result(text)
            db_add("verify", text, json.dumps(result, ensure_ascii=False)[:8000],
                   tag=demo_data.DEMO_TAG)
            return jsonify(result)
        result = models.verify(text, github, llm)
        result["text"] = text
        if demo and _verify_degraded(result):
            result = _demo_verify_result(text)
        db_add("verify", text, json.dumps(result, ensure_ascii=False)[:8000],
               tag=demo_data.DEMO_TAG if demo else "")
        return jsonify(result)
    except Exception as e:
        if demo:
            return jsonify(_demo_verify_result(text))
        body, status_code = _map_error(e)
        return jsonify(body), status_code


def _demo_verify_result(text):
    result = dict(demo_data.pick_demo_report(text))
    result["text"] = text
    result["demo"] = True
    return result


def _verify_degraded(result):
    """核验是否降级了(LLM 不可用 / 没识别出模型) —— 演示模式下这几种要兜底。"""
    if not isinstance(result, dict) or not result.get("ok"):
        return True
    if not result.get("models"):
        return True
    return "LLM核验失败" in (result.get("report") or "")


@app.route("/api/verify/export", methods=["POST"])
def verify_export():
    """把核验结果导出为 Markdown 报告 / 快讯播报稿(纯本地生成, 不联网)。"""
    body = request.json or {}
    result = body.get("result") or {}
    fmt = (body.get("format") or "markdown").lower()
    if not isinstance(result, dict):
        return jsonify({"ok": False, "code": "VALIDATION_ERROR", "message": "result 必须是对象"}), 400
    if fmt in ("broadcast", "script", "快讯"):
        return jsonify({"ok": True, "format": "broadcast", "content": to_broadcast(result)})
    return jsonify({"ok": True, "format": "markdown", "content": to_markdown(result)})


# --- 演示模式 -------------------------------------------------------------
@app.route("/api/demo/status")
def demo_status():
    return jsonify({"ok": True, "active": demo_active(), "stats": demo_data.demo_stats()})


@app.route("/api/demo/load", methods=["POST"])
def demo_load():
    try:
        stats = demo_data.load_demo_data()
        config.set("demo_mode", True)
        log.info("演示模式已开启: %s", stats)
        return jsonify({"ok": True, "active": True, "stats": stats,
                        "message": "演示数据已就绪"})
    except Exception as e:
        log.exception("加载演示数据失败")
        body, status_code = _map_error(e)
        return jsonify(body), status_code


@app.route("/api/demo/clear", methods=["POST"])
def demo_clear():
    try:
        info = demo_data.clear_demo_data()
        config.set("demo_mode", False)
        log.info("演示模式已退出: 清理 %s 条演示记录", info.get("removed"))
        return jsonify({"ok": True, "active": False, "stats": info,
                        "message": f"已退出演示模式, 清理 {info.get('removed', 0)} 条演示记录"})
    except Exception as e:
        log.exception("清理演示数据失败")
        body, status_code = _map_error(e)
        return jsonify(body), status_code


@app.route("/api/providers", methods=["GET", "POST"])
def providers():
    if request.method == "GET":
        return jsonify({"ok": True, "active": config.get("active_provider", ""),
                        "providers": llm.list_providers()})
    body = request.json or {}
    if body.get("set_active"):
        llm.set_active(body["set_active"])
        return jsonify({"ok": True})
    name = body.get("name", "")
    if not name:
        return jsonify({"ok": False, "error": "name required"}), 400
    llm.upsert(name, body.get("base_url", ""), body.get("api_key", ""), body.get("model", ""))
    if body.get("make_active"):
        llm.set_active(name)
    return jsonify({"ok": True})


@app.route("/api/providers/test", methods=["POST"])
def providers_test():
    """测试连接: 用临时配置发一个最小请求"""
    body = request.json or {}
    base_url = body.get("base_url", "")
    api_key = body.get("api_key", "")
    model = body.get("model", "")
    if not (base_url and model):
        return jsonify({"ok": False, "error": "base_url/model 必填"}), 400
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 5,
    }).encode()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(base_url.rstrip("/") + "/chat/completions",
                                 data=payload, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            json.loads(r.read())
        return jsonify({"ok": True, "message": "连接成功 ✓"})
    except urllib.error.HTTPError as e:
        return jsonify({"ok": False, "error": f"HTTP {e.code}: {e.read().decode()[:150]}"})
    except urllib.error.URLError as e:
        return jsonify({"ok": False, "error": f"网络错误: {e.reason}"})


@app.route("/api/client-error", methods=["POST"])
def client_error():
    """前端未捕获异常上报: 写进 error.log, 现场排障时前端后端一份日志看全。

    永远返回 ok, 上报本身绝不能变成新的错误源。
    """
    body = request.json or {}
    kind = str(body.get("kind") or "unknown")[:40]
    detail = str(body.get("detail") or "")[:1000]
    log.error("frontend %s: %s", kind, detail)
    return jsonify({"ok": True})


@app.route("/api/history")
def history():
    kind = request.args.get("kind", "verify")
    try:
        limit = int(request.args.get("limit", "10"))
    except ValueError:
        return to_error_response(ValidationError("limit 必须是数字"))
    if limit < 1:
        limit = 1  # 负数在 SQLite 中等于无上限,钳制到最小 1
    rows = db_query(kind, limit=min(limit, 50))
    return jsonify({"ok": True, "items": rows})


@app.route("/api/config", methods=["GET", "POST"])
def cfg():
    if request.method == "GET":
        # 不回传完整 key,只给掩码。
        # ⚠️ key 存在 provider 层（ask() 读那里），必须从这里读,否则设置页永远显示"未配置"。
        prov = active_provider_cfg()
        legacy = (config.get("deepseek", {}) or {}).get("api_key", "")
        key = prov.get("api_key") or legacy
        masked = (key[:4] + "..." + key[-4:]) if len(key) > 8 else ""
        return jsonify({"deepseek_configured": bool(key), "key_masked": masked,
                        "theme": config.get("theme"),
                        "proxy": config.get("proxy", ""),
                        "demo_mode": demo_active(),
                        "version": APP_VERSION})
    body = request.json or {}
    new_key = (body.get("api_key") or "").strip()
    if new_key:
        # ⚠️ 写到 provider 层（单一事实源），否则 key 存了但聊天仍报"未配置 API"。
        name = config.get("active_provider") or "deepseek"
        prov = (config.get("providers", {}) or {}).get(name, {}) or {}
        llm.upsert(name,
                   prov.get("base_url", "https://api.deepseek.com"),
                   new_key,
                   prov.get("model", "deepseek-chat"))
        if not config.get("active_provider"):
            llm.set_active(name)
        # 同步历史位置,兼容仍读 deepseek.api_key 的老代码路径
        config.update_deepseek(new_key)
    if "theme" in body:
        config.set("theme", body["theme"])
    if "proxy" in body:
        config.set("proxy", (body.get("proxy") or "").strip())
        github.http.invalidate()   # 代理改了, 下次请求重新决策
        models.http.invalidate()
    config.set("first_run", False)
    return jsonify({"ok": True})


@app.route("/")
def index():
    return send_from_directory(UI_DIR, "index.html")


@app.route("/<path:name>")
def static_files(name):
    return send_from_directory(UI_DIR, name)


def run(port=0):
    """启动内核;port=0 动态分配,返回实际端口"""
    import socket
    if port == 0:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
    log.info(f"内核启动 127.0.0.1:{port}")
    from waitress import serve
    serve(app, host="127.0.0.1", port=port, threads=4)
    return port


if __name__ == "__main__":
    run()
