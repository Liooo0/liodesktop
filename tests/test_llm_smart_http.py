"""Regression tests for BLOCKING-02: LLM requests routed through SmartHttp.

Validates:
A. Normal network: LLM requests succeed and return parsed completion text.
B. Normal proxy: LLM requests route through configured proxy.
C. Bad proxy: Proxy failure triggers SmartHttp automatic fallback to direct connection.
D. Dead proxy port: 7890/dead port probe falls back immediately to direct without blocking.
E. Disconnected network: Timed out requests raise clear error within timeout, never hanging for 120s.
"""
import http.server
import json
import os
import socket
import sys
import threading
import time
import urllib.error
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import core.config as core_config
import core.server as core_server
from adapters.llm import LLMProvider
from adapters.net import SmartHttp
from core.server import app

client = app.test_client()


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(core_config, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg = core_config.ConfigManager(path=str(tmp_path / "config.json"))
    monkeypatch.setattr(core_server, "config", cfg)
    llm = LLMProvider(cfg, proxy_provider=lambda: cfg.get("proxy", ""))
    monkeypatch.setattr(core_server, "llm", llm)
    return cfg


def test_llm_has_smart_http():
    """LLMProvider must have an initialized SmartHttp instance."""
    cfg = core_server.config
    llm = LLMProvider(cfg)
    assert hasattr(llm, "http")
    assert isinstance(llm.http, SmartHttp)


def test_llm_normal_network():
    """A. Normal network: LLM request succeeds and parses OpenAI-compatible response."""
    class LLMHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.dumps({
                "choices": [{"message": {"content": "这是大模型的回答"}}]
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), LLMHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base_url = f"http://127.0.0.1:{srv.server_address[1]}"
        cfg = core_server.config
        cfg.set("providers", {"mock": {"base_url": base_url, "api_key": "sk-test", "model": "m"}})
        cfg.set("active_provider", "mock")

        llm = LLMProvider(cfg, proxy_provider=lambda: "")
        ans = llm.ask("你好")
        assert ans == "这是大模型的回答"
    finally:
        srv.shutdown()
        srv.server_close()


def test_llm_normal_proxy():
    """B. Normal proxy: LLM request routes through configured proxy."""
    cfg = core_server.config
    cfg.set("providers", {"mock": {"base_url": "https://api.example.com", "api_key": "sk-test", "model": "m"}})
    cfg.set("active_provider", "mock")

    llm = LLMProvider(cfg, proxy="http://127.0.0.1:8888")

    captured_proxies = []

    def mock_raw_open(url, proxy, timeout, data, headers, method):
        captured_proxies.append(proxy)
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({
            "choices": [{"message": {"content": "代理返回成功"}}]
        }).encode()
        mock_resp.__enter__.return_value = mock_resp
        return mock_resp

    llm.http._raw_open = mock_raw_open
    ans = llm.ask("测试代理")
    assert ans == "代理返回成功"
    assert captured_proxies == ["http://127.0.0.1:8888"]
    assert llm.http.last_mode == "proxy"


def test_llm_bad_proxy_fallback_to_direct():
    """C. Bad proxy: Proxy failure triggers SmartHttp automatic fallback to direct connection."""
    cfg = core_server.config
    cfg.set("providers", {"mock": {"base_url": "https://api.example.com", "api_key": "sk-test", "model": "m"}})
    cfg.set("active_provider", "mock")

    llm = LLMProvider(cfg, proxy="http://127.0.0.1:19999")

    captured_proxies = []

    def mock_raw_open(url, proxy, timeout, data, headers, method):
        captured_proxies.append(proxy)
        if proxy is not None:
            # Proxy connection fails
            raise urllib.error.URLError(ConnectionRefusedError("Connection refused"))
        # Direct fallback succeeds
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({
            "choices": [{"message": {"content": "直连回退成功"}}]
        }).encode()
        mock_resp.__enter__.return_value = mock_resp
        return mock_resp

    llm.http._raw_open = mock_raw_open
    ans = llm.ask("测试回退")
    assert ans == "直连回退成功"
    assert captured_proxies == ["http://127.0.0.1:19999", None], "Must try proxy first then direct fallback"
    assert llm.http.last_mode == "direct"


def test_llm_dead_7890_probe_falls_back_immediately(monkeypatch):
    """D. Dead port 7890 probe does not hang and resolves directly."""
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    cfg = core_server.config
    dead_port = _free_port()
    llm = LLMProvider(cfg, proxy_provider=lambda: "", http=SmartHttp(proxy_provider=lambda: "", probe=f"http://127.0.0.1:{dead_port}"))

    # Current proxy should immediately be None because probe port is not listening
    assert llm.http.current_proxy() is None

    cfg.set("providers", {"mock": {"base_url": "https://api.example.com", "api_key": "sk-test", "model": "m"}})
    cfg.set("active_provider", "mock")

    captured_proxies = []

    def mock_raw_open(url, proxy, timeout, data, headers, method):
        captured_proxies.append(proxy)
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({
            "choices": [{"message": {"content": "直连无等待"}}]
        }).encode()
        mock_resp.__enter__.return_value = mock_resp
        return mock_resp

    llm.http._raw_open = mock_raw_open
    ans = llm.ask("测试未开启7890")
    assert ans == "直连无等待"
    assert captured_proxies == [None]
    assert llm.http.last_mode == "direct"


def test_llm_network_disconnect_timeout_no_120s_hang():
    """E. Network disconnected: Must fail with explicit error quickly and never hang for 120s."""
    cfg = core_server.config
    cfg.set("providers", {"mock": {"base_url": "https://api.example.com", "api_key": "sk-test", "model": "m"}})
    cfg.set("active_provider", "mock")

    llm = LLMProvider(cfg, proxy_provider=lambda: "")

    def mock_raw_open(url, proxy, timeout, data, headers, method):
        # Simulate timeout
        time.sleep(0.05)
        raise socket.timeout("timed out")

    llm.http._raw_open = mock_raw_open

    t0 = time.time()
    with pytest.raises(RuntimeError) as exc_info:
        llm.ask("超时测试", timeout=1)
    duration = time.time() - t0

    assert duration < 5, f"Timeout took {duration}s, must not hang for 120s"
    assert "network:" in str(exc_info.value) or "连接超时" in str(exc_info.value)


def test_providers_test_endpoint_uses_smart_http(monkeypatch):
    """Test /api/providers/test routes through SmartHttp and handles errors gracefully."""
    captured = []

    def fake_open(url, timeout=None, data=None, headers=None, method=None):
        captured.append((url, timeout))
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": true}'
        mock_resp.__enter__.return_value = mock_resp
        return mock_resp

    monkeypatch.setattr(core_server.llm.http, "open", fake_open)

    resp = client.post("/api/providers/test", json={
        "base_url": "https://api.example.com/v1",
        "api_key": "sk-test-key",
        "model": "gpt-4o"
    })
    assert resp.status_code == 200
    assert resp.get_json()["ok"] is True
    assert len(captured) == 1
    assert captured[0][0] == "https://api.example.com/v1/chat/completions"
    assert captured[0][1] == 15
