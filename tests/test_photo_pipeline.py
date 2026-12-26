"""漫展返图流水线 V1 核心模块测试 (TDD)

覆盖全部 10 项强制技术与安全约束:
1. 16-bit (uint16) 与 8-bit (uint8) 像素值、位深、TIFF 元数据保持与诚实标记(绝不经过 8-bit Pillow 降位深)。
2. EXIF/TIFF Orientation 1-8 完整变换映射(四角异色标记图逐一验证尺寸与四角像素排列, 且仅执行一次校正)。
3. 两种排版策略(allow_rotation vs no_rotation)与人物组严格隔离、组内顺序保持、方形构图不自动归类。
4. 小于单元格居中 1:1 留边(paste_box 精确恢复)、不足 6 张保留空槽位、固定画布尺寸输出。
5. 缺失 ICC、混合 ICC、非 RGB ICC、混合位深、超限尺寸(>单元格)、不支持像素格式(CMYK/RGBA/Gray/Int/Float/PlanarSeparate)严格拦截。
6. 原图 SHA-256 哈希前后完全不变、已存在输出文件绝不覆盖(自动 _v2/_v3 递增)。
7. Manifest 与输出 TIFF 一致性、PixelCake 手动圈脸提示文案与槽位坐标准确性。
8. 磁盘空间不足、中途写入失败、Manifest 写入失败时的异常恢复与临时文件清理(不留半成品、不删原图、不毁历史结果)。
9. 真实 12000×12000 画布 16-bit RGB 合版端到端验证。
10. 独立子进程测量 macOS 真实 RSS 内存峰值(ru_maxrss), 区分 NumPy 原生数组、旋转副本与 TIFF 编码开销。
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import tifffile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.photo_pipeline import (  # noqa: E402
    CANVAS_HEIGHT,
    CANVAS_WIDTH,
    DEFAULT_TIFF_ROWSPERSTRIP,
    NO_ROTATION_RISK_NOTE,
    PipelineValidationError,
    apply_exif_orientation,
    execute_plan,
    execute_sheet_merge,
    export_plan_summary_markdown,
    inspect_tiff,
    plan_sheets,
    scan_directory,
    sha256_file,
    validate_icc_profile,
)


# =========================================================================
# 合成测试图片与合法 RGB ICC Profile 辅助工具(纯本地生成, 零网络/零外部依赖)
# =========================================================================
def make_synthetic_rgb_icc(description: str = "Test Display P3 RGB") -> bytes:
    """构造符合 ICC.1:2010 规范的合法 RGB 色彩配置文件字节流(含 desc 标签)。"""
    desc_ascii = description.encode("ascii", errors="replace") + b"\x00"
    # 'desc' type structure: 'desc'(4) + reserved(4) + count(4) + ascii + unicode/scriptcode padding(70)
    desc_payload = (
        b"desc"
        + b"\x00\x00\x00\x00"
        + struct.pack(">I", len(desc_ascii))
        + desc_ascii
        + b"\x00" * 70
    )
    while len(desc_payload) % 4 != 0:
        desc_payload += b"\x00"

    header_size = 128
    tag_table_size = 4 + 12  # 1 tag ('desc')
    tag_offset = header_size + tag_table_size
    total_size = tag_offset + len(desc_payload)

    buf = bytearray(total_size)
    struct.pack_into(">I", buf, 0, total_size)  # Profile size
    buf[4:8] = b"appl"  # Preferred CMM
    struct.pack_into(">I", buf, 8, 0x02400000)  # Version 2.4.0
    buf[12:16] = b"mntr"  # Display device profile
    buf[16:20] = b"RGB "  # Data color space: RGB
    buf[20:24] = b"XYZ "  # PCS
    # Date/time (2026-10-13)
    struct.pack_into(">6H", buf, 24, 2026, 10, 13, 10, 0, 0)
    buf[36:40] = b"acsp"  # Profile file signature
    buf[40:44] = b"APPL"  # Primary platform
    # Illuminant D50 XYZ
    struct.pack_into(">3i", buf, 68, 0x0000F6D6, 0x00010000, 0x0000D32D)

    # Tag table: 1 entry ('desc')
    struct.pack_into(">I", buf, 128, 1)
    buf[132:136] = b"desc"
    struct.pack_into(">I", buf, 136, tag_offset)
    struct.pack_into(">I", buf, 140, len(desc_payload))
    buf[tag_offset:total_size] = desc_payload
    return bytes(buf)


def write_test_tiff(
    path: Path,
    arr: np.ndarray,
    *,
    icc_bytes: bytes | None = None,
    orientation: int = 1,
    photometric: str = "rgb",
    planarconfig: str = "contig",
    extrasamples: list[str] | None = None,
    compression: str | None = "adobe_deflate",
) -> Path:
    """向磁盘写入指定参数与标签的合成测试用 TIFF。"""
    extratags = []
    if orientation is not None:
        extratags.append((274, "H", 1, int(orientation), True))
    kwargs = {
        "photometric": photometric,
        "planarconfig": planarconfig,
        "compression": compression,
        "extratags": extratags,
        "metadata": None,
    }
    if icc_bytes is not None:
        kwargs["iccprofile"] = icc_bytes
    if extrasamples is not None:
        kwargs["extrasamples"] = extrasamples
    tifffile.imwrite(str(path), arr, **kwargs)
    return path


# =========================================================================
# 1. EXIF/TIFF Orientation 1-8 四角颜色标记图完整验证 & 单次校正保证
# =========================================================================
# 定义标准视觉摆正图(宽 W=60, 高 H=40)的四角独立颜色(uint16 全动态范围值):
TL_COLOR = np.array([65000, 1000, 2000], dtype=np.uint16)    # 左上: 高红
TR_COLOR = np.array([1000, 64000, 2000], dtype=np.uint16)    # 右上: 高绿
BL_COLOR = np.array([1000, 2000, 63000], dtype=np.uint16)    # 左下: 高蓝
BR_COLOR = np.array([62000, 61000, 1000], dtype=np.uint16)   # 右下: 高黄


def _make_canonical_marker_image(h: int = 40, w: int = 60) -> np.ndarray:
    """生成理想正立(Orientation=1)的四角异色标记图, 尺寸为 (h, w, 3)。"""
    img = np.full((h, w, 3), 30000, dtype=np.uint16)
    img[0, 0] = TL_COLOR
    img[0, w - 1] = TR_COLOR
    img[h - 1, 0] = BL_COLOR
    img[h - 1, w - 1] = BR_COLOR
    return img


def _inverse_orientation_for_storage(canonical: np.ndarray, orientation: int) -> np.ndarray:
    """将正立图像反变换为特定 EXIF Orientation 存储在文件中的原始像素阵列。"""
    if orientation == 1:
        return canonical.copy()
    if orientation == 2:
        return canonical[:, ::-1, :].copy()
    if orientation == 3:
        return np.rot90(canonical, k=2).copy()
    if orientation == 4:
        return canonical[::-1, :, :].copy()
    if orientation == 5:
        return np.transpose(canonical, (1, 0, 2)).copy()
    if orientation == 6:
        # Orientation 6 表示需顺时针旋转 90°(k=3)才正立, 因此存储态是逆时针 90°(k=1)
        return np.rot90(canonical, k=1).copy()
    if orientation == 7:
        # Transverse 是对自身的逆变换
        return np.transpose(canonical, (1, 0, 2))[::-1, ::-1, :].copy()
    if orientation == 8:
        # Orientation 8 表示需逆时针旋转 90°(k=1)才正立, 因此存储态是顺时针 90°(k=3)
        return np.rot90(canonical, k=3).copy()
    raise ValueError(f"unsupported orientation {orientation}")


@pytest.mark.parametrize("orientation", [1, 2, 3, 4, 5, 6, 7, 8])
def test_exif_orientation_1_to_8_four_corner_markers_and_single_correction(tmp_path: Path, orientation: int):
    """验证 Orientation 1-8 校正后尺寸、四角颜色完全还原正立图, 且合成后 Orientation 置为 1(不重复校正)。"""
    icc = make_synthetic_rgb_icc("MarkerTestICC")
    # 正立目标为竖图: 宽 40, 高 60
    canonical = _make_canonical_marker_image(h=60, w=40)
    stored_raw = _inverse_orientation_for_storage(canonical, orientation)

    src_file = tmp_path / "input" / "CoserA" / f"orient_{orientation}.tif"
    src_file.parent.mkdir(parents=True, exist_ok=True)
    write_test_tiff(src_file, stored_raw, icc_bytes=icc, orientation=orientation)

    # 1. inspect_tiff 必须在零解码像素的前提下正确推导有效宽高 (40, 60) 及 portrait 分类
    meta = inspect_tiff(src_file, root_dir=tmp_path / "input")
    assert meta["valid"] is True
    assert meta["exif_orientation"] == orientation
    assert meta["effective_width"] == 40
    assert meta["effective_height"] == 60
    assert meta["orientation_class"] == "portrait"

    # 2. apply_exif_orientation 像素级校正后必须与 canonical 逐像素完全相等
    corrected = apply_exif_orientation(stored_raw, orientation)
    assert corrected.shape == (60, 40, 3)
    assert corrected.dtype == np.uint16
    assert np.array_equal(corrected[0, 0], TL_COLOR), f"Orientation {orientation} TL mismatch"
    assert np.array_equal(corrected[0, -1], TR_COLOR), f"Orientation {orientation} TR mismatch"
    assert np.array_equal(corrected[-1, 0], BL_COLOR), f"Orientation {orientation} BL mismatch"
    assert np.array_equal(corrected[-1, -1], BR_COLOR), f"Orientation {orientation} BR mismatch"
    assert np.array_equal(corrected, canonical)

    # 3. 走完整合版流程(小画布 120×120: 布局 A 每格 40×60), 验证只执行一次方向校正且输出 Tag 274 == 1
    out_dir = tmp_path / "output"
    scan_res = scan_directory(tmp_path / "input")
    plan = plan_sheets(
        scan_res["photos"],
        strategy="allow_rotation",
        canvas_size=(120, 120),
    )
    assert len(plan["sheets"]) == 1
    res = execute_plan(plan, output_dir=out_dir)
    assert res["ok"] is True
    sheet_res = res["results"][0]
    out_tif = Path(sheet_res["output_path"])

    with tifffile.TiffFile(str(out_tif)) as tif:
        page = tif.pages[0]
        assert int(page.tags[274].value) == 1, "输出合版 Orientation 必须重置为 1 (TOPLEFT)"
        merged = page.asarray()
        # 第 0 槽位 (0:60, 0:40) 必须与正立标记图完全一致
        slot0 = merged[0:60, 0:40, :]
        assert np.array_equal(slot0, canonical)


# =========================================================================
# 2. 16-bit 像素无损保持、90° 顺时针旋转与居中 1:1 留边精确性
# =========================================================================
def test_16bit_pixel_preservation_rotation_and_center_padding(tmp_path: Path):
    """验证 >255 的精细 16-bit 梯度值不发生 8-bit 截断, 90° CW 旋转像素坐标正确, 小图居中留边 paste_box 精确。"""
    icc = make_synthetic_rgb_icc("ProPhoto16BitTest")
    in_dir = tmp_path / "in" / "Miku"
    in_dir.mkdir(parents=True)

    # 画布设为 300×300 -> 布局 A 单元格为 100×150 (宽 100, 高 150)
    # 图 1: 竖图 80×120 (小于单元格 100×150 -> 应居中留边: offset_x=10, offset_y=15, paste_box=[10, 15, 90, 135])
    arr_portrait = np.zeros((120, 80, 3), dtype=np.uint16)
    arr_portrait[:, :, 0] = 65533  # 若被降为 8-bit 再升回会丢失精度
    arr_portrait[:, :, 1] = 32769
    arr_portrait[0, 0] = [12345, 54321, 65535]
    write_test_tiff(in_dir / "01_portrait_small.tif", arr_portrait, icc_bytes=icc, orientation=1)

    # 图 2: 再放一张竖图 100×150 以使竖图占多数(2 竖 vs 1 横), 触发布局 A
    arr_portrait2 = np.full((150, 100, 3), 40001, dtype=np.uint16)
    write_test_tiff(in_dir / "02_portrait_full.tif", arr_portrait2, icc_bytes=icc, orientation=1)

    # 图 3: 横图 140×90 (在布局 A 中属于少数派方向 -> 顺时针旋转 90° 后变为 90×140, 放入单元格 100×150, offset_x=5, offset_y=5)
    arr_landscape = np.full((90, 140, 3), 50003, dtype=np.uint16)
    # 在横图左上角 (row=0, col=0) 放唯一特征值; 90° CW (np.rot90 k=3) 后应位于旋转后图像的右上角 (row=0, col=89)
    arr_landscape[0, 0] = [11111, 22222, 33333]
    write_test_tiff(in_dir / "03_landscape_rot.tif", arr_landscape, icc_bytes=icc, orientation=1)

    scan_res = scan_directory(tmp_path / "in")
    plan = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(300, 300))
    assert plan["ok"] is True
    assert len(plan["sheets"]) == 1
    sheet = plan["sheets"][0]
    assert sheet["layout"] == "A_PORTRAIT_3X2"

    # 检查槽位 0 (小竖图居中留边)
    slot0 = sheet["slots"][0]
    assert slot0["is_empty"] is False
    assert slot0["layout_rotation_deg"] == 0
    assert slot0["pad_mode"] == "CENTER_PAD_1_TO_1"
    assert slot0["cell_box"] == [0, 0, 100, 150]
    assert slot0["paste_box"] == [10, 15, 90, 135]

    # 检查槽位 2 (少数派横图 90° CW 旋转 + 居中留边)
    slot2 = sheet["slots"][2]
    assert slot2["is_empty"] is False
    assert slot2["layout_rotation_deg"] == 90
    assert slot2["cell_box"] == [200, 0, 300, 150]
    assert slot2["paste_box"] == [205, 5, 295, 145]

    # 检查槽位 3, 4, 5 为空槽位
    for empty_idx in (3, 4, 5):
        assert sheet["slots"][empty_idx]["is_empty"] is True
        assert sheet["slots"][empty_idx]["paste_box"] is None

    # 检查 PixelCake 手动圈脸提示: 第 3 格(slot_number=3)旋转了 90°
    guide = sheet["pixelcake_manual_face_guide"]
    assert guide["requires_manual_face_selection"] is True
    assert guide["rotated_slots"] == [3]
    assert "第 3 格已旋转 90°" in guide["notice_text"]
    assert "03_landscape_rot.tif" in [it["source_filename"] for it in guide["rotated_items"]]

    # 执行合版并验证像素与 TIFF 标签
    out_dir = tmp_path / "out"
    exec_res = execute_plan(plan, output_dir=out_dir)
    assert exec_res["ok"] is True
    out_path = Path(exec_res["results"][0]["output_path"])
    manifest_path = Path(exec_res["results"][0]["manifest_path"])
    assert out_path.exists() and manifest_path.exists()

    with tifffile.TiffFile(str(out_path)) as tif:
        page = tif.pages[0]
        assert page.dtype == np.uint16
        assert page.bitspersample == 16
        assert int(page.sampleformat) == 1
        assert int(page.photometric) == 2
        assert bytes(page.tags[34675].value) == icc
        canvas = page.asarray()

    # 验证留边背景为 0, 且 paste_box 内部 16-bit 数值分毫不差
    assert np.all(canvas[0:15, 0:100] == 0)
    pasted0 = canvas[15:135, 10:90]
    assert np.array_equal(pasted0, arr_portrait)
    assert tuple(int(x) for x in pasted0[0, 0]) == (12345, 54321, 65535)

    # 验证旋转后的横图特征点位于 paste_box 右上角 (y=5, x=294)
    pasted2 = canvas[5:145, 205:295]
    assert tuple(int(x) for x in pasted2[0, 89]) == (11111, 22222, 33333)
    # 逆向转回 np.rot90(pasted2, k=1) 必须与原图逐像素一致
    recovered2 = np.rot90(pasted2, k=1)
    assert np.array_equal(recovered2, arr_landscape)


# =========================================================================
# 3. 两种排版策略对比、人物组严格隔离与方形构图拦截
# =========================================================================
def test_character_group_isolation_and_dual_rotation_strategies(tmp_path: Path):
    """不同人物绝不混排; 同一人物下 allow_rotation 合并为 1 张, no_rotation 按横竖拆分为 2 张且文案准确。"""
    icc = make_synthetic_rgb_icc()
    in_dir = tmp_path / "in"
    (in_dir / "CharA").mkdir(parents=True)
    (in_dir / "CharB").mkdir(parents=True)

    # CharA: 3 张竖图 (80×120) + 2 张横图 (120×80) -> 共 5 张(按文件名排序第 4、5 张为横图)
    for i in range(3):
        write_test_tiff(
            in_dir / "CharA" / f"0{i+1}_p.tif",
            np.full((120, 80, 3), 1000 + i, dtype=np.uint16),
            icc_bytes=icc,
        )
    for i in range(2):
        write_test_tiff(
            in_dir / "CharA" / f"0{i+4}_l.tif",
            np.full((80, 120, 3), 2000 + i, dtype=np.uint16),
            icc_bytes=icc,
        )

    # CharB: 1 张横图 (120×80)
    write_test_tiff(
        in_dir / "CharB" / "01_b.tif",
        np.full((80, 120, 3), 3000, dtype=np.uint16),
        icc_bytes=icc,
    )

    scan_res = scan_directory(in_dir)
    assert len(scan_res["photos"]) == 6

    # 策略 1: allow_rotation -> CharA 1 张(布局 A, 第 4、5 格旋转 90°), CharB 1 张(布局 B, 仅 1 张横图, 5 个空槽位)
    plan_rot = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(300, 300))
    assert plan_rot["ok"] is True
    assert len(plan_rot["sheets"]) == 2
    sheet_a = next(s for s in plan_rot["sheets"] if s["group_id"] == "CharA")
    sheet_b = next(s for s in plan_rot["sheets"] if s["group_id"] == "CharB")
    assert sheet_a["layout"] == "A_PORTRAIT_3X2"
    assert sheet_a["photo_count"] == 5
    assert sheet_a["empty_slot_count"] == 1
    assert sheet_a["pixelcake_manual_face_guide"]["rotated_slots"] == [4, 5]
    assert sheet_b["layout"] == "B_LANDSCAPE_2X3"
    assert sheet_b["photo_count"] == 1
    assert sheet_b["empty_slot_count"] == 5

    # 验证手动调整分组与组内顺序 (将 04_l.tif 移到组首第 1 格, 并将 05_l.tif 拆到新建人物组 CharC)
    overrides = [
        {"rel_path": "CharA/04_l.tif", "group_id": "CharA", "order": 0},
        {"rel_path": "CharA/01_p.tif", "group_id": "CharA", "order": 1},
        {"rel_path": "CharA/02_p.tif", "group_id": "CharA", "order": 2},
        {"rel_path": "CharA/03_p.tif", "group_id": "CharA", "order": 3},
        {"rel_path": "CharA/05_l.tif", "group_id": "CharC", "order": 0},
    ]
    plan_custom = plan_sheets(
        scan_res["photos"],
        strategy="allow_rotation",
        group_overrides=overrides,
        canvas_size=(300, 300),
    )
    assert plan_custom["ok"] is True
    assert {s["group_id"] for s in plan_custom["sheets"]} == {"CharA", "CharB", "CharC"}
    sheet_a_custom = next(s for s in plan_custom["sheets"] if s["group_id"] == "CharA")
    assert sheet_a_custom["pixelcake_manual_face_guide"]["rotated_slots"] == [1]

    # 策略 2: no_rotation -> CharA 拆成 2 张(1 张竖版 3 图 + 1 张横版 2 图, 均 0° 旋转), CharB 1 张
    plan_norot = plan_sheets(scan_res["photos"], strategy="no_rotation", canvas_size=(300, 300))
    assert plan_norot["ok"] is True
    assert NO_ROTATION_RISK_NOTE in plan_norot["strategy_description"]
    assert len(plan_norot["sheets"]) == 3
    char_a_sheets = [s for s in plan_norot["sheets"] if s["group_id"] == "CharA"]
    assert len(char_a_sheets) == 2
    for s in char_a_sheets:
        assert s["pixelcake_manual_face_guide"]["requires_manual_face_selection"] is False
        assert s["pixelcake_manual_face_guide"]["rotated_slots"] == []
        assert NO_ROTATION_RISK_NOTE in s["pixelcake_manual_face_guide"]["notice_text"]


def test_square_photo_not_auto_classified_and_checked_strictly(tmp_path: Path):
    """方形构图不得自动归为横图或竖图; 不能安全适配所选布局时必须拦截并报告具体尺寸和原因。"""
    icc = make_synthetic_rgb_icc()
    in_dir = tmp_path / "in" / "CharSquare"
    in_dir.mkdir(parents=True)

    # 110×110 方形图: 在 300×300 画布下(单元格 100×150 或 150×100), 短边上限为 100, 110×110 无论如何都超出短边!
    write_test_tiff(
        in_dir / "sq_110.tif",
        np.full((110, 110, 3), 1000, dtype=np.uint16),
        icc_bytes=icc,
    )
    scan_res = scan_directory( tmp_path / "in")
    photo = scan_res["photos"][0]
    assert photo["orientation_class"] == "square"

    plan = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(300, 300))
    assert plan["ok"] is False
    assert len(plan["errors"]) >= 1
    err_msg = plan["errors"][0]["message"]
    assert "110×110" in err_msg

    # 在禁止旋转模式下, 即使 80×80 的方形图也不能被静默归入横版或竖版, 必须提示方形构图原因
    in_dir2 = tmp_path / "in2" / "CharSqSmall"
    in_dir2.mkdir(parents=True)
    write_test_tiff(
        in_dir2 / "sq_80.tif",
        np.full((80, 80, 3), 1000, dtype=np.uint16),
        icc_bytes=icc,
    )
    scan_res2 = scan_directory(tmp_path / "in2")
    assert scan_res2["photos"][0]["orientation_class"] == "square"
    plan2 = plan_sheets(scan_res2["photos"], strategy="no_rotation", canvas_size=(300, 300))
    assert plan2["ok"] is False
    assert any("方形构图" in e["message"] and "80×80" in e["message"] for e in plan2["errors"])


# =========================================================================
# 4. 严格格式门禁: 缺失/不一致/非RGB ICC、混合位深、超限尺寸、CMYK/Alpha/Float/Signed/Separate
# =========================================================================
def test_reject_missing_or_mismatched_or_non_rgb_icc(tmp_path: Path):
    """缺失 ICC、同批不同 ICC、或非 RGB ICC 必须被预检拦截。"""
    icc_p3 = make_synthetic_rgb_icc("Display P3")
    icc_srgb = make_synthetic_rgb_icc("sRGB IEC61966-2.1")

    # Case A: 缺失 ICC
    dir_missing = tmp_path / "missing" / "G1"
    dir_missing.mkdir(parents=True)
    write_test_tiff(dir_missing / "no_icc.tif", np.zeros((60, 40, 3), dtype=np.uint16), icc_bytes=None)
    scan_m = scan_directory(tmp_path / "missing")
    assert scan_m["photos"][0]["valid"] is False
    assert scan_m["photos"][0]["error_code"] == "ICC_MISSING"

    # Case B: 混合 ICC (Display P3 + sRGB)
    dir_mixed = tmp_path / "mixed" / "G1"
    dir_mixed.mkdir(parents=True)
    write_test_tiff(dir_mixed / "1.tif", np.zeros((60, 40, 3), dtype=np.uint16), icc_bytes=icc_p3)
    write_test_tiff(dir_mixed / "2.tif", np.zeros((60, 40, 3), dtype=np.uint16), icc_bytes=icc_srgb)
    scan_mix = scan_directory(tmp_path / "mixed")
    plan_mix = plan_sheets(scan_mix["photos"], strategy="allow_rotation", canvas_size=(300, 300))
    assert plan_mix["ok"] is False
    assert any(e["code"] == "MIXED_ICC_PROFILE" for e in plan_mix["errors"])

    # Case C: 伪造 CMYK ICC Profile 塞进 RGB TIFF
    bad_icc = bytearray(icc_p3)
    bad_icc[16:20] = b"CMYK"
    res_icc = validate_icc_profile(bytes(bad_icc))
    assert res_icc["valid"] is False
    assert res_icc["error_code"] == "ICC_NOT_RGB"


def test_reject_mixed_bit_depth_and_honest_8bit_support(tmp_path: Path):
    """8-bit 与 16-bit 混排必须拦截; 纯 8-bit 批次可正常合版但必须诚实标记位深为 8。"""
    icc = make_synthetic_rgb_icc()
    dir_mix = tmp_path / "mix_bits" / "G1"
    dir_mix.mkdir(parents=True)
    write_test_tiff(dir_mix / "u16.tif", np.zeros((60, 40, 3), dtype=np.uint16), icc_bytes=icc)
    write_test_tiff(dir_mix / "u8.tif", np.zeros((60, 40, 3), dtype=np.uint8), icc_bytes=icc)

    scan_mix = scan_directory(tmp_path / "mix_bits")
    plan_mix = plan_sheets(scan_mix["photos"], strategy="allow_rotation", canvas_size=(300, 300))
    assert plan_mix["ok"] is False
    assert any(e["code"] == "MIXED_BIT_DEPTH" for e in plan_mix["errors"])

    # 纯 8-bit 批次: 诚实标记为 8-bit
    dir_u8 = tmp_path / "pure_u8" / "G1"
    dir_u8.mkdir(parents=True)
    write_test_tiff(dir_u8 / "a.tif", np.full((60, 40, 3), 200, dtype=np.uint8), icc_bytes=icc)
    scan_u8 = scan_directory(tmp_path / "pure_u8")
    plan_u8 = plan_sheets(scan_u8["photos"], strategy="allow_rotation", canvas_size=(300, 300))
    assert plan_u8["ok"] is True
    out_u8 = tmp_path / "out_u8"
    exec_u8 = execute_plan(plan_u8, output_dir=out_u8)
    assert exec_u8["ok"] is True
    manifest = json.loads(Path(exec_u8["results"][0]["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["bits_per_sample"] == 8
    assert manifest["slots"][0]["source_bits_per_sample"] == 8
    with tifffile.TiffFile(exec_u8["results"][0]["output_path"]) as tif:
        assert tif.pages[0].bitspersample == 8
        assert tif.pages[0].dtype == np.uint8


def test_reject_oversize_photo_and_unsupported_tiff_formats(tmp_path: Path):
    """超出单元格尺寸的照片必须拦截; CMYK/RGBA/Grayscale/int16/float32/PlanarSeparate 必须全部拦截。"""
    icc = make_synthetic_rgb_icc()
    in_dir = tmp_path / "formats"
    in_dir.mkdir(parents=True)

    # 1. CMYK
    write_test_tiff(in_dir / "cmyk.tif", np.zeros((40, 40, 4), dtype=np.uint16), icc_bytes=icc, photometric="separated")
    assert inspect_tiff(in_dir / "cmyk.tif")["error_code"] == "UNSUPPORTED_PHOTOMETRIC"

    # 2. RGBA (Alpha 通道)
    write_test_tiff(
        in_dir / "rgba.tif",
        np.zeros((40, 40, 4), dtype=np.uint16),
        icc_bytes=icc,
        photometric="rgb",
        extrasamples=["unassalpha"],
    )
    assert inspect_tiff(in_dir / "rgba.tif")["error_code"] == "UNSUPPORTED_CHANNELS"

    # 3. Grayscale
    write_test_tiff(
        in_dir / "gray.tif",
        np.zeros((40, 40), dtype=np.uint16),
        icc_bytes=icc,
        photometric="minisblack",
    )
    assert inspect_tiff(in_dir / "gray.tif")["error_code"] == "UNSUPPORTED_PHOTOMETRIC"

    # 4. Signed int16
    write_test_tiff(in_dir / "int16.tif", np.zeros((40, 40, 3), dtype=np.int16), icc_bytes=icc, photometric="rgb")
    assert inspect_tiff(in_dir / "int16.tif")["error_code"] == "UNSUPPORTED_SAMPLE_FORMAT"

    # 5. Float32
    write_test_tiff(in_dir / "float32.tif", np.zeros((40, 40, 3), dtype=np.float32), icc_bytes=icc, photometric="rgb")
    assert inspect_tiff(in_dir / "float32.tif")["error_code"] == "UNSUPPORTED_SAMPLE_FORMAT"

    # 6. PlanarConfiguration = SEPARATE (2)
    write_test_tiff(
        in_dir / "planar_sep.tif",
        np.zeros((3, 40, 40), dtype=np.uint16),
        icc_bytes=icc,
        photometric="rgb",
        planarconfig="separate",
    )
    assert inspect_tiff(in_dir / "planar_sep.tif")["error_code"] == "UNSUPPORTED_PLANAR_CONFIG"

    # 7. 损坏的非 TIFF 文件
    bad_file = in_dir / "corrupt.tif"
    bad_file.write_bytes(b"not a valid tiff file at all")
    assert inspect_tiff(bad_file)["error_code"] == "CORRUPT_OR_UNSUPPORTED_FILE"

    # 8. 超出单元格尺寸 (画布 300×300 -> 竖格 100×150, 传入 101×150 竖图)
    over_dir = tmp_path / "oversize" / "G1"
    over_dir.mkdir(parents=True)
    write_test_tiff(over_dir / "too_wide.tif", np.zeros((150, 101, 3), dtype=np.uint16), icc_bytes=icc)
    scan_over = scan_directory(tmp_path / "oversize")
    plan_over = plan_sheets(scan_over["photos"], strategy="allow_rotation", canvas_size=(300, 300))
    assert plan_over["ok"] is False
    assert any(e["code"] == "OVERSIZE_FOR_CELL" for e in plan_over["errors"])


# =========================================================================
# 5. 原图只读保护、无覆盖原子提交(_v2/_v3)与异常恢复
# =========================================================================
def test_source_protection_non_overwriting_version_bump_and_failure_recovery(tmp_path: Path, monkeypatch):
    """验证原图哈希不变、同名输出自动递增 _v2 不覆盖旧结果、Manifest 失败时回滚新 TIFF 且不留 .tmp。"""
    icc = make_synthetic_rgb_icc()
    in_dir = tmp_path / "src" / "Rem"
    in_dir.mkdir(parents=True)
    src_file = in_dir / "shot01.tif"
    write_test_tiff(src_file, np.full((60, 40, 3), 43210, dtype=np.uint16), icc_bytes=icc)
    hash_before = sha256_file(src_file)

    # 1. 禁止输入目录与输出目录重叠
    scan_res = scan_directory(tmp_path / "src")
    plan = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(120, 120))
    with pytest.raises(PipelineValidationError):
        execute_plan(plan, output_dir=tmp_path / "src")

    # 2. 第一次正常输出 -> 生成 _001.tif 与 _001.manifest.json
    out_dir = tmp_path / "out"
    res1 = execute_plan(plan, output_dir=out_dir)
    assert res1["ok"] is True
    first_tif = Path(res1["results"][0]["output_path"])
    first_manifest = Path(res1["results"][0]["manifest_path"])
    assert first_manifest.exists()
    first_tif_hash = sha256_file(first_tif)

    # 3. 再次向同一输出目录执行相同计划 -> 绝不覆盖第一次结果, 自动生成 _v2
    res2 = execute_plan(plan, output_dir=out_dir)
    assert res2["ok"] is True
    second_tif = Path(res2["results"][0]["output_path"])
    assert second_tif != first_tif
    assert "_v2.tif" in second_tif.name
    assert sha256_file(first_tif) == first_tif_hash, "首次生成的合版文件绝不能被修改或覆盖"

    # 4. 模拟 Manifest 发布阶段抛出 OSError -> 新生成的 .tif 必须被回滚清理, 历史文件 first_tif/second_tif 完好无损
    import core.photo_pipeline as pp

    orig_publish_manifest = pp._publish_manifest_json

    def boom_manifest(*args, **kwargs):
        raise OSError("simulated disk error during manifest publish")

    monkeypatch.setattr(pp, "_publish_manifest_json", boom_manifest)
    res_fail = execute_plan(plan, output_dir=out_dir)
    assert res_fail["ok"] is False
    assert res_fail["results"][0]["status"] == "FAILED"

    # 检查输出目录: 只允许存在前两次成功的 2 个 .tif 和 2 个 .manifest.json, 不得残留 .tmp 或孤立的第 3 个 .tif
    all_files = sorted(p.name for p in out_dir.iterdir())
    assert len([f for f in all_files if f.startswith(".tmp.")]) == 0
    assert len([f for f in all_files if f.endswith(".tif")]) == 2
    assert len([f for f in all_files if f.endswith(".manifest.json")]) == 2
    assert sha256_file(src_file) == hash_before, "原图 SHA-256 必须分毫不变"

    monkeypatch.setattr(pp, "_publish_manifest_json", orig_publish_manifest)


def test_insufficient_disk_space_interception(tmp_path: Path, monkeypatch):
    """磁盘剩余空间不足时提前拦截, 不产生残缺文件。"""
    icc = make_synthetic_rgb_icc()
    in_dir = tmp_path / "in" / "G1"
    in_dir.mkdir(parents=True)
    write_test_tiff(in_dir / "1.tif", np.zeros((60, 40, 3), dtype=np.uint16), icc_bytes=icc)

    scan_res = scan_directory(tmp_path / "in")
    plan = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(120, 120))

    from collections import namedtuple
    DiskUsage = namedtuple("usage", ["total", "used", "free"])
    monkeypatch.setattr("shutil.disk_usage", lambda _: DiskUsage(1000, 999, 1))

    out_dir = tmp_path / "out_low_disk"
    res = execute_plan(plan, output_dir=out_dir)
    assert res["ok"] is False
    assert res["results"][0]["error_code"] == "INSUFFICIENT_DISK_SPACE"


# =========================================================================
# 6. 真实 12000×12000 画布 16-bit RGB 合成与独立子进程 macOS RSS 峰值实测
# =========================================================================
def test_real_12000x12000_16bit_merge_and_subprocess_rss_peak(tmp_path: Path):
    """在独立干净子进程中执行真实 12000×12000 16-bit RGB 六张合一, 验证输出位深/ICC/像素并记录真实 macOS ru_maxrss。"""
    assert CANVAS_WIDTH == 12000 and CANVAS_HEIGHT == 12000

    in_dir = tmp_path / "real12k_in" / "Asuka"
    in_dir.mkdir(parents=True, exist_ok=True)
    icc = make_synthetic_rgb_icc("Real 12000x12000 16-bit Display P3")

    # 在父进程先生成 5 张 16-bit RGB 源图(4 张竖图 4000×6000 + 1 张横图 6000×4000 触发 90° CW 旋转, 第 6 格留空)
    for i in range(4):
        arr = np.full((6000, 4000, 3), 10000 + i * 5000, dtype=np.uint16)
        arr[0, 0] = [65530, 12345, i + 1]
        write_test_tiff(in_dir / f"0{i+1}_p.tif", arr, icc_bytes=icc, orientation=1)
        del arr

    arr_l = np.full((4000, 6000, 3), 55000, dtype=np.uint16)
    arr_l[0, 0] = [54321, 11111, 9999]
    write_test_tiff(in_dir / "05_l.tif", arr_l, icc_bytes=icc, orientation=1)
    del arr_l

    # 启动全新独立子进程仅执行扫描、排版与 12000×12000 合成, 确保 ru_maxrss 不受造数阶段干扰
    script = f"""
import json, os, sys
from pathlib import Path
import tifffile

sys.path.insert(0, {repr(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))})
from core.photo_pipeline import get_peak_rss_mib, scan_directory, plan_sheets, execute_plan

tmp = Path({repr(str(tmp_path))})
out_dir = tmp / "real12k_out"
rss_startup_mib = get_peak_rss_mib()
scan_res = scan_directory(tmp / "real12k_in")
plan = plan_sheets(scan_res["photos"], strategy="allow_rotation")
res = execute_plan(plan, output_dir=out_dir, save_to_db=False)
rss_final_peak_mib = get_peak_rss_mib()

sheet_res = res["results"][0]
out_tif = Path(sheet_res["output_path"])
with tifffile.TiffFile(str(out_tif)) as tif:
    p = tif.pages[0]
    info = {{
        "ok": res["ok"],
        "width": p.imagewidth,
        "height": p.imagelength,
        "bits_per_sample": p.bitspersample,
        "sample_format": int(p.sampleformat),
        "photometric": int(p.photometric),
        "orientation": int(p.tags[274].value),
        "icc_bytes_hex": bytes(p.tags[34675].value).hex(),
        "rss_startup_mib": rss_startup_mib,
        "rss_final_peak_mib": rss_final_peak_mib,
        "memory_metrics": sheet_res["memory_metrics"],
        "output_size_mib": round(out_tif.stat().st_size / (1024 * 1024), 2),
        "rotated_slots": sheet_res["pixelcake_manual_face_guide"]["rotated_slots"],
    }}
print("SUBPROCESS_RESULT_JSON:" + json.dumps(info))
"""
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=180,
    )
    marker = "SUBPROCESS_RESULT_JSON:"
    line = next(ln for ln in proc.stdout.splitlines() if ln.startswith(marker))
    data = json.loads(line[len(marker):])
    print("\n[12000x12000 16-bit Subprocess Metrics]", json.dumps({k: v for k, v in data.items() if k != "icc_bytes_hex"}, ensure_ascii=False))

    assert data["ok"] is True
    assert data["width"] == 12000
    assert data["height"] == 12000
    assert data["bits_per_sample"] == 16
    assert data["sample_format"] == 1
    assert data["photometric"] == 2
    assert data["orientation"] == 1
    assert bytes.fromhex(data["icc_bytes_hex"]) == icc
    assert data["rotated_slots"] == [5]

    mm = data["memory_metrics"]
    assert mm["numpy_canvas_nbytes_mib"] == 823.97
    assert mm["max_slot_decode_nbytes_mib"] == 137.33
    assert mm["max_rotation_copy_nbytes_mib"] == 137.33
    assert data["rss_final_peak_mib"] > 824.0
    assert data["rss_final_peak_mib"] < 2500.0

    # 同时验证结果清单 Markdown 导出
    manifest_files = list((tmp_path / "real12k_out").glob("*.manifest.json"))
    assert len(manifest_files) == 1
    manifest_data = json.loads(manifest_files[0].read_text(encoding="utf-8"))
    md = export_plan_summary_markdown([manifest_data])
    assert "Asuka" in md
    assert "第 5 格已旋转 90°" in md


def test_tiff_final_publish_failure_after_manifest_leaves_no_orphan_and_next_merge_succeeds(
    tmp_path: Path, monkeypatch
):
    """专门模拟: 临时 TIFF 已准备并校验完毕、Manifest 已正式发布落盘, 但最终 TIFF 发布(_publish_final_tiff)失败。

    验收断言:
    1. 故障发生瞬间 Manifest 确实曾落盘, 且在异常处理中被立即回滚删除(输出目录不残留孤儿 .manifest.json 或 .tmp.*)。
    2. 原图 SHA-256 哈希保持不变。
    3. 故障恢复后再次对同一输出目录执行合版, 首张合版正常生成(不受上次失败影响)。
    """
    import core.photo_pipeline as pp

    icc = make_synthetic_rgb_icc("OrphanManifestGuardICC")
    in_dir = tmp_path / "in_orphan" / "Komi"
    out_dir = tmp_path / "out_orphan"
    in_dir.mkdir(parents=True)
    src_file = in_dir / "01_shot.tif"
    write_test_tiff(src_file, np.full((60, 40, 3), 51234, dtype=np.uint16), icc_bytes=icc)
    src_hash_before = sha256_file(src_file)

    scan_res = scan_directory(tmp_path / "in_orphan")
    plan = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(120, 120))

    orig_publish_final_tiff = pp._publish_final_tiff
    manifest_existed_at_failure_moment = []

    def boom_final_tiff(tmp_tif: Path, final_tif: Path) -> None:
        # 确认此时 tmp_tif 已准备就绪, 且对应的 .manifest.json 已经发布在磁盘上
        companion_manifest = final_tif.with_suffix(".manifest.json")
        manifest_existed_at_failure_moment.append(tmp_tif.exists() and companion_manifest.exists())
        raise OSError("simulated final TIFF publish failure after manifest published")

    monkeypatch.setattr(pp, "_publish_final_tiff", boom_final_tiff)
    res_fail = execute_plan(plan, output_dir=out_dir)
    assert res_fail["ok"] is False
    assert res_fail["results"][0]["status"] == "FAILED"
    assert manifest_existed_at_failure_moment == [True], "故障点触发时 tmp_tif 与已发布 Manifest 必须均已存在"

    # 验证双向回滚: 输出目录不得残留任何孤儿 .manifest.json、.tif 或 .tmp.*
    remaining_files = list(out_dir.iterdir())
    assert remaining_files == [], f"不应残留任何孤儿文件, 实际残留: {remaining_files}"
    assert sha256_file(src_file) == src_hash_before

    # 恢复正常发布函数, 立即再次执行合版 -> 必须正常生成无版本号后缀的首套文件
    monkeypatch.setattr(pp, "_publish_final_tiff", orig_publish_final_tiff)
    res_ok = execute_plan(plan, output_dir=out_dir)
    assert res_ok["ok"] is True
    assert res_ok["succeeded_count"] == 1
    out_tif = Path(res_ok["results"][0]["output_path"])
    out_man = Path(res_ok["results"][0]["manifest_path"])
    assert out_tif.name == "Komi_SHEET_0001_A_PORTRAIT_3X2.tif"
    assert out_man.name == "Komi_SHEET_0001_A_PORTRAIT_3X2.manifest.json"
    assert out_tif.exists() and out_man.exists()
    assert sha256_file(src_file) == src_hash_before


def test_real_12000x12000_six_photos_4p_2l_both_strategies_acceptance(tmp_path: Path):
    """最终试用验收场景: 同一人物组 6 张 16-bit 照片(4 张竖图 4000×6000 + 2 张横图 6000×4000), 验证两种策略与 12000×12000 输出。"""
    icc = make_synthetic_rgb_icc("TrialRun Display P3")
    in_dir = tmp_path / "trial_in" / "Raiden"
    in_dir.mkdir(parents=True)

    src_hashes_before: dict[str, str] = {}
    # 4 张竖图 (4000×6000)
    for i in range(4):
        p = in_dir / f"0{i+1}_portrait.tif"
        arr = np.full((6000, 4000, 3), 12000 + i * 3000, dtype=np.uint16)
        arr[0, 0] = [60001 + i, 20002, 30003]
        write_test_tiff(p, arr, icc_bytes=icc, orientation=1)
        del arr
        src_hashes_before[p.name] = sha256_file(p)

    # 2 张横图 (6000×4000)
    for i in range(2):
        p = in_dir / f"0{i+5}_landscape.tif"
        arr = np.full((4000, 6000, 3), 45000 + i * 4000, dtype=np.uint16)
        arr[0, 0] = [50005 + i, 10001, 40004]
        write_test_tiff(p, arr, icc_bytes=icc, orientation=1)
        del arr
        src_hashes_before[p.name] = sha256_file(p)

    scan_res = scan_directory(tmp_path / "trial_in")
    assert scan_res["total_count"] == 6
    assert scan_res["valid_count"] == 6

    # 1. 允许旋转 (allow_rotation): 生成 1 张 12000×12000 合版, 明确提示第 5、6 格需手动圈脸
    out_rot = tmp_path / "out_allow_rotation"
    plan_rot = plan_sheets(scan_res["photos"], strategy="allow_rotation")
    assert plan_rot["ok"] is True
    assert plan_rot["sheet_count"] == 1
    res_rot = execute_plan(plan_rot, output_dir=out_rot)
    assert res_rot["ok"] is True
    assert res_rot["succeeded_count"] == 1

    r1 = res_rot["results"][0]
    guide1 = r1["pixelcake_manual_face_guide"]
    assert guide1["requires_manual_face_selection"] is True
    assert guide1["rotated_slots"] == [5, 6]
    assert guide1["notice_text"] == "SHEET_0001：第 5、6 格已旋转 90°，导入 PixelCake 后请手动圈选对应人脸。"

    with tifffile.TiffFile(r1["output_path"]) as tif:
        p = tif.pages[0]
        assert (p.imagewidth, p.imagelength) == (12000, 12000)
        assert p.bitspersample == 16
        assert int(p.sampleformat) == 1
        assert int(p.photometric) == 2
        assert bytes(p.tags[34675].value) == icc

    man1 = json.loads(Path(r1["manifest_path"]).read_text(encoding="utf-8"))
    assert man1["group_id"] == "Raiden"
    assert man1["bits_per_sample"] == 16
    assert [s["source_filename"] for s in man1["slots"]] == [
        "01_portrait.tif",
        "02_portrait.tif",
        "03_portrait.tif",
        "04_portrait.tif",
        "05_landscape.tif",
        "06_landscape.tif",
    ]

    # 2. 禁止旋转 (no_rotation): 生成 2 张 12000×12000 合版(竖图 4 张 1 版 + 横图 2 张 1 版)
    out_norot = tmp_path / "out_no_rotation"
    plan_norot = plan_sheets(scan_res["photos"], strategy="no_rotation")
    assert plan_norot["ok"] is True
    assert plan_norot["sheet_count"] == 2
    res_norot = execute_plan(plan_norot, output_dir=out_norot)
    assert res_norot["ok"] is True
    assert res_norot["succeeded_count"] == 2

    s_portrait, s_landscape = res_norot["results"][0], res_norot["results"][1]
    assert s_portrait["layout"] == "A_PORTRAIT_3X2"
    assert s_landscape["layout"] == "B_LANDSCAPE_2X3"
    assert s_portrait["pixelcake_manual_face_guide"]["rotated_slots"] == []
    assert s_landscape["pixelcake_manual_face_guide"]["rotated_slots"] == []
    assert NO_ROTATION_RISK_NOTE in s_portrait["pixelcake_manual_face_guide"]["notice_text"]

    for r_item in (s_portrait, s_landscape):
        with tifffile.TiffFile(r_item["output_path"]) as tif:
            p = tif.pages[0]
            assert (p.imagewidth, p.imagelength) == (12000, 12000)
            assert p.bitspersample == 16
            assert bytes(p.tags[34675].value) == icc

    # 3. 确认 6 张原图 SHA-256 哈希分毫未变
    for fname, expected_hash in src_hashes_before.items():
        assert sha256_file(in_dir / fname) == expected_hash


def test_exfat_no_hardlink_preflight_and_safe_o_excl_publish_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模拟三星 T7 (exFAT) 文件系统不支持 os.link (ENOTSUP) 时的预检与 O_CREAT|O_EXCL 安全无覆盖发布。"""
    import errno

    import core.photo_pipeline as pp

    in_dir = tmp_path / "in" / "Komi"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir = tmp_path / "out_exfat"
    icc = make_synthetic_rgb_icc("sRGB IEC61966-2.1")
    arr = np.full((180, 120, 3), 24000, dtype=np.uint16)
    write_test_tiff(in_dir / "01.tif", arr, icc_bytes=icc)

    # 1. 默认 APFS 下预检应识别为 hardlink
    cap_apfs = pp.probe_output_publish_capability(out_dir)
    assert cap_apfs["ok"] is True
    assert cap_apfs["publish_mode"] == "hardlink"
    assert cap_apfs["hardlink_supported"] is True

    # 2. 模拟 exFAT: os.link 抛出 OSError(errno.ENOTSUP, "Operation not supported")
    def _enotsup_link(src: str, dst: str) -> None:
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(os, "link", _enotsup_link)

    cap_exfat = pp.probe_output_publish_capability(out_dir)
    assert cap_exfat["ok"] is True
    assert cap_exfat["publish_mode"] == "o_excl_copy"
    assert cap_exfat["hardlink_supported"] is False

    # 首次合版应通过 O_CREAT|O_EXCL 正常落盘 _0001
    scan_res = scan_directory(tmp_path / "in")
    plan = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(600, 600))
    res1 = execute_plan(plan, output_dir=out_dir)
    assert res1["ok"] is True
    assert res1["publish_capability"]["publish_mode"] == "o_excl_copy"
    r1 = res1["results"][0]
    assert r1["publish_mode"] == "o_excl_copy"
    assert r1["output_filename"] == "Komi_SHEET_0001_A_PORTRAIT_3X2.tif"
    first_tif = Path(r1["output_path"])
    first_sha = sha256_file(first_tif)

    # 再次向同一 exFAT 目录合版: 不得覆盖 _0001, 自动递增为 _v2
    res2 = execute_plan(plan, output_dir=out_dir)
    assert res2["ok"] is True
    r2 = res2["results"][0]
    assert r2["output_filename"] == "Komi_SHEET_0001_A_PORTRAIT_3X2_v2.tif"
    assert sha256_file(first_tif) == first_sha

    # 3. 若 os.link 报未知权限/I/O 错误(例如 EIO), 预检必须在进入合版画布分配前直接拦截
    def _eio_link(src: str, dst: str) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, "link", _eio_link)
    with pytest.raises(PipelineValidationError) as exc_info:
        execute_plan(plan, output_dir=out_dir)
    assert exc_info.value.code == "OUTPUT_PUBLISH_UNSUPPORTED"


def test_exfat_subprocess_sigkill_mid_write_recovery_and_audit(tmp_path: Path) -> None:
    """在三星 T7 (exFAT) 独立测试目录中启动独立子进程, 模拟 O_CREAT|O_EXCL 独占创建目标 TIFF 后、
    写入完成前进程被 SIGKILL (-9) 强制终止, 验证未完成事务识别、只读审计与安全恢复。
    """
    import shutil
    import signal
    import uuid

    from core.photo_pipeline import (
        audit_output_directory,
        recover_and_audit_output_directory,
        verify_published_sheet_pair,
    )

    exfat_env = os.environ.get("LIODESKTOP_EXFAT_TEST_DIR", "").strip()
    t7_root = Path(exfat_env) if exfat_env else None
    if t7_root is not None and t7_root.is_dir() and os.access(t7_root, os.W_OK):
        sandbox = t7_root / f".liodesktop_exfat_sigkill_test_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        sandbox.mkdir(parents=True, exist_ok=False)
        using_real_t7_exfat = True
    else:
        sandbox = tmp_path / "exfat_sigkill_sandbox"
        sandbox.mkdir(parents=True, exist_ok=True)
        using_real_t7_exfat = False

    try:
        in_dir = sandbox / "in" / "Komi"
        out_dir = sandbox / "out"
        in_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)

        icc = make_synthetic_rgb_icc("sRGB IEC61966-2.1")
        arr = np.full((180, 120, 3), 31000, dtype=np.uint16)
        src_photo = in_dir / "01.tif"
        write_test_tiff(src_photo, arr, icc_bytes=icc)
        src_sha_before = sha256_file(src_photo)

        # 在输出目录预置一个与流水线无关的既有文件, 任何恢复与清理绝不得触碰或修改它
        sentinel_file = out_dir / "existing_user_keep.tif"
        sentinel_file.write_bytes(b"USER_ORIGINAL_DO_NOT_TOUCH_" * 20)
        sentinel_sha_before = sha256_file(sentinel_file)

        # 1. 先正常执行一次合版, 生成已完整提交的 SHEET_0001
        scan_res = scan_directory(sandbox / "in")
        plan = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(600, 600))
        res1 = execute_plan(plan, output_dir=out_dir, save_to_db=False)
        assert res1["ok"] is True
        if using_real_t7_exfat:
            assert res1["publish_capability"]["publish_mode"] == "o_excl_copy"
            assert res1["publish_capability"]["hardlink_supported"] is False

        v1_tif = Path(res1["results"][0]["output_path"])
        v1_man = Path(res1["results"][0]["manifest_path"])
        v1_tif_sha = sha256_file(v1_tif)
        v1_man_sha = sha256_file(v1_man)
        assert verify_published_sheet_pair(v1_tif, v1_man)["ok"] is True

        # 2. 启动独立子进程执行第二次合版(目标为 _v2.tif):
        # 在 O_CREAT|O_EXCL 独占创建 _v2.tif 并仅写入前 64 字节后, 立即对自己发送 SIGKILL (-9)
        child_code = """
import errno, json, os, signal, sys
from pathlib import Path
from core.photo_pipeline import scan_directory, plan_sheets, execute_plan

sandbox = Path(sys.argv[1])
out_dir = sandbox / "out"

# 若在非 exFAT 回退环境中运行, 强制 os.link 报 ENOTSUP 以走 O_CREAT|O_EXCL 分支
def _enotsup_link(src, dst):
    raise OSError(errno.ENOTSUP, "Operation not supported")
os.link = _enotsup_link

real_open = os.open
real_write = os.write
target_tif_fd = None

def _hook_open(path, flags, mode=0o777):
    global target_tif_fd
    fd = real_open(path, flags, mode)
    p_str = os.fsdecode(path)
    if p_str.endswith("_v2.tif") and not Path(p_str).name.startswith(".tmp."):
        target_tif_fd = fd
    return fd

def _hook_write(fd, data):
    if target_tif_fd is not None and fd == target_tif_fd:
        # 仅写入前 64 字节半成品数据并刷盘, 随后立即以 SIGKILL 强杀当前子进程
        real_write(fd, data[:64])
        os.fsync(fd)
        os.kill(os.getpid(), signal.SIGKILL)
    return real_write(fd, data)

os.open = _hook_open
os.write = _hook_write

scan_res = scan_directory(sandbox / "in")
plan = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(600, 600))
execute_plan(plan, output_dir=out_dir, save_to_db=False)
"""
        proc = subprocess.run(  # noqa: S603
            [sys.executable, "-c", child_code, str(sandbox)],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == -signal.SIGKILL

        # 3. 检查 SIGKILL 强杀后的现场(尚未执行恢复前):
        # 磁盘上存在 64 字节半成品 _v2.tif、孤儿/未提交 _v2.manifest.json 以及预写事务日志 .tmp.txn.*_v2.json
        v2_stem = "Komi_SHEET_0001_A_PORTRAIT_3X2_v2"
        v2_tif = out_dir / f"{v2_stem}.tif"
        v2_man = out_dir / f"{v2_stem}.manifest.json"
        v2_txn = out_dir / f".tmp.txn.{v2_stem}.json"

        assert v2_tif.exists() and v2_tif.stat().st_size == 64
        assert v2_man.exists()
        assert v2_txn.exists()

        # 校验函数必须拒绝将该半成品/未完成事务识别为成功结果
        v2_check_with_txn = verify_published_sheet_pair(v2_tif, v2_man)
        assert v2_check_with_txn["ok"] is False
        assert v2_check_with_txn["code"] == "UNCOMMITTED_TRANSACTION"

        v2_check_ignore_txn = verify_published_sheet_pair(v2_tif, v2_man, ignore_pending_txn=True)
        assert v2_check_ignore_txn["ok"] is False
        assert v2_check_ignore_txn["code"] == "TIFF_SIZE_MISMATCH"

        # 只读目录审计必须仅把 v1 列为 verified_sheets, 而把 v2 列入未完成事务与未验证条目
        pre_audit = audit_output_directory(out_dir)
        assert pre_audit["ok"] is False
        assert [s["stem"] for s in pre_audit["verified_sheets"]] == ["Komi_SHEET_0001_A_PORTRAIT_3X2"]
        assert [t["candidate_stem"] for t in pre_audit["incomplete_transactions"]] == [v2_stem]
        assert any(u["stem"] == v2_stem for u in pre_audit["unverified_entries"])

        # 4. 执行事务恢复与清理: 必须精准清除未完成的 _v2 半成品与临时文件, 且丝毫不伤及 v1、既有文件与源照片
        rec = recover_and_audit_output_directory(out_dir)
        assert rec["ok"] is True
        assert rec["recovered_incomplete_transactions"] == [v2_stem]
        assert not v2_tif.exists()
        assert not v2_man.exists()
        assert not v2_txn.exists()
        assert list(out_dir.glob(".tmp.*")) == []

        # 既有文件、第一次成功的合版结果、源照片哈希 100% 不变
        assert sha256_file(sentinel_file) == sentinel_sha_before
        assert sha256_file(v1_tif) == v1_tif_sha
        assert sha256_file(v1_man) == v1_man_sha
        assert sha256_file(src_photo) == src_sha_before

        # 5. 恢复后再次执行正常合版: 应干净生成完整有效的 _v2.tif 与 _v2.manifest.json
        res_after = execute_plan(plan, output_dir=out_dir, save_to_db=False)
        assert res_after["ok"] is True
        assert res_after["results"][0]["output_filename"] == f"{v2_stem}.tif"
        assert verify_published_sheet_pair(v2_tif, v2_man)["ok"] is True
    finally:
        if sandbox.exists():
            shutil.rmtree(sandbox, ignore_errors=True)


def test_concurrent_merge_mutex_protects_active_transaction(tmp_path: Path) -> None:
    """并发故障注入测试（在三星 T7 exFAT 实盘上验证）：
    1. 任务 A 创建 .tmp.txn.* 并写入半成品 .tif 后暂停（仍存活且持有输出目录锁）；
    2. 任务 B 并发调用 execute_plan / execute_sheet_merge / recover_and_audit_output_directory 时，
       必须被互斥锁拦截（抛出 OUTPUT_DIR_BUSY），严禁误删任务 A 的 .tmp.txn.*、.manifest.json 或正在写入的 .tif；
    3. 任务 C 设置 lock_timeout_sec > 0 排队等待，待任务 A 恢复并完成 v1 后，任务 C 自动接续完成 _v2，双任务零冲突。
    """
    import shutil
    import threading
    import time
    import uuid

    from core.photo_pipeline import (
        audit_output_directory,
        execute_sheet_merge,
        recover_and_audit_output_directory,
        verify_published_sheet_pair,
    )

    exfat_env = os.environ.get("LIODESKTOP_EXFAT_TEST_DIR", "").strip()
    t7_root = Path(exfat_env) if exfat_env else None
    if t7_root is not None and t7_root.is_dir() and os.access(t7_root, os.W_OK):
        sandbox = t7_root / f".liodesktop_exfat_mutex_test_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        sandbox.mkdir(parents=True, exist_ok=False)
    else:
        sandbox = tmp_path / "exfat_mutex_sandbox"
        sandbox.mkdir(parents=True, exist_ok=True)

    proc_a: subprocess.Popen[str] | None = None
    try:
        in_dir = sandbox / "in" / "Komi"
        out_dir = sandbox / "out"
        in_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)

        icc = make_synthetic_rgb_icc("sRGB IEC61966-2.1")
        arr = np.full((180, 120, 3), 28000, dtype=np.uint16)
        src_photo = in_dir / "01.tif"
        write_test_tiff(src_photo, arr, icc_bytes=icc)

        ready_flag = sandbox / "task_a_paused.ready"
        resume_flag = sandbox / "task_a_resume.go"

        child_a_code = """
import errno, json, os, sys, time
from pathlib import Path
from core.photo_pipeline import scan_directory, plan_sheets, execute_plan

sandbox = Path(sys.argv[1])
out_dir = sandbox / "out"
ready_flag = sandbox / "task_a_paused.ready"
resume_flag = sandbox / "task_a_resume.go"

# 强制走 O_CREAT|O_EXCL 拷贝分支以便在半成品写入中途挂起
def _enotsup_link(src, dst):
    raise OSError(errno.ENOTSUP, "Operation not supported")
os.link = _enotsup_link

real_open = os.open
real_write = os.write
target_tif_fd = None
paused_once = False

def _hook_open(path, flags, mode=0o777):
    global target_tif_fd
    fd = real_open(path, flags, mode)
    p_str = os.fsdecode(path)
    if p_str.endswith("Komi_SHEET_0001_A_PORTRAIT_3X2.tif") and not Path(p_str).name.startswith(".tmp."):
        target_tif_fd = fd
    return fd

def _hook_write(fd, data):
    global paused_once
    if not paused_once and target_tif_fd is not None and fd == target_tif_fd:
        paused_once = True
        # 先写入前 64 字节半成品数据并落盘，随后通知父进程并挂起等待
        n = real_write(fd, data[:64])
        os.fsync(fd)
        ready_flag.write_text("READY", encoding="utf-8")
        deadline = time.monotonic() + 15.0
        while not resume_flag.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        rest = data[64:]
        if rest:
            real_write(fd, rest)
        return len(data)
    return real_write(fd, data)

os.open = _hook_open
os.write = _hook_write

scan_res = scan_directory(sandbox / "in")
plan = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(600, 600))
res = execute_plan(plan, output_dir=out_dir, save_to_db=False)
assert res["ok"] is True
print("TASK_A_DONE:" + res["results"][0]["output_filename"])
"""
        proc_a = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", child_a_code, str(sandbox)],
            cwd=str(Path(__file__).resolve().parent.parent),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        # 等待任务 A 创建 .tmp.txn.* 并写入 64 字节半成品 .tif 后进入挂起状态
        wait_deadline = time.monotonic() + 15.0
        while not ready_flag.exists() and time.monotonic() < wait_deadline:
            assert proc_a.poll() is None, f"Task A exited prematurely: {proc_a.stderr.read() if proc_a.stderr else ''}"
            time.sleep(0.05)
        assert ready_flag.exists(), "Task A did not reach mid-write pause state in time"

        stem_v1 = "Komi_SHEET_0001_A_PORTRAIT_3X2"
        tif_v1 = out_dir / f"{stem_v1}.tif"
        man_v1 = out_dir / f"{stem_v1}.manifest.json"
        txn_v1 = out_dir / f".tmp.txn.{stem_v1}.json"

        assert tif_v1.exists() and tif_v1.stat().st_size == 64
        assert man_v1.exists()
        assert txn_v1.exists()

        # 2. 当任务 A 仍在运行且持锁时，任务 B 尝试并发执行 execute_plan / execute_sheet_merge / recover_and_audit_output_directory
        scan_res = scan_directory(sandbox / "in")
        plan_b = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(600, 600))

        with pytest.raises(PipelineValidationError) as exc_plan:
            execute_plan(plan_b, output_dir=out_dir, save_to_db=False)
        assert exc_plan.value.code == "OUTPUT_DIR_BUSY"

        with pytest.raises(PipelineValidationError) as exc_sheet:
            execute_sheet_merge(plan_b["sheets"][0], output_dir=out_dir, save_to_db=False)
        assert exc_sheet.value.code == "OUTPUT_DIR_BUSY"

        with pytest.raises(PipelineValidationError) as exc_rec:
            recover_and_audit_output_directory(out_dir)
        assert exc_rec.value.code == "OUTPUT_DIR_BUSY"

        # 关键断言：任务 A 的未完成事务标记、Manifest 与 64 字节在写 TIFF 绝未被任务 B 误删！
        assert txn_v1.exists()
        assert man_v1.exists()
        assert tif_v1.exists() and tif_v1.stat().st_size == 64

        # 3. 启动带 lock_timeout_sec=10.0 的排队任务 C，然后放行任务 A
        task_c_result: dict[str, dict] = {}

        def _run_task_c() -> None:
            task_c_result["res"] = execute_plan(
                plan_b,
                output_dir=out_dir,
                save_to_db=False,
                lock_timeout_sec=10.0,
            )

        thread_c = threading.Thread(target=_run_task_c)
        thread_c.start()
        time.sleep(0.15)

        # 放行任务 A 完成写入与事务提交
        resume_flag.write_text("GO", encoding="utf-8")
        stdout_a, stderr_a = proc_a.communicate(timeout=15)
        assert proc_a.returncode == 0, f"Task A failed: {stderr_a}"
        assert f"TASK_A_DONE:{stem_v1}.tif" in stdout_a

        thread_c.join(timeout=15)
        assert not thread_c.is_alive()
        assert task_c_result.get("res", {}).get("ok") is True
        stem_v2 = f"{stem_v1}_v2"
        assert task_c_result["res"]["results"][0]["output_filename"] == f"{stem_v2}.tif"

        # 4. 最终验证：v1 与 v2 两个合版均完整有效，且无任何残留 .tmp.txn.* 或 .tmp.*
        tif_v2 = out_dir / f"{stem_v2}.tif"
        man_v2 = out_dir / f"{stem_v2}.manifest.json"
        assert verify_published_sheet_pair(tif_v1, man_v1)["ok"] is True
        assert verify_published_sheet_pair(tif_v2, man_v2)["ok"] is True

        final_audit = audit_output_directory(out_dir)
        assert final_audit["ok"] is True
        assert [s["stem"] for s in final_audit["verified_sheets"]] == [stem_v1, stem_v2]
        assert final_audit["incomplete_transactions"] == []
    finally:
        if proc_a is not None and proc_a.poll() is None:
            proc_a.kill()
            proc_a.wait()
        if sandbox.exists():
            shutil.rmtree(sandbox, ignore_errors=True)


# =========================================================================
# 15. 单张照片参与/排除、超尺寸默认排除、强行勾选门禁拦截与原图哈希不变验证
# =========================================================================
def test_15_photos_12_valid_3_oversize_participation_and_gate_and_source_immutability(tmp_path: Path):
    """
    验证 15 张照片（12 张合规 + 3 张超尺寸）场景：
    1. 扫描时对 3 张超尺寸照片标记 oversize_for_cell=True、记录实际尺寸与原因，并默认 included=False；
    2. 默认计划只处理 12 张合规照片并生成 2 张合版（每张 6 格），排除摘要记录 3 张超尺寸照片；
    3. 手动取消勾选合规照片或重新勾选后，计划数量与槽位安排准确更新；
    4. 手动勾选任意超尺寸照片时，必须触发 OVERSIZE_FOR_CELL 门禁拦截，绝不绕过；
    5. 全部取消勾选（0 张参与）时，禁止执行合版并返回 NO_INCLUDED_PHOTOS；
    6. 全流程结束后 15 张源文件的 SHA-256 哈希 100% 保持不变。
    """
    icc = make_synthetic_rgb_icc("Display P3")
    in_dir = tmp_path / "in" / "相册"
    in_dir.mkdir(parents=True)
    out_dir = tmp_path / "out"

    # 使用 300×300 测试画布：竖格上限 100×150，横格上限 150×100，方格上限 100×100
    canvas_size = (300, 300)

    # 创建 12 张合规照片（9 张竖图 80×120 + 3 张横图 120×80）
    for i in range(1, 10):
        arr = np.full((120, 80, 3), 10000 + i * 100, dtype=np.uint16)
        write_test_tiff(in_dir / f"valid_p_{i:02d}.tif", arr, icc_bytes=icc, orientation=1)
    for i in range(10, 13):
        arr = np.full((80, 120, 3), 20000 + i * 100, dtype=np.uint16)
        write_test_tiff(in_dir / f"valid_l_{i:02d}.tif", arr, icc_bytes=icc, orientation=1)

    # 创建 3 张超尺寸 3:4 竖图（对应实片中 6048×8064 与 4284×5712 超出单元格宽度/高度上限的情形）
    oversize_specs = [
        ("IMG_1022.tif", (200, 150, 3)),           # 有效宽高 150×200 > 100×150
        ("IMG_1177.tif", (142, 108, 3)),           # 有效宽高 108×142，宽度 108 > 100
        ("img_20261003_174601.tif", (200, 150, 3)), # 有效宽高 150×200 > 100×150
    ]
    for fn, shape in oversize_specs:
        arr = np.full(shape, 55000, dtype=np.uint16)
        write_test_tiff(in_dir / fn, arr, icc_bytes=icc, orientation=1)

    # 记录全部 15 张源文件的初始 SHA-256
    before_hashes = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(in_dir.glob("*.tif"))
    }
    assert len(before_hashes) == 15

    # 1. 扫描目录：验证 12 张默认参与、3 张超尺寸默认不参与且原因明确
    scan_res = scan_directory(tmp_path / "in", include_thumbnails=False, canvas_size=canvas_size)
    assert scan_res["ok"] is True
    assert scan_res["total_count"] == 15
    assert scan_res["valid_count"] == 15
    assert scan_res["oversize_count"] == 3
    assert scan_res["included_count"] == 12
    assert scan_res["excluded_count"] == 3

    by_name = {p["filename"]: p for p in scan_res["photos"]}
    for fn, _ in oversize_specs:
        p = by_name[fn]
        assert p["oversize_for_cell"] is True
        assert p["default_included"] is False
        assert p["included"] is False
        assert p["oversize_reason"] and "超出" in p["oversize_reason"]

    # 2. 默认合成计划：只使用 12 张合规照片，生成 2 张合版（每张 6 格）
    plan_default = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=canvas_size)
    assert plan_default["ok"] is True
    assert plan_default["included_count"] == 12
    assert plan_default["excluded_count"] == 3
    assert plan_default["sheet_count"] == 2
    assert [sh["photo_count"] for sh in plan_default["sheets"]] == [6, 6]
    excluded_names = {ex["filename"] for ex in plan_default["excluded_photos"]}
    assert excluded_names == {"IMG_1022.tif", "IMG_1177.tif", "img_20261003_174601.tif"}
    for ex in plan_default["excluded_photos"]:
        assert ex["effective_width"] > 100
        assert "超出" in ex["reason"]

    # 执行默认合版：生成 2 张合版 TIFF + 2 份 Manifest，并验证结果摘要与 Markdown 导出
    merge_res = execute_plan(plan_default, output_dir=out_dir, save_to_db=False)
    assert merge_res["ok"] is True
    assert merge_res["succeeded_count"] == 2
    assert merge_res["included_count"] == 12
    assert merge_res["excluded_count"] == 3
    assert len(merge_res["excluded_photos"]) == 3

    manifests = [
        json.loads(Path(r["manifest_path"]).read_text(encoding="utf-8"))
        for r in merge_res["results"]
    ]
    md = export_plan_summary_markdown(manifests)
    assert "参与照片: **12** 张 · 排除照片: **3** 张" in md
    assert "IMG_1022.tif" in md
    assert "IMG_1177.tif" in md
    assert "img_20261003_174601.tif" in md

    # 3. 手动额外排除 7 张合规照片（仅保留 5 张合规照片参与）-> 预计生成 1 张合版（5 张照片 + 1 空槽位）
    overrides_5 = []
    kept = 0
    for idx, p in enumerate(scan_res["photos"]):
        inc = False
        if not p["oversize_for_cell"] and kept < 5:
            inc = True
            kept += 1
        overrides_5.append({
            "rel_path": p["rel_path"],
            "group_id": p["group_id"],
            "order": idx,
            "included": inc,
        })
    plan_5 = plan_sheets(
        scan_res["photos"],
        strategy="allow_rotation",
        group_overrides=overrides_5,
        canvas_size=canvas_size,
    )
    assert plan_5["ok"] is True
    assert plan_5["included_count"] == 5
    assert plan_5["excluded_count"] == 10
    assert plan_5["sheet_count"] == 1
    assert plan_5["sheets"][0]["photo_count"] == 5
    assert plan_5["sheets"][0]["empty_slot_count"] == 1

    # 4. 手动强行勾选 1 张超尺寸照片（IMG_1177.tif）：必须触发 OVERSIZE_FOR_CELL 门禁拦截，绝不能绕过
    overrides_force_oversize = [
        {
            "rel_path": p["rel_path"],
            "group_id": p["group_id"],
            "order": idx,
            "included": True if p["filename"] == "IMG_1177.tif" else bool(p["included"]),
        }
        for idx, p in enumerate(scan_res["photos"])
    ]
    plan_forced = plan_sheets(
        scan_res["photos"],
        strategy="allow_rotation",
        group_overrides=overrides_force_oversize,
        canvas_size=canvas_size,
    )
    assert plan_forced["ok"] is False
    err_codes = [e["code"] for e in plan_forced["errors"]]
    assert "OVERSIZE_FOR_CELL" in err_codes
    with pytest.raises(PipelineValidationError) as exc_forced:
        execute_plan(plan_forced, output_dir=out_dir, save_to_db=False)
    assert exc_forced.value.code == "PLAN_HAS_ERRORS"

    # 5. 手动取消勾选所有照片（0 张参与）：必须返回 NO_INCLUDED_PHOTOS 且禁止执行合版
    overrides_none = [
        {
            "rel_path": p["rel_path"],
            "group_id": p["group_id"],
            "order": idx,
            "included": False,
        }
        for idx, p in enumerate(scan_res["photos"])
    ]
    plan_none = plan_sheets(
        scan_res["photos"],
        strategy="allow_rotation",
        group_overrides=overrides_none,
        canvas_size=canvas_size,
    )
    assert plan_none["ok"] is False
    assert plan_none["included_count"] == 0
    assert plan_none["excluded_count"] == 15
    assert any(e["code"] == "NO_INCLUDED_PHOTOS" for e in plan_none["errors"])
    with pytest.raises(PipelineValidationError) as exc_none:
        execute_plan(plan_none, output_dir=out_dir, save_to_db=False)
    assert exc_none.value.code == "NO_INCLUDED_PHOTOS"

    # 6. 验证全部 15 张源文件的路径与 SHA-256 哈希分毫不差（未删除、未移动、未修改）
    after_hashes = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(in_dir.glob("*.tif"))
    }
    assert after_hashes == before_hashes


def test_flask_api_participation_exclusion_and_no_included_guard(tmp_path: Path):
    """通过 Flask TestClient 验证 /api/pipeline/scan、/plan、/merge 的参与/排除与门禁链路。"""
    from core.server import app

    icc = make_synthetic_rgb_icc("sRGB IEC61966-2.1")
    in_dir = tmp_path / "api_in" / "CoserGroup"
    in_dir.mkdir(parents=True)
    out_dir = tmp_path / "api_out"
    canvas_size = [300, 300]

    # 2 张合规竖图 + 1 张超尺寸竖图
    write_test_tiff(in_dir / "ok_1.tif", np.full((120, 80, 3), 1000, dtype=np.uint16), icc_bytes=icc)
    write_test_tiff(in_dir / "ok_2.tif", np.full((120, 80, 3), 2000, dtype=np.uint16), icc_bytes=icc)
    write_test_tiff(in_dir / "big_3.tif", np.full((200, 150, 3), 3000, dtype=np.uint16), icc_bytes=icc)

    client = app.test_client()

    # 1. Scan
    r_scan = client.post("/api/pipeline/scan", json={"input_dir": str(tmp_path / "api_in"), "canvas_size": canvas_size})
    assert r_scan.status_code == 200
    d_scan = r_scan.get_json()
    assert d_scan["total_count"] == 3
    assert d_scan["oversize_count"] == 1
    assert d_scan["included_count"] == 2
    assert d_scan["excluded_count"] == 1

    # 2. Plan with default overrides -> ok=True, included_count=2, excluded_count=1
    r_plan = client.post("/api/pipeline/plan", json={"input_dir": str(tmp_path / "api_in"), "canvas_size": canvas_size})
    assert r_plan.status_code == 200
    d_plan = r_plan.get_json()
    assert d_plan["ok"] is True
    assert d_plan["included_count"] == 2
    assert d_plan["excluded_count"] == 1
    assert d_plan["sheet_count"] == 1

    # 3. Merge with default overrides -> succeeds for the 2 valid photos, records 1 excluded photo
    r_merge = client.post(
        "/api/pipeline/merge",
        json={
            "input_dir": str(tmp_path / "api_in"),
            "output_dir": str(out_dir),
            "canvas_size": canvas_size,
        },
    )
    assert r_merge.status_code == 200
    d_merge = r_merge.get_json()
    assert d_merge["ok"] is True
    assert d_merge["included_count"] == 2
    assert d_merge["excluded_count"] == 1
    assert d_merge["excluded_photos"][0]["filename"] == "big_3.tif"

    # 4. Merge when all photos are unchecked -> 400 NO_INCLUDED_PHOTOS
    overrides_all_off = [
        {"rel_path": p["rel_path"], "group_id": p["group_id"], "order": i, "included": False}
        for i, p in enumerate(d_scan["photos"])
    ]
    r_empty = client.post(
        "/api/pipeline/merge",
        json={
            "input_dir": str(tmp_path / "api_in"),
            "output_dir": str(out_dir),
            "canvas_size": canvas_size,
            "group_overrides": overrides_all_off,
        },
    )
    assert r_empty.status_code == 400
    d_empty = r_empty.get_json()
    assert d_empty["code"] == "NO_INCLUDED_PHOTOS"
    assert "禁止执行合版" in d_empty["message"]


def test_tiff_writer_resolution_and_rowsperstrip_parameters(tmp_path: Path):
    """验证合版 TIFF 输出参数修复:
    1. 写入分辨率 Tag 282/283 为 240 DPI，Tag 296 为 2 (INCH)；
    2. rowsperstrip 调大至 64 行，避免默认 RowsPerStrip=3 导致产生 4000 个碎片条带。
    """
    icc = make_synthetic_rgb_icc()
    in_dir = tmp_path / "in" / "G1"
    in_dir.mkdir(parents=True)
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True)

    arr = np.full((120, 80, 3), 30000, dtype=np.uint16)
    write_test_tiff(in_dir / "p1.tif", arr, icc_bytes=icc, orientation=1)

    scan_res = scan_directory(tmp_path / "in", canvas_size=(300, 300))
    plan_res = plan_sheets(scan_res["photos"], strategy="allow_rotation", canvas_size=(300, 300))
    assert plan_res["ok"] is True

    sheet = plan_res["sheets"][0]
    merge_res = execute_sheet_merge(sheet, out_dir, save_to_db=False)
    assert merge_res["ok"] is True

    out_tif_path = Path(merge_res["output_path"])
    with tifffile.TiffFile(str(out_tif_path)) as tif:
        page = tif.pages[0]
        # 1. 验证分辨率为 240 DPI 与 INCH 单位
        assert 282 in page.tags and 283 in page.tags
        x_val = page.tags[282].value
        y_val = page.tags[283].value
        x_dpi = float(x_val[0] / x_val[1]) if isinstance(x_val, tuple) else float(x_val)
        y_dpi = float(y_val[0] / y_val[1]) if isinstance(y_val, tuple) else float(y_val)
        assert x_dpi == 240.0
        assert y_dpi == 240.0
        assert int(page.tags[296].value) == 2  # RESUNIT.INCH

        # 2. 验证 rowsperstrip 为 64 (或者 min(height, 64))
        expected_rps = min(int(page.imagelength), DEFAULT_TIFF_ROWSPERSTRIP)
        assert page.rowsperstrip == expected_rps
        # 条带数量应为 ceil(height / expected_rps)
        expected_strips = (int(page.imagelength) + expected_rps - 1) // expected_rps
        assert len(page.tags[273].value) == expected_strips


def test_inspect_tiff_skips_sha256_and_pixel_decoding_for_oversize_photos(tmp_path: Path, monkeypatch):
    """验证扫描性能优化:
    1. 对已明确超尺寸的照片，不全量读盘计算 SHA-256 (sha256_file 不被调用)；
    2. 即使传入 include_thumbnail=True，也不全图解码，缩略图直接置空；
    3. 保留 oversize_for_cell=True, default_included=False, included=False 现有语义。
    """
    icc = make_synthetic_rgb_icc()
    photo_dir = tmp_path / "scan_perf"
    photo_dir.mkdir(parents=True)

    # 制作一张超尺寸照片 (200×200，在画布 300×300 下单元格为 100×150，宽和高均超限)
    over_file = photo_dir / "oversize.tif"
    write_test_tiff(over_file, np.zeros((200, 200, 3), dtype=np.uint16), icc_bytes=icc)

    # 制作一张合规照片 (120×80)
    valid_file = photo_dir / "valid.tif"
    write_test_tiff(valid_file, np.zeros((120, 80, 3), dtype=np.uint16), icc_bytes=icc)

    sha256_called_paths = []
    import core.photo_pipeline as pp
    orig_sha256 = pp.sha256_file

    def spy_sha256(p, *args, **kwargs):
        sha256_called_paths.append(Path(p).name)
        return orig_sha256(p, *args, **kwargs)

    monkeypatch.setattr(pp, "sha256_file", spy_sha256)

    # 1. 扫描超尺寸照片: 验证未调用 sha256_file，且未解码生成缩略图
    meta_over = inspect_tiff(over_file, canvas_size=(300, 300), include_thumbnail=True)
    assert meta_over["oversize_for_cell"] is True
    assert meta_over["default_included"] is False
    assert meta_over["included"] is False
    assert meta_over["sha256"] == ""
    assert meta_over.get("thumbnail_data_url") == ""
    assert "oversize.tif" not in sha256_called_paths

    # 2. 扫描合规照片: 验证正常调用 sha256_file 并生成缩略图
    meta_valid = inspect_tiff(valid_file, canvas_size=(300, 300), include_thumbnail=True)
    assert meta_valid["oversize_for_cell"] is False
    assert meta_valid["default_included"] is True
    assert meta_valid["included"] is True
    assert len(meta_valid["sha256"]) == 64
    assert meta_valid["thumbnail_data_url"].startswith("data:image/png;base64,")
    assert "valid.tif" in sha256_called_paths

