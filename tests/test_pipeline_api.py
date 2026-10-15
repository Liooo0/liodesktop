"""漫展返图流水线 Flask API 与前端静态契约集成测试 (TDD)"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core.config as core_config  # noqa: E402
import core.db as core_db  # noqa: E402
import core.server as core_server  # noqa: E402
from core.server import app  # noqa: E402
from tests.test_photo_pipeline import make_synthetic_rgb_icc, write_test_tiff  # noqa: E402

client = app.test_client()


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    """隔离测试配置与 SQLite 数据库, 不触碰用户真实目录。"""
    cfg_path = str(tmp_path / "config.json")
    monkeypatch.setattr(core_config, "CONFIG_PATH", cfg_path)
    cfg = core_config.ConfigManager(path=cfg_path)
    monkeypatch.setattr(core_server, "config", cfg)
    monkeypatch.setattr(core_db, "DB_PATH", str(tmp_path / "history.db"))
    return cfg


def _create_sample_input_tree(base_dir: Path) -> Path:
    in_dir = base_dir / "input_photos"
    (in_dir / "Frieren").mkdir(parents=True)
    (in_dir / "Fern").mkdir(parents=True)
    icc = make_synthetic_rgb_icc("Display P3")

    # Frieren: 2 张竖图 (80×120) + 1 张横图 (120×80, Orientation=6 存储为 120×80 -> 摆正后为 80×120 竖图) + 1 张真横图 (120×80)
    write_test_tiff(in_dir / "Frieren" / "01.tif", np.full((120, 80, 3), 10000, dtype=np.uint16), icc_bytes=icc)
    write_test_tiff(in_dir / "Frieren" / "02.tif", np.full((120, 80, 3), 20000, dtype=np.uint16), icc_bytes=icc)
    write_test_tiff(in_dir / "Frieren" / "03_horiz.tif", np.full((80, 120, 3), 30000, dtype=np.uint16), icc_bytes=icc)

    # Fern: 1 张横图 (120×80)
    write_test_tiff(in_dir / "Fern" / "01_land.tif", np.full((80, 120, 3), 40000, dtype=np.uint16), icc_bytes=icc)
    return in_dir


def test_pipeline_scan_plan_merge_manifest_and_export_lifecycle(tmp_path: Path):
    """完整验证 API 链路: /api/pipeline/scan -> /api/pipeline/plan -> /api/pipeline/merge -> manifest 查看与清单导出。"""
    in_dir = _create_sample_input_tree(tmp_path)
    out_dir = tmp_path / "merged_output"

    # 1. Scan (含 8-bit 预览缩略图)
    r_scan = client.post(
        "/api/pipeline/scan",
        json={"input_dir": str(in_dir), "include_thumbnails": True},
    )
    assert r_scan.status_code == 200
    d_scan = r_scan.get_json()
    assert d_scan["ok"] is True
    assert d_scan["total_count"] == 4
    assert d_scan["valid_count"] == 4
    assert len(d_scan["groups"]) == 2
    assert all(p["thumbnail_data_url"].startswith("data:image/png;base64,") for p in d_scan["photos"])

    # 2. Plan (允许旋转 vs 禁止旋转)
    r_plan = client.post(
        "/api/pipeline/plan",
        json={
            "input_dir": str(in_dir),
            "strategy": "allow_rotation",
            "canvas_size": [300, 300],
        },
    )
    assert r_plan.status_code == 200
    d_plan = r_plan.get_json()
    assert d_plan["ok"] is True
    assert d_plan["sheet_count"] == 2
    frieren_sheet = next(s for s in d_plan["sheets"] if s["group_id"] == "Frieren")
    assert frieren_sheet["pixelcake_manual_face_guide"]["rotated_slots"] == [3]
    assert "SHEET_0002：第 3 格已旋转 90°" in frieren_sheet["pixelcake_manual_face_guide"]["notice_text"] or (
        "第 3 格已旋转 90°" in frieren_sheet["pixelcake_manual_face_guide"]["notice_text"]
    )

    # 3. Merge 执行合成
    r_merge = client.post(
        "/api/pipeline/merge",
        json={
            "input_dir": str(in_dir),
            "output_dir": str(out_dir),
            "strategy": "allow_rotation",
            "canvas_size": [300, 300],
        },
    )
    assert r_merge.status_code == 200
    d_merge = r_merge.get_json()
    assert d_merge["ok"] is True
    assert d_merge["succeeded_count"] == 2
    assert d_merge["failed_count"] == 0
    assert any("第 3 格已旋转 90°" in msg for msg in d_merge["manual_face_notices"])

    # 4. 查看单张 Manifest
    first_manifest_path = d_merge["results"][0]["manifest_path"]
    r_man = client.get("/api/pipeline/manifest", query_string={"path": first_manifest_path})
    assert r_man.status_code == 200
    d_man = r_man.get_json()
    assert d_man["ok"] is True
    assert d_man["manifest"]["publish_status"] == "COMPLETE"
    assert d_man["manifest"]["bits_per_sample"] == 16

    # 5. 导出结果清单 Markdown 并落盘
    r_exp = client.post(
        "/api/pipeline/export-summary",
        json={"output_dir": str(out_dir), "save_to_file": True},
    )
    assert r_exp.status_code == 200
    d_exp = r_exp.get_json()
    assert d_exp["ok"] is True
    assert "LioDesktop 漫展返图合版结果清单" in d_exp["content"]
    assert Path(d_exp["saved_path"]).exists()

    # 6. 验证 SQLite 历史备份可通过 /api/history?kind=photo_sheet 查询
    r_hist = client.get("/api/history?kind=photo_sheet&limit=10")
    assert r_hist.status_code == 200
    hist_items = r_hist.get_json()["items"]
    assert len(hist_items) == 2

    # 7. 验证打开输出目录接口 (dry_run 模式不弹出真实 Finder 窗口)
    r_open = client.post("/api/pipeline/open-output", json={"output_dir": str(out_dir), "dry_run": True})
    assert r_open.status_code == 200
    assert r_open.get_json()["ok"] is True


def test_pipeline_api_rejects_overlapping_input_and_output_dirs(tmp_path: Path):
    """输入目录与输出目录相同时 API 必须返回 400 错误码 PATH_OVERLAP_ERROR。"""
    in_dir = _create_sample_input_tree(tmp_path)
    r_merge = client.post(
        "/api/pipeline/merge",
        json={
            "input_dir": str(in_dir),
            "output_dir": str(in_dir),
            "strategy": "allow_rotation",
            "canvas_size": [300, 300],
        },
    )
    assert r_merge.status_code == 400
    body = r_merge.get_json()
    assert body["ok"] is False
    assert body["code"] == "PATH_OVERLAP_ERROR"


def test_ui_includes_photo_pipeline_navigation_and_controls():
    """验证前端 HTML / JS / CSS 已接入漫展返图合版工作流全部控件。"""
    html = client.get("/").get_data(as_text=True)
    assert 'data-page="pipeline"' in html
    assert 'id="page-pipeline"' in html
    assert 'id="pipe-input-dir"' in html
    assert 'id="pipe-output-dir"' in html
    assert 'id="pipe-scan-btn"' in html
    assert 'id="pipe-plan-btn"' in html
    assert 'id="pipe-merge-btn"' in html

    js = client.get("/app.js").get_data(as_text=True)
    assert "/api/pipeline/scan" in js
    assert "/api/pipeline/plan" in js
    assert "/api/pipeline/merge" in js
    assert "手动圈选对应人脸" in js or "pixelcake_manual_face_guide" in js


def test_ui_app_js_includes_pipeline_plan_race_condition_protection():
    """验证前端 app.js 中排版计划请求具备防竞态机制 (AbortController、请求序号递增、丢弃过期响应)。"""
    js = client.get("/app.js").get_data(as_text=True)
    assert "PIPE_PLAN_REQ_ID" in js or "pipePlanRequestId" in js
    assert "PIPE_PLAN_ABORT" in js or "pipePlanAbortController" in js
    assert "AbortController" in js
    assert "AbortError" in js
    assert "currentReqId" in js
