# Changelog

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