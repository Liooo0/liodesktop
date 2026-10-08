"""智能网络层: 代理探测 + 直连平滑回退

历史痛点: GitHubRadar / ModelRadar 硬编码 proxy="http://127.0.0.1:7890"。
机器上没开这个端口时, 所有外网请求直接 "Connection refused" 报错,
界面一片红 —— 现场演示直接翻车。

现在的决策链(逐级降级, 任何一级不通都平滑落到直连):
    1. 应用配置里的自定义代理 (设置页可填)
    2. 环境变量 HTTPS_PROXY / HTTP_PROXY
    3. 探测本机 127.0.0.1:7890 是否真的有人监听
    4. 直连 (Direct Connection)

双向容错: 走代理的请求若抛连接类错误, 自动去掉代理直连重试一次。
"""
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request

# 最常见的本地代理端口(Clash / V2Ray 默认)
PROBE_PROXY = "http://127.0.0.1:7890"

# 显式直连的写法: 配置里填这些等价于"不用代理"
DIRECT_WORDS = ("", "direct", "none", "off", "直连")

# 连接类异常 —— 只有这些才值得回退直连重试;
# HTTPError(404/401 等) 是服务器真实响应, 重试没有意义。
_CONN_ERRORS = (urllib.error.URLError, socket.timeout, ConnectionError, OSError)


def _proxy_host_port(proxy, default_port=7890):
    """把 'http://127.0.0.1:7890' / '127.0.0.1:7890' 解析成 (host, port)。"""
    raw = (proxy or "").strip()
    if "://" not in raw:
        raw = "http://" + raw
    u = urllib.parse.urlparse(raw)
    return u.hostname, (u.port or default_port)


def proxy_alive(proxy, timeout=0.4):
    """TCP 探测代理端口是否真的有服务在监听(不发起 HTTP 请求, 快且无副作用)。"""
    try:
        host, port = _proxy_host_port(proxy)
        if not host:
            return False
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def resolve_proxy(configured="", env=None, probe=PROBE_PROXY):
    """代理决策链。返回可用的代理地址, 或 None 表示直连。纯函数, 便于单测。"""
    env = os.environ if env is None else env
    cand = (configured or "").strip()
    if cand:
        # 用户在设置页明确指定了代理, 就尊重它(即使探测不通, 也交给回退逻辑兜底)
        return None if cand.lower() in DIRECT_WORDS else cand
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = (env.get(key) or "").strip()
        if val:
            return val
    if probe and proxy_alive(probe):
        return probe
    return None


def build_opener(proxy=None):
    """构造 opener。proxy 为空时显式清空 ProxyHandler, 确保是"真直连"而不是
    又被环境变量悄悄带进代理。"""
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    else:
        handler = urllib.request.ProxyHandler({})
    return urllib.request.build_opener(handler)


class SmartHttp:
    """带代理探测与直连回退的 HTTP 客户端。

    proxy_provider: 无参 callable, 返回应用配置里的代理字符串(可热更新)。
    """

    def __init__(self, proxy_provider=None, probe=PROBE_PROXY, timeout=20):
        self._proxy_provider = proxy_provider or (lambda: "")
        self.probe = probe
        self.timeout = timeout
        self.last_mode = "unknown"   # proxy | direct, 供状态面板展示
        self._cached = None
        self._resolved = False

    # --- 代理决策 -------------------------------------------------------
    def current_proxy(self, refresh=False):
        if refresh or not self._resolved:
            self._cached = resolve_proxy(self._proxy_provider(), probe=self.probe)
            self._resolved = True
        return self._cached

    def invalidate(self):
        """配置变更后调用, 下次请求重新决策。"""
        self._resolved = False

    def describe(self):
        p = self.current_proxy()
        return {"proxy": p or "", "mode": "direct" if not p else "proxy"}

    # --- 请求 -----------------------------------------------------------
    def open(self, url, timeout=None, data=None, headers=None, method=None):
        """发起请求。先按决策链走; 代理连接失败则自动直连重试一次。"""
        timeout = timeout or self.timeout
        proxy = self.current_proxy()
        try:
            resp = self._raw_open(url, proxy, timeout, data, headers, method)
            self.last_mode = "proxy" if proxy else "direct"
            return resp
        except urllib.error.HTTPError:
            raise
        except _CONN_ERRORS as e:
            if not proxy:
                raise
            # 代理挂了/端口没开 → 无感降级直连
            self._cached = None
            self._resolved = True
            try:
                resp = self._raw_open(url, None, timeout, data, headers, method)
            except Exception:
                raise e
            self.last_mode = "direct"
            return resp

    def _raw_open(self, url, proxy, timeout, data, headers, method):
        req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        return build_opener(proxy).open(req, timeout=timeout)

    def get_json(self, url, timeout=None, headers=None):
        with self.open(url, timeout=timeout, headers=headers) as r:
            return json.loads(r.read())
