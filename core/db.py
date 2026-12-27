"""SQLite 历史: 核验/搜索/聊天记录持久化(评审: SQLite 从"工具"到"应用")

健壮性(桌面级加固):
- 表不存在自动建表; 老库缺列自动 ALTER 补列(自愈,不用用户手动删库)
- 并发写用 WAL + busy_timeout, 多线程下不再 "database is locked"
- 写失败自动重试(锁竞争/瞬时 IO), 重试耗尽才静默放弃 —— 历史记录永远不该弄崩主流程
"""
import os
import sqlite3
import threading
import time

DATA_DIR = os.path.expanduser("~/.liodesktop")
DB_PATH = os.path.join(DATA_DIR, "liodesktop.db")
_lock = threading.Lock()

# 演示数据打标: 一键清除时只删这些行, 用户真实数据分毫不动
DEMO_TAG = "demo"

_SCHEMA = """CREATE TABLE IF NOT EXISTS history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        query TEXT,
        result TEXT,
        created_at TEXT DEFAULT (datetime('now', 'localtime'))
    )"""

_MAX_RETRY = 3
_RETRY_WAIT = 0.08


def _conn():
    os.makedirs(DATA_DIR, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=5)
    c.execute("PRAGMA busy_timeout=5000")
    try:
        c.execute("PRAGMA journal_mode=WAL")
    except sqlite3.Error:
        pass  # 只读文件系统等场景下降级为默认日志模式
    c.execute(_SCHEMA)
    _ensure_columns(c)
    return c


def _ensure_columns(c):
    """老库缺 tag 列时自动补上(自愈), 避免用户升级后直接报 "no such column"。"""
    try:
        cols = {row[1] for row in c.execute("PRAGMA table_info(history)").fetchall()}
        if "tag" not in cols:
            c.execute("ALTER TABLE history ADD COLUMN tag TEXT DEFAULT ''")
            c.commit()
    except sqlite3.Error:
        pass


def _with_retry(fn, default=None):
    """执行 fn(), 锁竞争/瞬时 IO 错误时退避重试。"""
    last = None
    for attempt in range(_MAX_RETRY):
        try:
            return fn()
        except sqlite3.OperationalError as e:
            last = e
            time.sleep(_RETRY_WAIT * (attempt + 1))
        except Exception:
            return default
    if last:
        return default
    return default


def db_add(kind, query, result, tag=""):
    """写一条历史。tag=DEMO_TAG 时标记为演示数据, 便于一键清除。"""

    def _do():
        with _lock:
            c = _conn()
            try:
                c.execute("INSERT INTO history (kind, query, result, tag) VALUES (?,?,?,?)",
                          (kind, query, result, tag))
                c.commit()
            finally:
                c.close()
        return True

    return _with_retry(_do, default=False)


def db_query(kind, limit=10, q=""):
    kw = (q or "").strip().lower()

    def _do():
        with _lock:
            c = _conn()
            try:
                if kw:
                    like = f"%{kw}%"
                    rows = c.execute(
                        "SELECT id, query, result, created_at, COALESCE(tag,'') FROM history "
                        "WHERE kind=? AND (LOWER(COALESCE(query,'')) LIKE ? OR LOWER(COALESCE(result,'')) LIKE ?) "
                        "ORDER BY id DESC LIMIT ?",
                        (kind, like, like, limit),
                    ).fetchall()
                else:
                    rows = c.execute(
                        "SELECT id, query, result, created_at, COALESCE(tag,'') FROM history WHERE kind=? "
                        "ORDER BY id DESC LIMIT ?",
                        (kind, limit),
                    ).fetchall()
            finally:
                c.close()
        return [{"id": rid, "query": qry, "result": res, "time": ts, "tag": g}
                for rid, qry, res, ts, g in rows]

    return _with_retry(_do, default=[])


def db_delete_by_id(row_id):
    """按 ID 删除单条历史记录, 返回删除行数(0 或 1)。"""
    try:
        rid = int(row_id)
    except (TypeError, ValueError):
        return 0

    def _do():
        with _lock:
            c = _conn()
            try:
                cur = c.execute("DELETE FROM history WHERE id=?", (rid,))
                c.commit()
                return cur.rowcount
            finally:
                c.close()

    return _with_retry(_do, default=0)


def db_clear_kind(kind, tag=None):
    """清空指定类型的历史记录(可选按 tag 过滤), 返回删除行数。"""
    if not kind:
        return 0

    def _do():
        with _lock:
            c = _conn()
            try:
                if tag is not None:
                    cur = c.execute("DELETE FROM history WHERE kind=? AND COALESCE(tag,'')=?", (kind, tag))
                else:
                    cur = c.execute("DELETE FROM history WHERE kind=?", (kind,))
                c.commit()
                return cur.rowcount
            finally:
                c.close()

    return _with_retry(_do, default=0)


def db_delete_tag(tag):
    """删除指定标记的全部记录, 返回删除行数。"""
    if not tag:
        return 0

    def _do():
        with _lock:
            c = _conn()
            try:
                cur = c.execute("DELETE FROM history WHERE tag=?", (tag,))
                c.commit()
                return cur.rowcount
            finally:
                c.close()

    return _with_retry(_do, default=0)


def db_count(kind=None, tag=None):
    """统计记录数(演示模式状态展示用)。"""

    def _do():
        sql = "SELECT COUNT(*) FROM history WHERE 1=1"
        args = []
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        if tag is not None:
            sql += " AND COALESCE(tag,'')=?"
            args.append(tag)
        with _lock:
            c = _conn()
            try:
                return c.execute(sql, args).fetchone()[0]
            finally:
                c.close()

    return _with_retry(_do, default=0)
