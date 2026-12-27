# LioDesktop — AI 行业情报雷达与本地桌面工作台

[![CI](https://github.com/Liooo0/liodesktop/actions/workflows/ci.yml/badge.svg)](https://github.com/Liooo0/liodesktop/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Version](https://img.shields.io/badge/version-v0.3.0-1f6feb.svg)](CHANGELOG.md)

> 本地优先的 AI 行业资讯雷达 + 传闻核验台 + 多轮流式多模型问答 + 16-bit 漫展返图无损合版工作台。
> 架构：Python Core（Flask / Waitress + SQLite WAL）+ macOS 原生 pywebview 壳 / 跨平台 `--web` 模式 + 零构建原生前端（浅/深双主题）。
>
> 📖 路演与交付手册见 **[`docs/CLIENT_DEMO_GUIDE.md`](docs/CLIENT_DEMO_GUIDE.md)** ｜ ✅ 自动化验证记录见 **[`VERIFICATION.md`](VERIFICATION.md)**

---

## 界面预览

### 🛰 资讯雷达（深色 / 浅色双主题）
![LioDesktop 资讯雷达深色模式](docs/screenshots/radar-dark.png)
![LioDesktop 资讯雷达浅色模式](docs/screenshots/radar-light.png)

### 🔬 传闻核验台（结构化报告 + 可点击证据链 + 一键导出）
![LioDesktop 传闻核验报告](docs/screenshots/verify-report-dark.png)

### 💬 多轮 SSE 流式问答（GFM 对比表格 + 代码块复制）
![LioDesktop 流式问答](docs/screenshots/chat-stream-dark.png)

### 📸 漫展返图流水线（16-bit Display P3 / 12000×12000 六张合一预览）
![LioDesktop 返图合版预览](docs/screenshots/pipeline-preview-dark.png)

---

## 核心功能

- **🛰 资讯雷达（GitHub Radar）**
  - 按时间窗口（近 7 / 14 / 30 天）与排序方式（按 Star / 按最近更新）追踪开源 AI / Agent / LLM 热门仓库，支持 GitHub 高级搜索语法与可选 `GITHUB_TOKEN` 提速（10 → 30 req/min）。
  - 每张项目卡片支持一键 **🔬 核验** 或 **💬 问 AI**，直接跨页联动。
- **🔬 模型情报与传闻核验台（Model Radar & Verifier）**
  - 自动从自然语言传闻提取模型名（兼容连字符与空格写法，如 `Mistral Large 4`、`DeepSeek R1`、`Qwen 3 32B`、`Claude 4 Sonnet`、`Gemini 2.5 Pro`、`o3-mini`、`Llama 4 Scout`）。
  - 自动抓取 HuggingFace 模型卡与 GitHub 官方仓库一手证据，经 LLM 生成四档评级（✅ 官方证实 / ⚠️ 部分存疑 / ❌ 纯属谣言 / 🔍 证据不足）、置信度进度条、核心事实清单、可点击溯源卡片与质询建议。
  - 支持一键导出 **Markdown 报告** 或 **50 秒口播快讯稿**；历史核验记录支持搜索、删除及**点击恢复完整结构化报告**。
- **💬 多轮 SSE 流式问答（Multi-turn Streaming Chat）**
  - 全链路 OpenAI 兼容协议，支持 DeepSeek / 阿里百炼 Qwen / OpenAI / Kimi / 智谱 GLM / Ollama 本地 / OpenRouter / 自定义网关；编辑已有供应商时留空 Key 自动保留原密钥。
  - 前端逐块增量渲染安全 Markdown（GFM 表格、带复制按钮的围栏代码块、协议白名单链接防 XSS），支持**多轮上下文开关**、**AbortController 随时停止生成**与**中文输入法防误触**。
- **📸 漫展返图流水线 V1（16-bit 无损合版）**
  - 原生 NumPy (`uint16`/`uint8`) + `tifffile` 流式拼接 `12000×12000` 6-in-1 TIFF，严禁经过 Pillow 8-bit 降位深。
  - 自动 EXIF Orientation 1-8 摆正、严格格式与 ICC Profile 门禁、双旋转策略（生成 PixelCake 手动圈脸清单）、无覆盖双文件原子发布（`.tif` + `.manifest.json`）及前端防竞态排版预览。
- **🎭 零依赖离线演示模式（Demo Mode）**
  - 一键（或命令行 `--demo`）加载内置精选情报（5 条资讯 + 6 个模型 + 2 份核验报告 + 3 轮问答），**零网络请求、零 API Key 即可完整路演**；所有演示数据独立打 `DEMO_TAG`，退出演示自动清空，真实历史分毫不动。
- **🌐 网络弹性与桌面级工程加固**
  - `SmartHttp` 统一代理决策链（配置 → 环境变量 → 探测 `127.0.0.1:7890` → 直连），代理异常自动无缝降级直连（覆盖 `ask`、`ask_stream`、GitHub 与 HuggingFace 全链路）。
  - 并发状态灯探测（`ServiceManager`）、全局异常兜底 + `~/.liodesktop/logs/error.log` 专线日志、脱敏运行诊断导出（`/api/diagnostics`，绝不含密钥）、浅/深/跟随系统三态主题与原生 `<dialog closedby="any">` 弹窗。

---

## 快速启动

### 方式一：跨平台 10 秒体验（Linux / macOS / Windows，零 API Key）

```bash
git clone https://github.com/Liooo0/liodesktop.git
cd liodesktop
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 启动本地 Web 服务并自动加载离线演示数据
.venv/bin/python app.py --web --demo --open
```

> 不加 `--web` 时：若环境已安装 `pywebview` 则弹出原生桌面窗口，未安装则自动平滑降级为本地 Web 服务。

### 方式二：macOS 原生桌面应用（含系统托盘）

双击项目根目录的 **`启动LioDesktop.command`**，脚本会自动创建 `.venv`、补齐依赖（含 `pywebview` / `pyobjc` / `imagecodecs`）、检查端口占用并唤起原生窗口。

或手动安装原生依赖并打包为 `.app`：

```bash
.venv/bin/pip install -r requirements.txt pywebview pyobjc imagecodecs
.venv/bin/python app.py

# 打包独立 macOS App Bundle
.venv/bin/pyinstaller --noconfirm --clean LioDesktop.spec
# 产物: dist/LioDesktop.app
```

---

## 快捷键

| 快捷键 | 动作 |
| :--- | :--- |
| `⌘ / Ctrl` + `1`…`5` | 切换模块（资讯雷达 / AI 问答 / 模型情报 / 返图合版 / 设置） |
| `⌘ / Ctrl` + `K` | 聚焦当前页面搜索框或聊天输入框 |
| `Enter` / `Shift + Enter` | 聊天发送 / 换行（已做中文输入法 `isComposing` 保护） |
| `?` | 打开快捷键速查弹窗 |
| `Esc` 或点击遮罩 | 关闭当前原生模态对话框 |

---

## 架构速览

```text
pywebview 原生窗口 / 浏览器 UI（原生 HTML/CSS/JS · 零构建 · light-dark() 双主题）
   │
   ├── GET  /health, /status, /api/diagnostics      内核健康 / 并发状态灯 / 脱敏诊断
   ├── GET  /api/radar, /api/models                 GitHub & HuggingFace 情报适配器
   ├── POST /api/verify, /api/verify/export         证据抓取 → LLM 评级 → Markdown / 50s 口播稿
   ├── POST /api/chat, /api/chat/stream             多轮上下文 + SSE 流式推送（统一经 SmartHttp）
   ├── GET/POST/DELETE /api/providers, /api/history 多供应商管理与 SQLite WAL 历史持久化
   ├── POST /api/demo/{load,clear}, GET /status     离线演示模式（DEMO_TAG 严格隔离）
   └── POST /api/pipeline/{scan,plan,merge,...}     16-bit 12000×12000 无损返图合版引擎
```

### 本地数据与隐私边界

内核仅绑定 `127.0.0.1`，所有个人数据与历史只留在本地：
- 配置文件：`~/.liodesktop/config.json`（强制 `0600` 权限，API 仅返回掩码）
- 历史记录：`~/.liodesktop/liodesktop.db`（SQLite WAL + `busy_timeout` + 自动表结构自愈）
- 运行日志：`~/.liodesktop/logs/app.log`（常规）+ `~/.liodesktop/logs/error.log`（错误专线）

---

## 测试与质量保障

```bash
# 安装测试与 Lint 工具
.venv/bin/pip install -r requirements.txt pytest ruff

# 静态检查
.venv/bin/ruff check .

# 全量测试（166 项）
.venv/bin/pytest tests/ -q
```

GitHub Actions 在 Python **3.11 / 3.12** 矩阵上自动执行 `ruff check .` 与全量 `pytest`；完整端到端 Playwright 验证报告与结果见 **[`VERIFICATION.md`](VERIFICATION.md)**。

## License

[MIT](LICENSE)
