"""模型情报雷达: HuggingFace 新模型追踪 + 消息真伪核验(证据收集→LLM评级)

网络走 adapters/net.SmartHttp: 配置代理 → 环境变量 → 本机 7890 探测 → 直连,
代理不可用时自动无缝回退直连。
"""
import datetime
import json
import re
import urllib.error
import urllib.parse

from .base import Adapter
from .net import SmartHttp


class ModelRadar(Adapter):
    name = "models"

    def __init__(self, proxy=None, proxy_provider=None):
        self._fixed_proxy = proxy
        self._provider = proxy_provider
        self.http = SmartHttp(proxy_provider=self._config_proxy)

    def _config_proxy(self):
        if self._fixed_proxy is not None:
            return self._fixed_proxy
        if self._provider:
            return self._provider() or ""
        return ""

    def health(self) -> bool:
        try:
            with self.http.open("https://huggingface.co/api/models?limit=1", timeout=8) as r:
                return r.status == 200
        except Exception:
            return False

    def recent_models(self, limit=15, days=7):
        """近 N 天更新的模型(按最后修改排序)"""
        since = datetime.date.today() - datetime.timedelta(days=days)
        url = ("https://huggingface.co/api/models?sort=lastModified&direction=-1"
               f"&limit={limit * 3}")
        try:
            items = self.http.get_json(url, timeout=20)
        except Exception as e:
            raise RuntimeError(f"hf_recent: {e}") from e
        out = []
        for it in items:
            mod = (it.get("lastModified") or "")[:10]
            try:
                mod_date = datetime.date.fromisoformat(mod)
            except Exception:
                continue
            if mod_date < since:
                continue
            tags = it.get("tags", [])
            size = next((t for t in tags if re.fullmatch(r"\d+[MBK]?", t)), "")
            out.append({
                "id": it.get("id", ""),
                "downloads": it.get("downloads", 0),
                "likes": it.get("likes", 0),
                "size": size,
                "modified": mod,
                "url": f"https://huggingface.co/{it.get('id', '')}",
                "pipeline": next((t for t in tags if t.startswith(("text-generation", "text-to-speech",
                                                                  "image", "audio", "automatic"))), ""),
            })
            if len(out) >= limit:
                break
        return out

    def lookup_model(self, model_id):
        """查单个模型元数据;401/404 时用 search 兜底(真实id常带org)"""
        url = "https://huggingface.co/api/models/" + urllib.parse.quote(model_id)
        try:
            it = self.http.get_json(url, timeout=15)
        except urllib.error.HTTPError as e:
            if e.code not in (401, 404):
                return {"error": str(e.code)}
            # search 兜底: 找最匹配的模型
            try:
                su = ("https://huggingface.co/api/models?search=" +
                      urllib.parse.quote(model_id) + "&limit=1")
                arr = self.http.get_json(su, timeout=15)
                if not arr:
                    return None
                it = arr[0]
            except Exception as e2:
                return {"error": f"search: {e2}"}
        except Exception as e:
            return {"error": str(e)}
        tags = it.get("tags", [])
        return {
            "id": it.get("id", ""),
            "downloads": it.get("downloads", 0),
            "likes": it.get("likes", 0),
            "modified": it.get("lastModified", "")[:10],
            "library": next((t for t in tags if t in ("transformers", "vllm", "safetensors", "gguf", "diffusers")), ""),
            "license": next((t for t in tags if t.startswith("license:")), "")[8:],
            "size": next((t for t in tags if re.fullmatch(r"\d+[MBK]?", t)), ""),
            "url": f"https://huggingface.co/{it.get('id', '')}",
        }

    def extract_model_names(self, text):
        """从消息文本提取候选模型名(如 qwen3.8-27b / deepseek-v4 / llama-4-27b)"""
        pats = [
            r"[a-z][a-z0-9-]*(?:-\d+(?:\.\d+)?(?:[a-z-]+\d*[bBmM]?)?)",
            r"qwen[0-9.]*-[0-9]+[a-z]*\d*[bB]",
        ]
        names = set()
        for pat in pats:
            for m in re.finditer(pat, text.lower()):
                s = m.group(0)
                if any(k in s for k in ("qwen", "deepseek", "llama", "gemma", "mistral", "gpt", "claude",
                                        "glm", "kimi", "yi", "phi", "olmo", "minicpm", "ernie", "doubao")):
                    names.add(s)
        return list(names)[:3]

    def collect_evidence(self, names, github_radar):
        """对每个候选模型名收集一手证据。

        返回 (evidence_texts, sources): 前者是给 LLM 看的扁平文本,
        后者是给 UI 渲染的「可点击溯源卡片」。
        """
        evidence, sources = [], []
        for n in names:
            info = self.lookup_model(n)
            if info and "error" not in info:
                evidence.append(f"HF模型[{n}]: 下载{info['downloads']} 许可{info.get('license','?')} "
                                f"库{info.get('library','?')} 大小{info.get('size','?')} 更新{info['modified']}")
                sources.append({
                    "kind": "hf",
                    "label": f"HuggingFace · {info.get('id') or n}",
                    "url": info.get("url", f"https://huggingface.co/{n}"),
                    "detail": f"下载 {info.get('downloads', 0)} · 许可 {info.get('license') or '未知'} · "
                              f"更新 {info.get('modified', '')}",
                })
            else:
                detail = info if isinstance(info, dict) else "404"
                evidence.append(f"HF模型[{n}]: 未找到或查询失败({detail})")
                sources.append({
                    "kind": "hf-miss",
                    "label": f"HuggingFace · {n}(未检索到)",
                    "url": f"https://huggingface.co/models?search={n}",
                    "detail": "官方模型库无同名条目, 这是判定「证据不足/谣言」的关键信号",
                })
            # GitHub 官方 repo
            try:
                repos = github_radar.search_repos(n, per_page=3)
                for rp in repos[:2]:
                    evidence.append(f"GitHub[{rp['name']}]: ★{rp['stars']} {rp['lang'] or ''} 更新{rp['pushed']}")
                    sources.append({
                        "kind": "github",
                        "label": f"GitHub · {rp['name']}",
                        "url": rp["url"],
                        "detail": f"★{rp['stars']} · {rp['lang'] or '未知语言'} · 最近推送 {rp['pushed']}",
                    })
            except Exception as e:
                evidence.append(f"GitHub查询[{n}]失败: {e}")
        return evidence, sources

    def verify(self, text, github_radar, deepseek_adapter):
        """核验消息: 提取模型名→HF查证→GitHub查官方repo→LLM评级→结构化报告"""
        from core.report import normalize_rating, parse_verdict

        names = self.extract_model_names(text)
        if not names:
            empty = {
                "ok": True, "models": [], "evidence": [], "sources": [],
                "rating": normalize_rating("insufficient"),
                "key_points": [], "inquiry_angles": [],
                "headline": "未在消息中识别出已知模型名",
                "report": "未在消息中识别出已知模型名(仅支持 qwen/deepseek/llama/claude 等常见系列)。",
            }
            return empty

        evidence, sources = self.collect_evidence(names, github_radar)

        prompt = f"""你是 LioDesktop 情报核验台的资深分析师。请核验以下 AI 模型传闻。

传闻: {text}

一手证据:
{chr(10).join(evidence) if evidence else '(无)'}

只输出一个 JSON 对象(不要任何额外说明文字), 字段如下:
{{
  "verdict": "confirmed | partial | rumor | insufficient 四选一",
  "confidence": 0-100 的整数,
  "headline": "一句话结论(30 字内)",
  "key_points": ["核心事实1(必须引用证据里的数字)", "核心事实2", "核心事实3"],
  "inquiry_angles": ["质询建议1(下一步该追问什么)", "质询建议2"],
  "report": "详细分析正文, 用 Markdown 列表, 逐条判断传闻说法并指出常见误区"
}}

判定口径:
- confirmed: 官方模型卡/仓库可对应, 参数与说法一致
- partial: 主体成立但存在夸大(如"媲美旗舰"这类营销话术)
- rumor: 官方渠道查无此物, 证据与说法冲突
- insufficient: 公开渠道无一手证据可交叉验证"""
        try:
            pro_model = getattr(deepseek_adapter, "PRO_MODEL", None)
            raw = deepseek_adapter.ask(prompt, temperature=0.2, max_tokens=900, model=pro_model)
            parsed = parse_verdict(raw, fallback_text="\n".join(evidence))
        except Exception as e:
            fallback = f"(LLM核验失败: {e}) 以下为原始证据:\n" + "\n".join(evidence)
            parsed = parse_verdict("", fallback_text="\n".join(evidence))
            parsed["report"] = fallback

        return {"ok": True, "models": names, "evidence": evidence,
                "sources": sources, **parsed}

