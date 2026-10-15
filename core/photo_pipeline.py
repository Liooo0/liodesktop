"""漫展返图流水线 V1 核心模块: 人物分组、构图识别、双旋转策略、16-bit/8-bit 12000×12000 合版与 Manifest 生成

严格技术边界:
- 原生使用 NumPy (uint16/uint8) + tifffile 处理像素, 严禁将 16-bit RGB 经过 Pillow 8-bit RGB 模式。
- 完整支持 EXIF/TIFF Orientation 1-8 一次性像素摆正, 合成输出统一写入 Orientation=1 (TOPLEFT)。
- 严格门禁: 仅支持 3 通道无符号整数 RGB (uint8/uint16)、PlanarConfiguration=CONTIG(1);
  对 CMYK、RGBA/Alpha、灰度、有符号整数、浮点、PlanarSeparate(2)、缺失或不一致 ICC、混排位深、超限尺寸一律拦截报错。
- 写入 ICC Profile 使用 tifffile.TiffWriter.write(iccprofile=...), 落盘后立即重读 Tag 34675 逐字节比对。
- 无覆盖双文件协调发布: 先写 .tmp 并 fsync + 读回校验, 再用 os.link 原子发布 .tif 与 .manifest.json;
  冲突时自动递增 _v2/_v3, 任一步失败回滚本次未完成产物且绝不触碰原图或历史结果。
"""
from __future__ import annotations

import base64
import errno
import fcntl
import hashlib
import json
import os
import re
import resource
import shutil
import struct
import sys
import threading
import time
import uuid
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import tifffile

from core.db import db_add
from core.errors import ValidationError
from core.logger import get_logger

log = get_logger("photo_pipeline")

CANVAS_WIDTH = 12000
CANVAS_HEIGHT = 12000
MAX_SLOTS_PER_SHEET = 6

LAYOUT_A = "A_PORTRAIT_3X2"
LAYOUT_B = "B_LANDSCAPE_2X3"

STRATEGY_ALLOW_ROTATION = "allow_rotation"
STRATEGY_NO_ROTATION = "no_rotation"

NO_ROTATION_RISK_NOTE = "不因 90° 旋转额外增加人脸识别风险"

DEFAULT_TIFF_RESOLUTION = (240, 240)
DEFAULT_TIFF_RESOLUTION_UNIT = "INCH"
# 调大 rowsperstrip 依据:
# 12000×12000 16-bit RGB 单行像素为 72KB。若使用默认 3 行(~216KB)会生成多达 4000 个条带，
# 导致 StripOffsets/ByteCounts 膨胀并使 macOS ImageIO/预览等解码器产生 4000 次碎片读取与上下文切换。
# 设为 64 行(~4.5MB 未压缩条带，Deflate 压缩后约 2~3MB)将条带数降至 188 个(降幅 95.3%)，
# 且每个未压缩条带可完整装入当代 CPU L3 缓存，兼顾高效解码、流式内存占用与 tifffile 压缩兼容性。
DEFAULT_TIFF_ROWSPERSTRIP = 64

STRATEGY_DESCRIPTIONS = {
    STRATEGY_ALLOW_ROTATION: "允许少数派方向顺时针旋转 90°，尽量减少合版张数（旋转槽位需在 PixelCake 手动圈脸）",
    STRATEGY_NO_ROTATION: f"禁止旋转，在同一人物组内按横竖构图分批合版（{NO_ROTATION_RISK_NOTE}，但仍建议在 PixelCake 中核对人脸识别结果）",
}

PHOTOMETRIC_NAMES = {
    0: "MinIsWhite (灰度)",
    1: "MinIsBlack (灰度)",
    2: "RGB",
    3: "Palette (索引色)",
    4: "TransparencyMask",
    5: "Separated / CMYK",
    6: "YCbCr",
    8: "CIELab",
}

SAMPLE_FORMAT_NAMES = {
    1: "UINT (无符号整数)",
    2: "INT (带符号整数)",
    3: "IEEEFP (浮点数)",
    4: "VOID (未定义)",
}

EXIF_ORIENTATION_OPS = {
    1: "none",
    2: "mirror_horizontal",
    3: "rotate_180",
    4: "mirror_vertical",
    5: "transpose",
    6: "rotate_90_cw",
    7: "transverse",
    8: "rotate_270_cw",
}


class PipelineValidationError(ValidationError):
    """流水线校验或安全边界错误。"""

    def __init__(self, message: str, code: str = "PIPELINE_VALIDATION_ERROR", detail: Any = None):
        super().__init__(message=message, detail=detail)
        self.code = code


def sha256_file(path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    """流式计算文件 SHA-256。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _sanitize_name(name: str) -> str:
    """将人物组名清理为安全的文件名片段。"""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", (name or "").strip())
    return cleaned or "未分组"


def parse_icc_description(icc_bytes: bytes) -> str:
    """从 ICC Profile 的 desc 标签解析可读名称(兼容 ICC v2 'desc' 与 v4 'mluc')。"""
    try:
        if len(icc_bytes) < 132:
            return "RGB ICC Profile"
        tag_count = struct.unpack_from(">I", icc_bytes, 128)[0]
        if tag_count > 200 or 132 + tag_count * 12 > len(icc_bytes):
            return "RGB ICC Profile"
        for i in range(tag_count):
            pos = 132 + i * 12
            sig = icc_bytes[pos : pos + 4]
            offset, size = struct.unpack_from(">II", icc_bytes, pos + 4)
            if sig == b"desc" and offset + size <= len(icc_bytes) and size >= 12:
                tag_data = icc_bytes[offset : offset + size]
                tag_type = tag_data[0:4]
                if tag_type == b"desc":
                    str_len = struct.unpack_from(">I", tag_data, 8)[0]
                    raw = tag_data[12 : 12 + max(0, min(str_len, size - 12))].rstrip(b"\x00")
                    text = raw.decode("ascii", errors="ignore").strip()
                    if text:
                        return text
                elif tag_type == b"mluc" and size >= 16:
                    rec_count, rec_size = struct.unpack_from(">II", tag_data, 8)
                    if rec_count >= 1 and rec_size >= 12 and size >= 16 + 12:
                        str_len, str_off = struct.unpack_from(">II", tag_data, 16 + 4)
                        if str_off + str_len <= size:
                            text = (
                                tag_data[str_off : str_off + str_len]
                                .decode("utf-16-be", errors="ignore")
                                .rstrip("\x00")
                                .strip()
                            )
                            if text:
                                return text
    except Exception:
        pass
    return "RGB ICC Profile"


def validate_icc_profile(icc_bytes: bytes | None) -> dict[str, Any]:
    """校验嵌入的 ICC Profile 字节流是否合法且属于 RGB 色彩空间。"""
    if not icc_bytes:
        return {
            "valid": False,
            "error_code": "ICC_MISSING",
            "error_message": "缺失内嵌 ICC 色彩配置文件（Tag 34675），请在 Lightroom 导出时勾选嵌入色彩配置文件（如 sRGB / Display P3 / Adobe RGB）",
            "description": "",
            "sha256": "",
            "color_space": "",
            "byte_length": 0,
        }
    if len(icc_bytes) < 128:
        return {
            "valid": False,
            "error_code": "ICC_CORRUPT",
            "error_message": f"ICC 配置文件长度异常（仅 {len(icc_bytes)} 字节，不足标准 128 字节头部）",
            "description": "",
            "sha256": "",
            "color_space": "",
            "byte_length": len(icc_bytes),
        }
    declared_size = struct.unpack_from(">I", icc_bytes, 0)[0]
    signature = icc_bytes[36:40]
    color_space = icc_bytes[16:20].decode("ascii", errors="replace")
    if signature != b"acsp" or declared_size != len(icc_bytes):
        return {
            "valid": False,
            "error_code": "ICC_CORRUPT",
            "error_message": "ICC 配置文件头部签名（acsp）或声明长度校验失败",
            "description": "",
            "sha256": "",
            "color_space": color_space.strip(),
            "byte_length": len(icc_bytes),
        }
    if icc_bytes[16:20] != b"RGB ":
        return {
            "valid": False,
            "error_code": "ICC_NOT_RGB",
            "error_message": f"ICC 配置文件色彩空间为 {color_space.strip()!r}，V1 仅支持 RGB 色彩空间配置文件",
            "description": "",
            "sha256": "",
            "color_space": color_space.strip(),
            "byte_length": len(icc_bytes),
        }
    return {
        "valid": True,
        "error_code": None,
        "error_message": None,
        "description": parse_icc_description(icc_bytes),
        "sha256": hashlib.sha256(icc_bytes).hexdigest(),
        "color_space": "RGB",
        "byte_length": len(icc_bytes),
    }


def apply_exif_orientation(arr: np.ndarray, orientation: int) -> np.ndarray:
    """对 (H, W, 3) 像素矩阵执行完整的 EXIF/TIFF Orientation 1-8 摆正变换。

    变换映射(严格对应 TIFF 6.0 / EXIF 2.32 Orientation 1-8):
    1 (Top-Left):     原样返回
    2 (Top-Right):    水平镜像 arr[:, ::-1, :]
    3 (Bottom-Right): 180° 旋转 np.rot90(arr, k=2)
    4 (Bottom-Left):  垂直镜像 arr[::-1, :, :]
    5 (Left-Top):     主对角线转置 np.transpose(arr, (1, 0, 2))
    6 (Right-Top):    顺时针旋转 90° np.rot90(arr, k=3)
    7 (Right-Bottom): 副对角线转置 np.transpose(arr, (1, 0, 2))[::-1, ::-1, :]
    8 (Left-Bottom):  逆时针旋转 90° (顺时针 270°) np.rot90(arr, k=1)
    """
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise PipelineValidationError(f"仅支持 (H, W, 3) 三通道图像矩阵，当前形状: {arr.shape}")
    if orientation == 1:
        out = arr
    elif orientation == 2:
        out = arr[:, ::-1, :]
    elif orientation == 3:
        out = np.rot90(arr, k=2)
    elif orientation == 4:
        out = arr[::-1, :, :]
    elif orientation == 5:
        out = np.transpose(arr, (1, 0, 2))
    elif orientation == 6:
        out = np.rot90(arr, k=3)
    elif orientation == 7:
        out = np.transpose(arr, (1, 0, 2))[::-1, ::-1, :]
    elif orientation == 8:
        out = np.rot90(arr, k=1)
    else:
        raise PipelineValidationError(f"不支持的 EXIF Orientation 值: {orientation}（仅支持 1-8）")
    return np.ascontiguousarray(out)


def _encode_rgb8_png_data_url(rgb8: np.ndarray) -> str:
    """使用标准库 zlib + struct 将缩略图 (h, w, 3) uint8 编码为 PNG data URL(仅供前端预览显示)。"""
    h, w, _ = rgb8.shape
    raw_rows = b"".join(b"\x00" + rgb8[y].tobytes() for y in range(h))
    compressed = zlib.compress(raw_rows, level=6)

    def _chunk(c_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(c_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + c_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", compressed) + _chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")


def _build_preview_thumbnail(page: Any, orientation: int, max_side: int = 120) -> str:
    """从 TIFF 页生成仅用于 UI 预览的 8-bit 缩略图 Data URL(绝不用于合版计算)。"""
    try:
        arr = page.asarray()
        arr = apply_exif_orientation(arr, orientation)
        h, w, _ = arr.shape
        step = max(1, max(h, w) // max_side)
        sub = np.ascontiguousarray(arr[::step, ::step, :])
        if sub.dtype == np.uint16:
            sub8 = (sub >> 8).astype(np.uint8)
        else:
            sub8 = sub.astype(np.uint8)
        return _encode_rgb8_png_data_url(sub8)
    except Exception:
        return ""


def _extract_orientation(page: Any) -> int:
    """提取 TIFF Orientation Tag (274), 若未设置则默认返回 1。"""
    if 274 in page.tags:
        try:
            return int(page.tags[274].value)
        except Exception:
            return -1
    if 34665 in page.tags:
        exif_val = page.tags[34665].value
        if isinstance(exif_val, dict) and "Orientation" in exif_val:
            try:
                return int(exif_val["Orientation"])
            except Exception:
                return -1
    return 1


def _suggest_group_from_filename(filename: str) -> str:
    """从文件名提取可选的人物组建议前缀(仅供用户审核, 不自动强制拆分)。"""
    stem = Path(filename).stem
    m = re.match(r"^([A-Za-z\u4e00-\u9fa5]+)[\-_]\d+", stem)
    if m:
        return m.group(1)
    return ""


def _evaluate_cell_fit(
    eff_w: int,
    eff_h: int,
    orientation_class: str,
    canvas_w: int = CANVAS_WIDTH,
    canvas_h: int = CANVAS_HEIGHT,
) -> dict[str, Any]:
    """评估单张照片的有效宽高是否满足目标画布单元格尺寸上限（不启用自动缩放）。"""
    p_cell_w, p_cell_h = canvas_w // 3, canvas_h // 2
    l_cell_w, l_cell_h = canvas_w // 2, canvas_h // 3
    if orientation_class == "portrait":
        expected_layout = LAYOUT_A
        cell_w, cell_h = p_cell_w, p_cell_h
    elif orientation_class == "landscape":
        expected_layout = LAYOUT_B
        cell_w, cell_h = l_cell_w, l_cell_h
    else:
        expected_layout = LAYOUT_A
        cell_w, cell_h = min(p_cell_w, l_cell_w), min(p_cell_h, l_cell_h)

    oversize = eff_w > cell_w or eff_h > cell_h
    if not oversize:
        return {
            "oversize_for_cell": False,
            "cell_limit": [cell_w, cell_h],
            "oversize_reason": None,
        }

    exceeded_parts: list[str] = []
    if eff_w > cell_w:
        exceeded_parts.append(f"宽 {eff_w}px > {cell_w}px")
    if eff_h > cell_h:
        exceeded_parts.append(f"高 {eff_h}px > {cell_h}px")
    detail_str = "、".join(exceeded_parts)
    long_limit = max(cell_w, cell_h)
    short_limit = min(cell_w, cell_h)
    reason = (
        f"实际有效尺寸 {eff_w}×{eff_h} 超出布局 {expected_layout} 单元格上限 {cell_w}×{cell_h}"
        f"（{detail_str}；请在 Lightroom 将导出尺寸限制在长边 ≤ {long_limit}px、短边 ≤ {short_limit}px）"
    )
    return {
        "oversize_for_cell": True,
        "cell_limit": [cell_w, cell_h],
        "oversize_reason": reason,
    }


def inspect_tiff(
    path: str | Path,
    root_dir: str | Path | None = None,
    *,
    include_thumbnail: bool = False,
    canvas_size: tuple[int, int] = (CANVAS_WIDTH, CANVAS_HEIGHT),
) -> dict[str, Any]:
    """只读检查单张 TIFF 照片的元数据、位深、方向、ICC Profile 与格式合法性。"""
    p = Path(path).resolve()
    root = Path(root_dir).resolve() if root_dir else p.parent
    try:
        rel_path = str(p.relative_to(root))
    except ValueError:
        rel_path = p.name

    # 根据相对路径的子文件夹推导初始人物组
    rel_parts = Path(rel_path).parts
    if len(rel_parts) > 1:
        group_id = rel_parts[0]
        group_source = "subfolder"
    else:
        group_id = "未分组"
        group_source = "default_ungrouped"

    base_info: dict[str, Any] = {
        "path": str(p),
        "filename": p.name,
        "rel_path": rel_path,
        "group_id": group_id,
        "group_source": group_source,
        "suggested_group": _suggest_group_from_filename(p.name),
        "valid": False,
        "error_code": None,
        "error_message": None,
        "oversize_for_cell": False,
        "cell_limit": None,
        "oversize_reason": None,
        "default_included": False,
        "included": True,
        "exclude_reason": None,
    }

    if not p.is_file():
        base_info["error_code"] = "FILE_NOT_FOUND"
        base_info["error_message"] = f"文件不存在: {p.name}"
        return base_info

    try:
        file_size = p.stat().st_size
    except OSError as e:
        base_info["error_code"] = "FILE_READ_ERROR"
        base_info["error_message"] = f"读取文件失败: {e}"
        return base_info

    base_info["sha256"] = ""
    base_info["file_size_bytes"] = file_size

    try:
        with tifffile.TiffFile(str(p)) as tif:
            if not tif.pages:
                base_info["error_code"] = "CORRUPT_OR_UNSUPPORTED_FILE"
                base_info["error_message"] = "TIFF 文件不包含任何图像页"
                return base_info
            page = tif.pages[0]
            raw_w = int(page.imagewidth)
            raw_h = int(page.imagelength)
            photometric = int(page.photometric) if page.photometric is not None else -1
            spp = int(page.samplesperpixel)
            extra_samples = tuple(int(x) for x in (page.extrasamples or ()))
            sample_format = int(page.sampleformat) if page.sampleformat is not None else 1
            planar_config = int(page.planarconfig) if page.planarconfig is not None else 1
            raw_bps = page.bitspersample
            if isinstance(raw_bps, (tuple, list)):
                bps_tuple = tuple(int(x) for x in raw_bps)
            else:
                bps_tuple = (int(raw_bps),) * spp
            orientation = _extract_orientation(page)

            icc_bytes = None
            if 34675 in page.tags:
                raw_icc = page.tags[34675].value
                icc_bytes = bytes(raw_icc) if raw_icc is not None else None

            base_info.update({
                "raw_width": raw_w,
                "raw_height": raw_h,
                "photometric": photometric,
                "photometric_name": PHOTOMETRIC_NAMES.get(photometric, f"Unknown({photometric})"),
                "samples_per_pixel": spp,
                "extra_samples": list(extra_samples),
                "sample_format": sample_format,
                "sample_format_name": SAMPLE_FORMAT_NAMES.get(sample_format, f"Unknown({sample_format})"),
                "planar_config": planar_config,
                "bits_per_sample_tuple": list(bps_tuple),
                "bits_per_sample": bps_tuple[0] if bps_tuple else 0,
                "exif_orientation": orientation,
            })

            # 1. 门禁: PhotometricInterpretation 必须为 RGB (2)
            if photometric != 2:
                base_info["error_code"] = "UNSUPPORTED_PHOTOMETRIC"
                base_info["error_message"] = (
                    f"不支持的色彩模式 {base_info['photometric_name']}（V1 仅支持 3 通道 RGB TIFF，不静默转换 CMYK/灰度）"
                )
                return base_info

            # 2. 门禁: 必须为纯 3 通道 RGB, 不含 Alpha 或额外通道
            if spp != 3 or len(extra_samples) > 0:
                base_info["error_code"] = "UNSUPPORTED_CHANNELS"
                base_info["error_message"] = (
                    f"不支持的通道数 SamplesPerPixel={spp}, ExtraSamples={list(extra_samples)}（V1 仅支持无 Alpha 通道的 3 通道 RGB TIFF）"
                )
                return base_info

            # 3. 门禁: SampleFormat 必须为无符号整数 UINT (1)
            if sample_format != 1:
                base_info["error_code"] = "UNSUPPORTED_SAMPLE_FORMAT"
                base_info["error_message"] = (
                    f"不支持的采样格式 {base_info['sample_format_name']}（V1 仅支持无符号整数 uint8 / uint16，不支持浮点或带符号数据）"
                )
                return base_info

            # 4. 门禁: PlanarConfiguration 必须为 CONTIG (1)
            if planar_config != 1:
                base_info["error_code"] = "UNSUPPORTED_PLANAR_CONFIG"
                base_info["error_message"] = (
                    f"不支持的像素平面布局 PlanarConfiguration={planar_config}（V1 仅支持 Contiguous 交错 RGB，不支持 Separate 分平面存储）"
                )
                return base_info

            # 5. 门禁: 位深必须为 (8, 8, 8) 或 (16, 16, 16)
            if bps_tuple not in ((8, 8, 8), (16, 16, 16)):
                base_info["error_code"] = "UNSUPPORTED_BIT_DEPTH"
                base_info["error_message"] = (
                    f"不支持的位深 BitsPerSample={bps_tuple}（V1 仅支持 16-bit 或 8-bit 三通道 RGB TIFF）"
                )
                return base_info

            # 6. 门禁: EXIF Orientation 必须在 1..8 范围内
            if orientation not in EXIF_ORIENTATION_OPS:
                base_info["error_code"] = "UNSUPPORTED_ORIENTATION"
                base_info["error_message"] = f"非法的 EXIF Orientation 值: {orientation}（必须为 1-8）"
                return base_info

            # 计算 EXIF 摆正后的有效宽高与构图分类(方形构图单独标记为 square, 绝不自动归入横/竖)
            if orientation in (1, 2, 3, 4):
                eff_w, eff_h = raw_w, raw_h
            else:
                eff_w, eff_h = raw_h, raw_w

            if eff_h > eff_w:
                orientation_class = "portrait"
            elif eff_w > eff_h:
                orientation_class = "landscape"
            else:
                orientation_class = "square"

            base_info.update({
                "exif_op": EXIF_ORIENTATION_OPS[orientation],
                "effective_width": eff_w,
                "effective_height": eff_h,
                "orientation_class": orientation_class,
            })

            # 7. 门禁: ICC Profile 必须存在且为合法 RGB Profile
            icc_check = validate_icc_profile(icc_bytes)
            base_info.update({
                "icc_valid": icc_check["valid"],
                "icc_description": icc_check["description"],
                "icc_sha256": icc_check["sha256"],
                "icc_byte_length": icc_check["byte_length"],
            })
            if not icc_check["valid"]:
                base_info["error_code"] = icc_check["error_code"]
                base_info["error_message"] = icc_check["error_message"]
                return base_info

            fit_info = _evaluate_cell_fit(
                eff_w,
                eff_h,
                orientation_class,
                int(canvas_size[0]),
                int(canvas_size[1]),
            )
            is_oversize = bool(fit_info["oversize_for_cell"])
            base_info.update(fit_info)
            base_info["valid"] = True
            base_info["default_included"] = not is_oversize
            base_info["included"] = not is_oversize
            base_info["exclude_reason"] = fit_info["oversize_reason"] if is_oversize else None

            # 扫描性能优化: 已明确超尺寸的照片不要全量读盘算 SHA-256 / 全图解码；先读头部元数据判定，超尺寸直接按规则排除并给出警告
            if is_oversize:
                if include_thumbnail:
                    base_info["thumbnail_data_url"] = ""
                return base_info

            # 仅对尺寸合格且参与合版的照片流式计算 SHA-256 并按需生成预览缩略图
            try:
                base_info["sha256"] = sha256_file(p)
            except OSError as e:
                base_info["valid"] = False
                base_info["error_code"] = "FILE_READ_ERROR"
                base_info["error_message"] = f"读取文件计算 SHA-256 失败: {e}"
                return base_info

            if include_thumbnail:
                base_info["thumbnail_data_url"] = _build_preview_thumbnail(page, orientation)
            return base_info

    except Exception as e:
        base_info["error_code"] = "CORRUPT_OR_UNSUPPORTED_FILE"
        base_info["error_message"] = f"无法解析 TIFF 文件（可能已损坏或格式不受支持）: {e}"
        return base_info


def scan_directory(
    input_dir: str | Path,
    *,
    include_thumbnails: bool = False,
    canvas_size: tuple[int, int] = (CANVAS_WIDTH, CANVAS_HEIGHT),
) -> dict[str, Any]:
    """扫描输入目录下的所有 TIFF 照片并生成初始人物分组与预检摘要。"""
    in_path = Path(input_dir).expanduser().resolve()
    if not in_path.exists() or not in_path.is_dir():
        raise PipelineValidationError(f"输入目录不存在或不是有效文件夹: {input_dir}", code="INVALID_INPUT_DIR")

    tiff_paths: list[Path] = []
    for root, dirs, files in os.walk(in_path):
        # 忽略隐藏文件夹与临时文件夹
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            if fname.startswith(".") or fname.startswith(".tmp."):
                continue
            if fname.lower().endswith((".tif", ".tiff")):
                tiff_paths.append(Path(root) / fname)

    photos: list[dict[str, Any]] = []
    groups_map: dict[str, dict[str, Any]] = {}

    for idx, tp in enumerate(tiff_paths):
        meta = inspect_tiff(
            tp,
            root_dir=in_path,
            include_thumbnail=include_thumbnails,
            canvas_size=canvas_size,
        )
        meta["scan_index"] = idx
        photos.append(meta)

        gid = meta["group_id"]
        if gid not in groups_map:
            groups_map[gid] = {
                "group_id": gid,
                "group_source": meta["group_source"],
                "photo_count": 0,
                "valid_count": 0,
                "invalid_count": 0,
                "oversize_count": 0,
                "included_count": 0,
                "excluded_count": 0,
                "portrait_count": 0,
                "landscape_count": 0,
                "square_count": 0,
            }
        g = groups_map[gid]
        g["photo_count"] += 1
        if meta["valid"]:
            g["valid_count"] += 1
            if meta.get("oversize_for_cell"):
                g["oversize_count"] += 1
            if meta.get("included", True):
                g["included_count"] += 1
            else:
                g["excluded_count"] += 1
            oc = meta["orientation_class"]
            if oc == "portrait":
                g["portrait_count"] += 1
            elif oc == "landscape":
                g["landscape_count"] += 1
            else:
                g["square_count"] += 1
        else:
            g["invalid_count"] += 1
            g["excluded_count"] += 1

    valid_photos = [p for p in photos if p["valid"]]
    invalid_photos = [p for p in photos if not p["valid"]]
    oversize_photos = [p for p in photos if p.get("oversize_for_cell")]
    included_photos = [p for p in photos if p.get("valid") and p.get("included", True)]
    excluded_photos = [p for p in photos if not (p.get("valid") and p.get("included", True))]

    return {
        "ok": True,
        "input_dir": str(in_path),
        "total_count": len(photos),
        "valid_count": len(valid_photos),
        "invalid_count": len(invalid_photos),
        "oversize_count": len(oversize_photos),
        "included_count": len(included_photos),
        "excluded_count": len(excluded_photos),
        "groups": list(groups_map.values()),
        "photos": photos,
    }


def _slot_grid_for_layout(layout: str, canvas_w: int, canvas_h: int) -> tuple[int, int, int, int, list[tuple[int, int, list[int]]]]:
    """根据布局类型返回 (cols, rows, cell_w, cell_h, [(row, col, cell_box), ...])。"""
    if layout == LAYOUT_A:
        cols, rows = 3, 2
    elif layout == LAYOUT_B:
        cols, rows = 2, 3
    else:
        raise PipelineValidationError(f"未知的布局类型: {layout}")

    if canvas_w % cols != 0 or canvas_h % rows != 0:
        raise PipelineValidationError(f"画布尺寸 {canvas_w}×{canvas_h} 无法被网格 {cols}×{rows} 整除")

    cell_w = canvas_w // cols
    cell_h = canvas_h // rows
    cells: list[tuple[int, int, list[int]]] = []
    for r in range(rows):
        for c in range(cols):
            x0 = c * cell_w
            y0 = r * cell_h
            cells.append((r, c, [x0, y0, x0 + cell_w, y0 + cell_h]))
    return cols, rows, cell_w, cell_h, cells


def _apply_group_overrides(
    photos: list[dict[str, Any]],
    group_overrides: list[dict[str, Any]] | dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """应用用户在前端调整的人物分组、组内排序与单张「参与本次合版」(included) 状态。

    支持两种形式:
    1. list[{"rel_path" | "path": ..., "group_id": ..., "order": int, "included": bool}]
    2. dict[rel_path_or_path, {"group_id": ..., "order": int, "included": bool} | str]
    """
    cloned = [dict(p) for p in photos]
    if not group_overrides:
        return cloned

    override_lookup: dict[str, dict[str, Any]] = {}
    if isinstance(group_overrides, list):
        for idx, item in enumerate(group_overrides):
            if not isinstance(item, dict):
                continue
            key = item.get("rel_path") or item.get("path") or item.get("filename")
            if key:
                entry: dict[str, Any] = {
                    "group_id": str(item.get("group_id") or "").strip(),
                    "order": int(item.get("order", idx)),
                }
                if "included" in item and item["included"] is not None:
                    entry["included"] = bool(item["included"])
                if "exclude_reason" in item and item["exclude_reason"]:
                    entry["exclude_reason"] = str(item["exclude_reason"])
                override_lookup[str(key)] = entry
    elif isinstance(group_overrides, dict):
        for idx, (k, v) in enumerate(group_overrides.items()):
            if isinstance(v, str):
                override_lookup[str(k)] = {"group_id": v.strip(), "order": idx}
            elif isinstance(v, dict):
                entry = {
                    "group_id": str(v.get("group_id") or "").strip(),
                    "order": int(v.get("order", idx)),
                }
                if "included" in v and v["included"] is not None:
                    entry["included"] = bool(v["included"])
                if "exclude_reason" in v and v["exclude_reason"]:
                    entry["exclude_reason"] = str(v["exclude_reason"])
                override_lookup[str(k)] = entry

    for idx, p in enumerate(cloned):
        match = (
            override_lookup.get(p.get("rel_path", ""))
            or override_lookup.get(p.get("path", ""))
            or override_lookup.get(p.get("filename", ""))
        )
        if match:
            new_gid = match["group_id"] or p.get("group_id") or "未分组"
            if new_gid != p.get("group_id"):
                p["group_source"] = "manual_override"
            p["group_id"] = new_gid
            p["_sort_order"] = match["order"]
            if "included" in match:
                p["included"] = bool(match["included"])
                if not p["included"] and not p.get("exclude_reason"):
                    p["exclude_reason"] = match.get("exclude_reason") or "用户手动取消勾选，不参与本次合版"
        else:
            p["_sort_order"] = p.get("scan_index", idx)

    cloned.sort(key=lambda x: x.get("_sort_order", 0))
    return cloned


def _build_sheet_slots(
    sheet_id: str,
    group_id: str,
    batch_index: int,
    layout: str,
    batch_photos: list[dict[str, Any]],
    strategy: str,
    canvas_w: int,
    canvas_h: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """为单张合版计算 6 个槽位的精确坐标、旋转角度、居中 1:1 留边与 PixelCake 手动圈脸提示。"""
    cols, rows, cell_w, cell_h, cells = _slot_grid_for_layout(layout, canvas_w, canvas_h)
    native_orientation = "portrait" if layout == LAYOUT_A else "landscape"
    slots: list[dict[str, Any]] = []
    sheet_errors: list[dict[str, Any]] = []

    for slot_idx in range(MAX_SLOTS_PER_SHEET):
        slot_num = slot_idx + 1
        r, c, cell_box = cells[slot_idx]
        if slot_idx >= len(batch_photos):
            slots.append({
                "slot_index": slot_idx,
                "slot_number": slot_num,
                "row": r,
                "col": c,
                "is_empty": True,
                "cell_box": cell_box,
                "paste_box": None,
                "layout_rotation_deg": 0,
            })
            continue

        photo = batch_photos[slot_idx]
        eff_w = int(photo["effective_width"])
        eff_h = int(photo["effective_height"])
        oc = photo["orientation_class"]

        if oc in ("square", native_orientation):
            rot_deg = 0
        else:
            rot_deg = 90 if strategy == STRATEGY_ALLOW_ROTATION else 0

        if rot_deg == 90:
            placed_w, placed_h = eff_h, eff_w
            restore_op = "rotate_90_ccw"
        else:
            placed_w, placed_h = eff_w, eff_h
            restore_op = "none"

        if placed_w > cell_w or placed_h > cell_h:
            reason = (
                f"照片 [{photo['rel_path']}] 有效尺寸为 {eff_w}×{eff_h}"
                + (f"（旋转 90° 后为 {placed_w}×{placed_h}）" if rot_deg == 90 else "")
                + f"，超出布局 {layout} 单元格上限 {cell_w}×{cell_h}。"
                "第一版不启用自动缩放，请在 Lightroom 将导出尺寸限制在长边 ≤ 6000px、短边 ≤ 4000px。"
            )
            sheet_errors.append({
                "code": "OVERSIZE_FOR_CELL",
                "group_id": group_id,
                "rel_path": photo["rel_path"],
                "filename": photo["filename"],
                "effective_size": [eff_w, eff_h],
                "cell_size": [cell_w, cell_h],
                "message": reason,
            })

        offset_x = max(0, (cell_w - placed_w) // 2)
        offset_y = max(0, (cell_h - placed_h) // 2)
        paste_box = [
            cell_box[0] + offset_x,
            cell_box[1] + offset_y,
            cell_box[0] + offset_x + placed_w,
            cell_box[1] + offset_y + placed_h,
        ]
        pad_mode = "ONE_TO_ONE" if (placed_w == cell_w and placed_h == cell_h) else "CENTER_PAD_1_TO_1"

        slots.append({
            "slot_index": slot_idx,
            "slot_number": slot_num,
            "row": r,
            "col": c,
            "is_empty": False,
            "source_path": photo["path"],
            "source_rel_path": photo["rel_path"],
            "source_filename": photo["filename"],
            "source_sha256": photo["sha256"],
            "source_bits_per_sample": int(photo["bits_per_sample"]),
            "raw_width": int(photo["raw_width"]),
            "raw_height": int(photo["raw_height"]),
            "exif_orientation": int(photo["exif_orientation"]),
            "exif_op": photo["exif_op"],
            "effective_width": eff_w,
            "effective_height": eff_h,
            "orientation_class": oc,
            "layout_rotation_deg": rot_deg,
            "restore_from_sheet_op": restore_op,
            "placed_width": placed_w,
            "placed_height": placed_h,
            "scale_factor": 1.0,
            "pad_mode": pad_mode,
            "cell_box": cell_box,
            "paste_box": paste_box,
            "icc_description": photo["icc_description"],
            "icc_sha256": photo["icc_sha256"],
            "thumbnail_data_url": photo.get("thumbnail_data_url", ""),
        })

    rotated_slots = [s["slot_number"] for s in slots if not s["is_empty"] and s["layout_rotation_deg"] == 90]
    rotated_items = [
        {
            "slot_number": s["slot_number"],
            "row": s["row"] + 1,
            "col": s["col"] + 1,
            "source_filename": s["source_filename"],
            "source_rel_path": s["source_rel_path"],
            "rotation_deg": s["layout_rotation_deg"],
        }
        for s in slots
        if not s["is_empty"] and s["layout_rotation_deg"] == 90
    ]

    if rotated_slots:
        slots_str = "、".join(str(n) for n in rotated_slots)
        notice_text = f"{sheet_id}：第 {slots_str} 格已旋转 90°，导入 PixelCake 后请手动圈选对应人脸。"
    elif strategy == STRATEGY_NO_ROTATION:
        notice_text = f"{sheet_id}：本张合版无 90° 旋转槽位（{NO_ROTATION_RISK_NOTE}；导入 PixelCake 后仍建议核对人脸识别结果）。"
    else:
        notice_text = f"{sheet_id}：本张合版无 90° 旋转槽位（导入 PixelCake 后仍建议核对人脸识别结果）。"

    first_valid = batch_photos[0]
    portrait_in_batch = sum(1 for p in batch_photos if p["orientation_class"] == "portrait")
    landscape_in_batch = sum(1 for p in batch_photos if p["orientation_class"] == "landscape")
    square_in_batch = sum(1 for p in batch_photos if p["orientation_class"] == "square")

    sheet_dict = {
        "sheet_id": sheet_id,
        "group_id": group_id,
        "group_batch_index": batch_index,
        "strategy": strategy,
        "layout": layout,
        "grid_cols": cols,
        "grid_rows": rows,
        "canvas_width": canvas_w,
        "canvas_height": canvas_h,
        "cell_width": cell_w,
        "cell_height": cell_h,
        "bits_per_sample": int(first_valid["bits_per_sample"]),
        "icc_description": first_valid["icc_description"],
        "icc_sha256": first_valid["icc_sha256"],
        "photo_count": len(batch_photos),
        "empty_slot_count": MAX_SLOTS_PER_SHEET - len(batch_photos),
        "portrait_count": portrait_in_batch,
        "landscape_count": landscape_in_batch,
        "square_count": square_in_batch,
        "rotated_count": len(rotated_slots),
        "pixelcake_manual_face_guide": {
            "requires_manual_face_selection": len(rotated_slots) > 0,
            "rotated_slots": rotated_slots,
            "rotated_items": rotated_items,
            "notice_text": notice_text,
        },
        "slots": slots,
    }
    return sheet_dict, sheet_errors


def plan_sheets(
    photos: list[dict[str, Any]],
    *,
    strategy: str = STRATEGY_ALLOW_ROTATION,
    group_overrides: list[dict[str, Any]] | dict[str, Any] | None = None,
    canvas_size: tuple[int, int] = (CANVAS_WIDTH, CANVAS_HEIGHT),
) -> dict[str, Any]:
    """根据人物分组与排版策略生成合成前预览计划(绝不跨人物混排)。"""
    if strategy not in (STRATEGY_ALLOW_ROTATION, STRATEGY_NO_ROTATION):
        raise PipelineValidationError(f"不支持的排版策略: {strategy}")

    canvas_w, canvas_h = int(canvas_size[0]), int(canvas_size[1])
    ordered_photos = _apply_group_overrides(photos, group_overrides)

    included_photos: list[dict[str, Any]] = []
    excluded_photos: list[dict[str, Any]] = []
    for p in ordered_photos:
        if p.get("included", True):
            included_photos.append(p)
        else:
            eff_w = p.get("effective_width")
            eff_h = p.get("effective_height")
            size_str = f"{eff_w}×{eff_h}" if (eff_w and eff_h) else "未知尺寸"
            if p.get("oversize_for_cell"):
                r_code = "OVERSIZE_FOR_CELL"
                r_text = p.get("oversize_reason") or p.get("exclude_reason") or f"尺寸 {size_str} 超出单元格上限"
            elif not p.get("valid"):
                r_code = str(p.get("error_code") or "INVALID_FILE")
                r_text = str(p.get("error_message") or p.get("exclude_reason") or "预检未通过")
            else:
                r_code = "USER_EXCLUDED"
                r_text = str(p.get("exclude_reason") or "用户手动取消勾选，不参与本次合版")
            excluded_photos.append({
                "filename": p.get("filename", ""),
                "rel_path": p.get("rel_path", p.get("filename", "")),
                "group_id": p.get("group_id", "未分组"),
                "effective_width": eff_w,
                "effective_height": eff_h,
                "effective_size": [int(eff_w), int(eff_h)] if (eff_w and eff_h) else None,
                "reason_code": r_code,
                "reason": r_text,
            })

    errors: list[dict[str, Any]] = []
    # 收集已勾选但扫描阶段即不合法的文件错误
    for p in included_photos:
        if not p.get("valid"):
            errors.append({
                "code": p.get("error_code") or "INVALID_FILE",
                "group_id": p.get("group_id", "未分组"),
                "rel_path": p.get("rel_path", p.get("filename", "")),
                "filename": p.get("filename", ""),
                "message": f"文件 [{p.get('rel_path', p.get('filename'))}] 预检未通过: {p.get('error_message')}",
            })

    # 按人物组聚合(保持人物组出现的先后顺序与组内照片顺序, 仅使用已勾选且通过扫描预检的照片)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for p in included_photos:
        if not p.get("valid"):
            continue
        gid = p.get("group_id") or "未分组"
        grouped.setdefault(gid, []).append(p)

    # 检查已勾选照片全局与人物组内的位深一致性、ICC Profile 一致性
    all_valid = [p for p in included_photos if p.get("valid")]
    distinct_bits = sorted({int(p["bits_per_sample"]) for p in all_valid})
    if len(distinct_bits) > 1:
        errors.append({
            "code": "MIXED_BIT_DEPTH",
            "group_id": "*",
            "rel_path": "",
            "filename": "",
            "message": f"检测到混合位深输入（包含 {', '.join(f'{b}-bit' for b in distinct_bits)}），同批次必须统一位深（建议在 Lightroom 统一导出为 16-bit TIFF）",
        })

    distinct_iccs = {p["icc_sha256"]: p["icc_description"] for p in all_valid if p.get("icc_sha256")}
    if len(distinct_iccs) > 1:
        desc_list = "、".join(f"{desc} ({sha[:8]})" for sha, desc in distinct_iccs.items())
        errors.append({
            "code": "MIXED_ICC_PROFILE",
            "group_id": "*",
            "rel_path": "",
            "filename": "",
            "message": f"检测到不一致的 ICC 色彩配置文件（{desc_list}）。V1 严禁未经验证的 16-bit 色彩空间转换，请在 Lightroom 中统一导出色彩空间后再合版。",
        })

    sheets: list[dict[str, Any]] = []
    sheet_seq = 1

    for gid, g_photos in grouped.items():
        if not g_photos:
            continue

        if strategy == STRATEGY_ALLOW_ROTATION:
            # 同一人物组内按 6 张一批切分
            for b_idx, i in enumerate(range(0, len(g_photos), MAX_SLOTS_PER_SHEET), start=1):
                batch = g_photos[i : i + MAX_SLOTS_PER_SHEET]
                n_p = sum(1 for p in batch if p["orientation_class"] == "portrait")
                n_l = sum(1 for p in batch if p["orientation_class"] == "landscape")
                n_sq = sum(1 for p in batch if p["orientation_class"] == "square")

                if n_sq > 0 and n_p == 0 and n_l == 0:
                    # 仅有方形构图时无法自动归为横图或竖图, 汇报尺寸与原因交由用户处理
                    for sq_p in batch:
                        ew, eh = sq_p["effective_width"], sq_p["effective_height"]
                        errors.append({
                            "code": "SQUARE_ORIENTATION_REQUIRES_ACTION",
                            "group_id": gid,
                            "rel_path": sq_p["rel_path"],
                            "filename": sq_p["filename"],
                            "effective_size": [ew, eh],
                            "message": (
                                f"照片 [{sq_p['rel_path']}] 为方形构图（{ew}×{eh}），"
                                "系统不会自动将其归类为横图或竖图，请核对裁剪比例或与同组横/竖构图照片编排。"
                            ),
                        })
                layout = LAYOUT_A if n_p >= n_l else LAYOUT_B
                sheet_id = f"SHEET_{sheet_seq:04d}"
                sheet_seq += 1
                sheet_dict, sheet_errs = _build_sheet_slots(
                    sheet_id=sheet_id,
                    group_id=gid,
                    batch_index=b_idx,
                    layout=layout,
                    batch_photos=batch,
                    strategy=strategy,
                    canvas_w=canvas_w,
                    canvas_h=canvas_h,
                )
                sheets.append(sheet_dict)
                errors.extend(sheet_errs)
        else:
            # 禁止旋转模式: 同一人物组内按竖图(LAYOUT_A)与横图(LAYOUT_B)分别分批, 方形构图不自动归类
            portraits = [p for p in g_photos if p["orientation_class"] == "portrait"]
            landscapes = [p for p in g_photos if p["orientation_class"] == "landscape"]
            squares = [p for p in g_photos if p["orientation_class"] == "square"]

            for sq_p in squares:
                ew, eh = sq_p["effective_width"], sq_p["effective_height"]
                errors.append({
                    "code": "SQUARE_ORIENTATION_REQUIRES_ACTION",
                    "group_id": gid,
                    "rel_path": sq_p["rel_path"],
                    "filename": sq_p["filename"],
                    "effective_size": [ew, eh],
                    "message": (
                        f"照片 [{sq_p['rel_path']}] 为方形构图（{ew}×{eh}），"
                        "在「禁止旋转、按横竖构图分批」模式下不能自动归为横图或竖图，请在 Lightroom 调整构图比例后重试。"
                    ),
                })

            b_idx = 1
            for sub_list, layout in ((portraits, LAYOUT_A), (landscapes, LAYOUT_B)):
                for i in range(0, len(sub_list), MAX_SLOTS_PER_SHEET):
                    batch = sub_list[i : i + MAX_SLOTS_PER_SHEET]
                    sheet_id = f"SHEET_{sheet_seq:04d}"
                    sheet_seq += 1
                    sheet_dict, sheet_errs = _build_sheet_slots(
                        sheet_id=sheet_id,
                        group_id=gid,
                        batch_index=b_idx,
                        layout=layout,
                        batch_photos=batch,
                        strategy=strategy,
                        canvas_w=canvas_w,
                        canvas_h=canvas_h,
                    )
                    b_idx += 1
                    sheets.append(sheet_dict)
                    errors.extend(sheet_errs)

    # 若没有任何合格且已勾选的照片可参与合版，禁止执行合版并给出明确提示
    if len(all_valid) == 0:
        for ex in excluded_photos:
            if ex.get("reason_code") == "OVERSIZE_FOR_CELL":
                errors.append({
                    "code": "OVERSIZE_FOR_CELL",
                    "group_id": ex.get("group_id", "未分组"),
                    "rel_path": ex.get("rel_path", ""),
                    "filename": ex.get("filename", ""),
                    "effective_size": ex.get("effective_size"),
                    "message": f"照片 [{ex.get('rel_path')}] {ex.get('reason')}",
                })
        errors.append({
            "code": "NO_INCLUDED_PHOTOS",
            "group_id": "*",
            "rel_path": "",
            "filename": "",
            "message": (
                f"当前没有任何合格且已勾选「参与本次合版」的照片（已排除 {len(excluded_photos)} 张），"
                "禁止执行合版。请至少勾选 1 张尺寸合规的照片，或在 Lightroom 调整导出尺寸后重试。"
            ),
        })

    for sh in sheets:
        sh["batch_excluded_count"] = len(excluded_photos)
        sh["batch_excluded_photos"] = excluded_photos

    total_rotated = sum(s["rotated_count"] for s in sheets)
    total_empty = sum(s["empty_slot_count"] for s in sheets)
    total_placed = sum(s["photo_count"] for s in sheets)

    return {
        "ok": len(errors) == 0 and len(sheets) > 0,
        "strategy": strategy,
        "strategy_description": STRATEGY_DESCRIPTIONS[strategy],
        "canvas_width": canvas_w,
        "canvas_height": canvas_h,
        "total_scanned_count": len(ordered_photos),
        "included_count": total_placed,
        "excluded_count": len(excluded_photos),
        "excluded_photos": excluded_photos,
        "sheet_count": len(sheets),
        "total_photo_count": total_placed,
        "total_rotated_count": total_rotated,
        "total_empty_slots": total_empty,
        "sheets": sheets,
        "errors": errors,
    }


_HARDLINK_FALLBACK_ERRNOS = (
    errno.EXDEV,
    errno.EPERM,
    errno.ENOTSUP,
    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
    errno.ENOSYS,
    errno.EINVAL,
)

_THREAD_LOCAL_LOCK_STATE = threading.local()


@contextmanager
def output_directory_lock(
    output_dir: str | Path,
    *,
    timeout_sec: float = 0.0,
) -> Iterator[Path]:
    """针对目标输出目录的进程间/线程间内核级互斥锁（基于 fcntl.flock 目录描述符锁）。

    关键保证：
    1. 锁直接施加在输出目录打开的内核文件描述符 (`os.open(out_dir, os.O_RDONLY)`) 上，
       已在 macOS APFS 与三星 T7 (exFAT) 实测验证；不依赖磁盘上是否存在锁文件来判断进程存活。
    2. 若持锁进程被 SIGKILL (-9) 强杀，内核自动关闭其文件描述符并立即释放 flock，不会形成死锁。
    3. 同一线程内支持安全重入（例如 execute_plan 持锁期间调用 recover_and_audit_output_directory 与 execute_sheet_merge）；
       不同进程或同进程的不同线程将阻塞等待（timeout_sec > 0）或立即抛出 OUTPUT_DIR_BUSY。
    4. 在成功获取该互斥锁之前，严禁执行任何未完成事务恢复或临时文件清理。
    """
    out_p = Path(output_dir).expanduser().resolve()
    held_map: dict[str, int] | None = getattr(_THREAD_LOCAL_LOCK_STATE, "held_dir_fds", None)
    if held_map is None:
        held_map = {}
        _THREAD_LOCAL_LOCK_STATE.held_dir_fds = held_map

    key = str(out_p)
    if key in held_map:
        yield out_p
        return

    try:
        out_p.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise PipelineValidationError(
            f"无法创建或访问输出目录 [{out_p}]: {e}",
            code="OUTPUT_DIR_NOT_WRITABLE",
        ) from e

    try:
        dir_fd = os.open(str(out_p), os.O_RDONLY)
    except OSError as e:
        raise PipelineValidationError(
            f"无法打开输出目录描述符 [{out_p}]: {e}",
            code="OUTPUT_DIR_NOT_WRITABLE",
        ) from e

    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    acquired = False
    try:
        while True:
            try:
                fcntl.flock(dir_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError as e:
                if e.errno not in (errno.EAGAIN, errno.EACCES, getattr(errno, "EWOULDBLOCK", errno.EAGAIN)):
                    raise PipelineValidationError(
                        f"输出目录互斥锁获取异常 [{out_p}]: {e}",
                        code="OUTPUT_LOCK_ERROR",
                    ) from e
                if time.monotonic() >= deadline:
                    raise PipelineValidationError(
                        f"输出目录 [{out_p}] 当前正被另一个合版任务占用，请等待当前任务完成后再试",
                        code="OUTPUT_DIR_BUSY",
                    ) from e
                time.sleep(0.05)

        held_map[key] = dir_fd
        yield out_p
    finally:
        held_map.pop(key, None)
        if acquired:
            try:
                fcntl.flock(dir_fd, fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            os.close(dir_fd)
        except OSError:
            pass


def probe_output_publish_capability(output_dir: str | Path) -> dict[str, Any]:
    """在合版开始前对目标输出目录执行硬链接与无覆盖发布能力预检。

    - 若目标卷（如 APFS/HFS+）支持 os.link 且可对已存在目标原子报 EEXIST，返回 publish_mode='hardlink'。
    - 若目标卷（如三星 T7 常用的 exFAT）不支持 os.link（报 ENOTSUP 等），立即验证 O_CREAT|O_EXCL 独占创建与防覆盖能力，
      通过后返回 publish_mode='o_excl_copy'。
    - 若目录不可写或两种无覆盖机制均不可用，在合成开始前立即抛 PipelineValidationError 拦截。
    """
    out_dir = Path(output_dir).expanduser().resolve()
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise PipelineValidationError(
            f"无法创建或访问输出目录 [{out_dir}]: {e}",
            code="OUTPUT_DIR_NOT_WRITABLE",
        ) from e

    tag = f"{os.getpid()}_{uuid.uuid4().hex[:10]}"
    probe_src = out_dir / f".tmp_cap_src_{tag}"
    probe_dst = out_dir / f".tmp_cap_dst_{tag}"
    try:
        try:
            with open(probe_src, "wb") as f:
                f.write(b"lio_probe")
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:
            raise PipelineValidationError(
                f"输出目录不可写 [{out_dir}]: {e}",
                code="OUTPUT_DIR_NOT_WRITABLE",
            ) from e

        # 1. 检测 os.link 硬链接能力
        try:
            os.link(str(probe_src), str(probe_dst))
        except OSError as e:
            if e.errno not in _HARDLINK_FALLBACK_ERRNOS:
                raise PipelineValidationError(
                    f"输出目录硬链接预检失败 [{out_dir}]: {e}",
                    code="OUTPUT_PUBLISH_UNSUPPORTED",
                ) from e
        else:
            # 确认目标已存在时 os.link 必定触发 FileExistsError (EEXIST)
            try:
                os.link(str(probe_src), str(probe_dst))
            except FileExistsError:
                return {
                    "ok": True,
                    "publish_mode": "hardlink",
                    "hardlink_supported": True,
                    "note": "目标文件系统支持 os.link 原子硬链接防覆盖发布",
                }
            raise PipelineValidationError(
                f"输出目录文件系统异常：os.link 未能拦截同名文件覆盖 [{out_dir}]",
                code="OUTPUT_PUBLISH_UNSUPPORTED",
            )

        # 2. 目标文件系统不支持硬链接（如 exFAT）：预检 O_CREAT | O_EXCL 独占防覆盖发布能力
        try:
            fd1 = os.open(str(probe_dst), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            try:
                os.write(fd1, b"lio_probe_excl")
                os.fsync(fd1)
            finally:
                os.close(fd1)
        except OSError as e:
            raise PipelineValidationError(
                f"输出目录不支持硬链接，且 O_CREAT|O_EXCL 独占创建预检失败 [{out_dir}]: {e}",
                code="OUTPUT_PUBLISH_UNSUPPORTED",
            ) from e

        try:
            fd2 = os.open(str(probe_dst), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.close(fd2)
        except FileExistsError:
            return {
                "ok": True,
                "publish_mode": "o_excl_copy",
                "hardlink_supported": False,
                "note": (
                    "目标卷不支持硬链接（如 exFAT），已启用 O_CREAT|O_EXCL 防覆盖独占创建 + "
                    "预写事务日志与 TIFF/Manifest 完整性关联校验恢复机制"
                ),
            }
        raise PipelineValidationError(
            f"输出目录文件系统异常：O_CREAT|O_EXCL 未能拦截同名文件覆盖 [{out_dir}]",
            code="OUTPUT_PUBLISH_UNSUPPORTED",
        )
    finally:
        for p in (probe_src, probe_dst):
            try:
                p.unlink()
            except OSError:
                pass


def _txn_marker_path(out_dir: Path, candidate_stem: str) -> Path:
    """生成指定候选输出文件名的预写未完成事务标记路径。"""
    return out_dir / f".tmp.txn.{candidate_stem}.json"


def _write_pending_txn_marker(txn_path: Path, payload: dict[str, Any]) -> None:
    """以 O_CREAT | O_EXCL 独占写入未完成事务日志并刷盘，记录即将发布的 .tif 与 .manifest.json 元数据。"""
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    fd = os.open(str(txn_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(str(txn_path))
        except OSError:
            pass
        raise
    else:
        os.close(fd)


def _atomic_link_no_overwrite(tmp_path: Path, target_path: Path) -> None:
    """将已校验的临时文件无覆盖发布到目标路径。

    - APFS / HFS+ 等支持硬链接的卷：使用 os.link 原子发布（若目标已存在立即报 FileExistsError）。
    - exFAT 等不支持硬链接的卷：使用 O_CREAT | O_EXCL 原子防覆盖创建目标文件并流式写入 + fsync；
      注意 O_CREAT | O_EXCL 仅保证“不覆盖同名旧文件”，写入中途若进程被 SIGKILL 强杀的完整性恢复
      由外层 _txn_marker_path 预写事务日志与 verify_published_sheet_pair / recover_and_audit_output_directory 保障。
    """
    try:
        os.link(str(tmp_path), str(target_path))
    except OSError as e:
        if e.errno == errno.EEXIST:
            raise FileExistsError(f"目标文件已存在: {target_path}")
        if e.errno in _HARDLINK_FALLBACK_ERRNOS:
            fd = os.open(str(target_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            try:
                with open(tmp_path, "rb") as src_f:
                    while True:
                        buf = src_f.read(1024 * 1024)
                        if not buf:
                            break
                        os.write(fd, buf)
                os.fsync(fd)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                try:
                    os.unlink(str(target_path))
                except OSError:
                    pass
                raise
            else:
                os.close(fd)
        else:
            raise


def _publish_final_tiff(tmp_tif: Path, final_tif: Path) -> None:
    """将已通过回读校验的临时 TIFF 通过无覆盖机制发布为最终 .tif。"""
    _atomic_link_no_overwrite(tmp_tif, final_tif)


def _publish_manifest_json(tmp_manifest: Path, final_manifest: Path, manifest_data: dict[str, Any]) -> None:
    """将 Manifest 写入临时文件并 fsync, 然后通过无覆盖机制发布为最终 .manifest.json。"""
    payload = json.dumps(manifest_data, ensure_ascii=False, indent=2).encode("utf-8")
    with open(tmp_manifest, "wb") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    _atomic_link_no_overwrite(tmp_manifest, final_manifest)


def _verify_written_tiff(
    tif_path: Path,
    *,
    expected_w: int,
    expected_h: int,
    expected_bps: int,
    expected_icc: bytes,
) -> None:
    """落盘后立即重新读取 TIFF 标签与 ICC Profile 原始字节, 确保与预期完全一致。"""
    with tifffile.TiffFile(str(tif_path)) as tif:
        if not tif.pages:
            raise PipelineValidationError("写出的合版 TIFF 不包含图像页", code="OUTPUT_VERIFY_FAILED")
        page = tif.pages[0]
        if int(page.imagewidth) != expected_w or int(page.imagelength) != expected_h:
            raise PipelineValidationError(
                f"输出尺寸校验失败: 期望 {expected_w}×{expected_h}, 实际 {page.imagewidth}×{page.imagelength}",
                code="OUTPUT_VERIFY_FAILED",
            )
        if int(page.photometric) != 2:
            raise PipelineValidationError(
                f"输出 PhotometricInterpretation 校验失败: {page.photometric}",
                code="OUTPUT_VERIFY_FAILED",
            )
        if int(page.planarconfig) != 1:
            raise PipelineValidationError(
                f"输出 PlanarConfiguration 校验失败: {page.planarconfig}",
                code="OUTPUT_VERIFY_FAILED",
            )
        if int(page.samplesperpixel) != 3 or page.extrasamples:
            raise PipelineValidationError("输出通道数校验失败", code="OUTPUT_VERIFY_FAILED")
        if int(page.sampleformat) != 1:
            raise PipelineValidationError(
                f"输出 SampleFormat 校验失败: {page.sampleformat}",
                code="OUTPUT_VERIFY_FAILED",
            )
        if page.bitspersample != expected_bps:
            raise PipelineValidationError(
                f"输出位深校验失败: 期望 {expected_bps}-bit, 实际 {page.bitspersample}",
                code="OUTPUT_VERIFY_FAILED",
            )
        if 274 not in page.tags or int(page.tags[274].value) != 1:
            raise PipelineValidationError("输出 Orientation Tag (274) 未正确置为 1", code="OUTPUT_VERIFY_FAILED")
        if 34675 not in page.tags:
            raise PipelineValidationError("输出 TIFF 缺失 ICC Profile Tag (34675)", code="OUTPUT_VERIFY_FAILED")
        written_icc = bytes(page.tags[34675].value)
        if written_icc != expected_icc:
            raise PipelineValidationError(
                "输出 TIFF 的 ICC Profile (Tag 34675) 与源 Profile 逐字节校验不一致",
                code="OUTPUT_VERIFY_FAILED",
            )
        # 校验 DPI 分辨率 (Tag 282/283) 与单位 (Tag 296: 2 = INCH)
        if 282 not in page.tags or 283 not in page.tags:
            raise PipelineValidationError("输出 TIFF 缺失分辨率元数据 Tag (282/283)", code="OUTPUT_VERIFY_FAILED")
        x_val = page.tags[282].value
        y_val = page.tags[283].value
        x_dpi = float(x_val[0] / x_val[1]) if isinstance(x_val, tuple) else float(x_val)
        y_dpi = float(y_val[0] / y_val[1]) if isinstance(y_val, tuple) else float(y_val)
        if abs(x_dpi - 240.0) > 0.01 or abs(y_dpi - 240.0) > 0.01:
            raise PipelineValidationError(
                f"输出 TIFF 分辨率异常: X={x_dpi}, Y={y_dpi}（期望 240 DPI）",
                code="OUTPUT_VERIFY_FAILED",
            )
        if 296 in page.tags and int(page.tags[296].value) != 2:
            raise PipelineValidationError(
                f"输出 TIFF 分辨率单位异常: {page.tags[296].value}（期望 2 = INCH）",
                code="OUTPUT_VERIFY_FAILED",
            )
        expected_rps = min(expected_h, DEFAULT_TIFF_ROWSPERSTRIP)
        if page.rowsperstrip != expected_rps:
            raise PipelineValidationError(
                f"输出 TIFF 条带高度异常: 期望 {expected_rps}, 实际 {page.rowsperstrip}",
                code="OUTPUT_VERIFY_FAILED",
            )


def verify_published_sheet_pair(
    tif_path: str | Path,
    manifest_path: str | Path,
    *,
    ignore_pending_txn: bool = False,
) -> dict[str, Any]:
    """校验已发布的 (.tif, .manifest.json) 结果对是否完整、关联一致且事务已提交。

    只有同时满足以下全部条件，才返回 ok=True:
    1. 不存在未提交事务标记 .tmp.txn.<stem>.json（除非 ignore_pending_txn=True 用于提交前终检）；
    2. .tif 与 .manifest.json 均存在，无孤儿文件；
    3. Manifest JSON 合法，publish_status == 'COMPLETE'，且记录的文件名与实际文件一致；
    4. .tif 实际文件字节长度等于 Manifest 的 output_size_bytes；
    5. .tif 可被 tifffile 完整解析，宽高、位深、RGB 通道、Orientation=1、Tag 34675 ICC SHA-256 与 Manifest 完全匹配；
    6. .tif 实际 SHA-256 等于 Manifest 的 output_tiff_sha256。
    """
    tif_p = Path(tif_path).expanduser().resolve()
    man_p = Path(manifest_path).expanduser().resolve()
    stem = tif_p.stem
    txn_p = _txn_marker_path(tif_p.parent, stem)

    if not ignore_pending_txn and txn_p.exists():
        return {
            "ok": False,
            "code": "UNCOMMITTED_TRANSACTION",
            "stem": stem,
            "message": f"合版事务 [{stem}] 存在未提交标记 ({txn_p.name})，可能因进程强制终止而中断",
        }

    tif_exists = tif_p.is_file()
    man_exists = man_p.is_file()
    if man_exists and not tif_exists:
        return {
            "ok": False,
            "code": "ORPHAN_MANIFEST",
            "stem": stem,
            "message": f"发现孤儿 Manifest [{man_p.name}]，缺失配套的 TIFF 文件 [{tif_p.name}]",
        }
    if tif_exists and not man_exists:
        return {
            "ok": False,
            "code": "ORPHAN_TIFF",
            "stem": stem,
            "message": f"发现孤儿或半成品 TIFF [{tif_p.name}]，缺失配套的 Manifest 文件 [{man_p.name}]",
        }
    if not tif_exists and not man_exists:
        return {
            "ok": False,
            "code": "MISSING_FILES",
            "stem": stem,
            "message": f"目标文件对 [{stem}] 不存在",
        }

    try:
        manifest = json.loads(man_p.read_text(encoding="utf-8"))
    except Exception as e:
        return {
            "ok": False,
            "code": "CORRUPT_MANIFEST",
            "stem": stem,
            "message": f"Manifest [{man_p.name}] JSON 解析失败: {e}",
        }

    if not isinstance(manifest, dict) or manifest.get("publish_status") != "COMPLETE":
        return {
            "ok": False,
            "code": "INCOMPLETE_MANIFEST_STATUS",
            "stem": stem,
            "message": f"Manifest [{man_p.name}] 状态非 COMPLETE",
        }

    if manifest.get("output_filename") != tif_p.name or manifest.get("manifest_filename") != man_p.name:
        return {
            "ok": False,
            "code": "MANIFEST_FILENAME_MISMATCH",
            "stem": stem,
            "message": f"Manifest 文件名关联不一致: {manifest.get('output_filename')} vs {tif_p.name}",
        }

    try:
        expected_size = int(manifest["output_size_bytes"])
        expected_sha256 = str(manifest["output_tiff_sha256"])
        expected_w = int(manifest["canvas_width"])
        expected_h = int(manifest["canvas_height"])
        expected_bps = int(manifest["bits_per_sample"])
        expected_icc_sha = str(manifest["icc_sha256"])
    except (KeyError, TypeError, ValueError) as e:
        return {
            "ok": False,
            "code": "INVALID_MANIFEST_FIELDS",
            "stem": stem,
            "message": f"Manifest 缺少关键校验字段: {e}",
        }

    try:
        actual_size = tif_p.stat().st_size
    except OSError as e:
        return {
            "ok": False,
            "code": "TIFF_STAT_ERROR",
            "stem": stem,
            "message": f"无法读取 TIFF 文件大小: {e}",
        }

    if actual_size != expected_size:
        return {
            "ok": False,
            "code": "TIFF_SIZE_MISMATCH",
            "stem": stem,
            "message": (
                f"TIFF [{tif_p.name}] 实际大小 ({actual_size} B) 与 Manifest 记录 ({expected_size} B) 不符，"
                "属于未写完的半成品文件"
            ),
        }

    try:
        with tifffile.TiffFile(str(tif_p)) as tif:
            if not tif.pages:
                return {"ok": False, "code": "CORRUPT_TIFF", "stem": stem, "message": "TIFF 不含图像页"}
            page = tif.pages[0]
            if int(page.imagewidth) != expected_w or int(page.imagelength) != expected_h:
                return {"ok": False, "code": "TIFF_DIMENSION_MISMATCH", "stem": stem, "message": "TIFF 尺寸不匹配"}
            if int(page.photometric) != 2 or int(page.planarconfig) != 1 or int(page.samplesperpixel) != 3:
                return {"ok": False, "code": "TIFF_FORMAT_MISMATCH", "stem": stem, "message": "TIFF 像素格式不匹配"}
            if int(page.sampleformat) != 1 or page.bitspersample != expected_bps:
                return {"ok": False, "code": "TIFF_BIT_DEPTH_MISMATCH", "stem": stem, "message": "TIFF 位深不匹配"}
            if 274 not in page.tags or int(page.tags[274].value) != 1:
                return {"ok": False, "code": "TIFF_ORIENTATION_MISMATCH", "stem": stem, "message": "TIFF 方向标签异常"}
            if 34675 not in page.tags:
                return {"ok": False, "code": "TIFF_ICC_MISSING", "stem": stem, "message": "TIFF 缺失 ICC 标签"}
            actual_icc_sha = hashlib.sha256(bytes(page.tags[34675].value)).hexdigest()
            if actual_icc_sha != expected_icc_sha:
                return {"ok": False, "code": "TIFF_ICC_MISMATCH", "stem": stem, "message": "TIFF ICC 哈希不匹配"}
    except Exception as e:
        return {
            "ok": False,
            "code": "CORRUPT_TIFF",
            "stem": stem,
            "message": f"TIFF [{tif_p.name}] 结构损坏或未写完: {e}",
        }

    actual_sha256 = sha256_file(tif_p)
    if actual_sha256 != expected_sha256:
        return {
            "ok": False,
            "code": "TIFF_HASH_MISMATCH",
            "stem": stem,
            "message": f"TIFF [{tif_p.name}] SHA-256 校验不一致",
        }

    return {
        "ok": True,
        "code": "VERIFIED",
        "stem": stem,
        "tif_path": str(tif_p),
        "manifest_path": str(man_p),
        "manifest": manifest,
    }


def audit_output_directory(output_dir: str | Path) -> dict[str, Any]:
    """只读审计输出目录：区分已完整验证的合版结果、未完成事务（.tmp.txn.*）以及孤儿/损坏文件。

    本函数不删除、不修改任何文件。
    """
    out_p = Path(output_dir).expanduser().resolve()
    if not out_p.is_dir():
        return {
            "ok": True,
            "output_dir": str(out_p),
            "incomplete_transactions": [],
            "verified_sheets": [],
            "verified_manifests": [],
            "unverified_entries": [],
        }

    incomplete_txns: list[dict[str, Any]] = []
    txn_stems: set[str] = set()
    for txn_f in sorted(out_p.glob(".tmp.txn.*.json")):
        stem = txn_f.name[len(".tmp.txn.") : -len(".json")]
        txn_stems.add(stem)
        try:
            txn_data = json.loads(txn_f.read_text(encoding="utf-8"))
        except Exception:
            txn_data = {}
        incomplete_txns.append({
            "candidate_stem": stem,
            "txn_file": txn_f.name,
            "txn_data": txn_data,
        })

    candidate_stems: set[str] = set(txn_stems)
    for mp in sorted(out_p.glob("*.manifest.json")):
        if not mp.name.startswith("."):
            candidate_stems.add(mp.name[: -len(".manifest.json")])
    for tp in sorted(out_p.glob("*_SHEET_*.tif")):
        if not tp.name.startswith("."):
            candidate_stems.add(tp.stem)

    verified_sheets: list[dict[str, Any]] = []
    verified_manifests: list[dict[str, Any]] = []
    unverified_entries: list[dict[str, Any]] = []

    for stem in sorted(candidate_stems):
        tif_p = out_p / f"{stem}.tif"
        man_p = out_p / f"{stem}.manifest.json"
        v = verify_published_sheet_pair(tif_p, man_p, ignore_pending_txn=False)
        if v["ok"]:
            verified_sheets.append({
                "stem": stem,
                "tif_path": str(tif_p),
                "manifest_path": str(man_p),
            })
            verified_manifests.append(v["manifest"])
        else:
            unverified_entries.append({
                "stem": stem,
                "code": v["code"],
                "message": v["message"],
                "tif_exists": tif_p.exists(),
                "manifest_exists": man_p.exists(),
                "has_pending_txn": stem in txn_stems,
            })

    return {
        "ok": len(incomplete_txns) == 0 and len(unverified_entries) == 0,
        "output_dir": str(out_p),
        "incomplete_transactions": incomplete_txns,
        "verified_sheets": verified_sheets,
        "verified_manifests": verified_manifests,
        "unverified_entries": unverified_entries,
    }


def recover_and_audit_output_directory(
    output_dir: str | Path,
    *,
    lock_timeout_sec: float = 0.0,
) -> dict[str, Any]:
    """对输出目录执行未完成事务恢复与临时文件清理，然后返回完整性审计结果。

    恢复安全边界（铁律）：
    - 必须在获取输出目录互斥锁 (`output_directory_lock`) 后方可执行，严禁清理正在运行的并发任务事务；
    - 仅处理存在明确预写事务标记 `.tmp.txn.<stem>.json` 的未完成事务，以及 `.tmp.*` 临时文件；
    - 若某 `.tmp.txn.<stem>.json` 对应的 `.tif` 与 `.manifest.json` 实际上已完成写入且通过全部完整性与哈希校验，
      则仅移除 `.tmp.txn.<stem>.json` 完成提交，绝不误删已完成结果；
    - 若对应 `.tif` 或 `.manifest.json` 缺失、截断或校验失败（例如 exFAT 上 O_CREAT|O_EXCL 创建后进程被 SIGKILL 强杀），
      则精准清理该未完成事务名下的半成品 `.tif`、孤儿 `.manifest.json` 与 `.tmp.txn.<stem>.json`；
    - 绝不删除、绝不修改任何无 `.tmp.txn.*` 标记的既有文件或用户照片。
    """
    out_p = Path(output_dir).expanduser().resolve()
    if not out_p.is_dir():
        return {
            "ok": True,
            "output_dir": str(out_p),
            "recovered_incomplete_transactions": [],
            "completed_pending_transactions": [],
            "removed_temp_files": 0,
            "verified_sheets": [],
            "verified_manifests": [],
            "unverified_entries": [],
        }

    with output_directory_lock(out_p, timeout_sec=lock_timeout_sec):
        recovered_stems: list[str] = []
        completed_stems: list[str] = []

        # 1. 恢复或提交所有带 .tmp.txn.<stem>.json 的事务
        for txn_f in sorted(out_p.glob(".tmp.txn.*.json")):
            stem = txn_f.name[len(".tmp.txn.") : -len(".json")]
            try:
                txn_data = json.loads(txn_f.read_text(encoding="utf-8"))
            except Exception:
                txn_data = {}

            tif_name = str(txn_data.get("tif_filename") or f"{stem}.tif")
            man_name = str(txn_data.get("manifest_filename") or f"{stem}.manifest.json")
            # 严格限制在当前 out_p 目录内，防止任何路径越界
            cand_tif = out_p / Path(tif_name).name
            cand_man = out_p / Path(man_name).name

            check = verify_published_sheet_pair(cand_tif, cand_man, ignore_pending_txn=True)
            expected_sha = txn_data.get("expected_tiff_sha256")
            expected_size = txn_data.get("expected_tiff_size")
            sha_matches = (not expected_sha) or (
                check.get("ok") and check["manifest"].get("output_tiff_sha256") == expected_sha
            )
            size_matches = (expected_size is None) or (
                check.get("ok") and int(check["manifest"].get("output_size_bytes", -1)) == int(expected_size)
            )

            if check["ok"] and sha_matches and size_matches:
                # 两个文件均已完整落盘并通过校验，仅清理事务日志完成最终提交
                for f_to_rm in (txn_f, out_p / f"._{txn_f.name}"):
                    try:
                        f_to_rm.unlink()
                    except OSError:
                        pass
                completed_stems.append(stem)
            else:
                # 未完成事务（半成品 TIFF 或孤儿 Manifest）：精准回滚该事务名下的文件及其 AppleDouble 副文件
                for partial_f in (
                    cand_tif,
                    cand_man,
                    txn_f,
                    out_p / f"._{cand_tif.name}",
                    out_p / f"._{cand_man.name}",
                    out_p / f"._{txn_f.name}",
                ):
                    if partial_f.is_file():
                        try:
                            partial_f.unlink()
                        except OSError:
                            pass
                recovered_stems.append(stem)

        # 2. 清理其余 .tmp.* / .tmp_cap_* 临时文件及其 AppleDouble 副文件
        removed_tmp = 0
        for child in out_p.iterdir():
            if child.is_file() and (
                child.name.startswith(".tmp.")
                or child.name.startswith("._.tmp.")
                or child.name.startswith(".tmp_cap_")
                or child.name.startswith("._.tmp_cap_")
            ):
                try:
                    child.unlink()
                    removed_tmp += 1
                except OSError:
                    pass

        # 3. 执行只读审计
        audit = audit_output_directory(out_p)
        return {
            "ok": audit["ok"],
            "output_dir": str(out_p),
            "recovered_incomplete_transactions": recovered_stems,
            "completed_pending_transactions": completed_stems,
            "removed_temp_files": removed_tmp,
            "incomplete_transactions": audit["incomplete_transactions"],
            "verified_sheets": audit["verified_sheets"],
            "verified_manifests": audit["verified_manifests"],
            "unverified_entries": audit["unverified_entries"],
        }


def cleanup_temp_files(output_dir: str | Path, *, lock_timeout_sec: float = 0.0) -> int:
    """恢复未完成事务（.tmp.txn.*）并清理指定输出目录中残留的 .tmp.* 临时文件, 绝不触碰既有正式结果或原图。"""
    res = recover_and_audit_output_directory(output_dir, lock_timeout_sec=lock_timeout_sec)
    return int(res["removed_temp_files"]) + len(res["recovered_incomplete_transactions"])


def _validate_io_paths_no_overlap(source_paths: list[Path], output_dir: Path) -> None:
    """校验输出目录与所有源文件路径/目录不发生危险重叠。"""
    out_real = output_dir.resolve()
    src_Set = {p.resolve() for p in source_paths}
    if out_real in src_Set:
        raise PipelineValidationError("输出目录与源文件路径冲突", code="PATH_OVERLAP_ERROR")

    src_parents = {p.resolve().parent for p in source_paths}
    if out_real in src_parents:
        raise PipelineValidationError(
            "安全拦截：输出目录不能直接等于包含源照片的输入目录，请选择独立的输出文件夹以保护原图",
            code="PATH_OVERLAP_ERROR",
        )
    # 檢查是否有源文件的公共输入根目录等于 output_dir
    for sp in src_parents:
        if sp == out_real or out_real in sp.parents:
            raise PipelineValidationError(
                "安全拦截：输出目录不能包含源照片所在的目录，请选择独立的输出文件夹",
                code="PATH_OVERLAP_ERROR",
            )


def get_peak_rss_mib() -> float:
    """获取当前进程操作系统级峰值 RSS (MiB)。macOS ru_maxrss 单位为字节, Linux 为 KiB。"""
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return round(raw / (1024 * 1024), 2)
    return round(raw / 1024, 2)


def execute_sheet_merge(
    sheet: dict[str, Any],
    output_dir: str | Path,
    *,
    compression: str | None = "adobe_deflate",
    save_to_db: bool = True,
    lock_timeout_sec: float = 0.0,
) -> dict[str, Any]:
    """执行单张 12000×12000 合版: 逐槽位流式解码、16-bit/8-bit 原生拼接、ICC 逐字节回读校验与双文件无覆盖发布。"""
    t0 = time.monotonic()
    out_dir = Path(output_dir).expanduser().resolve()

    non_empty_slots = [s for s in sheet["slots"] if not s["is_empty"]]
    if not non_empty_slots:
        raise PipelineValidationError(f"合版 {sheet['sheet_id']} 不包含任何有效照片槽位")

    source_paths = [Path(s["source_path"]) for s in non_empty_slots]
    _validate_io_paths_no_overlap(source_paths, out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    with output_directory_lock(out_dir, timeout_sec=lock_timeout_sec):
        publish_cap = probe_output_publish_capability(out_dir)
        # 在持有输出目录互斥锁的前提下，先恢复并清理可能因上次进程被 SIGKILL 强杀残留的未完成事务 (.tmp.txn.*)
        recover_and_audit_output_directory(out_dir)

        canvas_w = int(sheet["canvas_width"])
        canvas_h = int(sheet["canvas_height"])
        bps = int(sheet["bits_per_sample"])
        target_dtype = np.uint16 if bps == 16 else np.uint8
        bytes_per_pixel = 6 if bps == 16 else 3

        # 磁盘剩余空间检查(预留至少 1.2 倍未压缩画布体积或最低 4 MiB)
        estimated_raw_bytes = canvas_w * canvas_h * bytes_per_pixel
        required_free_bytes = max(int(estimated_raw_bytes * 1.2), 4 * 1024 * 1024)
        free_bytes = shutil.disk_usage(str(out_dir)).free
        if free_bytes < required_free_bytes:
            return {
                "ok": False,
                "status": "FAILED",
                "sheet_id": sheet["sheet_id"],
                "group_id": sheet["group_id"],
                "error_code": "INSUFFICIENT_DISK_SPACE",
                "error_message": (
                    f"输出目录磁盘可用空间不足（当前可用 {free_bytes // (1024 * 1024)} MiB，"
                    f"安全写入至少需要 {required_free_bytes // (1024 * 1024)} MiB）"
                ),
            }

        # 读取首张照片的原始 ICC Profile 字节流并在后续逐张比对
        reference_icc: bytes | None = None
        expected_icc_sha256 = sheet["icc_sha256"]

        rss_before_canvas_mib = get_peak_rss_mib()
        # 分配单张固定画布 (12000×12000×3 uint16 约 864 MB / 823.97 MiB)
        canvas = np.zeros((canvas_h, canvas_w, 3), dtype=target_dtype)
        canvas_nbytes_mib = round(canvas.nbytes / (1024 * 1024), 2)
        max_slot_decode_nbytes = 0
        max_rotation_copy_nbytes = 0

        for slot in non_empty_slots:
            src_p = Path(slot["source_path"])
            current_sha = sha256_file(src_p)
            if current_sha != slot["source_sha256"]:
                raise PipelineValidationError(
                    f"源文件 [{slot['source_rel_path']}] 在扫描后被外部修改（SHA-256 不一致），已中止合版以保证数据一致",
                    code="SOURCE_MODIFIED",
                )

            with tifffile.TiffFile(str(src_p)) as tif:
                page = tif.pages[0]
                if 34675 not in page.tags:
                    raise PipelineValidationError(
                        f"源文件 [{slot['source_rel_path']}] 缺失 ICC Profile Tag 34675",
                        code="ICC_MISSING",
                    )
                slot_icc = bytes(page.tags[34675].value)
                if hashlib.sha256(slot_icc).hexdigest() != expected_icc_sha256:
                    raise PipelineValidationError(
                        f"源文件 [{slot['source_rel_path']}] 的 ICC Profile 与同批其他照片不一致",
                        code="MIXED_ICC_PROFILE",
                    )
                if reference_icc is None:
                    reference_icc = slot_icc

                arr = page.asarray()

            if arr.dtype != target_dtype:
                raise PipelineValidationError(
                    f"源文件 [{slot['source_rel_path']}] 像素类型 {arr.dtype} 与目标 {target_dtype} 不一致",
                    code="MIXED_BIT_DEPTH",
                )
            if arr.nbytes > max_slot_decode_nbytes:
                max_slot_decode_nbytes = int(arr.nbytes)

            # 仅执行一次 EXIF Orientation 1-8 摆正
            arr = apply_exif_orientation(arr, int(slot["exif_orientation"]))
            if arr.shape[1] != int(slot["effective_width"]) or arr.shape[0] != int(slot["effective_height"]):
                raise PipelineValidationError(
                    f"源文件 [{slot['source_rel_path']}] 方向校正后尺寸 {arr.shape[1]}×{arr.shape[0]} 与预期不符",
                    code="ORIENTATION_SIZE_MISMATCH",
                )

            # 若排版要求顺时针旋转 90° (k=3)
            if int(slot["layout_rotation_deg"]) == 90:
                arr = np.ascontiguousarray(np.rot90(arr, k=3))
                if arr.nbytes > max_rotation_copy_nbytes:
                    max_rotation_copy_nbytes = int(arr.nbytes)

            x0, y0, x1, y1 = (int(v) for v in slot["paste_box"])
            if arr.shape != (y1 - y0, x1 - x0, 3):
                raise PipelineValidationError(
                    f"槽位 #{slot['slot_number']} 粘贴区域尺寸 {(x1 - x0, y1 - y0)} 与图像尺寸 {(arr.shape[1], arr.shape[0])} 不匹配",
                    code="PASTE_BOX_MISMATCH",
                )

            canvas[y0:y1, x0:x1, :] = arr
            # 立即释放单张临时数组引用, 避免同时驻留多张原图解码副本
            del arr

        rss_after_slots_mib = get_peak_rss_mib()
        assert reference_icc is not None
        safe_group = _sanitize_name(sheet["group_id"])
        base_stem = f"{safe_group}_{sheet['sheet_id']}_{sheet['layout']}"
        unique_token = f"{os.getpid()}.{uuid.uuid4().hex[:8]}"
        tmp_tif = out_dir / f".tmp.{base_stem}.{unique_token}.tif"
        tmp_manifest = out_dir / f".tmp.{base_stem}.{unique_token}.manifest.json"

        linked_tif: Path | None = None
        linked_manifest: Path | None = None

        try:
            # 1. 写入临时 TIFF 并刷盘
            with open(tmp_tif, "wb") as f:
                with tifffile.TiffWriter(f, bigtiff=False) as writer:
                    writer.write(
                        canvas,
                        photometric="rgb",
                        planarconfig="contig",
                        compression=compression,
                        iccprofile=reference_icc,
                        resolution=DEFAULT_TIFF_RESOLUTION,
                        resolutionunit=DEFAULT_TIFF_RESOLUTION_UNIT,
                        rowsperstrip=DEFAULT_TIFF_ROWSPERSTRIP,
                        extratags=[(274, "H", 1, 1, True)],
                        metadata=None,
                    )
                f.flush()
                os.fsync(f.fileno())

            rss_peak_after_encode_mib = get_peak_rss_mib()
            # 释放画布内存后再做落盘文件校验与哈希计算
            del canvas

            memory_metrics = {
                "numpy_canvas_nbytes_mib": canvas_nbytes_mib,
                "max_slot_decode_nbytes_mib": round(max_slot_decode_nbytes / (1024 * 1024), 2),
                "max_rotation_copy_nbytes_mib": round(max_rotation_copy_nbytes / (1024 * 1024), 2),
                "rss_before_canvas_mib": rss_before_canvas_mib,
                "rss_after_slots_mib": rss_after_slots_mib,
                "rss_peak_after_encode_mib": rss_peak_after_encode_mib,
                "encode_buffer_delta_mib": round(max(0.0, rss_peak_after_encode_mib - rss_after_slots_mib), 2),
            }

            # 2. 重新读取临时 TIFF, 逐项核对位深、SampleFormat、Photometric、Orientation 与 Tag 34675 原始字节
            _verify_written_tiff(
                tmp_tif,
                expected_w=canvas_w,
                expected_h=canvas_h,
                expected_bps=bps,
                expected_icc=reference_icc,
            )
            output_tiff_sha256 = sha256_file(tmp_tif)
            output_size_bytes = tmp_tif.stat().st_size

            # 3. 协调无覆盖发布 + 预写事务日志:
            # 寻找首个 .tif、.manifest.json 与 .tmp.txn.* 均不存在的版本号, 先写 PENDING 事务标记,
            # 仅当双文件落盘并通过 verify_published_sheet_pair 终检后才移除事务标记完成提交。
            for version in range(1, 10000):
                candidate_stem = base_stem if version == 1 else f"{base_stem}_v{version}"
                cand_tif = out_dir / f"{candidate_stem}.tif"
                cand_manifest = out_dir / f"{candidate_stem}.manifest.json"
                txn_file = _txn_marker_path(out_dir, candidate_stem)
                if cand_tif.exists() or cand_manifest.exists() or txn_file.exists():
                    continue

                # 构建正式 Manifest 内容(去除仅供前端预览的 thumbnail_data_url 以保持 Manifest 精简干净)
                clean_slots = []
                for s in sheet["slots"]:
                    sc = dict(s)
                    sc.pop("thumbnail_data_url", None)
                    clean_slots.append(sc)

                manifest_data = {
                    "schema_version": "1.0",
                    "publish_status": "COMPLETE",
                    "publish_mode": publish_cap["publish_mode"],
                    "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "sheet_id": sheet["sheet_id"],
                    "group_id": sheet["group_id"],
                    "group_batch_index": sheet["group_batch_index"],
                    "strategy": sheet["strategy"],
                    "strategy_description": STRATEGY_DESCRIPTIONS.get(sheet["strategy"], ""),
                    "layout": sheet["layout"],
                    "grid_cols": sheet["grid_cols"],
                    "grid_rows": sheet["grid_rows"],
                    "canvas_width": canvas_w,
                    "canvas_height": canvas_h,
                    "cell_width": sheet["cell_width"],
                    "cell_height": sheet["cell_height"],
                    "bits_per_sample": bps,
                    "honest_bit_depth_note": (
                        "16-bit 原生无损合版 (uint16)"
                        if bps == 16
                        else "源文件为 8-bit (uint8)，按 8-bit 兼容路径原样合版，未伪造 16-bit 精度"
                    ),
                    "icc_description": sheet["icc_description"],
                    "icc_sha256": expected_icc_sha256,
                    "output_filename": cand_tif.name,
                    "output_path": str(cand_tif),
                    "output_tiff_sha256": output_tiff_sha256,
                    "output_size_bytes": output_size_bytes,
                    "manifest_filename": cand_manifest.name,
                    "manifest_path": str(cand_manifest),
                    "photo_count": sheet["photo_count"],
                    "empty_slot_count": sheet["empty_slot_count"],
                    "rotated_count": sheet["rotated_count"],
                    "batch_excluded_count": sheet.get("batch_excluded_count", 0),
                    "batch_excluded_photos": sheet.get("batch_excluded_photos", []),
                    "memory_metrics": memory_metrics,
                    "pixelcake_manual_face_guide": sheet["pixelcake_manual_face_guide"],
                    "slots": clean_slots,
                }

                txn_created = False
                try:
                    _write_pending_txn_marker(
                        txn_file,
                        {
                            "schema": "liodesktop.publish_txn.v1",
                            "state": "PENDING",
                            "pid": os.getpid(),
                            "candidate_stem": candidate_stem,
                            "tif_filename": cand_tif.name,
                            "manifest_filename": cand_manifest.name,
                            "expected_tiff_sha256": output_tiff_sha256,
                            "expected_tiff_size": output_size_bytes,
                        },
                    )
                    txn_created = True
                    _publish_manifest_json(tmp_manifest, cand_manifest, manifest_data)
                    linked_manifest = cand_manifest
                    _publish_final_tiff(tmp_tif, cand_tif)
                    linked_tif = cand_tif

                    # 终检：确认最终落盘的 .tif 与 .manifest.json 完整性与关联校验全部通过，方可提交事务
                    final_check = verify_published_sheet_pair(cand_tif, cand_manifest, ignore_pending_txn=True)
                    if not final_check["ok"]:
                        raise PipelineValidationError(
                            f"合版发布终检未通过: {final_check.get('message')}",
                            code=final_check.get("code", "OUTPUT_VERIFY_FAILED"),
                        )
                    try:
                        txn_file.unlink()
                    except OSError:
                        pass
                    break
                except FileExistsError:
                    # 并发下事务标记、cand_manifest 或 cand_tif 已存在 -> 立即回滚本次已创建的文件并尝试下一版本号
                    for partial_f in (linked_manifest, linked_tif, txn_file if txn_created else None):
                        if partial_f is not None:
                            try:
                                partial_f.unlink()
                            except OSError:
                                pass
                    linked_manifest = None
                    linked_tif = None
                    continue
                except Exception:
                    # 任一步写入或最终发布失败 -> 双向回滚本次创建的 cand_manifest、cand_tif 与事务标记
                    for partial_f in (linked_manifest, linked_tif, txn_file if txn_created else None):
                        if partial_f is not None:
                            try:
                                partial_f.unlink()
                            except OSError:
                                pass
                    linked_manifest = None
                    linked_tif = None
                    raise

            if linked_tif is None or linked_manifest is None:
                raise PipelineValidationError("无法分配不冲突的输出文件名", code="FILENAME_ALLOCATION_FAILED")

            # 4. 同步备份到现有 SQLite history 表 (kind="photo_sheet")
            db_backed_up = False
            if save_to_db:
                try:
                    db_backed_up = bool(
                        db_add(
                            "photo_sheet",
                            f"{sheet['sheet_id']} | {sheet['group_id']} ({linked_tif.name})",
                            json.dumps(manifest_data, ensure_ascii=False),
                        )
                    )
                except Exception:
                    db_backed_up = False

            elapsed_s = round(time.monotonic() - t0, 3)
            return {
                "ok": True,
                "status": "COMPLETE",
                "publish_mode": publish_cap["publish_mode"],
                "sheet_id": sheet["sheet_id"],
                "group_id": sheet["group_id"],
                "layout": sheet["layout"],
                "bits_per_sample": bps,
                "icc_description": sheet["icc_description"],
                "output_filename": linked_tif.name,
                "output_path": str(linked_tif),
                "output_tiff_sha256": output_tiff_sha256,
                "output_size_bytes": output_size_bytes,
                "manifest_filename": linked_manifest.name,
                "manifest_path": str(linked_manifest),
                "memory_metrics": memory_metrics,
                "pixelcake_manual_face_guide": sheet["pixelcake_manual_face_guide"],
                "db_backed_up": db_backed_up,
                "elapsed_seconds": elapsed_s,
            }

        finally:
            # 无论成功或异常中止, 彻底清理本次临时文件
            for tmp_f in (tmp_tif, tmp_manifest):
                if tmp_f.exists():
                    try:
                        tmp_f.unlink()
                    except OSError:
                        pass


def execute_plan(
    plan: dict[str, Any],
    output_dir: str | Path,
    *,
    compression: str | None = "adobe_deflate",
    save_to_db: bool = True,
    lock_timeout_sec: float = 0.0,
) -> dict[str, Any]:
    """按合成预览计划逐张执行合版, 汇总成功结果、失败原因与 PixelCake 手动圈脸清单。"""
    if not plan.get("ok"):
        err_list = plan.get("errors") or []
        no_inc = next((e for e in err_list if e.get("code") == "NO_INCLUDED_PHOTOS"), None)
        if no_inc is not None and int(plan.get("included_count", 0)) == 0:
            raise PipelineValidationError(
                no_inc.get("message") or "没有任何合格且已勾选「参与本次合版」的照片，禁止执行合版",
                code="NO_INCLUDED_PHOTOS",
                detail=err_list,
            )
        err_summary = "；".join(f"[{e.get('code')}] {e.get('message')}" for e in err_list[:3])
        msg = "当前排版计划包含未解决的预检错误，请先处理异常文件后再执行合成"
        if err_summary:
            msg = f"{msg}：{err_summary}"
        raise PipelineValidationError(
            msg,
            code="PLAN_HAS_ERRORS",
            detail=err_list,
        )
    sheets = plan.get("sheets") or []
    if not sheets:
        raise PipelineValidationError("没有可执行的合版批次", code="EMPTY_PLAN")

    out_dir = Path(output_dir).expanduser().resolve()
    # 先对所有即将读取的源文件路径与输出目录做统一防重叠检查
    all_src_paths = [
        Path(s["source_path"])
        for sh in sheets
        for s in sh.get("slots", [])
        if not s.get("is_empty") and s.get("source_path")
    ]
    _validate_io_paths_no_overlap(all_src_paths, out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 在获取输出目录互斥锁后，统一执行发布能力预检、残留事务恢复、全批次合成与最终目录审计
    with output_directory_lock(out_dir, timeout_sec=lock_timeout_sec):
        publish_cap = probe_output_publish_capability(out_dir)
        pre_recovery = recover_and_audit_output_directory(out_dir)

        results: list[dict[str, Any]] = []
        manual_face_notices: list[str] = []

        for sh in sheets:
            try:
                r = execute_sheet_merge(sh, out_dir, compression=compression, save_to_db=save_to_db)
                results.append(r)
                if r.get("ok"):
                    guide = r.get("pixelcake_manual_face_guide") or {}
                    if guide.get("notice_text"):
                        manual_face_notices.append(guide["notice_text"])
            except Exception as e:
                log.exception("sheet merge failed for %s", sh.get("sheet_id"))
                code = getattr(e, "code", "SHEET_MERGE_FAILED")
                results.append({
                    "ok": False,
                    "status": "FAILED",
                    "sheet_id": sh.get("sheet_id"),
                    "group_id": sh.get("group_id"),
                    "error_code": code,
                    "error_message": str(e),
                })

        post_audit = recover_and_audit_output_directory(out_dir)
        succeeded = [r for r in results if r.get("ok")]
        failed = [r for r in results if not r.get("ok")]
        included_count = plan.get("included_count", sum(sh.get("photo_count", 0) for sh in sheets))
        excluded_photos = list(plan.get("excluded_photos") or [])

        return {
            "ok": len(failed) == 0 and len(succeeded) == len(sheets),
            "output_dir": str(out_dir),
            "publish_capability": publish_cap,
            "recovered_incomplete_transactions": pre_recovery["recovered_incomplete_transactions"],
            "verified_sheet_count": len(post_audit["verified_sheets"]),
            "total_sheets": len(sheets),
            "succeeded_count": len(succeeded),
            "failed_count": len(failed),
            "included_count": included_count,
            "excluded_count": len(excluded_photos),
            "excluded_photos": excluded_photos,
            "manual_face_notices": manual_face_notices,
            "results": results,
        }


def export_plan_summary_markdown(
    manifests: list[dict[str, Any]],
    excluded_photos: list[dict[str, Any]] | None = None,
) -> str:
    """将已生成的合版 Manifest 列表导出为人类可读的 Markdown 结果与 PixelCake 手动圈脸清单。"""
    if excluded_photos is None and manifests:
        excluded_photos = list(manifests[0].get("batch_excluded_photos") or [])
    excl_list = list(excluded_photos or [])
    total_included = sum(int(m.get("photo_count", 0)) for m in manifests)

    lines = [
        "# LioDesktop 漫展返图合版结果清单",
        "",
        f"- 生成时间: `{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S')}`",
        f"- 合版总数: **{len(manifests)}** 张",
        f"- 参与照片: **{total_included}** 张 · 排除照片: **{len(excl_list)}** 张（原图未修改）",
        "",
        "## 一、PixelCake 手动圈脸提示汇总",
        "",
    ]
    for m in manifests:
        guide = m.get("pixelcake_manual_face_guide") or {}
        notice = guide.get("notice_text") or f"{m.get('sheet_id')}: 无提示"
        lines.append(f"- **{m.get('output_filename', m.get('sheet_id'))}** — {notice}")

    lines.extend(["", "## 二、各合版槽位明细", ""])
    for m in manifests:
        lines.append(
            f"### {m.get('sheet_id')} · 人物组「{m.get('group_id')}」"
            f"（布局 `{m.get('layout')}` · `{m.get('bits_per_sample')}-bit` · ICC `{m.get('icc_description')}`）"
        )
        lines.append(f"- 输出文件: `{m.get('output_filename', '-')}`")
        lines.append(f"- Manifest: `{m.get('manifest_filename', '-')}`")
        lines.append("")
        lines.append("| 槽位 | 行/列 | 原图文件 | 有效尺寸 | 合版旋转 | 留边模式 | 粘贴坐标 (paste_box) |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
        for s in m.get("slots", []):
            if s.get("is_empty"):
                lines.append(
                    f"| 第 {s['slot_number']} 格 | R{s['row']+1}C{s['col']+1} | *(空槽位)* | - | - | - | - |"
                )
            else:
                rot_label = "🔄 顺时针 90° (需手动圈脸)" if s.get("layout_rotation_deg") == 90 else "0°"
                lines.append(
                    f"| 第 {s['slot_number']} 格 | R{s['row']+1}C{s['col']+1} | "
                    f"`{s.get('source_rel_path', s.get('source_filename'))}` | "
                    f"`{s['effective_width']}×{s['effective_height']}` | {rot_label} | "
                    f"`{s.get('pad_mode')}` | `{s.get('paste_box')}` |"
                )
        lines.append("")

    if excl_list:
        lines.extend([
            "## 三、本次排除照片清单（原图未修改）",
            "",
            f"- 排除数量: **{len(excl_list)}** 张",
            "",
            "| 文件名 | 相对路径 | 人物组 | 实际有效尺寸 | 排除原因 |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ])
        for ex in excl_list:
            eff_sz = ex.get("effective_size") or f"{ex.get('effective_width', 0)}×{ex.get('effective_height', 0)}"
            lines.append(
                f"| `{ex.get('filename', '-')}` | `{ex.get('rel_path', ex.get('filename', '-'))}` | "
                f"`{ex.get('group_id', '-')}` | `{eff_sz}` | {ex.get('reason', '-')} |"
            )
        lines.append("")

    return "\n".join(lines)

