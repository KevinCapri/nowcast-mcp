"""공통 '기간' 입력(server/period.py) — 날짜·주차·달·명절·공휴일·계절 이름."""
import datetime as dt
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import period  # noqa: E402

HOL = [("2025-01-28", "설날"), ("2025-01-29", "설날"), ("2025-01-30", "설날"),
       ("2025-10-03", "개천절"), ("2025-10-05", "추석"), ("2025-10-06", "추석"), ("2025-10-07", "추석"),
       ("2025-10-08", "대체공휴일"), ("2025-10-09", "한글날"), ("2025-08-15", "광복절"),
       ("2026-02-16", "설날"), ("2026-02-17", "설날"), ("2026-02-18", "설날"), ("2027-02-09", "대체공휴일(설날)")]
TODAY = dt.date(2026, 12, 11)


class PeriodTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = sqlite3.connect(":memory:")
        cls.db.execute("CREATE TABLE holidays(day, name)")
        cls.db.executemany("INSERT INTO holidays VALUES(?,?)", HOL)
        period._cache.update(key=None, cal=None)

    def r(self, text):
        return period.resolve(text, self.db, TODAY)

    def test_week(self):
        p = self.r("2025.10.1주차")
        self.assertEqual((p["종류"], str(p["시작"]), str(p["끝"]), p["주차"]), ("주", "2025-09-29", "2025-10-05", [2025101]))
        self.assertEqual(period.main_week(p), 2025101)

    def test_day_range_month(self):
        self.assertEqual(self.r("2025-10-03")["주차"], [2025101])
        self.assertEqual(self.r("2025년 10월 3일")["주차"], [2025101])
        self.assertEqual(self.r("2025-10-03~2025-10-09")["주차"], [2025101, 2025102])
        m = self.r("2025-10")
        self.assertEqual((str(m["시작"]), str(m["끝"])), ("2025-10-01", "2025-10-31"))
        self.assertIsNone(period.main_week(m))

    def test_lunar(self):
        p = self.r("2025 추석")
        self.assertEqual((p["종류"], str(p["시작"]), str(p["끝"]), str(p["기준일"])),
                         ("명절", "2025-10-03", "2025-10-09", "2025-10-06"))
        self.assertEqual(self.r("작년 설")["이름"], "2025 설 연휴")
        self.assertEqual(self.r("설 연휴")["이름"], "2026 설 연휴")      # 해가 없으면 오늘까지 가장 가까운 해
        self.assertIn("error", self.r("2027 설"))                      # 대체공휴일(설날)은 설날로 안 셈

    def test_holiday_season(self):
        self.assertEqual(period.main_week(self.r("광복절")), 2025082)
        self.assertEqual(str(self.r("2025 단풍철")["시작"]), "2025-10-10")
        self.assertEqual(str(self.r("휴가철")["시작"]), "2026-07-21")
        self.assertEqual(str(self.r("겨울")["끝"]), "2027-02-28")

    def test_relative_and_bad(self):
        self.assertEqual(str(self.r("지난주")["시작"]), "2026-11-30")
        self.assertEqual(self.r("지난달")["이름"], "2026-11")
        self.assertIn("error", self.r("엉터리"))
        self.assertIn("error", self.r(""))


if __name__ == "__main__":
    unittest.main()
