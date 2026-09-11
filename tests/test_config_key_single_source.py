"""/api/config 与 provider 层的一致性修复（2026-09-11）。

背景 bug：
    LLMProvider.ask() 从 config["providers"][<active>]["api_key"] 读 key，
    但 /api/config 的 GET/POST 读写的是 config["deepseek"]["api_key"]（历史位置）。
    结果：在设置页填了 API Key → key 存进老位置 → 聊天仍报「未配置任何 API」；
    同时设置页永远显示「未配置」，因为 GET 也读老位置。

修复：以 provider 层为单一事实源，老位置降级为兜底读取 + 写入时同步。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import core.config as core_config  # noqa: E402
import core.server as core_server  # noqa: E402
from core.server import app  # noqa: E402

client = app.test_client()

KEY = "sk-test-1234567890abcdef"


def _isolate(monkeypatch, tmp_path):
    """把 config 指向临时文件，并把模块级 config/llm 换成隔离实例。"""
    monkeypatch.setattr(core_config, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg = core_config.ConfigManager(path=str(tmp_path / "config.json"))
    monkeypatch.setattr(core_server, "config", cfg)
    from adapters.llm import LLMProvider
    monkeypatch.setattr(core_server, "llm", LLMProvider(cfg))
    return cfg


def test_get_reports_configured_when_key_in_provider_layer(monkeypatch, tmp_path):
    """key 在 provider 层时，GET 必须报已配置（原 bug 下会报未配置）。"""
    cfg = _isolate(monkeypatch, tmp_path)
    cfg.set("providers", {"deepseek": {"base_url": "https://api.deepseek.com",
                                       "api_key": KEY, "model": "deepseek-chat"}})
    cfg.set("active_provider", "deepseek")

    body = client.get("/api/config").get_json()
    assert body["deepseek_configured"] is True
    assert body["key_masked"] == KEY[:4] + "..." + KEY[-4:]


def test_get_falls_back_to_legacy_location(monkeypatch, tmp_path):
    """老配置文件只写了 deepseek.api_key 时，仍要能识别出已配置。"""
    cfg = _isolate(monkeypatch, tmp_path)
    cfg.set("deepseek", {"api_key": KEY, "base_url": "https://api.deepseek.com"})

    body = client.get("/api/config").get_json()
    assert body["deepseek_configured"] is True


def test_get_empty_when_no_key_anywhere(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    body = client.get("/api/config").get_json()
    assert body["deepseek_configured"] is False
    assert body["key_masked"] == ""


def test_post_writes_to_provider_layer_where_ask_reads_it(monkeypatch, tmp_path):
    """核心回归：设置页提交的 key 必须落到 ask() 实际读取的位置。"""
    cfg = _isolate(monkeypatch, tmp_path)

    resp = client.post("/api/config", json={"api_key": KEY})
    assert resp.status_code == 200 and resp.get_json()["ok"] is True

    stored = (cfg.get("providers", {}) or {}).get("deepseek", {}) or {}
    assert stored.get("api_key") == KEY, "key 必须写进 providers 层，否则 ask() 读不到"
    assert cfg.get("active_provider") == "deepseek", "首次配置要顺带设好 active_provider"
    # 历史位置同步保留，兼容老代码路径
    assert cfg.get("deepseek", {}).get("api_key") == KEY


def test_post_preserves_existing_base_url_and_model(monkeypatch, tmp_path):
    """只改 key 不能把 base_url/model 冲掉。"""
    cfg = _isolate(monkeypatch, tmp_path)
    cfg.set("providers", {"deepseek": {"base_url": "https://my.gateway/v1",
                                       "api_key": "old", "model": "my-model"}})
    cfg.set("active_provider", "deepseek")

    client.post("/api/config", json={"api_key": KEY})

    stored = cfg.get("providers", {})["deepseek"]
    assert stored["base_url"] == "https://my.gateway/v1"
    assert stored["model"] == "my-model"
    assert stored["api_key"] == KEY


def test_post_then_get_roundtrip(monkeypatch, tmp_path):
    """写入后立刻读回，必须一致（设置页刷新的实际路径）。"""
    _isolate(monkeypatch, tmp_path)
    client.post("/api/config", json={"api_key": KEY})
    body = client.get("/api/config").get_json()
    assert body["deepseek_configured"] is True
    assert body["key_masked"] == KEY[:4] + "..." + KEY[-4:]


def test_post_ignores_empty_key(monkeypatch, tmp_path):
    """空 key 不应该覆盖已有配置。"""
    cfg = _isolate(monkeypatch, tmp_path)
    cfg.set("providers", {"deepseek": {"base_url": "https://api.deepseek.com",
                                       "api_key": KEY, "model": "deepseek-chat"}})
    cfg.set("active_provider", "deepseek")

    client.post("/api/config", json={"api_key": "   "})

    stored = cfg.get("providers", {})["deepseek"]
    assert stored["api_key"] == KEY


def test_post_theme_still_works(monkeypatch, tmp_path):
    cfg = _isolate(monkeypatch, tmp_path)
    client.post("/api/config", json={"theme": "light"})
    assert cfg.get("theme") == "light"
