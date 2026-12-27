# Changelog

## [0.3.0] — 2026-12-27

全面工程打磨与体验升级：修复流式网络一致性、PyObjC 托盘回调、多轮问答与前端渲染缺陷，补齐浅/深双主题、跨平台 CLI 模式与端到端自动化验证。

### Added

- **跨平台 CLI 模式（`app.py`）**：新增 `--web`、`--open`、`--port`、`--demo`、`--version` 参数；缺少 `pywebview` 时自动降级为本地 Web 服务，Linux / macOS / Windows 均可一键运行离线演示。
- **浅色 / 深色双主题系统**：基于 `<meta name="color-scheme" content="light dark">` + CSS `light-dark()`（带 `prefers-color-scheme` 兜底），提供设置页三态选择（跟随系统 / 浅色 / 深色）与顶栏快捷切换，并持久化同步至 `/api/config`。
- **多轮流式问答增强**：`/api/chat` 与 `/api/chat/stream` 支持多轮 `history` 上下文；前端新增连续对话开关、**AbortController 停止生成**、新对话/清空历史、代码块与回复一键复制、自适应多行输入与 IME 中文选词防误触。
- **全页情报联动与历史管理**：资讯雷达与 HuggingFace 模型卡片新增一键「核验」与「问 AI」；雷达新增时间窗口（7/14/30 天）与排序切换；核验历史改为可视化评级卡片，支持搜索、单条删除（`DELETE /api/history/<id>`）、按类清空（`POST /api/history/clear`）与**点击恢复完整结构化报告**。
- **供应商管理增强与脱敏诊断**：新增 `DELETE /api/providers/<name>`、`GET /api/providers/presets`、可选 `GITHUB_TOKEN` 配置以及脱敏运行诊断接口 `GET /api/diagnostics`（绝不含任何密钥）。
- **原生模态对话框与快捷键**：Manifest 详情与新增快捷键速查弹窗升级为原生 `<dialog closedby="any">`（含 Safari/WebKit Light-Dismiss 兜底），支持 `⌘/Ctrl+1..5`、`⌘/Ctrl+K`、`?` 与 `Esc`。
- **测试与验证文档**：新增 `tests/test_v03_upgrades.py`（20 项测试，全量增至 **166 项**），CI 扩展为 Python 3.11 / 3.12 矩阵，新增 `VERIFICATION.md` 与 5 张真实 Playwright 截图。

### Fixed

- **SSE 流式问答绕过 `SmartHttp`（网络一致性修复）**：`LLMProvider.ask_stream()` 改走 `self.http.open()`，与 `ask()` 共享代理探测与直连回退，且默认 DeepSeek 预设更新为真实可用的 `deepseek-chat`。
- **编辑供应商清空已有 Key / 丢失 Label**：`LLMProvider.upsert()` 在留空 `api_key` 时自动保留已存密钥并继承预设 `label`；`/api/providers/test` 在编辑已有供应商时支持复用已存 Key 测试连接。
- **macOS 系统托盘点击失效隐患**：移除 `core/tray.py` 中 `showClicked_` 与 `quitClicked_` 上错误的 `@objc.python_method` 装饰器，确保 ObjC `NSMenuItem` action selector 正常触发。
- **CLI `--demo` 配置双实例不同步**：`app.py` 改为直接复用 `core.server.config` 单例，避免启动时写入的 `demo_mode` 未同步到内存。
- **离线演示模式 `/status` 探测阻塞**：演示模式下 `/status` 不再向外部 GitHub/HF 发起阻塞探测；在线模式下 `ServiceManager.probe_all()` 改为线程池并发探测，大幅降低首屏等待。
- **模型名提取漏匹配空格写法**：重构 `ModelRadar.extract_model_names()`，准确识别 `Mistral Large 4`、`DeepSeek R1`、`Qwen 3 32B`、`Claude 4 Sonnet`、`Gemini 2.5 Pro`、`o3-mini`、`Llama 4 Scout` 等现代模型名。
- **Markdown 渲染 XSS 与表格/列表缺陷**：重构 `mdRender()`，强制 `https/http/mailto` 链接协议白名单、优先调用原生 `setHTML` Sanitizer、支持 GFM 表格与缩进续行有序/无序列表；新增 `ui/favicon.svg` 消除 404 控制台报错；锁定顶栏与侧栏布局防滚动裁切。

## [0.3.0-photo-pipeline] — 2026-10-15

漫展返图流水线 V1 功能上线与 3 项工程收口：

### Added

- **漫展返图流水线 V1**（`core/photo_pipeline.py`、Flask API 与 UI）：
  - 自动读取 EXIF/TIFF Orientation 1-8 一次性像素摆正并统一输出 Orientation=1。
  - 人物自动分组与重命名建议、横竖构图分类（方形构图独立保护）。
  - 双排版策略：`allow_rotation`（允许少数派 90° 旋转并生成 PixelCake 手动圈脸提示）与 `no_rotation`（禁止旋转，同人物内横竖分批合版）。
  - 原生 NumPy (uint16/uint8) + tifffile 流式拼接 12000×12000 画布，严禁走 Pillow 8-bit 降位深。
  - 严格格式门禁：拦截 CMYK、RGBA/Alpha、灰度、带符号整数、浮点数、分平面存储及非 RGB / 混排 ICC。
  - 无覆盖双文件（.tif + .manifest.json）原子协调发布与防冲突递增（_v2/_v3）。
  - 结果清单 Markdown 导出与 SQLite 历史落盘。

### Fixed

- **TIFF 写入参数修复**：合版写盘写入 `resolution=(240, 240), resolutionunit="INCH"`（修复默认 1.0 DPI 的异常值）；并将 `rowsperstrip` 调大至 64 行（避免默认 RowsPerStrip=3 导致 12000×12000 产生 4000 个碎片条带拖慢 macOS 解码，调大后条带数降至 188 个，单条带约 4.5MB 适配当代 CPU L3 缓存）。
- **前端复选框异步竞态修复**：`ui/app.js` 排版请求引入 `AbortController` 与全局请求序号 `PIPE_PLAN_REQ_ID`，主动中断前序在途请求并忽略过期响应，保证界面状态永不被错乱覆盖。
- **扫描性能优化**：`inspect_tiff` 优先解析头部元数据判定有效尺寸；对已超出单元格上限的照片跳过全量文件 SHA-256 计算与全图解码，即时排除并给出明确原因警告，使包含多张两百兆大图的目录扫描耗时由数分钟缩减至 2.0 秒内。

## [0.2.0-client-preview] — 2026-10-08

甲方交付级打磨：从「内核能跑」到「能直接路演、断网不翻车」。

### Added

- **演示模式（Demo Mode）**：`/api/demo/load`、`/api/demo/clear`、`/api/demo/status`。
  一键载入 5 条精选 AI 资讯 + 6 个新模型 + 2 份完整核验报告 + 3 轮问答历史，全程零网络请求。
  演示数据全部打 `DEMO_TAG` 标记，退出演示只删这些行，**用户真实历史分毫不动**。
- **结构化核验报告**（`core/report.py`）：四档结论评级（✅官方证实 / ⚠️部分存疑 / ❌纯属谣言 / 🔍证据不足）
  + 置信度 + 核心事实清单 + 可点击的证据链溯源卡片 + 质询建议。LLM 输出解析失败也绝不抛异常，
  降级为「证据不足」+ 原始证据正文。
- **一键导出**：`/api/verify/export` 生成 Markdown 报告与 50 秒快讯播报稿。
- **网络弹性**（`adapters/net.py`）：代理决策链「配置 → 环境变量 → 探测 127.0.0.1:7890 → 直连」，
  代理连接失败自动无缝直连重试。设置页新增「网络代理」输入框。
- **桌面级加固**：Flask 全局 `@app.errorhandler(Exception)` 兜底（HTTPException 正常放行）、
  新增 `~/.liodesktop/logs/error.log` 专用错误通道、`/api/client-error` 接收前端异常上报；
  前端 `window.onerror` / `unhandledrejection` 捕获 → Toast 友好提示。
- **数据层自愈**：WAL + `busy_timeout` + 写失败退避重试；老库缺列自动 `ALTER` 补列。
- **UI 质感**：顶栏版本号与供应商徽标、状态灯悬停 Tooltip、网络模式展示、
  骨架屏 Skeleton、空状态引导 + 快捷 Tag、Toast 悬浮通知组件、导出按钮。
- **一键启动** `启动LioDesktop.command`：自动建/激活 `.venv`、依赖自检、单实例检查、端口占用检查、异常留窗。
- **交付文档** `docs/CLIENT_DEMO_GUIDE.md`：3 分钟路演剧本、商业价值主张、现场应急预案、验收清单。
- 测试 `tests/test_smoke_client_ready.py`（53 例）—— 全量 **98 passed**（基线 45 全绿）。

### Fixed

- **核验台必崩的调用约定 bug**：`ModelRadar.verify()` 调用 `ask(..., model=PRO_MODEL)`，
  但传入的是 `LLMProvider`（没有 `PRO_MODEL` 属性、`ask()` 也不接受 `model` 参数）→ `AttributeError`。
  现在 `LLMProvider.ask()` 支持 `model` 覆盖，`PRO_MODEL` 用 `getattr` 安全取值。
- **Demo 模式配置 API Key 误入真实 LLM 核验（BLOCKING-01）**：`/api/verify` 在 `demo == True` 且存在 API Key 时错误进入真实 LLM 核验路径，导致现场演示出现网络依赖与延迟。现强制隔离，演示模式直接返回内置核验报告，绝对不调用真实 LLM。
- **LLM 请求未走统一 SmartHttp 代理弹性层（BLOCKING-02）**：`LLMProvider.ask()` 原直接使用 `urllib.request.urlopen(..., timeout=120)`，导致应用代理设置失效且异常代理或断网时最长卡死 120 秒。现接入统一 `SmartHttp`，支持配置代理、环境变量、7890 探测、平滑直连回退与明确超时。
- **演示数据多次加载重复累计**：`load_demo_data()` 连续调用时演示数据翻倍。现改为加载前清理已有演示标记记录，保持幂等，且绝不影响用户真实历史。
- **硬编码代理端口**：`GitHubRadar` / `ModelRadar` 默认 `proxy="http://127.0.0.1:7890"`，
  机器上没开该端口时所有外网请求直接失败。已改为智能探测 + 直连回退。
- **固定端口被占用导致起不来**：`app.py` 新增 `resolve_port()`，配置端口不可用时自动退回动态分配。
- **多个 RotatingFileHandler 抢同一日志文件**：改为按文件缓存共享 handler 实例。

### Changed

- 版本号统一为 `0.2.0-client-preview`（`/health`、`/api/config`、顶栏徽标三处一致）。
- 首屏自动加载资讯雷达，不再让用户对着空白页。

## [Unreleased]

### Fixed

- **设置页 API Key 存了但不生效（2026-09-11）**：`LLMProvider.ask()` 从 `config["providers"][<active>]`
  读 key，而 `/api/config` 的 GET/POST 读写的是 `config["deepseek"]["api_key"]`（历史位置）。
  后果：设置页填了 key，聊天仍报「未配置任何 API」；设置页也永远显示「未配置」。
  现在以 provider 层为单一事实源，历史位置降级为兜底读取 + 写入时同步。
  `POST` 只写 key 时不再冲掉已有 `base_url` / `model`；空白 key 不再覆盖已有配置。
- **窗口恢复后跑到屏幕外（2026-09-11）**：`window` 状态记忆里存过 `y=-376`（窗口整个在屏幕上边之外），
  下次启动用户看不到窗口、以为程序坏了。新增纯函数 `valid_position()` 在恢复前校验，越界则退回居中。
- **死锁**: `ConfigManager.set()/update_deepseek()` 持锁后再次 `save()` 抢同一把非重入锁导致死锁,拆出 `_save_locked()`(锁由调用方持有)
- `app.py` 清理历史死代码:`start_kernel()`/`READY` 事件/无意义的 `PORT = 0` 全局变量

### Changed

- **配置系统**: 浅 `dict.update` 改为递归 `deep_merge`——用户只配 `deepseek.api_key` 时,`base_url` 等嵌套默认值不再被整体覆盖;新增 `config_version` 字段与 `update_deepseek()` 专用入口
- **错误体系**: 新增 `core/errors.py`(`AppError` 层次: Auth/Network/RateLimit/Provider/Validation),API 统一返回 `{code, message}`,真实异常进日志不泄漏给前端;适配层 `auth:/limit:/network:/service:` 前缀异常自动映射错误码
- 路由错误处理统一走 `to_error_response`,删除裸 `str(e)` 外泄

### Added

- 测试: `test_config_key_single_source.py`(8 例) + `test_window_position.py`(11 例) —— 2026-09-11 新增,全量 45 通过
- 测试: `test_config.py`(deep_merge/权限600/损坏文件兜底) + `test_service_manager.py`(状态机) + `test_errors.py`(错误码映射),共 19 个用例
- GitHub Actions CI(pytest + ruff)