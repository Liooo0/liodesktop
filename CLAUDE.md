# CLAUDE.md — LioDesktop 开发规范与环境约定

## 项目定位
LioDesktop 是一款轻量级 AI 行业资讯雷达桌面应用：
- 架构：Python Core (Flask + Waitress) + pywebview 原生窗口壳 + 现代化 HTML/CSS/JS UI + 多供应商 LLM (OpenAI 兼容协议)
- 核心功能：资讯雷达（GitHub 新项目）、模型情报（HuggingFace 新模型 + 传闻核验台）、AI 问答、多模型切换

## 开发与测试命令
所有命令必须在项目根目录下通过本地虚拟环境执行，禁用全局包与 sudo：
- 虚拟环境：`.venv`
- 运行测试：`env -u PYTHONPATH .venv/bin/pytest -v`
- 冒烟测试：`env -u PYTHONPATH .venv/bin/pytest tests/test_smoke_client_ready.py -v`
- 启动应用：`env -u PYTHONPATH .venv/bin/python app.py`
- 打包构建：`env -u PYTHONPATH .venv/bin/pyinstaller --noconfirm --clean LioDesktop.spec`

## 安全红线与开发纪律
1. **仅在项目目录操作**：严禁修改除项目目录以外的文件，严禁修改全局环境与系统配置。
2. **凭据安全**：生产凭据与 API Key 严禁落盘入库；测试使用 Fake/Mock 配置；任何扫描工具不得检出真实 key。
3. **测试防作弊**：禁止删除既有测试（原 45 个测试必须持续全绿），禁止添加 skip 或无故放宽断言。
4. **提交纪律**：按阶段进行小步本地提交（`feat(...)` / `fix(...)`），提交信息中附带任务或问题 ID。禁止 push，禁止 rebase / reset --hard 历史。
5. **版本与构建**：所有新增功能必须保证通过静态语法检查与全量单测，构建产物 `dist/LioDesktop.app` 须能正常完成打包。
