"""解析层回归：16 条解析验收用例（原 B 返工单第 7 节）。

today 固定 2026-11-17（周二），换日期等于换基准，别改。
"""

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.parser import parse_question, parse_text  # noqa: E402

TODAY = date(2026, 11, 17)


class ParseTextCases(unittest.TestCase):
    """parse_text：一句话 → 一笔流水。"""

    def test_case_01_explicit_date_not_eaten_by_amount(self):
        r = parse_text("2026-11-13 打车 30", today=TODAY)
        self.assertEqual(r["day"], "2026-11-13", r)
        self.assertEqual(r["amount"], 3000, r)
        self.assertEqual(r["category"], "交通", r)

    def test_case_02_month_day(self):
        r = parse_text("11月13日 吃饭 30块", today=TODAY)
        self.assertEqual(r["day"], "2026-11-13", r)
        self.assertEqual(r["amount"], 3000, r)
        self.assertEqual(r["category"], "餐饮", r)

    def test_case_03_lone_chinese_one_is_not_money(self):
        r = parse_text("买了一本书", today=TODAY)
        self.assertIsNone(r["amount"], r)  # 不许是 100
        self.assertIn(r["category"], ("学习教育", "其他"), r)

    def test_case_04_ambiguous_sentence_is_not_forced(self):
        r = parse_text("打车去吃饭 50", today=TODAY)
        self.assertIn(r["category"], ("餐饮", "其他"), r)

    def test_case_05_milk_tea_is_food(self):
        r = parse_text("买了一杯奶茶 18", today=TODAY)
        self.assertEqual(r["category"], "餐饮", r)
        self.assertEqual(r["amount"], 1800, r)

    def test_case_09_chinese_number_with_unit(self):
        r = parse_text("二十块买菜", today=TODAY)
        self.assertEqual(r["amount"], 2000, r)

        # 口语里经常不带「块/元」：午饭二十五、打车十二。
        r = parse_text("午饭二十五，打车十二", today=TODAY)
        self.assertEqual(r["amount"], 2500, r)
        self.assertTrue(r["understood"]["amount"], r)
        # 量词/日期后面的中文数字不是钱
        self.assertIsNone(parse_text("三十个苹果", today=TODAY)["amount"])
        self.assertIsNone(parse_text("十二月份房租", today=TODAY)["amount"])
        self.assertIsNone(parse_text("二十分钟地铁", today=TODAY)["amount"])

    def test_case_10_yesterday_and_understood_flags(self):
        r = parse_text("昨天打车 23 块", today=TODAY)
        self.assertEqual(r["day"], "2026-11-16", r)
        self.assertEqual(r["amount"], 2300, r)
        self.assertEqual(r["category"], "交通", r)
        self.assertTrue(r["understood"]["day"], r)
        self.assertTrue(r["understood"]["amount"], r)
        self.assertTrue(r["understood"]["category"], r)
        self.assertFalse(r["understood"]["type"], r)   # 没说收支，type 是默认值
        self.assertFalse(r["understood"]["merchant"], r)

    def test_case_11_decimal_amount_and_merchant(self):
        r = parse_text("前天麦当劳 35.5", today=TODAY)
        self.assertEqual(r["day"], "2026-11-15", r)
        self.assertEqual(r["amount"], 3550, r)  # 整数分，不许 3549
        self.assertEqual(r["category"], "餐饮", r)
        self.assertEqual(r["merchant"], "麦当劳", r)
        self.assertTrue(r["understood"]["merchant"], r)

    def test_case_12_today_bus(self):
        r = parse_text("今天公交 2", today=TODAY)
        self.assertEqual(r["day"], "2026-11-17", r)
        self.assertEqual(r["amount"], 200, r)

    def test_case_15_big_day_before_yesterday(self):
        r = parse_text("大前天 打车 20", today=TODAY)
        self.assertEqual(r["day"], "2026-11-14", r)  # 「大前天」先于「前天」判断
        self.assertEqual(r["amount"], 2000, r)
        self.assertEqual(r["category"], "交通", r)

    def test_case_16_income_not_hardcoded_expense(self):
        r = parse_text("工资到账 8000", today=TODAY)
        self.assertEqual(r["type"], "income", r)
        self.assertEqual(r["category"], "收入", r)
        self.assertEqual(r["amount"], 800000, r)
        self.assertTrue(r["understood"]["type"], r)

    def test_case_17_lunch_word(self):
        r = parse_text("午饭 25", today=TODAY)
        self.assertEqual(r["category"], "餐饮", r)
        self.assertEqual(r["amount"], 2500, r)

    def test_case_18_breakfast_word(self):
        r = parse_text("早饭 8", today=TODAY)
        self.assertEqual(r["category"], "餐饮", r)
        self.assertEqual(r["amount"], 800, r)

    def test_case_19_noon_meal_word(self):
        r = parse_text("中饭 30", today=TODAY)
        self.assertEqual(r["category"], "餐饮", r)
        self.assertEqual(r["amount"], 3000, r)

    def test_case_20_dinner_word(self):
        r = parse_text("晚饭 45", today=TODAY)
        self.assertEqual(r["category"], "餐饮", r)
        self.assertEqual(r["amount"], 4500, r)

    def test_shape_required_keys(self):
        r = parse_text("午饭 25", today=TODAY)
        for key in ("day", "amount", "type", "category", "merchant"):
            self.assertIn(key, r)
        self.assertEqual(
            set(r["understood"]),
            {"day", "amount", "type", "category", "merchant"},
        )
        self.assertIsInstance(r["merchant"], str)  # 认不出是空串，不是 None
        self.assertIsInstance(r["amount"], int)

    def test_arabic_month_is_not_amount(self):
        # 「11月份」的 11 是月份，不是 11 元（中文「十二月份」已有用例覆盖）
        r = parse_text("11月份花了多少钱", today=TODAY)
        self.assertIsNone(r["amount"], r)
        self.assertFalse(r["understood"]["amount"], r)

        r = parse_text("11月份房租 3000", today=TODAY)
        self.assertEqual(r["amount"], 300000, r)

        r = parse_text("十一月房租 3000", today=TODAY)
        self.assertEqual(r["amount"], 300000, r)


class ParseQuestionCases(unittest.TestCase):
    """parse_question：一句话 → 查询条件。"""

    def test_absolute_month(self):
        r = parse_question("11月份花了多少钱", today=TODAY)
        self.assertEqual(r["from"], "2026-11-01", r)
        self.assertEqual(r["to"], "2026-11-30", r)
        self.assertTrue(r["understood"]["from"], r)

        r = parse_question("2025年12月消费多少", today=TODAY)
        self.assertEqual(r["from"], "2025-12-01", r)
        self.assertEqual(r["to"], "2025-12-31", r)
        self.assertTrue(r["understood"]["from"], r)

        # 中文数字月份：十一月 / 十二月份
        r = parse_question("十一月花了多少钱", today=TODAY)
        self.assertEqual(r["from"], "2026-11-01", r)
        self.assertEqual(r["to"], "2026-11-30", r)
        self.assertTrue(r["understood"]["from"], r)

        r = parse_question("十二月份花了多少", today=TODAY)
        self.assertEqual(r["from"], "2026-12-01", r)
        self.assertEqual(r["to"], "2026-12-31", r)

    def test_case_06_last_month_is_natural_month(self):
        r = parse_question("上个月吃饭花了多少", today=TODAY)
        self.assertEqual(r["from"], "2026-10-01", r)
        self.assertEqual(r["to"], "2026-10-31", r)
        self.assertEqual(r["category"], "餐饮", r)

    def test_case_07_recent_30_days(self):
        r = parse_question("最近30天消费多少", today=TODAY)
        self.assertEqual(r["from"], "2026-10-19", r)
        self.assertEqual(r["to"], "2026-11-17", r)
        self.assertIsNone(r["category"], r)

    def test_case_08_ranking(self):
        r = parse_question("哪个分类花得最多", today=TODAY)
        self.assertEqual(r["from"], "2026-11-01", r)
        self.assertEqual(r["to"], "2026-11-30", r)
        self.assertEqual(r["metric"], "ranking", r)

    def test_case_13_this_week_natural_week(self):
        r = parse_question("本周吃饭花了多少", today=TODAY)
        self.assertEqual(r["from"], "2026-11-16", r)
        self.assertEqual(r["to"], "2026-11-17", r)
        self.assertEqual(r["category"], "餐饮", r)
        self.assertEqual(r["metric"], "sum", r)

    def test_case_14_last_week_count(self):
        r = parse_question("上周打车多少笔", today=TODAY)
        self.assertEqual(r["from"], "2026-11-09", r)
        self.assertEqual(r["to"], "2026-11-15", r)
        self.assertEqual(r["category"], "交通", r)
        self.assertEqual(r["metric"], "count", r)

    def test_default_range_is_this_month(self):
        r = parse_question("吃饭花了多少", today=TODAY)
        self.assertEqual(r["from"], "2026-11-01", r)
        self.assertEqual(r["to"], "2026-11-30", r)
        self.assertEqual(r["type"], "expense", r)
        self.assertEqual(r["metric"], "sum", r)

    def test_shape_required_keys(self):
        r = parse_question("上个月吃饭花了多少", today=TODAY)
        for key in ("from", "to", "category", "type", "metric"):
            self.assertIn(key, r)
        self.assertEqual(
            set(r["understood"]),
            {"from", "to", "category", "type", "metric"},
        )
        self.assertIn(r["metric"], ("sum", "count", "ranking"))


if __name__ == "__main__":
    unittest.main()
