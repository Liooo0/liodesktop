"""Test idempotency of demo data loading."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import core.config as core_config
import core.db as core_db
import core.demo as core_demo
import core.server as core_server
from adapters.llm import LLMProvider
from core.server import app

client = app.test_client()


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(core_config, "CONFIG_PATH", str(tmp_path / "config.json"))
    cfg = core_config.ConfigManager(path=str(tmp_path / "config.json"))
    monkeypatch.setattr(core_server, "config", cfg)
    monkeypatch.setattr(core_server, "llm", LLMProvider(cfg))
    monkeypatch.setattr(core_db, "DB_PATH", str(tmp_path / "history.db"))
    return cfg


def test_load_demo_data_is_idempotent_and_preserves_real_data():
    """Consecutive load_demo_data calls should not duplicate demo rows, and must preserve real data."""
    # 1. Add real user data
    core_db.db_add("chat", "用户真实问题1", "用户真实回答1")
    core_db.db_add("verify", "用户真实核验", "用户真实报告")

    # 2. First load
    stats1 = core_demo.load_demo_data()
    assert stats1["verify_records"] == 2
    assert stats1["chat_records"] == 3

    # 3. Second load
    stats2 = core_demo.load_demo_data()
    assert stats2["verify_records"] == 2, "Demo verify records must not double"
    assert stats2["chat_records"] == 3, "Demo chat records must not double"

    # 4. Third load via HTTP endpoint
    resp = client.post("/api/demo/load")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["stats"]["verify_records"] == 2
    assert body["stats"]["chat_records"] == 3

    # 5. Check real data is intact
    chat_rows = core_db.db_query("chat", limit=20)
    verify_rows = core_db.db_query("verify", limit=20)

    # Total rows = 1 real + 3 demo for chat = 4
    # Total rows = 1 real + 2 demo for verify = 3
    assert len(chat_rows) == 4
    assert len(verify_rows) == 3

    real_chats = [r for r in chat_rows if r["tag"] != core_demo.DEMO_TAG]
    real_verifies = [r for r in verify_rows if r["tag"] != core_demo.DEMO_TAG]
    assert len(real_chats) == 1 and real_chats[0]["query"] == "用户真实问题1"
    assert len(real_verifies) == 1 and real_verifies[0]["query"] == "用户真实核验"
