"""LioDesktop 壳入口: Launcher + pywebview 原生窗口 / 跨平台 Web 模式

启动编排: 预选端口 → 起内核(waitress) → /health 轮询 → 开窗口(或 --web 本地浏览器模式)
生命周期: macOS 原生模式关窗=隐藏, 托盘退出=停内核; 无 pywebview 时自动降级为 Web 模式。
"""
import argparse
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import demo as demo_data
from core.logger import get_logger
from core.server import APP_VERSION, config
from core.server import run as run_server

log = get_logger("launcher")


def parse_args(argv=None):
    """解析命令行参数, 支持跨平台纯 Web 模式与一键演示模式。"""
    p = argparse.ArgumentParser(prog="liodesktop", description="LioDesktop — AI 资讯雷达与返图工作台")
    p.add_argument("--web", action="store_true", help="仅启动本地 Web 服务(不加载 pywebview, 跨平台可用)")
    p.add_argument("--open", action="store_true", help="配合 --web 自动打开系统浏览器")
    p.add_argument("--port", type=int, default=0, help="指定本地监听端口(0 = 读取配置或自动分配)")
    p.add_argument("--demo", action="store_true", help="启动时自动加载离线演示数据(无 Key 可体验)")
    p.add_argument("--version", action="store_true", help="打印版本号并退出")
    return p.parse_args(argv)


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


def main(argv=None):
    args = parse_args(argv)
    if args.version:
        print(f"LioDesktop v{APP_VERSION}")
        return 0

    if args.demo:
        demo_data.load_demo_data()
        config.set("demo_mode", True)
        log.info("CLI --demo 已预加载离线演示数据")

    port = resolve_port(args.port or config.get("port", 0))
    url = f"http://127.0.0.1:{port}"
    log.info(f"启动编排: 端口 {port}")

    webview = None
    if not args.web:
        try:
            import webview as _wv
            webview = _wv
        except ImportError:
            log.info("未安装 pywebview, 自动降级为本地 Web 服务模式")

    if webview is None:
        print(f"📡 LioDesktop v{APP_VERSION} 运行在 {url}")
        if args.demo:
            print("🎭 演示模式已开启(零网络 / 零 API Key 可用)")
        print("按 Ctrl+C 停止服务")
        if args.open:
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        try:
            run_server(port)
        except KeyboardInterrupt:
            print("\n已停止 LioDesktop。")
        return 0

    t = threading.Thread(target=run_server, args=(port,), daemon=True)
    t.start()
    if not wait_health(port):
        log.error("内核 health 检查失败")
        sys.exit(1)
    log.info("内核就绪,打开窗口")

    # 窗口状态记忆(位置/大小恢复)
    ws = config.get("window", {}) or {}
    sw, sh = screen_size()
    wx, wy = valid_position(ws.get("x"), ws.get("y"),
                            ws.get("width", 1120), ws.get("height", 760), sw, sh)
    if wx is None and ws.get("x") is not None:
        log.warning(f"恢复的窗口位置不可用(x={ws.get('x')}, y={ws.get('y')}, "
                    f"屏幕 {sw}x{sh}) → 退回居中显示")
    w = webview.create_window(f"LioDesktop v{APP_VERSION} · AI 资讯雷达",
                              url,
                              width=ws.get("width", 1120), height=ws.get("height", 760),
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
        try:
            from PyObjCTools import AppHelper

            from core.tray import TrayHandler
            handler = TrayHandler.alloc().init()
            AppHelper.callAfter(handler.setup,
                                lambda: w.show(), lambda: os._exit(0))
        except Exception as exc:
            log.warning(f"系统托盘初始化跳过: {exc}")

    webview.start(func=setup_tray)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
