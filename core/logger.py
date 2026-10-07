"""Logger: 滚动日志到 ~/.liodesktop/logs/

双通道:
- app.log    常规运行日志(INFO+)
- error.log  只收 ERROR 及以上, 含完整调用栈 —— 现场出问题直接把这一份发给研发

所有 logger 共享同一组 handler 实例(按文件缓存), 避免多个 RotatingFileHandler
同时抓同一个文件导致滚动竞争。
"""
import logging
import os
from logging.handlers import RotatingFileHandler

DATA_DIR = os.path.expanduser("~/.liodesktop")
LOG_DIR = os.path.join(DATA_DIR, "logs")

_LOGGERS = {}
_HANDLERS = {}


def logs_dir():
    return LOG_DIR


def _file_handlers():
    """构造(并缓存)一组共享 handler。"""
    if _HANDLERS:
        return _HANDLERS
    os.makedirs(LOG_DIR, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    app_h = RotatingFileHandler(os.path.join(LOG_DIR, "app.log"),
                                maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    app_h.setFormatter(fmt)
    err_h = RotatingFileHandler(os.path.join(LOG_DIR, "error.log"),
                                maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    err_h.setLevel(logging.ERROR)
    err_h.setFormatter(fmt)
    stream_h = logging.StreamHandler()
    stream_h.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    _HANDLERS.update(app=app_h, error=err_h, stream=stream_h)
    return _HANDLERS


def get_logger(name="liodesktop"):
    logger = _LOGGERS.get(name)
    if logger is not None and logger.handlers:
        return logger
    logger = logging.getLogger(name)
    if not logger.handlers:
        hs = _file_handlers()
        logger.setLevel(logging.INFO)
        for key in ("app", "error", "stream"):
            logger.addHandler(hs[key])
        logger.propagate = False
    _LOGGERS[name] = logger
    return logger
