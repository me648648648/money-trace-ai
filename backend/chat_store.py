"""会话历史持久化 —— 归属 C。

已实现：8 个公开函数 + 两表（契约 v5 · 九 第 5 节 / 第 17~19 条），
真实库用例见 tests/test_chat_store_sqlite.py（21 条）。

硬性约束（违反即打回）：
  1. 只碰 data/sessions.db；读写 ledger.db 一个字节都算违约。
  2. 全项目第二个允许写 SQL 的文件（第一个是 db.py），SQL 只准出现在本文件里。
  3. 不许出现在 /api/export、data/backup、/api/meta 里。
  4. 任何函数都不许 import db / parser / ai。
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

#: 会话库路径，固定为 data/sessions.db，与账本物理隔离。
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "sessions.db"

#: session_id 合法格式，契约钉死，不许放宽成一个字符都不许改。
SESSION_ID_RE = r"^[A-Za-z0-9_-]{1,32}$"

_TITLE_EMPTY = "新对话"
_TITLE_LEN = 20


def _now() -> str:
    """时间戳格式与契约第 16/18 条一致：YYYY-MM-DD HH:MM:SS。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def _conn():
    """会话库连接。data/ 不存在时自建，只连 sessions.db。"""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def init_sessions() -> None:
    """建表，幂等（CREATE TABLE IF NOT EXISTS），启动时由 main.py 调一次。

    两表字段（照抄契约，别自己加列）：
      sessions(id, title, created_at, updated_at)
      messages(id, session_id, role, text, kind, payload, at)
    data/ 目录不存在时要自己建。
    """
    with _conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id         TEXT PRIMARY KEY,
                title      TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT,
                role       TEXT,
                text       TEXT,
                kind       TEXT,
                payload    TEXT,
                at         TEXT
            )
            """
        )
        conn.commit()


def new_session() -> str:
    """新建空会话，返回 12 位十六进制 id。不写任何 message，不碰 ledger.db。"""
    now = _now()
    with _conn() as conn:
        for _ in range(16):
            sid = uuid.uuid4().hex[:12]
            cur = conn.execute(
                "INSERT OR IGNORE INTO sessions (id, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (sid, _TITLE_EMPTY, now, now),
            )
            conn.commit()
            if cur.rowcount == 1:
                return sid
    raise RuntimeError("无法生成唯一的 session_id")


def ensure_session(session_id: str) -> str:
    """id 合法且存在 → 原样返回；合法但不存在 → 建空壳；不合法 → 抛 ValueError。

    ValueError 由 main.py 转 400，不许在这里抛 HTTPException。
    """
    if not isinstance(session_id, str) or not re.fullmatch(SESSION_ID_RE, session_id):
        raise ValueError("session_id 只允许 [A-Za-z0-9_-]{1,32}")

    now = _now()
    with _conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO sessions (id, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (session_id, _TITLE_EMPTY, now, now),
        )
        conn.commit()
    return session_id


def append(session_id: str, role: str, text: str, kind: str,
           payload: "dict | None" = None) -> None:
    """追加一条消息。

    role: user | assistant
    kind: chat | query | draft
    payload: dict | None，入库前 json.dumps(ensure_ascii=False)
    写失败**不许**把异常抛给调用方（历史写不进去不能影响这一轮回答）。
    """
    try:
        sid = ensure_session(session_id)

        try:
            payload_text = None if payload is None else json.dumps(payload, ensure_ascii=False)
        except (TypeError, ValueError):
            payload_text = None

        now = _now()
        with _conn() as conn:
            conn.execute(
                "INSERT INTO messages (session_id, role, text, kind, payload, at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sid, role, text or "", kind, payload_text, now),
            )
            # 活跃会话排前面（第 16 条按 updated_at 倒序）
            conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, sid),
            )
            # 标题取第一条用户消息前 20 字，空会话保持「新对话」
            if role == "user":
                user_count = conn.execute(
                    "SELECT COUNT(*) AS n FROM messages WHERE session_id = ? AND role = 'user'",
                    (sid,),
                ).fetchone()["n"]
                if user_count == 1:
                    conn.execute(
                        "UPDATE sessions SET title = ? WHERE id = ?",
                        ((text or "")[:_TITLE_LEN] or _TITLE_EMPTY, sid),
                    )
            conn.commit()
    except Exception:
        # 历史写失败绝不影响这一轮回答（降级矩阵：sessions.db 打不开仍 200）
        pass


def context(session_id: str, turns: int = 6) -> list[dict]:
    """取最近 turns 轮，供模型多轮。每项 {"role": str, "text": str}，按时间正序。

    12 条 / 单条 500 字的裁剪在 ai.py 里做，这里不重复裁剪。
    """
    if not isinstance(session_id, str) or not re.fullmatch(SESSION_ID_RE, session_id):
        return []
    try:
        n = max(1, int(turns))
    except (TypeError, ValueError):
        n = 6

    with _conn() as conn:
        # 一轮 = user + assistant 两条，取最近 turns*2 条后反转成时间正序。
        rows = conn.execute(
            "SELECT role, text FROM messages WHERE session_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (session_id, n * 2),
        ).fetchall()
    return [{"role": row["role"], "text": row["text"]} for row in reversed(rows)]


def list_sessions(limit: int = 50) -> list[dict]:
    """第 16 条。limit 夹在 1~200，按 updated_at 倒序，title 空则「新对话」。"""
    try:
        n = int(limit)
    except (TypeError, ValueError):
        n = 50
    n = max(1, min(200, n))

    with _conn() as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.title, s.created_at, s.updated_at,
                   (SELECT COUNT(*) FROM messages m
                    WHERE m.session_id = s.id AND m.role = 'user') AS turns
            FROM sessions s
            ORDER BY s.updated_at DESC, s.rowid DESC
            LIMIT ?
            """,
            (n,),
        ).fetchall()
    return [
        {
            "id": row["id"],
            "title": row["title"] or _TITLE_EMPTY,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "turns": row["turns"],
        }
        for row in rows
    ]


def session_detail(session_id: str) -> dict | None:
    """第 18 条。不存在返回 None（main.py 转 404）。

    payload 反序列化失败按 None 处理，**不许 500**。
    """
    if not isinstance(session_id, str) or not re.fullmatch(SESSION_ID_RE, session_id):
        return None

    with _conn() as conn:
        s = conn.execute(
            "SELECT id, title, created_at, updated_at FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if s is None:
            return None

        rows = conn.execute(
            "SELECT role, text, kind, payload, at FROM messages "
            "WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()

    messages = []
    for row in rows:
        raw = row["payload"]
        payload = None
        if raw is not None:
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError):
                payload = None
        messages.append(
            {
                "role": row["role"],
                "text": row["text"],
                "kind": row["kind"],
                "payload": payload,
                "at": row["at"],
            }
        )

    return {
        "id": s["id"],
        "title": s["title"] or _TITLE_EMPTY,
        "created_at": s["created_at"],
        "updated_at": s["updated_at"],
        "messages": messages,
    }


def delete_session(session_id: str) -> bool:
    """第 19 条。删会话及全部消息，返回是否真删到。绝不触碰 ledger.db。"""
    if not isinstance(session_id, str) or not re.fullmatch(SESSION_ID_RE, session_id):
        return False

    with _conn() as conn:
        try:
            conn.execute("BEGIN")
            conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            conn.commit()
            return cur.rowcount > 0
        except Exception:
            conn.rollback()
            return False
