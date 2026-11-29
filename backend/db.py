"""C 负责：数据层，全项目唯一写 SQL 的地方。"""

import sqlite3
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime

# 数据库文件路径
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ledger.db"

# ==========================================
# 版本化迁移配置 (v4 补丁)
# 格式: (版本号, 版本名称, [要执行的 SQL 语句列表])
# ==========================================
MIGRATIONS = [
    (
        1,
        "baseline",
        [
            """
            CREATE TABLE IF NOT EXISTS transactions (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                day      TEXT    NOT NULL,
                amount   INTEGER NOT NULL,
                type     TEXT    NOT NULL,
                category TEXT    NOT NULL,
                merchant TEXT    NOT NULL DEFAULT '',
                note     TEXT    NOT NULL DEFAULT ''
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS budgets (
                month    TEXT    NOT NULL,
                category TEXT    NOT NULL,
                amount   INTEGER NOT NULL,
                PRIMARY KEY (month, category)
            )
            """
        ]
    )
]


@contextmanager
def _conn():
    """上下文管理器：自动处理数据库连接与关闭"""
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _backup_db() -> None:
    """内部辅助函数：迁移前自动备份数据库 (带微秒防重名)"""
    if DB_PATH.exists() and DB_PATH.stat().st_size > 0:
        backup_dir = DB_PATH.parent / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        
        # 加上 %f 微秒，防止同一秒内多次调用导致文件覆盖
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup_path = backup_dir / f"ledger-{timestamp}.db"
        
        src_conn = sqlite3.connect(DB_PATH)
        dst_conn = sqlite3.connect(backup_path)
        try:
            src_conn.backup(dst_conn)
        finally:
            src_conn.close()
            dst_conn.close()


def migrate() -> None:
    """
    v4 核心：执行版本化迁移。
    只做加法，永不删库，带病启动比启动失败更危险。
    """
    with _conn() as conn:
        # 获取当前数据库的版本号
        current_version = conn.execute("PRAGMA user_version").fetchone()[0]
        
        # 过滤出需要执行的迁移
        pending = [m for m in MIGRATIONS if m[0] > current_version]
        
        # 如果没有需要迁移的内容，直接返回，不备份
        if not pending:
            return

        # 只有真正需要迁移时，才进行备份
        _backup_db()

        # 开启事务：任何一步失败都回滚并抛出异常
        try:
            conn.execute("BEGIN")
            for version, name, statements in pending:
                for stmt in statements:
                    conn.execute(stmt)
                # 执行成功后，更新数据库版本号
                conn.execute(f"PRAGMA user_version = {version}")
            conn.commit()
        except Exception as e:
            conn.rollback()
            # 加上 from e 保留原始报错堆栈
            raise RuntimeError(f"数据库迁移失败 (当前版本 {current_version}): {e}") from e


def init_db() -> None:
    """建表，重复调用不报错。改为调用 migrate()。"""
    migrate()


def add_row(day, amount, type, category, merchant, note) -> int:
    """新增一条记录，返回新记录的 id。"""
    if not isinstance(amount, int):
        raise ValueError("金额必须是整数分")

    # 恢复 None 兜底，避免上游传 None 导致 IntegrityError
    merchant = merchant or ""
    note = note or ""

    with _conn() as conn:
        cur = conn.execute(
            """INSERT INTO transactions (day, amount, type, category, merchant, note)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (day, amount, type, category, merchant, note),
        )
        conn.commit()
        return cur.lastrowid

# ... 后面 12 个函数保持原样不变（list_rows, count_rows 等） ...
def _build_where(month=None, category=None, type=None, q=None) -> tuple[str, list]:
    conditions = []
    params = []
    if month:
        conditions.append("day LIKE ?")
        params.append(f"{month}-%")
    if category:
        conditions.append("category = ?")
        params.append(category)
    if type:
        conditions.append("type = ?")
        params.append(type)
    if q:
        conditions.append("(merchant LIKE ? OR note LIKE ?)")
        params.append(f"%{q}%")
        params.append(f"%{q}%")
    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    return where_clause, params

def list_rows(limit=20, offset=0, month=None, category=None, type=None, q=None) -> list[dict]:
    where_clause, params = _build_where(month, category, type, q)
    sql = f"""
        SELECT id, day, amount, type, category, merchant, note 
        FROM transactions 
        {where_clause} 
        ORDER BY day DESC, id DESC 
        LIMIT ? OFFSET ?
    """
    params.extend([int(limit), int(offset)])
    with _conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

def count_rows(month=None, category=None, type=None, q=None) -> int:
    where_clause, params = _build_where(month, category, type, q)
    sql = f"SELECT COUNT(*) AS count FROM transactions {where_clause}"
    with _conn() as conn:
        row = conn.execute(sql, params).fetchone()
        return row["count"]

def delete_row(tx_id) -> int:
    try:
        tx_id = int(tx_id)
    except (ValueError, TypeError):
        raise ValueError("无效的记录 ID")
    with _conn() as conn:
        cur = conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
        conn.commit()
        return cur.rowcount

def category_totals(month=None, type="expense") -> dict:
    conditions = ["type = ?"]
    params = [type]
    if month:
        conditions.append("day LIKE ?")
        params.append(f"{month}-%")
    where_clause = f"WHERE {' AND '.join(conditions)}"
    with _conn() as conn:
        rows = conn.execute(f"""
            SELECT category, SUM(amount) AS total
            FROM transactions
            {where_clause}
            GROUP BY category
        """, params).fetchall()
        return {row["category"]: row["total"] for row in rows}

def month_summary(month) -> tuple:
    with _conn() as conn:
        row = conn.execute("""
            SELECT 
                COALESCE(SUM(CASE WHEN type = 'expense' THEN amount END), 0) AS expense,
                COALESCE(SUM(CASE WHEN type = 'income' THEN amount END), 0)  AS income,
                COUNT(*) AS count
            FROM transactions
            WHERE day LIKE ?
        """, (f"{month}-%",)).fetchone()
        return (row["expense"], row["income"], row["count"])

def daily_totals(month, type="expense") -> list:
    with _conn() as conn:
        rows = conn.execute("""
            SELECT day, SUM(amount) AS total
            FROM transactions
            WHERE day LIKE ? AND type = ?
            GROUP BY day
            ORDER BY day ASC
        """, (f"{month}-%", type)).fetchall()
        return [(row["day"], row["total"]) for row in rows]

def query_sum(day_from, day_to, category=None, type=None) -> tuple:
    sql = "SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS count FROM transactions WHERE day BETWEEN ? AND ?"
    params = [day_from, day_to]
    if category:
        sql += " AND category = ?"
        params.append(category)
    if type:
        sql += " AND type = ?"
        params.append(type)
    with _conn() as conn:
        row = conn.execute(sql, params).fetchone()
        return (row["total"], row["count"])

def query_ranking(day_from, day_to, limit=5, type="expense") -> list:
    with _conn() as conn:
        rows = conn.execute("""
            SELECT category, SUM(amount) AS total
            FROM transactions
            WHERE day BETWEEN ? AND ? AND type = ?
            GROUP BY category
            ORDER BY total DESC
            LIMIT ?
        """, (day_from, day_to, type, int(limit))).fetchall()
        return [(row["category"], row["total"]) for row in rows]

def get_budget(month, category) -> int | None:
    with _conn() as conn:
        row = conn.execute(
            "SELECT amount FROM budgets WHERE month = ? AND category = ?",
            (month, category)
        ).fetchone()
        return None if row is None else row["amount"]

def set_budget(month, category, amount) -> None:
    if not isinstance(amount, int):
        raise ValueError("金额必须是整数分")
    with _conn() as conn:
        conn.execute(
            """
            INSERT INTO budgets (month, category, amount)
            VALUES (?, ?, ?) ON CONFLICT(month, category) DO
            UPDATE SET amount = excluded.amount
            """,
            (month, category, amount),
        )
        conn.commit()

def list_budgets(month) -> list[dict]:
    with _conn() as conn:
        rows = conn.execute(
            "SELECT month, category, amount FROM budgets WHERE month = ? ORDER BY category",
            (month,)
        ).fetchall()
        return [dict(r) for r in rows]
