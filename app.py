"""LioDesktop 壳入口: Launcher + pywebview 窗口
启动编排: 预选端口 → 起内核(waitress) → /health 轮询 → 开窗口
生命周期: 关窗=隐藏;托盘退出=停内核
"""
import os
import socket
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core.config import ConfigManager
from core.logger import get_logger
from core.server import run as run_server

log = get_logger("launcher")
config = ConfigManager()


def pick_port():
    """预选一个空闲端口(监听 loopback)。"""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def resolve_port(configured=0):
    """决定内核监听端口。

    配置里写了固定端口就优先用; 一旦被别的程序占用, 静默退回自动分配 ——
    绝不能因为"7890 被占了"这种理由让整个应用起不来(演示现场的铁律)。
    """
    try:
        configured = int(configured or 0)
    except (TypeError, ValueError):
        configured = 0
    if configured > 0:
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", configured))
            return configured
        except OSError:
            log.warning(f"配置端口 {configured} 已被占用 → 退回自动分配")
        finally:
            s.close()
    return pick_port()


MIN_VISIBLE = 120   # 窗口至少要留这么多像素在屏幕内,否则用户点不到


def valid_position(x, y, w, h, screen_w, screen_h):
    """判断恢复的窗口位置是否可用（纯函数，便于单测）。

    ⚠️ 历史 bug：配置里存过 y=-376（窗口整个跑到屏幕上边之外），
    下次启动用户看不到窗口、以为程序坏了。所以恢复前必须校验，
    不可用就返回 None,交给 pywebview 默认居中。
    """
    if x is None or y is None:
        return None, None
    try:
        x, y, w, h = float(x), float(y), float(w), float(h)
        screen_w, screen_h = float(screen_w), float(screen_h)
    except (TypeError, ValueError):
        return None, None
    if screen_w <= 0 or screen_h <= 0:
        return None, None
    # 水平方向：至少留 MIN_VISIBLE 在屏内
    if x < -(w - MIN_VISIBLE) or x > screen_w - MIN_VISIBLE:
        return None, None
    # 垂直方向：标题栏不能被推到屏幕上方之外，底部也要留出可见区
    if y < 0 or y > screen_h - MIN_VISIBLE:
        return None, None
    return int(x), int(y)


def screen_size():
    """主屏可用尺寸（拿不到返回 (0, 0)，调用方会退回居中）。"""
    try:
        from AppKit import NSScreen
        f = NSScreen.mainScreen().visibleFrame()
        return float(f.size.width), float(f.size.height)
    except Exception:
        return 0.0, 0.0


def wait_health(port, timeout=20):
    """轮询内核 /health,就绪返回 True。"""
    for _ in range(timeout * 5):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def main():
    port = resolve_port(config.get("port", 0))
    log.info(f"启动编排: 端口 {port}")
    t = threading.Thread(target=run_server, args=(port,), daemon=True)
    t.start()
    if not wait_health(port):
        log.error("内核 health 检查失败")
        sys.exit(1)
    log.info("内核就绪,打开窗口")
    import webview

    # 窗口状态记忆(位置/大小恢复)
    ws = config.get("window", {}) or {}
    sw, sh = screen_size()
    wx, wy = valid_position(ws.get("x"), ws.get("y"),
                            ws.get("width", 1080), ws.get("height", 720), sw, sh)
    if wx is None and ws.get("x") is not None:
        log.warning(f"恢复的窗口位置不可用(x={ws.get('x')}, y={ws.get('y')}, "
                    f"屏幕 {sw}x{sh}) → 退回居中显示")
    w = webview.create_window("LioDesktop · AI 资讯雷达",
                              f"http://127.0.0.1:{port}",
                              width=ws.get("width", 1080), height=ws.get("height", 720),
                              x=wx, y=wy,
                              min_size=(860, 600))

    # 关窗=隐藏 + 记忆窗口状态(托盘退出才真退出)
    def on_closing():
        try:
            config.set("window", {"x": w.x, "y": w.y, "width": w.width, "height": w.height})
        except Exception:
            pass
        w.hide()
        return False

    w.events.closing += on_closing

    def setup_tray():
        # NSStatusItem 必须在主线程创建(AppHelper.callAfter 调度)
        from PyObjCTools import AppHelper

        from core.tray import TrayHandler
        handler = TrayHandler.alloc().init()
        AppHelper.callAfter(handler.setup,
                            lambda: w.show(), lambda: os._exit(0))

    webview.start(func=setup_tray)


if __name__ == "__main__":
    main()
