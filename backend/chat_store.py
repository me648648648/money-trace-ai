"""会话历史持久化 —— 归属 C。

⚠️ 骨架：只有签名与契约引用，函数体全部待实现。
   动笔前先读 contract.py「v5 · 九」第 5 节（8 个函数 + 两表）与第 17~19 条。

硬性约束（违反即打回）：
  1. 只碰 data/sessions.db；读写 ledger.db 一个字节都算违约。
  2. 全项目第二个允许写 SQL 的文件（第一个是 db.py），SQL 只准出现在本文件里。
  3. 不许出现在 /api/export、data/backup、/api/meta 里。
  4. 任何函数都不许 import db / parser / ai。
"""

from __future__ import annotations

#: 会话库路径，固定为 data/sessions.db，与账本物理隔离。
DB_PATH = None  # TODO(C): Path(...) / "data" / "sessions.db"

#: session_id 合法格式，契约钉死，不许放宽成一个字符都不许改。
SESSION_ID_RE = r"^[A-Za-z0-9_-]{1,32}$"


def init_sessions() -> None:
    """建表，幂等（CREATE TABLE IF NOT EXISTS），启动时由 main.py 调一次。

    两表字段（照抄契约，别自己加列）：
      sessions(id, title, created_at, updated_at)
      messages(id, session_id, role, text, kind, payload, at)
    data/ 目录不存在时要自己建。
    """
    raise NotImplementedError("TODO(C)")


def new_session() -> str:
    """新建空会话，返回 12 位十六进制 id。不写任何 message，不碰 ledger.db。"""
    raise NotImplementedError("TODO(C)")


def ensure_session(session_id: str) -> str:
    """id 合法且存在 → 原样返回；合法但不存在 → 建空壳；不合法 → 抛 ValueError。

    ValueError 由 main.py 转 400，不许在这里抛 HTTPException。
    """
    raise NotImplementedError("TODO(C)")


def append(session_id: str, role: str, text: str, kind: str,
           payload: "dict | None" = None) -> None:
    """追加一条消息。

    role: user | assistant
    kind: chat | query | draft
    payload: dict | None，入库前 json.dumps(ensure_ascii=False)
    写失败**不许**把异常抛给调用方（历史写不进去不能影响这一轮回答）。
    """
    raise NotImplementedError("TODO(C)")


def context(session_id: str, turns: int = 6) -> list[dict]:
    """取最近 turns 轮，供模型多轮。每项 {"role": str, "text": str}，按时间正序。

    12 条 / 单条 500 字的裁剪在 ai.py 里做，这里不重复裁剪。
    """
    raise NotImplementedError("TODO(C)")


def list_sessions(limit: int = 50) -> list[dict]:
    """第 16 条。limit 夹在 1~200，按 updated_at 倒序，title 空则「新对话」。"""
    raise NotImplementedError("TODO(C)")


def session_detail(session_id: str) -> dict | None:
    """第 18 条。不存在返回 None（main.py 转 404）。

    payload 反序列化失败按 None 处理，**不许 500**。
    """
    raise NotImplementedError("TODO(C)")


def delete_session(session_id: str) -> bool:
    """第 19 条。删会话及全部消息，返回是否真删到。绝不触碰 ledger.db。"""
    raise NotImplementedError("TODO(C)")
