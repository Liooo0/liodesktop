"""/api/history 接口测试: limit 参数校验与边界钳制(回归: 非法值曾导致未捕获异常)"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import core.db  # noqa: E402
from core.server import app  # noqa: E402

client = app.test_client()


def _use_tmp_db(monkeypatch, tmp_path):
    """把历史库指到临时目录,避免读写真实 ~/.liodesktop 数据"""
    monkeypatch.setattr(core.db, "DB_PATH", str(tmp_path / "history_test.db"))


def _seed_rows(n):
    for i in range(n):
        core.db.db_add("pytest-kind", f"q{i}", f"r{i}")


def test_history_limit_non_numeric_returns_400(monkeypatch, tmp_path):
    _use_tmp_db(monkeypatch, tmp_path)
    resp = client.get("/api/history?limit=abc")
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "VALIDATION_ERROR"


def test_history_default_limit_is_10(monkeypatch, tmp_path):
    _use_tmp_db(monkeypatch, tmp_path)
    _seed_rows(12)
    resp = client.get("/api/history?kind=pytest-kind")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True
    assert len(body["items"]) == 10


def test_history_limit_respected(monkeypatch, tmp_path):
    _use_tmp_db(monkeypatch, tmp_path)
    _seed_rows(5)
    resp = client.get("/api/history?kind=pytest-kind&limit=2")
    assert resp.status_code == 200
    assert len(resp.get_json()["items"]) == 2


def test_history_limit_capped_at_50(monkeypatch, tmp_path):
    _use_tmp_db(monkeypatch, tmp_path)
    _seed_rows(60)
    resp = client.get("/api/history?kind=pytest-kind&limit=9999")
    assert resp.status_code == 200
    assert len(resp.get_json()["items"]) == 50


def test_history_negative_limit_clamped_to_1(monkeypatch, tmp_path):
    # SQLite 中负数 LIMIT 等于"无上限",必须钳制而不是透传
    _use_tmp_db(monkeypatch, tmp_path)
    _seed_rows(3)
    resp = client.get("/api/history?kind=pytest-kind&limit=-5")
    assert resp.status_code == 200
    assert len(resp.get_json()["items"]) == 1


def test_history_zero_limit_clamped_to_1(monkeypatch, tmp_path):
    _use_tmp_db(monkeypatch, tmp_path)
    _seed_rows(3)
    resp = client.get("/api/history?kind=pytest-kind&limit=0")
    assert resp.status_code == 200
    assert len(resp.get_json()["items"]) == 1


def test_history_unknown_kind_empty(monkeypatch, tmp_path):
    _use_tmp_db(monkeypatch, tmp_path)
    _seed_rows(3)
    resp = client.get("/api/history?kind=no-such-kind&limit=5")
    assert resp.status_code == 200
    assert resp.get_json()["items"] == []
