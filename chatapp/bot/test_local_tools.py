"""本地 P0/P1 工具处理器测试：农历/时区/黄历/AA。"""

from datetime import datetime
from datetime import timezone as dt_timezone
from unittest.mock import patch

from django.test import TestCase

from .agent.tools import handlers as h
from .agent.tools.registry import ToolError


class LocalHandlerTests(TestCase):
    """纯函数输出与意图识别的关键边界。"""

    def test_world_time_known_zone(self):
        """纽约与上海时区、偏移与工作日输出正确。"""
        with patch("bot.agent.tools.handlers.world_time._now") as clock:
            clock.return_value = datetime(2026, 12, 28, 0, 0, tzinfo=dt_timezone.utc)
            out = h.get("world_time").executor({"timezone": "America/New_York"})
        self.assertEqual(out["timezone"], "America/New_York")
        self.assertIn("2026-12-27", out["local_time"])
        self.assertEqual(out["utc_offset"], "-05:00")
        self.assertEqual(out["weekday"], 7)

    def test_world_time_intent_and_invalid_zone(self):
        """城市别名意图识别；非法时区与无关原话被拒绝。"""
        intent = h.get("world_time").intent
        self.assertEqual(intent("纽约现在几点", {"timezone": "America/New_York"}), "")
        self.assertEqual(intent("今天天气怎么样", {"timezone": "America/New_York"}),
                         "intent_mismatch")
        with self.assertRaises(ToolError):
            h.get("world_time").executor({"timezone": "Not/A_Zone"})

    def test_bill_split_rounding(self):
        """AA 分摊保留两位小数并回显输入。"""
        out = h.get("bill_split").executor({"total": 100, "people": 3})
        self.assertEqual(out["total"], 100)
        self.assertEqual(out["people"], 3)
        self.assertEqual(out["per_person"], 33.33)
        with_tip = h.get("bill_split").executor({"total": 200, "people": 2, "tip_percent": 10})
        self.assertEqual(with_tip["total_with_tip"], 220.0)
        self.assertEqual(with_tip["per_person"], 110.0)
        self.assertEqual(with_tip["tip_percent"], 10.0)

    def test_bill_split_invalid_values(self):
        """人数越界或金额非法时拒绝。"""
        for arguments in ({"total": 0, "people": 2}, {"total": 100, "people": 1},
                          {"total": 100, "people": 21}, {"total": 100, "people": 2,
                                                         "tip_percent": 51}):
            with self.subTest(arguments=arguments), self.assertRaises(ToolError):
                h.get("bill_split").executor(arguments)

    def test_bill_split_intent_negative(self):
        """没有分摊问法、金额或人数时 intent 拒绝。"""
        intent = h.get("bill_split").intent
        self.assertEqual(intent("今天心情不好", {"total": 100, "people": 2}), "intent_mismatch")
        self.assertEqual(intent("100元两个人AA怎么分", {"total": 100, "people": 2}), "")

    def test_lunar_known_dates(self):
        """2027 年七夕为公历 2027-08-08；春节 2027-02-06。"""
        ex = h.get("lunar_calendar").executor
        self.assertEqual(ex({"mode": "festival_lookup", "festival": "七夕", "year": 2027})["solar_date"], "2027-08-08")
        self.assertEqual(ex({"mode": "festival_lookup", "festival": "春节", "year": 2027})["solar_date"], "2027-02-06")
        out = ex({"mode": "solar_to_lunar", "date": "2027-08-08"})
        self.assertEqual((out["lunar_month"], out["lunar_day"]), (7, 7))

    def test_lunar_to_solar_and_leap_month(self):
        """农历转公历、闰月往返与不存在的闰月拒绝。"""
        ex = h.get("lunar_calendar").executor
        out = ex({"mode": "lunar_to_solar", "lunar_year": 2027, "lunar_month": 7,
                  "lunar_day": 7, "is_leap_month": False})
        self.assertEqual(out["solar_date"], "2027-08-08")
        leap = ex({"mode": "lunar_to_solar", "lunar_year": 2023, "lunar_month": 2,
                   "lunar_day": 1, "is_leap_month": True})
        self.assertEqual(leap["solar_date"], "2023-03-22")
        with self.assertRaises(ToolError):
            ex({"mode": "lunar_to_solar", "lunar_year": 2027, "lunar_month": 7,
                "lunar_day": 1, "is_leap_month": True})

    def test_lunar_boundaries_and_normalize(self):
        """1900/2100 边界与 normalize 必填字段组合校验。"""
        ex = h.get("lunar_calendar").executor
        self.assertEqual(ex({"mode": "solar_to_lunar", "date": "1900-01-01"})["lunar_year"], 1899)
        self.assertTrue(ex({"mode": "solar_to_lunar", "date": "2100-12-31"})["lunar_text"])
        with self.assertRaises(ToolError):
            ex({"mode": "solar_to_lunar", "date": "1899-12-31"})
        with self.assertRaises(ToolError):
            h.get("lunar_calendar").normalize({"mode": "festival_lookup", "festival": "春节"}, "")
        normalized = h.get("lunar_calendar").normalize(
            {"mode": "festival_lookup", "festival": "春节", "year": 2027, "extra": 1}, "")
        self.assertNotIn("extra", normalized)

    def test_almanac_output_bounded(self):
        """黄历输出含回显日期、农历文本与受限长度的宜/忌列表。"""
        out = h.get("almanac_lookup").executor({"date": "2026-12-28"})
        self.assertEqual(out["date"], "2026-12-28")
        self.assertTrue(out["lunar_date"])
        self.assertLessEqual(len(out["yi"]), 6)
        self.assertLessEqual(len(out["ji"]), 6)
        self.assertTrue(out["chong_sha"])
        self.assertEqual(h.get("almanac_lookup").intent("今天黄历宜什么", {}), "")
        self.assertEqual(h.get("almanac_lookup").intent("今天天气怎么样", {}), "intent_mismatch")
