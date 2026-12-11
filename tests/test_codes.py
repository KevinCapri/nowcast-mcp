"""코드층 C1·C1a·C2(server/codes.py) — 실제 region_map에서 바뀐 곳(부천·화성·군위·인천·광주·전남)과 보통 곳 몇을 넣어 봄."""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import codes  # noqa: E402

F, E = 2019011, 2026105
# sido, sigungu, a, b, reg_pop, datalab, life_pop, commute, foreigners, commute_city
ROWS = [
    ("강원특별자치도", "고성군", F, E, "51820", "51820", "32600", "3240", "AC134", 0),
    ("경상남도", "고성군", F, E, "48820", "48820", "38540", "3834", "AC252", 0),
    ("경기도", "수원시 권선구", F, E, "41113", "41113", None, "3101", "AC104", 1),
    ("경기도", "수원시 장안구", F, E, "41111", "41111", None, "3101", "AC106", 1),
    ("경기도", "부천시", F, 2024014, "41190", "41190", None, "3105", "AC096", 0),
    ("경기도", "부천시 소사구", 2024021, E, "41194", "41194", None, "3105", "AC097", 1),
    ("경기도", "부천시 오정구", 2024021, E, "41196", "41196", None, "3105", "AC098", 1),
    ("경기도", "부천시 원미구", 2024021, E, "41192", "41192", None, "3105", "AC099", 1),
    ("경기도", "화성시", F, 2026015, "41590", "41590", None, "3124", "AC130", 0),
    ("경기도", "화성시 동탄구", 2026021, E, "41597", "41597", None, "3124", None, 1),
    ("경상북도", "군위군", F, 2023065, "27720,47720", "27720", "22520", "3731", "AC04401,AC229", 0),
    ("대구광역시", "군위군", 2023071, E, "27720,47720", "27720", "22520", "3731", "AC04401,AC229", 0),
    ("대구광역시", "중구", F, E, "27110", "27110", None, "2201", "AC052", 0),
    ("인천광역시", "중구", F, 2026064, "28110", "28110", None, "2301", "AC063", 0),
    ("인천광역시", "동구", F, 2026064, "28140", "28140", "23020", "2302", "AC058", 0),
    ("인천광역시", "제물포구", 2026071, E, "28125", "28125", None, None, None, 0),
    ("인천광역시", "영종구", 2026071, E, "28155", "28155", None, None, None, 0),
    ("광주광역시", "광산구", F, 2026064, "12330,29200", "12330,29200", None, "2405", "AC065", 0),
    ("전남광주통합특별시", "광산구", 2026071, E, "12330,29200", "12330,29200", None, "2405", "AC065", 0),
    ("전라남도", "함평군", F, 2026064, "12820,46860", "12820,46860", "36630", "3643", "AC221", 0),
    ("전남광주통합특별시", "함평군", 2026071, E, "12820,46860", "12820,46860", "36630", "3643", "AC221", 0),
    ("세종특별자치시", "세종특별자치시", F, E, "36110", "36110", None, None, "AC082", 0),
]


class CodesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.region, cls.names = codes.build_rows(ROWS)
        cls.by = {}
        for r in cls.region:
            cls.by.setdefault(r[0], []).append(dict(zip(codes.REGION_COLS, r)))
        cls.name = {}
        for n, rid, amb in cls.names:
            cls.name.setdefault(n, set()).add(rid)

    def test_same_id_as_region_code(self):
        # 0.7.6 service.db region_code(=reg_pop 첫 값)와 같은 번호 — 마트 code 칸과 그대로 이어짐
        for sd, sg, *_r in ROWS:
            rp = _r[2]
            self.assertTrue(any(x["sido"] == sd and x["sigungu"] == sg for x in self.by[rp.split(",")[0]]))

    def test_periods_do_not_overlap(self):
        for rid, rows in self.by.items():
            spans = sorted((x["start_week"], x["end_week"], x["level"], x["sido"]) for x in rows)
            for p, q in zip(spans, spans[1:]):
                self.assertLess(p[1], q[0], f"{rid} 기간 겹침 {p} {q}")

    def test_dates_from_lineage(self):
        bucheon = {x["level"]: x for x in self.by["41190"]}
        self.assertEqual(bucheon["시군구"]["end_date"], "2024-01-01")
        self.assertEqual(bucheon["시"]["start_week"], 2024021)
        self.assertEqual(self.by["41194"][0]["start_date"], "2024-01-01")
        gw = {x["sido"]: x for x in self.by["27720"]}
        self.assertEqual(gw["경상북도"]["end_date"], "2023-07-01")
        self.assertEqual(gw["대구광역시"]["start_date"], "2023-07-01")
        gs = {x["sido"]: x for x in self.by["12330"]}
        self.assertEqual(gs["광주광역시"]["end_date"], "2026-07-01")
        self.assertEqual(gs["전남광주통합특별시"]["start_date"], "2026-07-01")
        self.assertEqual(self.by["28125"][0]["start_date"], "2026-07-01")

    def test_levels_and_parents(self):
        suwon = self.by["41110"][0]
        self.assertEqual((suwon["level"], suwon["parent_id"]), ("시", "41000"))
        self.assertEqual(self.by["41113"][0]["parent_id"], "41110")
        self.assertEqual(self.by["12000"][0]["level"], "시도")
        self.assertEqual(self.by["00000"][0]["level"], "전국")
        self.assertEqual(self.by["36110"][0]["parent_id"], "36000")

    def test_names(self):
        self.assertEqual(self.name["권선구"], {"41113"})
        self.assertEqual(self.name["수원 권선구"], {"41113"})
        self.assertEqual(self.name["수원시"], {"41110"})
        self.assertEqual(self.name["고성군"], {"51820", "48820"})
        self.assertEqual(self.name["중구"], {"27110", "28110"})
        self.assertEqual(self.name["광주 광산구"], {"12330"})
        self.assertEqual(self.name["전남광주 광산구"], {"12330"})
        self.assertEqual(self.name["경북 군위군"], {"27720"})
        self.assertEqual(self.name["대구 군위군"], {"27720"})
        self.assertEqual(self.name["세종특별자치시"], {"36110"})
        self.assertEqual(self.by["00000"][0]["sido"], "전국")
        amb = {n for n, _r, a in self.names if a}
        self.assertIn("고성군", amb)
        self.assertNotIn("권선구", amb)

    def test_build_into_db(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE region_map(sido, sigungu, a, b, reg_pop, datalab, life_pop, commute, "
                    "foreigners, commute_city)")
        con.executemany("INSERT INTO region_map VALUES(?,?,?,?,?,?,?,?,?,?)", ROWS)
        n_region, n_names = codes.build(con)
        self.assertEqual(n_region, con.execute("SELECT COUNT(*) FROM c1_region").fetchone()[0])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM c1a_lineage").fetchone()[0],
                         len(codes.load_lineage()))
        self.assertEqual(con.execute("SELECT region_id FROM c2_region_name WHERE name='함평군'").fetchone()[0], "12820")



class CalendarTest(unittest.TestCase):
    def test_week_rule_same_as_pipeline(self):
        import datetime as dt
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
        from common import week_label
        d = dt.date(2019, 1, 1)
        while d <= dt.date(2027, 12, 31):
            self.assertEqual(codes.week_order(d), week_label(d)[1], d)
            d += dt.timedelta(days=1)

    def test_long_holiday(self):
        import datetime as dt
        hol = [("2025-10-03", "개천절"), ("2025-10-05", "추석"), ("2025-10-06", "추석"), ("2025-10-07", "추석"),
               ("2025-10-08", "대체공휴일"), ("2025-10-09", "한글날"), ("2025-12-25", "기독탄신일")]
        cal = {r[0]: r for r in codes.calendar_rows(hol, dt.date(2025, 9, 29), dt.date(2025, 12, 31))}
        self.assertTrue(cal["2025-10-03"][7] and cal["2025-10-09"][7])      # 10-03~10-09 이레 연휴
        self.assertEqual(cal["2025-10-10"][7], "")
        self.assertEqual(cal["2025-10-02"][7], "")
        self.assertEqual(cal["2025-12-25"][7], "")                          # 목요일 하루는 연휴 아님
        self.assertEqual(cal["2025-10-06"][5], "추석")
        self.assertEqual(cal["2025-10-06"][2], 202510)



class SourceTest(unittest.TestCase):
    def test_rows_and_notes(self):
        import json
        st = [("나우캐스트 인구이동(유입)", "주 단위", "2026.11.4주차", "2026-12-10T21:20:34+09:00", 0),
              ("새 자료(설명 없음)", "월", "202611", "2026-12-01", 1)]
        manual = json.loads(codes.MANUAL_JSON.read_text(encoding="utf-8"))
        rows = codes.source_rows(st, {"나우캐스트 인구이동(유입)": "2026.11.4주차"}, codes.load_notes(), manual)
        d = {r[0]: dict(zip(codes.SOURCE_COLS, r)) for r in rows}
        self.assertIn("군위", d["나우캐스트 인구이동(유입)"]["breaks"])
        self.assertEqual(d["새 자료(설명 없음)"]["last_failed"], 1)
        self.assertEqual(d["새 자료(설명 없음)"]["region_level"], "")
        self.assertEqual(sum(1 for r in rows if r[1] == "손"), len(manual))
        self.assertTrue(all(r[1] in ("자동", "손") for r in rows))


if __name__ == "__main__":
    unittest.main()
