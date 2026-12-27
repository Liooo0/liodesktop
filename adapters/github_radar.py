"""GitHub 资讯雷达: 搜索新项目/新模型仓库(GitHub Search API, 免 token 或可选 GITHUB_TOKEN 提速)

网络走 adapters/net.SmartHttp: 配置代理 → 环境变量 → 本机 7890 探测 → 直连,
代理不可用时自动无缝回退直连, 不再硬编码 7890 端口。
"""
import datetime
import os
import urllib.error
import urllib.parse

from .base import Adapter
from .net import SmartHttp

ALLOWED_SORTS = ("stars", "updated", "forks")


class GitHubRadar(Adapter):
    name = "github"

    def __init__(self, proxy=None, proxy_provider=None, token_provider=None):
        """proxy: 显式固定代理(留空=走智能决策链); proxy_provider: 读应用配置的回调。"""
        self._fixed_proxy = proxy
        self._provider = proxy_provider
        self._token_provider = token_provider
        self.http = SmartHttp(proxy_provider=self._config_proxy)

    def _config_proxy(self):
        if self._fixed_proxy is not None:
            return self._fixed_proxy
        if self._provider:
            return self._provider() or ""
        return ""

    def _headers(self):
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "LioDesktop/0.3",
        }
        token = ""
        if self._token_provider:
            token = (self._token_provider() or "").strip()
        if not token:
            token = (os.environ.get("GITHUB_TOKEN") or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def health(self) -> bool:
        try:
            with self.http.open("https://api.github.com", timeout=4, headers=self._headers()) as r:
                return r.status == 200
        except Exception:
            return False

    def search_repos(self, query, sort="stars", order="desc", per_page=15):
        """搜索仓库。query 例: 'qwen created:>2026-08-10' """
        safe_sort = sort if sort in ALLOWED_SORTS else "stars"
        safe_order = "asc" if order == "asc" else "desc"
        safe_per_page = max(1, min(int(per_page or 15), 30))
        url = ("https://api.github.com/search/repositories?q=" +
               urllib.parse.quote(query) +
               f"&sort={safe_sort}&order={safe_order}&per_page={safe_per_page}")
        try:
            d = self.http.get_json(url, timeout=20, headers=self._headers())
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise RuntimeError("limit: GitHub Search API 触发频率限制, 请稍后再试或配置 GITHUB_TOKEN") from e
            raise RuntimeError(f"service: GitHub API 返回 HTTP {e.code}") from e
        except Exception as e:
            raise RuntimeError(f"network: github_search 失败 ({e})") from e
        out = []
        for item in d.get("items", []):
            out.append({
                "name": item["full_name"],
                "stars": item["stargazers_count"],
                "desc": (item.get("description") or "")[:160],
                "url": item["html_url"],
                "lang": item.get("language"),
                "created": item.get("created_at", "")[:10],
                "pushed": item.get("pushed_at", "")[:10],
                "topics": (item.get("topics") or [])[:4],
            })
        return out

    def new_models(self, days=7, sort="stars"):
        """近 N 天创建的 AI 相关仓库(按 star 或更新时间排序)"""
        days = max(1, min(int(days or 7), 90))
        since = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
        return self.search_repos(
            f"AI OR agent OR llm OR model created:>{since} stars:>50",
            sort=sort,
            per_page=20,
        )

    def network_mode(self):
        """当前走的是代理还是直连(供状态面板展示)。"""
        return self.http.describe()

