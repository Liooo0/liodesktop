#!/bin/bash
# =============================================================================
#  LioDesktop 一键启动脚本(双击即可运行)
#  - 自动定位项目目录与 .venv(缺失则自动创建并安装依赖)
#  - 启动前自检依赖、单实例、端口占用
#  - 任何异常都会把窗口留住并给出人话提示, 不会一闪而过
# =============================================================================
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR" || exit 1

VENV="$SCRIPT_DIR/.venv"
PY="$VENV/bin/python"
LOG_DIR="$HOME/.liodesktop/logs"
LAUNCH_LOG="$LOG_DIR/launcher.log"
mkdir -p "$LOG_DIR"

pause_exit() {
  echo ""
  echo "❌ $1"
  echo ""
  echo "按任意键关闭窗口…"
  read -n 1 -s </dev/tty 2>/dev/null || true
  exit 1
}

echo "📡 LioDesktop — AI 资讯雷达"
echo "----------------------------------------"

# --- 1. 虚拟环境 -------------------------------------------------------------
if [ ! -x "$PY" ]; then
  echo "· 未检测到 .venv, 正在创建(首次约需 1-2 分钟)…"
  python3 -m venv "$VENV" || pause_exit "创建虚拟环境失败, 请确认已安装 Python 3 (brew install python3)"
  "$VENV/bin/pip" install --quiet --upgrade pip >/dev/null 2>&1
  "$VENV/bin/pip" install --quiet flask waitress pywebview pyobjc numpy tifffile imagecodecs \
    || pause_exit "依赖安装失败, 请检查网络后重试"
fi
echo "· 虚拟环境就绪: $VENV"

# --- 2. 依赖自检(缺啥补啥) --------------------------------------------------
if ! "$PY" -c "import flask, waitress, webview, numpy, tifffile, imagecodecs" >/dev/null 2>&1; then
  echo "· 依赖不完整, 正在补齐…"
  "$VENV/bin/pip" install --quiet flask waitress pywebview pyobjc numpy tifffile imagecodecs \
    || pause_exit "依赖补齐失败, 请在终端手动执行: .venv/bin/pip install flask waitress pywebview pyobjc numpy tifffile imagecodecs"
fi
echo "· 运行依赖齐全"

# --- 3. 单实例检查 -----------------------------------------------------------
if pgrep -f "$SCRIPT_DIR/app.py" >/dev/null 2>&1; then
  echo ""
  echo "⚠️  LioDesktop 已经在运行了。"
  echo "   如果是窗口被关到后台, 请点击顶部菜单栏的 📡 图标重新唤出窗口。"
  echo "   确实要重启: 先在托盘图标里选「退出」, 再双击本脚本。"
  echo ""
  echo "按任意键关闭窗口…"
  read -n 1 -s </dev/tty 2>/dev/null || true
  exit 0
fi

# --- 4. 端口占用检查 ---------------------------------------------------------
FIXED_PORT="$("$PY" - <<'PY' 2>/dev/null || echo 0
import json, os
try:
    with open(os.path.expanduser("~/.liodesktop/config.json"), encoding="utf-8") as f:
        print(int(json.load(f).get("port") or 0))
except Exception:
    print(0)
PY
)"

if [ "$FIXED_PORT" != "0" ]; then
  if "$PY" - "$FIXED_PORT" <<'PY' >/dev/null 2>&1
import socket, sys
s = socket.socket()
try:
    s.bind(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)
finally:
    s.close()
PY
  then
    echo "· 端口 $FIXED_PORT 可用"
  else
    echo "⚠️  端口 $FIXED_PORT 已被占用 → 本次自动改用空闲端口(不影响功能)"
  fi
else
  echo "· 端口策略: 自动分配空闲端口"
fi

# --- 5. 启动 ---------------------------------------------------------------
echo "· 正在唤起内核与窗口…"
echo "  (日志: $LAUNCH_LOG)"
echo "----------------------------------------"

env -u PYTHONPATH "$PY" "$SCRIPT_DIR/app.py" 2>&1 | tee -a "$LAUNCH_LOG"
STATUS=${PIPESTATUS[0]}

if [ "$STATUS" -ne 0 ]; then
  pause_exit "LioDesktop 异常退出(退出码 $STATUS)。详细日志: $LAUNCH_LOG 与 $LOG_DIR/error.log"
fi

echo ""
echo "✅ LioDesktop 已退出。"
