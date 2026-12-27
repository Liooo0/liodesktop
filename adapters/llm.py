"""通用 LLM Provider(OpenAI 兼容协议): 一套代码覆盖市面大多数 API
预设: DeepSeek / 阿里百炼Qwen / OpenAI / Kimi / GLM / Ollama / OpenRouter
错误分层: auth / limit / network / service

所有请求(含普通问答 ask 与流式问答 ask_stream)统一经由 adapters/net.SmartHttp 发出,
自动遵守应用代理设置、环境变量、本地代理探测与直连回退。
"""
import json
import socket
import urllib.error

from .base import Adapter
from .net import SmartHttp

STREAM_DEFAULT_SYSTEM = "你是 LioDesktop 的 AI 助手,回答简洁准确,用中文。"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"
MAX_HISTORY_TURNS = 10

PRESETS = {
    "deepseek":   {"label": "DeepSeek",    "base_url": "https://api.deepseek.com",                           "model": DEFAULT_DEEPSEEK_MODEL},
    "qwen":       {"label": "阿里百炼Qwen", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",  "model": "qwen-plus"},
    "openai":     {"label": "OpenAI",      "base_url": "https://api.openai.com/v1",                          "model": "gpt-4o-mini"},
    "kimi":       {"label": "Kimi",        "base_url": "https://api.moonshot.cn/v1",                         "model": "moonshot-v1-8k"},
    "glm":        {"label": "智谱GLM",     "base_url": "https://open.bigmodel.cn/api/paas/v4",               "model": "glm-4-flash"},
    "ollama":     {"label": "Ollama本地",  "base_url": "http://127.0.0.1:11434/v1",                          "model": "qwen2.5:7b"},
    "openrouter": {"label": "OpenRouter",  "base_url": "https://openrouter.ai/api/v1",                       "model": "openai/gpt-4o-mini"},
}


def _is_local_base(base_url: str) -> bool:
    low = (base_url or "").strip().lower()
    return low.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]"))


def _build_messages(question: str, system=None, history=None):
    """组装 OpenAI 兼容 messages 数组(带可选多轮上下文, 自动裁剪与清洗)。"""
    msgs = [{"role": "system", "content": system or STREAM_DEFAULT_SYSTEM}]
    if isinstance(history, (list, tuple)):
        cleaned = []
        for item in history[-(MAX_HISTORY_TURNS * 2):]:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "").strip().lower()
            content = str(item.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                cleaned.append({"role": role, "content": content[:4000]})
        msgs.extend(cleaned)
    msgs.append({"role": "user", "content": question})
    return msgs


def _map_http_error(e: urllib.error.HTTPError, label: str) -> RuntimeError:
    try:
        body = e.read().decode("utf-8", "replace")[:200]
    except Exception:
        body = ""
    tag = label or "LLM"
    if e.code == 401:
        return RuntimeError(f"auth: API Key 无效({tag})")
    if e.code == 402:
        return RuntimeError(f"limit: 余额不足({tag})")
    if e.code == 429:
        return RuntimeError(f"limit: 请求过于频繁({tag})")
    return RuntimeError(f"service: {tag} {e.code} {body}")


class LLMProvider(Adapter):
    name = "llm"

    def __init__(self, config, proxy=None, proxy_provider=None, http=None):
        self.config = config
        self._fixed_proxy = proxy
        self._provider = proxy_provider
        self.http = http or SmartHttp(proxy_provider=self._config_proxy, timeout=30)

    def _config_proxy(self):
        if self._fixed_proxy is not None:
            return self._fixed_proxy
        if self._provider:
            return self._provider() or ""
        if hasattr(self.config, "get"):
            return self.config.get("proxy", "") or ""
        return ""

    def active(self):
        """当前激活的 provider 配置"""
        providers = self.config.get("providers", {}) or {}
        active = self.config.get("active_provider", "deepseek")
        return providers.get(active, {}) or {}

    def _active_label(self, provider_cfg: dict) -> str:
        active = self.config.get("active_provider", "")
        return (
            provider_cfg.get("label")
            or PRESETS.get(active, {}).get("label")
            or active
            or "LLM"
        )

    def health(self) -> bool:
        p = self.active()
        return bool(p.get("api_key") or _is_local_base(p.get("base_url", "")))

    def list_providers(self):
        providers = self.config.get("providers", {}) or {}
        out = []
        for k, v in providers.items():
            if not isinstance(v, dict):
                continue
            item = {kk: vv for kk, vv in v.items() if kk != "api_key"}
            item["name"] = k
            item.setdefault("label", PRESETS.get(k, {}).get("label", k))
            key = str(v.get("api_key") or "")
            item["has_key"] = bool(key)
            item["key_masked"] = (key[:4] + "..." + key[-4:]) if len(key) > 8 else ""
            out.append(item)
        return out

    def upsert(self, name, base_url, api_key, model, label=None, preserve_empty_key=True):
        """新增或更新供应商配置。

        preserve_empty_key=True 时, 若该供应商已存在且本次 api_key 留空,
        保留原有 Key(便于用户仅改模型或 Base URL 而不必重新输入密钥)。
        """
        providers = dict(self.config.get("providers", {}) or {})
        existing = providers.get(name) if isinstance(providers.get(name), dict) else {}
        clean_key = (api_key or "").strip()
        if not clean_key and preserve_empty_key and existing.get("api_key"):
            clean_key = str(existing.get("api_key") or "").strip()
        resolved_label = (
            (label or "").strip()
            or existing.get("label")
            or PRESETS.get(name, {}).get("label")
            or name
        )
        providers[name] = {
            "label": resolved_label,
            "base_url": (base_url or existing.get("base_url") or "").strip(),
            "api_key": clean_key,
            "model": (model or existing.get("model") or "").strip(),
        }
        self.config.set("providers", providers)

    def delete(self, name) -> bool:
        """删除指定供应商; 若删的是当前激活项, 自动切换到剩余第一项或清空。"""
        providers = dict(self.config.get("providers", {}) or {})
        if name not in providers:
            return False
        del providers[name]
        self.config.set("providers", providers)
        if self.config.get("active_provider") == name:
            next_active = next(iter(providers.keys()), "")
            self.config.set("active_provider", next_active)
        return True

    def set_active(self, name):
        self.config.set("active_provider", name)

    def _validate_active(self):
        p = self.active()
        if not p:
            raise RuntimeError("auth: 未配置任何 API,请到设置页配置")
        if not (p.get("api_key") or _is_local_base(p.get("base_url", ""))):
            raise RuntimeError("auth: 当前供应商缺少 API Key,请到设置页配置")
        if not (p.get("base_url") or "").strip():
            raise RuntimeError("auth: 当前供应商缺少 Base URL,请到设置页配置")
        return p

    def ask(self, question, system=None, temperature=0.3, max_tokens=800, model=None, timeout=30, history=None):
        """model 显式指定则覆盖供应商默认模型(核验台的深度分析会传 Pro 档)。"""
        p = self._validate_active()
        label = self._active_label(p)
        base = p["base_url"].rstrip("/")
        url = base + "/chat/completions"
        payload = json.dumps({
            "model": (model or "").strip() or p.get("model") or DEFAULT_DEEPSEEK_MODEL,
            "messages": _build_messages(question, system=system, history=history),
            "max_tokens": max_tokens,
            "temperature": temperature,
        }).encode()
        headers = {"Content-Type": "application/json"}
        if p.get("api_key"):
            headers["Authorization"] = f"Bearer {p['api_key']}"
        try:
            with self.http.open(url, timeout=timeout, data=payload, headers=headers) as r:
                return json.loads(r.read())["choices"][0]["message"]["content"].strip()
        except urllib.error.HTTPError as e:
            raise _map_http_error(e, label)
        except urllib.error.URLError as e:
            raise RuntimeError(f"network: 无法连接 {label}({e.reason})")
        except (TimeoutError, socket.timeout) as e:
            raise RuntimeError(f"network: 连接超时 {label}({e})")
        except Exception as e:
            raise RuntimeError(f"network: 无法连接 {label}({e})")

    def ask_stream(self, question, system=None, temperature=0.3, max_tokens=800,
                   model=None, timeout=60, history=None):
        """流式提问: 逐块 yield 增量文本(OpenAI 兼容 SSE 解析)。

        与 ask() 共享同一套 SmartHttp 代理弹性层、鉴权与错误映射;
        对上游返回的 data: 行做容错解析, 无法解析的块跳过不中断。
        """
        p = self._validate_active()
        label = self._active_label(p)
        base = p["base_url"].rstrip("/")
        url = base + "/chat/completions"
        payload = json.dumps({
            "model": (model or "").strip() or p.get("model") or DEFAULT_DEEPSEEK_MODEL,
            "messages": _build_messages(question, system=system, history=history),
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
        }).encode()
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if p.get("api_key"):
            headers["Authorization"] = f"Bearer {p['api_key']}"
        try:
            with self.http.open(url, timeout=timeout, data=payload, headers=headers) as r:
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    delta = ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content")
                    if delta:
                        yield delta
        except urllib.error.HTTPError as e:
            raise _map_http_error(e, label)
        except urllib.error.URLError as e:
            raise RuntimeError(f"network: 无法连接 {label}({e.reason})")
        except (TimeoutError, socket.timeout) as e:
            raise RuntimeError(f"network: 连接超时 {label}({e})")
        except Exception as e:
            raise RuntimeError(f"network: 无法连接 {label}({e})")
