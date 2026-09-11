"""窗口位置恢复的越界校验（2026-09-11）。

背景 bug：~/.liodesktop/config.json 里存过 window.x=1806 / y=-376，
下次启动窗口会被放到屏幕上边之外，用户看不到窗口、以为程序坏了。

修复：恢复前用纯函数 valid_position() 校验，越界就返回 (None, None) 交给 pywebview 居中。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from app import MIN_VISIBLE, valid_position  # noqa: E402

SW, SH = 1728.0, 1117.0   # 典型 MacBook 可用区


def test_negative_y_is_rejected():
    """实测到的真实坏值：y=-376 必须被拒（原 bug 的直接复现）。"""
    assert valid_position(1806, -376, 860, 809, SW, SH) == (None, None)


def test_normal_position_is_kept():
    assert valid_position(100, 80, 1080, 720, SW, SH) == (100, 80)


def test_bottom_edge_within_screen_kept():
    x, y = valid_position(0, SH - 200, 1080, 720, SW, SH)
    assert (x, y) == (0, SH - 200)


def test_y_beyond_bottom_rejected():
    assert valid_position(0, SH - 10, 1080, 720, SW, SH) == (None, None)


def test_x_far_right_rejected_but_small_overhang_kept():
    """完全跑出右边要拒；只露出一点点（>= MIN_VISIBLE）也拒。"""
    assert valid_position(SW + 50, 100, 1080, 720, SW, SH) == (None, None)
    assert valid_position(SW - MIN_VISIBLE + 1, 100, 1080, 720, SW, SH) == (None, None)


def test_x_slight_negative_kept_when_visible_enough():
    """左边超出但还留着可用宽度 → 可接受。"""
    x, y = valid_position(-100, 100, 1080, 720, SW, SH)
    assert (x, y) == (-100, 100)


def test_x_too_far_left_rejected():
    assert valid_position(-(1080 - MIN_VISIBLE) - 1, 100, 1080, 720, SW, SH) == (None, None)


def test_none_coordinates_return_none():
    assert valid_position(None, None, 1080, 720, SW, SH) == (None, None)
    assert valid_position(100, None, 1080, 720, SW, SH) == (None, None)


def test_unknown_screen_size_returns_none():
    """拿不到屏幕尺寸（screen_size 兜底返回 0,0）时不能盲信配置里的位置。"""
    assert valid_position(100, 100, 1080, 720, 0, 0) == (None, None)


def test_garbage_values_do_not_raise():
    assert valid_position("abc", "def", 1080, 720, SW, SH) == (None, None)


def test_string_numbers_accepted_and_normalized_to_int():
    x, y = valid_position("120.0", "90.0", 1080, 720, SW, SH)
    assert (x, y) == (120, 90)
