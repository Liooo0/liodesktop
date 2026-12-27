"""LioDesktop 内核: Flask 统一入口(health/status/radar/chat/config/demo)

错误统一经 errors.to_error_response 转换: 对外只暴露 code/message,
真实异常进日志,不泄漏内部细节。

桌面级加固: 全局 @app.errorhandler(Exception) 兜底, 任何未捕获异常都不会
把 Traceback 喷到前端, 而是转成友好 JSON + 落盘 ~/.liodesktop/logs/error.log。
"""
import json
import os
import socket
import sys
import urllib.error
import urllib.request

from flask import Flask, Response, jsonify, request, send_from_directory, stream_with_context

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adapters.github_radar import GitHubRadar
from adapters.llm import PRESETS as LLM_PRESETS
from adapters.llm import LLMProvider
from adapters.model_radar import ModelRadar
from core import demo as demo_data
from core.config import ConfigManager
from core.db import db_add, db_clear_kind, db_count, db_delete_by_id, db_query
from core.errors import (
    AppError,
    AuthError,
    NetworkError,
    ProviderError,
    RateLimitError,
    ValidationError,
    to_error_response,
)
from core.logger import get_logger, logs_dir
from core.photo_pipeline import (
    CANVAS_HEIGHT,
    CANVAS_WIDTH,
    PipelineValidationError,
    _atomic_link_no_overwrite,
    execute_plan,
    export_plan_summary_markdown,
    plan_sheets,
    recover_and_audit_output_directory,
    scan_directory,
    verify_published_sheet_pair,
)
from core.report import to_broadcast, to_markdown
from core.service_manager import ServiceManager

log = get_logger("server")
APP_VERSION = "0.3.0"
app = Flask(__name__, static_folder=None)

config = ConfigManager()
sm = ServiceManager()
github = GitHubRadar(
    proxy_provider=lambda: config.get("proxy", ""),
    token_provider=lambda: config.get("github_token", ""),
)
models = ModelRadar(proxy_provider=lambda: config.get("proxy", ""))
llm = LLMProvider(config, proxy_provider=lambda: config.get("proxy", ""))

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
    if demo_active() and request.args.get("live") != "1":
        # 演示模式零外网请求: 避免无网/防火墙环境下外部健康探测阻塞 10s+
        return jsonify({
            "github": "online",
            "models": "online",
            "llm": "online" if llm.health() else "offline",
            "demo": True,
            "network": github.network_mode(),
        })
    body = sm.probe_all()
    body["network"] = github.network_mode()
    return jsonify(body)


@app.route("/api/radar")
def radar():
    q = request.args.get("q", "").strip()
    sort = request.args.get("sort", "stars").strip().lower()
    if sort not in ("stars", "updated", "forks"):
        sort = "stars"
    try:
        days = int(request.args.get("days", "7"))
    except ValueError:
        return to_error_response(ValidationError("days 必须是数字"))
    days = max(1, min(days, 90))
    try:
        if demo_active():
            items = list(demo_data.DEMO_RADAR)
            if q:
                low = q.lower()
                items = [it for it in items
                         if low in it["name"].lower() or low in (it["desc"] or "").lower()
                         or low in (it.get("lang") or "").lower()]
            if sort == "updated":
                items.sort(key=lambda it: it.get("pushed", ""), reverse=True)
            else:
                items.sort(key=lambda it: it.get("stars", 0), reverse=True)
            return jsonify({"ok": True, "items": items, "demo": True})
        if q:
            items = github.search_repos(q, sort=sort)
        else:
            items = github.new_models(days=days, sort=sort)
        return jsonify({"ok": True, "items": items})
    except Exception as e:
        body, status_code = _map_error(e)
        return jsonify(body), status_code


@app.route("/api/chat", methods=["POST"])
def chat():
    body_in = request.json or {}
    q = str(body_in.get("q") or "").strip()
    history = body_in.get("history")
    if not q:
        return jsonify({"ok": False, "code": "VALIDATION_ERROR", "message": "请输入问题"}), 400
    demo = demo_active()
    if demo:
        # 演示模式: 严格隔离真实 LLM, 统一使用内置问答, 绝不消耗真实 Token, 且标记 tag=DEMO_TAG
        fallback = _demo_chat_answer(q)
        db_add("chat", q, fallback, tag=demo_data.DEMO_TAG)
        return jsonify({"ok": True, "answer": fallback, "demo": True})
    try:
        answer = llm.ask(q, history=history)
        db_add("chat", q, answer)
        return jsonify({"ok": True, "answer": answer})
    except Exception as e:
        body, status_code = _map_error(e)
        return jsonify(body), status_code


def _demo_chat_answer(q):
    low = q.lower()
    for kw, idx in (("moe", 0), ("专家", 0), ("选", 1), ("对比", 1), ("qwen", 1),
                    ("deepseek", 1), ("演示", 2), ("离线", 2), ("没网", 2), ("断网", 2)):
        if kw in low:
            return demo_data.DEMO_CHAT[idx][1]
    return demo_data.DEMO_CHAT[0][1]


def _chunk_demo_text(text: str, step: int = 36):
    """把演示回答拆成多段增量块, 既让前端真实呈现流式渲染, 又保持 0 人工延迟。"""
    if not text:
        return
    for i in range(0, len(text), step):
        yield text[i:i + step]


@app.route("/api/chat/stream", methods=["POST"])
def chat_stream():
    """流式问答(SSE): 边生成边推给 UI, 支持可选多轮 history 上下文。

    事件协议:
      data: {"delta": "..."}   增量文本
      data: [DONE]             结束(完整答案此时落库)
      event: error             出错时(负载同 to_error_response: code/message)
    """
    body_in = request.json or {}
    q = str(body_in.get("q") or "").strip()
    history = body_in.get("history")
    if not q:
        return jsonify({"ok": False, "code": "VALIDATION_ERROR", "message": "请输入问题"}), 400

    def gen():
        chunks = []
        try:
            if demo_active():
                fallback = _demo_chat_answer(q)
                for piece in _chunk_demo_text(fallback):
                    yield f"data: {json.dumps({'delta': piece, 'demo': True}, ensure_ascii=False)}\n\n"
                db_add("chat", q, fallback, tag=demo_data.DEMO_TAG)
                yield "data: [DONE]\n\n"
                return
            for delta in llm.ask_stream(q, history=history):
                chunks.append(delta)
                yield f"data: {json.dumps({'delta': delta}, ensure_ascii=False)}\n\n"
            answer = "".join(chunks).strip()
            if answer:
                db_add("chat", q, answer)
            yield "data: [DONE]\n\n"
        except Exception as e:
            body, _ = _map_error(e)
            yield f"event: error\ndata: {json.dumps(body, ensure_ascii=False)}\n\n"

    return Response(stream_with_context(gen()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.route("/api/models")
def api_models():
    q = request.args.get("q", "").strip()
    try:
        days = int(request.args.get("days", "7"))
        limit = int(request.args.get("limit", "15"))
    except ValueError:
        return to_error_response(ValidationError("days/limit 必须是数字"))
    try:
        if demo_active():
            items = list(demo_data.DEMO_MODELS)
            if q:
                low = q.lower()
                items = [it for it in items if low in it["id"].lower() or low in (it.get("pipeline") or "").lower()]
            return jsonify({"ok": True, "items": items[:max(1, min(limit, 30))], "demo": True})
        items = models.recent_models(limit=limit, days=days, search=q)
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
        if demo:
            # 演示模式: 严格隔离真实 LLM 与外网请求, 直接返回内置报告, 保证 0 延迟 0 失败
            result = _demo_verify_result(text)
            db_add("verify", text, json.dumps(result, ensure_ascii=False)[:8000],
                   tag=demo_data.DEMO_TAG)
            return jsonify(result)
        result = models.verify(text, github, llm)
        result["text"] = text
        db_add("verify", text, json.dumps(result, ensure_ascii=False)[:8000],
               tag="")
        return jsonify(result)
    except Exception as e:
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
                        "providers": llm.list_providers(),
                        "presets": LLM_PRESETS})
    body = request.json or {}
    if body.get("set_active"):
        llm.set_active(body["set_active"])
        return jsonify({"ok": True})
    name = str(body.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "code": "VALIDATION_ERROR",
                        "message": "供应商名称不能为空", "error": "name required"}), 400
    llm.upsert(
        name,
        str(body.get("base_url") or ""),
        str(body.get("api_key") or ""),
        str(body.get("model") or ""),
        label=body.get("label"),
    )
    if body.get("make_active"):
        llm.set_active(name)
    return jsonify({"ok": True})


@app.route("/api/providers/presets")
def providers_presets():
    return jsonify({"ok": True, "presets": LLM_PRESETS})


@app.route("/api/providers/<name>", methods=["DELETE"])
def provider_delete(name):
    ok = llm.delete(name)
    if not ok:
        return jsonify({"ok": False, "code": "NOT_FOUND", "message": f"供应商 {name} 不存在"}), 404
    return jsonify({"ok": True, "active": config.get("active_provider", "")})


@app.route("/api/providers/test", methods=["POST"])
def providers_test():
    """测试连接: 用临时配置发一个最小请求(编辑已有供应商时若未重填 Key, 可回落已存 Key)。"""
    body = request.json or {}
    name = str(body.get("name") or "").strip()
    base_url = str(body.get("base_url") or "").strip()
    api_key = str(body.get("api_key") or "").strip()
    model = str(body.get("model") or "").strip()
    if not api_key and name:
        stored = (config.get("providers", {}) or {}).get(name, {}) or {}
        api_key = str(stored.get("api_key") or "").strip()
    if not (base_url and model):
        return jsonify({"ok": False, "code": "VALIDATION_ERROR",
                        "message": "Base URL 与模型必填", "error": "base_url/model 必填"}), 400
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 5,
    }).encode()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        with llm.http.open(base_url.rstrip("/") + "/chat/completions",
                           timeout=15, data=payload, headers=headers) as r:
            json.loads(r.read())
        return jsonify({"ok": True, "message": "连接成功 ✓"})
    except urllib.error.HTTPError as e:
        return jsonify({"ok": False, "error": f"HTTP {e.code}: {e.read().decode()[:150]}"})
    except urllib.error.URLError as e:
        return jsonify({"ok": False, "error": f"网络错误: {e.reason}"})
    except (TimeoutError, socket.timeout) as e:
        return jsonify({"ok": False, "error": f"网络错误: 连接超时 ({e})"})
    except Exception as e:
        return jsonify({"ok": False, "error": f"网络错误: {e}"})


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
    q = request.args.get("q", "").strip()
    try:
        limit = int(request.args.get("limit", "10"))
    except ValueError:
        return to_error_response(ValidationError("limit 必须是数字"))
    if limit < 1:
        limit = 1  # 负数在 SQLite 中等于无上限,钳制到最小 1
    rows = db_query(kind, limit=min(limit, 50), q=q)
    return jsonify({"ok": True, "items": rows})


@app.route("/api/history/<int:row_id>", methods=["DELETE"])
def history_delete(row_id):
    removed = db_delete_by_id(row_id)
    if not removed:
        return jsonify({"ok": False, "code": "NOT_FOUND", "message": "记录不存在"}), 404
    return jsonify({"ok": True, "removed": removed})


@app.route("/api/history/clear", methods=["POST"])
def history_clear():
    body = request.json or {}
    kind = str(body.get("kind") or "").strip()
    if kind not in ("chat", "verify", "photo_sheet"):
        return to_error_response(ValidationError("kind 必须是 chat / verify / photo_sheet"))
    removed = db_clear_kind(kind)
    return jsonify({"ok": True, "kind": kind, "removed": removed})


@app.route("/api/diagnostics")
def diagnostics():
    """导出脱敏的运行诊断摘要(绝对不含任何 API Key / Token)。"""
    prov = active_provider_cfg()
    active_name = config.get("active_provider", "")
    return jsonify({
        "ok": True,
        "app": "liodesktop",
        "version": APP_VERSION,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "demo_mode": demo_active(),
        "theme": config.get("theme", "dark"),
        "network": github.network_mode(),
        "github_token_configured": bool(config.get("github_token") or os.environ.get("GITHUB_TOKEN")),
        "active_provider": {
            "name": active_name,
            "model": prov.get("model", ""),
            "base_url": prov.get("base_url", ""),
            "has_key": bool(prov.get("api_key")),
            "ready": llm.health(),
        },
        "services": sm.status_map(),
        "history_counts": {
            "chat": db_count(kind="chat"),
            "verify": db_count(kind="verify"),
            "photo_sheet": db_count(kind="photo_sheet"),
            "demo_total": db_count(tag=demo_data.DEMO_TAG),
        },
        "logs_dir": logs_dir(),
    })


@app.route("/api/config", methods=["GET", "POST"])
def cfg():
    if request.method == "GET":
        # 不回传完整 key,只给掩码。
        # ⚠️ key 存在 provider 层（ask() 读那里），必须从这里读,否则设置页永远显示"未配置"。
        prov = active_provider_cfg()
        legacy = (config.get("deepseek", {}) or {}).get("api_key", "")
        key = prov.get("api_key") or legacy
        masked = (key[:4] + "..." + key[-4:]) if len(key) > 8 else ""
        gh_tok = str(config.get("github_token") or "").strip()
        return jsonify({
            "deepseek_configured": bool(key),
            "key_masked": masked,
            "github_token_configured": bool(gh_tok or os.environ.get("GITHUB_TOKEN")),
            "theme": config.get("theme"),
            "proxy": config.get("proxy", ""),
            "demo_mode": demo_active(),
            "version": APP_VERSION,
        })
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
        theme = str(body["theme"] or "").strip().lower()
        if theme in ("dark", "light", "system"):
            config.set("theme", theme)
    if "proxy" in body:
        config.set("proxy", (body.get("proxy") or "").strip())
        github.http.invalidate()   # 代理改了, 下次请求重新决策
        models.http.invalidate()
        llm.http.invalidate()
    if "github_token" in body:
        config.set("github_token", str(body.get("github_token") or "").strip())
    config.set("first_run", False)
    return jsonify({"ok": True})


# --- 漫展返图流水线 V1 -----------------------------------------------------
_PIPELINE_SCAN_CACHE: dict = {}


def _parse_canvas_size(body: dict):
    raw = body.get("canvas_size")
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            w, h = int(raw[0]), int(raw[1])
            if w > 0 and h > 0:
                return (w, h)
        except (TypeError, ValueError):
            pass
    return (CANVAS_WIDTH, CANVAS_HEIGHT)


@app.route("/api/pipeline/pick-folder", methods=["POST"])
def pipeline_pick_folder():
    """唤起原生文件夹选择框(优先使用 pywebview 窗口对话框, 降级为 macOS osascript)。"""
    body = request.json or {}
    prompt = str(body.get("prompt") or "请选择文件夹")[:80]
    try:
        import webview
        if getattr(webview, "windows", None):
            win = webview.windows[0]
            res = win.create_file_dialog(webview.FOLDER_DIALOG)
            if res and len(res) > 0:
                return jsonify({"ok": True, "path": str(res[0])})
            return jsonify({"ok": False, "cancelled": True, "message": "已取消选择"})
    except Exception:
        pass

    if sys.platform == "darwin":
        import subprocess
        try:
            proc = subprocess.run(  # noqa: S603
                ["/usr/bin/osascript", "-e", f'POSIX path of (choose folder with prompt "{prompt}")'],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return jsonify({"ok": True, "path": proc.stdout.strip()})
            return jsonify({"ok": False, "cancelled": True, "message": "已取消选择"})
        except Exception as e:
            return jsonify({"ok": False, "code": "DIALOG_ERROR", "message": f"无法唤起文件夹选择器: {e}"}), 400
    return jsonify({"ok": False, "code": "UNSUPPORTED_PLATFORM", "message": "请在输入框直接粘贴文件夹路径"}), 400


@app.route("/api/pipeline/scan", methods=["POST"])
def pipeline_scan():
    body = request.json or {}
    input_dir = str(body.get("input_dir") or "").strip()
    if not input_dir:
        return to_error_response(ValidationError("请提供输入目录路径"))
    include_thumbnails = bool(body.get("include_thumbnails", True))
    canvas_size = _parse_canvas_size(body)
    try:
        res = scan_directory(input_dir, include_thumbnails=include_thumbnails, canvas_size=canvas_size)
        _PIPELINE_SCAN_CACHE[res["input_dir"]] = res
        return jsonify(res)
    except Exception as e:
        err_body, status_code = _map_error(e)
        return jsonify(err_body), status_code


@app.route("/api/pipeline/plan", methods=["POST"])
def pipeline_plan():
    body = request.json or {}
    input_dir = str(body.get("input_dir") or "").strip()
    if not input_dir:
        return to_error_response(ValidationError("请先选择并扫描输入目录"))
    strategy = str(body.get("strategy") or "allow_rotation").strip()
    group_overrides = body.get("group_overrides")
    canvas_size = _parse_canvas_size(body)
    try:
        from pathlib import Path
        resolved_in = str(Path(input_dir).expanduser().resolve())
        scan_res = _PIPELINE_SCAN_CACHE.get(resolved_in)
        cached_cs = tuple(scan_res.get("canvas_size") or (CANVAS_WIDTH, CANVAS_HEIGHT)) if scan_res else None
        if not scan_res or body.get("rescan") or cached_cs != canvas_size:
            scan_res = scan_directory(resolved_in, include_thumbnails=True, canvas_size=canvas_size)
            _PIPELINE_SCAN_CACHE[resolved_in] = scan_res
        plan = plan_sheets(
            scan_res["photos"],
            strategy=strategy,
            group_overrides=group_overrides,
            canvas_size=canvas_size,
        )
        return jsonify(plan)
    except Exception as e:
        err_body, status_code = _map_error(e)
        return jsonify(err_body), status_code


@app.route("/api/pipeline/merge", methods=["POST"])
def pipeline_merge():
    body = request.json or {}
    input_dir = str(body.get("input_dir") or "").strip()
    output_dir = str(body.get("output_dir") or "").strip()
    if not input_dir or not output_dir:
        return to_error_response(ValidationError("请同时指定输入目录与独立的输出目录"))
    strategy = str(body.get("strategy") or "allow_rotation").strip()
    group_overrides = body.get("group_overrides")
    canvas_size = _parse_canvas_size(body)
    try:
        from pathlib import Path
        resolved_in = str(Path(input_dir).expanduser().resolve())
        scan_res = _PIPELINE_SCAN_CACHE.get(resolved_in)
        cached_cs = tuple(scan_res.get("canvas_size") or (CANVAS_WIDTH, CANVAS_HEIGHT)) if scan_res else None
        if not scan_res or body.get("rescan") or cached_cs != canvas_size:
            scan_res = scan_directory(resolved_in, include_thumbnails=False, canvas_size=canvas_size)
            _PIPELINE_SCAN_CACHE[resolved_in] = scan_res
        plan = plan_sheets(
            scan_res["photos"],
            strategy=strategy,
            group_overrides=group_overrides,
            canvas_size=canvas_size,
        )
        res = execute_plan(plan, output_dir=output_dir)
        return jsonify(res)
    except Exception as e:
        err_body, status_code = _map_error(e)
        return jsonify(err_body), status_code


@app.route("/api/pipeline/manifest")
def pipeline_manifest():
    manifest_path = str(request.args.get("path") or "").strip()
    if not manifest_path or not manifest_path.endswith(".manifest.json"):
        return to_error_response(ValidationError("请提供合法的 .manifest.json 文件路径"))
    from pathlib import Path
    p = Path(manifest_path).expanduser().resolve()
    if not p.is_file():
        return to_error_response(ValidationError("指定的 Manifest 文件不存在"))
    try:
        stem = p.name[: -len(".manifest.json")]
        companion_tif = p.parent / f"{stem}.tif"
        v = verify_published_sheet_pair(companion_tif, p)
        if not v["ok"]:
            raise PipelineValidationError(
                v["message"],
                code=v["code"],
            )
        return jsonify({"ok": True, "path": str(p), "manifest": v["manifest"]})
    except Exception as e:
        err_body, status_code = _map_error(e)
        return jsonify(err_body), status_code


@app.route("/api/pipeline/export-summary", methods=["POST"])
def pipeline_export_summary():
    body = request.json or {}
    output_dir = str(body.get("output_dir") or "").strip()
    manifests = body.get("manifests")
    save_to_file = bool(body.get("save_to_file", False))
    try:
        import uuid
        from pathlib import Path
        if not isinstance(manifests, list) or not manifests:
            if not output_dir:
                raise PipelineValidationError("请提供输出目录或 Manifest 列表")
            out_p = Path(output_dir).expanduser().resolve()
            if not out_p.is_dir():
                raise PipelineValidationError("输出目录不存在")
            audit = recover_and_audit_output_directory(out_p)
            manifests = audit["verified_manifests"]
        if not manifests:
            raise PipelineValidationError("未找到任何已通过完整性验证的 Manifest 记录")
        content = export_plan_summary_markdown(manifests)
        saved_path = ""
        if save_to_file and output_dir:
            out_p = Path(output_dir).expanduser().resolve()
            out_p.mkdir(parents=True, exist_ok=True)
            tmp_md = out_p / f".tmp.summary.{os.getpid()}.{uuid.uuid4().hex[:6]}.md"
            try:
                with open(tmp_md, "wb") as f:
                    f.write(content.encode("utf-8"))
                    f.flush()
                    os.fsync(f.fileno())
                for ver in range(1, 1000):
                    stem = "合版结果与圈脸清单" if ver == 1 else f"合版结果与圈脸清单_v{ver}"
                    cand = out_p / f"{stem}.md"
                    if cand.exists():
                        continue
                    try:
                        _atomic_link_no_overwrite(tmp_md, cand)
                        saved_path = str(cand)
                        break
                    except FileExistsError:
                        continue
            finally:
                if tmp_md.exists():
                    try:
                        tmp_md.unlink()
                    except OSError:
                        pass
        return jsonify({"ok": True, "content": content, "saved_path": saved_path})
    except Exception as e:
        err_body, status_code = _map_error(e)
        return jsonify(err_body), status_code


@app.route("/api/pipeline/open-output", methods=["POST"])
def pipeline_open_output():
    body = request.json or {}
    output_dir = str(body.get("output_dir") or "").strip()
    dry_run = bool(body.get("dry_run", False))
    if not output_dir:
        return to_error_response(ValidationError("请提供要打开的输出目录路径"))
    from pathlib import Path
    out_p = Path(output_dir).expanduser().resolve()
    if not out_p.is_dir():
        return to_error_response(ValidationError("输出目录尚不存在，请先执行合版"))
    if not dry_run and sys.platform == "darwin":
        import subprocess
        subprocess.Popen(["/usr/bin/open", str(out_p)])  # noqa: S603
    return jsonify({"ok": True, "output_dir": str(out_p)})


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(UI_DIR, "favicon.svg", mimetype="image/svg+xml")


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
    serve(app, host="127.0.0.1", port=port, threads=8)
    return port


if __name__ == "__main__":
    run()
