"""Regression tests for BLOCKING-01: Demo verification isolation from live LLM.

Ensures that when demo mode is active (demo == true):
- Live LLM (LLMProvider.ask) is NEVER called (call_count == 0).
- ModelRadar.verify is NOT invoked.
- No network requests are made.
- Demo results are returned immediately regardless of API key presence or network status.
"""
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import core.config as core_config
import core.db as core_db
import core.server as core_server
from adapters.llm import LLMProvider
from core.server import app

client = app.test_client()


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """Isolate config and database for every test."""
    monkeypatch.setattr(core_config, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg = core_config.ConfigManager(path=str(tmp_path / "config.json"))
    monkeypatch.setattr(core_server, "config", cfg)
    monkeypatch.setattr(core_server, "llm", LLMProvider(cfg))
    monkeypatch.setattr(core_db, "DB_PATH", str(tmp_path / "history.db"))
    return cfg


def test_blocking_01_test_a_demo_without_key_and_without_network():
    """Test A: Demo = True, API Key = None, Network = Unavailable -> returns demo result immediately."""
    client.post("/api/demo/load")
    assert core_server.demo_active() is True
    assert core_server.llm.health() is False

    # Block all urllib network calls to simulate no network
    with patch("urllib.request.urlopen", side_effect=RuntimeError("NETWORK_DISCONNECTED")):
        resp = client.post("/api/verify", json={"text": "传闻 mistral-large-4 是 1T 参数 MoE, 4090 单卡能跑"})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["ok"] is True
        assert body["demo"] is True
        assert body["headline"]
        assert len(body["key_points"]) >= 3


def test_blocking_01_test_b_demo_with_key_and_network_available():
    """Test B: Demo = True, API Key = Valid, Network = Available -> returns demo result, NEVER calls real LLM."""
    client.post("/api/demo/load")
    cfg = core_server.config
    cfg.set("providers", {"deepseek": {"base_url": "https://api.deepseek.com", "api_key": "sk-real-valid-key", "model": "deepseek-chat"}})
    cfg.set("active_provider", "deepseek")
    assert core_server.demo_active() is True
    assert core_server.llm.health() is True

    # Spy on LLMProvider.ask
    spy_ask = MagicMock(return_value="REAL LLM OUTPUT SHOULD NOT APPEAR")
    with patch.object(core_server.llm, "ask", spy_ask):
        resp = client.post("/api/verify", json={"text": "传闻 mistral-large-4 是 1T 参数 MoE, 4090 单卡能跑"})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["ok"] is True
        assert body["demo"] is True
        assert spy_ask.call_count == 0, "LLMProvider.ask must NOT be called in demo mode"


def test_blocking_01_test_c_demo_with_key_and_network_unavailable():
    """Test C: Demo = True, API Key = Valid, Network = Unavailable -> returns demo result immediately without network wait."""
    client.post("/api/demo/load")
    cfg = core_server.config
    cfg.set("providers", {"deepseek": {"base_url": "https://api.deepseek.com", "api_key": "sk-real-valid-key", "model": "deepseek-chat"}})
    cfg.set("active_provider", "deepseek")
    assert core_server.demo_active() is True
    assert core_server.llm.health() is True

    # Simulate network failure or timeout
    with patch("urllib.request.urlopen", side_effect=TimeoutError("Network timeout")), \
         patch.object(core_server.llm, "ask", side_effect=RuntimeError("Should not reach LLM")):
        resp = client.post("/api/verify", json={"text": "传闻 mistral-large-4 是 1T 参数 MoE, 4090 单卡能跑"})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["ok"] is True
        assert body["demo"] is True


def test_blocking_01_test_d_strict_spy_zero_llm_calls():
    """Test D: Strict Mock / Spy proving LLMProvider.ask call count is strictly 0."""
    client.post("/api/demo/load")
    cfg = core_server.config
    cfg.set("providers", {"deepseek": {"base_url": "https://api.deepseek.com", "api_key": "sk-real-valid-key", "model": "deepseek-chat"}})
    cfg.set("active_provider", "deepseek")

    spy_ask = MagicMock()
    spy_models_verify = MagicMock()
    with patch.object(core_server.llm, "ask", spy_ask), \
         patch.object(core_server.models, "verify", spy_models_verify):
        resp = client.post("/api/verify", json={"text": "传 DeepSeek 将在本月发布 V4"})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["ok"] is True
        assert body["demo"] is True

        assert spy_ask.call_count == 0, "LLMProvider.ask call count must strictly be 0"
        assert spy_models_verify.call_count == 0, "ModelRadar.verify call count must strictly be 0"
