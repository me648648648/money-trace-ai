#!/usr/bin/env python3
"""演示数据导入脚本：把 data/sample/示例账单.csv 灌进本地账本库。

用法（在仓库根执行）：
    python tools/seed_demo.py            # 正式导入 data/ledger.db
    python tools/seed_demo.py --dry-run  # 只解析并统计，不写库

设计说明：
1. 只通过 backend.db 的 add_row / set_budget 写库，不在脚本里写 SQL，
   保证「数据层唯一写入口」这条约定不被绕过。
2. CSV 里的日期以 2026-12 为基准月；导入时整体平移到「当前月」，
   这样不管评审哪天执行，「这个月 / 上个月」的查账演示都有数据。
3. 默认不覆盖已有流水：账本里已经有记录就拒绝导入，避免重复灌入。
   需要干净账本时，先删除 data/ledger.db 再跑（服务启动会自动重建空库）。
4. 金额在 CSV 里是「元」，入库前用 Decimal 精确转成整数「分」，
   不走 float，避免 0.1 + 0.2 这类误差。
"""

import argparse
import calendar
import csv
import sys
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

# 仓库根目录：本文件在 tools/ 下，往上一层就是根
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import db  # noqa: E402  （必须在 sys.path 调整之后导入）

# 示例账单可能出现在两个位置：
#   本机仓库：data/sample/示例账单.csv
#   Docker 镜像：/app/sample/示例账单.csv（放在卷外面，才不会被挂载覆盖）
CSV_CANDIDATES = [
    ROOT / "data" / "sample" / "示例账单.csv",
    ROOT / "sample" / "示例账单.csv",
]
BASE_YEAR, BASE_MONTH = 2026, 12
EXPECTED_COLUMNS = ["日期", "类型", "类别", "金额(元)", "商家", "备注"]

# CSV 用的是给人看的中文（与 /api/export 导出的格式一致，可以来回倒），
# 但数据库里的 type 只认英文 expense / income，入库前必须翻译。
TYPE_TO_DB = {"支出": "expense", "收入": "income"}

# 演示用预算：购物故意设低，让「超支提醒」有东西可看
DEMO_BUDGETS = {
    "餐饮": 1200.00,
    "交通": 300.00,
    "购物": 400.00,
    "娱乐": 200.00,
}


def shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    """把年月平移 delta 个月，返回新的 (年, 月)。"""
    total = year * 12 + (month - 1) + delta
    return total // 12, total % 12 + 1


def shift_day(day_text: str, delta_months: int) -> str:
    """把 YYYY-MM-DD 的日期整体平移若干个月，月末不存在的日期夹到当月最后一天。"""
    year, month, day = (int(part) for part in day_text.split("-"))
    new_year, new_month = shift_month(year, month, delta_months)
    last_day = calendar.monthrange(new_year, new_month)[1]
    return f"{new_year:04d}-{new_month:02d}-{min(day, last_day):02d}"


def yuan_to_cents(text: str) -> int:
    """「25.00」→ 2500。用 Decimal 避免浮点误差。"""
    try:
        return int(Decimal(text.strip()) * 100)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"金额格式不对：{text!r}") from exc


def read_csv(path: Path) -> list[dict]:
    """读取并校验 CSV，返回统一格式的行（金额已转成分）。"""
    if not path.exists():
        tried = "、".join(str(p) for p in CSV_CANDIDATES)
        raise SystemExit(f"找不到示例账单：{path}\n已尝试：{tried}")

    # utf-8-sig：兼容带 BOM 的文件（/api/export 导出的 CSV 就带 BOM）
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != EXPECTED_COLUMNS:
            raise SystemExit(
                "CSV 表头不符合要求。\n"
                f"  期望：{','.join(EXPECTED_COLUMNS)}\n"
                f"  实际：{','.join(reader.fieldnames or [])}"
            )
        result = []
        for row in reader:
            label = row["类型"].strip()
            if label not in TYPE_TO_DB:
                raise SystemExit(
                    f"第 {reader.line_num} 行的类型是 {label!r}，只能是「支出」或「收入」"
                )
            result.append(
                {
                    "day": row["日期"].strip(),
                    "type": TYPE_TO_DB[label],
                    "category": row["类别"].strip(),
                    "amount": yuan_to_cents(row["金额(元)"]),
                    "merchant": row["商家"].strip(),
                    "note": row["备注"].strip(),
                }
            )
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description="导入演示账单到本地账本库")
    parser.add_argument("--csv", type=Path, default=None, help="示例账单 CSV 路径（默认自动查找）")
    parser.add_argument("--dry-run", action="store_true", help="只解析统计，不写库")
    args = parser.parse_args()

    csv_path = args.csv or next((p for p in CSV_CANDIDATES if p.exists()), CSV_CANDIDATES[0])
    rows = read_csv(csv_path)
    today = date.today()
    delta_months = (today.year - BASE_YEAR) * 12 + (today.month - BASE_MONTH)

    translated = [dict(row, day=shift_day(row["day"], delta_months)) for row in rows]
    expense = sum(r["amount"] for r in translated if r["type"] == "expense")
    income = sum(r["amount"] for r in translated if r["type"] == "income")

    print(f"读取 {len(translated)} 条；日期基准 {BASE_YEAR}-{BASE_MONTH:02d} → "
          f"平移 {delta_months} 个月（落点 {today:%Y-%m}）")
    print(f"支出合计 {expense / 100:.2f} 元，收入合计 {income / 100:.2f} 元")

    if args.dry_run:
        print("--dry-run：未写入任何数据。")
        return 0

    db.init_db()
    existing = db.count_rows()
    if existing:
        print(f"账本里已有 {existing} 条流水，已停止导入（避免重复）。")
        print("若确认要换成演示数据：先关闭服务，删除 data/ledger.db，再重新执行本脚本。")
        return 1

    for row in translated:
        db.add_row(
            day=row["day"],
            amount=row["amount"],
            type=row["type"],
            category=row["category"],
            merchant=row["merchant"],
            note=row["note"],
        )

    # 预算：当前月和上个月各设一份，方便演示「本月 / 上月对比 + 超支提醒」
    for month in {f"{today:%Y-%m}", f"{shift_month(today.year, today.month, -1)[0]:04d}-"
                                     f"{shift_month(today.year, today.month, -1)[1]:02d}"}:
        for category, yuan in DEMO_BUDGETS.items():
            db.set_budget(month, category, yuan_to_cents(f"{yuan:.2f}"))

    print(f"已写入 {len(translated)} 条流水，{len(DEMO_BUDGETS)} 个类别 × 2 个月的预算。")
    print("下一步：启动服务后打开 http://localhost:8000 查看；或跑 python tools/preflight_check.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
