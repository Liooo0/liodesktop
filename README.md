# LioDesktop — AI 资讯雷达桌面应用

[![CI](https://github.com/Liooo0/liodesktop/actions/workflows/ci.yml/badge.svg)](https://github.com/Liooo0/liodesktop/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)

> 不用开浏览器,双击即用的 AI 行业资讯雷达:自动追踪新模型/新项目,贴一条传闻自动核验真伪。
> 架构:Python Core(Flask/Waitress)+ pywebview 壳 + HTML UI + 多供应商 LLM(OpenAI 兼容)
>
> 当前版本:**`v0.2.0-client-preview`** ｜ 📖 路演与交付指南见 **[`docs/CLIENT_DEMO_GUIDE.md`](docs/CLIENT_DEMO_GUIDE.md)**

## 一键启动(推荐)

双击项目根目录的 **`启动LioDesktop.command`**。脚本会自动准备虚拟环境、自检依赖、检查端口占用并唤起窗口。

## 功能

- **资讯雷达**:GitHub 搜新项目/新仓库(近 7 天新项目一键拉取),支持快捷热词 Tag
- **模型情报**:HuggingFace 新模型列表 + **传闻核验台** —— 贴传闻 → 自动查 HF/GitHub 一手证据 →
  输出带**结论评级 / 核心事实 / 可点击证据链 / 质询建议**的权威报告,可一键导出 Markdown 报告或 50 秒快讯播报稿
- **AI 问答**:通用对话,支持切换供应商与 **SSE 流式输出**,边生成边渲染
- **🎭 演示模式**:一键载入内置精选情报(5 条资讯 + 2 份核验报告 + 3 轮问答),
  **无 API Key、断网也能完整路演**;退出演示自动清空演示数据,真实历史不受影响
- **多供应商**:DeepSeek / 阿里百炼 Qwen / OpenAI / Kimi / GLM / Ollama / OpenRouter / 自定义(测试连接+一键切换)
- **网络弹性**:代理智能探测(配置 → 环境变量 → 127.0.0.1:7890 → 直连),代理不通自动无缝降级直连
- **桌面体验**:系统托盘、关窗隐藏、窗口状态记忆、SQLite 历史、Markdown 渲染、
  骨架屏、Toast 通知、全局异常守护(不弹 Traceback,自动落盘 error.log)

## 开发运行

```bash
python3 -m venv .venv
env -u PYTHONPATH .venv/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple flask waitress pywebview pyobjc
env -u PYTHONPATH .venv/bin/python app.py

# 测试(全量 146 例)
env -u PYTHONPATH .venv/bin/pytest -v
# 打包冒烟测试
env -u PYTHONPATH .venv/bin/pytest tests/test_smoke_client_ready.py -v
```

## 打包分发

```bash
env -u PYTHONPATH .venv/bin/pyinstaller --noconfirm --clean LioDesktop.spec
# 产出 dist/LioDesktop.app(标准 bundle,arm64)
```

## 数据位置

- 配置/Key: `~/.liodesktop/config.json`(600 权限)
- 历史记录: `~/.liodesktop/liodesktop.db`
- 日志: `~/.liodesktop/logs/app.log`(常规)+ `~/.liodesktop/logs/error.log`(错误专线,现场排障看这份)

## 里程碑

M0 工程骨架 ✅ → M1 Desktop Shell ✅ → M2 雷达+核验+SQLite ✅ → M3 桌面体验 ✅ → M4 打包分发 ✅
→ **M5 甲方交付级打磨 ✅(演示模式 / 核验报告结构化 / 网络弹性 / 全局异常守护)** → **M6 流式问答(SSE) ✅**

## 架构速览

```
pywebview UI ──fetch──→ Flask/Waitress(Core)
                          ├── /api/chat/stream  SSE 逐块推送(stream_with_context, 兼容演示模式)
                          ├── /api/radar|models|verify  适配器层(GitHub/HF/LLM + SmartHttp 代理降级)
                          ├── /api/providers  多供应商配置(Key 只回传掩码)
                          └── ServiceManager  状态灯探测 + 错误分级(AppError 六分类 / code+message)
```

- 问答链路:UI → POST /api/chat/stream → LLMProvider.ask_stream() 逐块 yield → `data: {delta}` 事件 → UI 增量 mdRender → `[DONE]` 落库 SQLite
- 错误统一:适配层抛 `auth:/limit:/network:/service:` 前缀,`_map_error` 转标准 `{code, message}`;SSE 中途出错走 `event: error` 不破坏流

## 后续演进(学习路线)

- M6:Electron 版 Mini DSH Desktop(Host 架构学习项目)
- 插件化(Plugin Manager)、多 Profile(工作环境)
- 自动更新、Keychain 存 Key、更多情报源(RSS / arXiv / 官方博客)
