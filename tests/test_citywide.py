"""0.9.0 시 전체 시험(작은 임시 DB): 시 이름으로 물으면 관광공사 시 값으로 답하고, 이동 건수 구 합계는 결과에 안 나온다.
① 이름 풀기(수원·경기 수원·수원시) ② 날짜별 사람 수가 시 코드 값(구 합 아님) ③ 최근 추정이 나오고 건수 합계는 안 나옴
④ 한 주: 시 사람 수 + 구마다 판정 ⑤ 비교·해마다 ⑥ 흐름·몰린 주·일정·앞날은 구 안내 ⑦ 구 결과에는 시 칸이 안 생김
  python tests/test_citywide.py
"""
import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
tmp = Path(tempfile.mkdtemp()) / "t.db"
con = sqlite3.connect(tmp)
con.execute("CREATE TABLE region_map(sido,sigungu,a,b,reg_pop,datalab,life_pop,commute,foreigners,commute_city)")
G = [("경기도", "수원시 장안구", "41111"), ("경기도", "수원시 권선구", "41113"), ("경기도", "수원시 팔달구", "41115"),
     ("경기도", "수원시 영통구", "41117"), ("강원특별자치도", "화천군", "51790"),
     ("경기도", "성남시 분당구", "41135"), ("경기도", "성남시 수정구", "41131"), ("경기도", "성남시 중원구", "41133")]
con.executemany("INSERT INTO region_map VALUES (?,?,2019011,2026113,?,?,NULL,NULL,NULL,NULL)", [(a, b, c, c) for a, b, c in G])
con.execute("CREATE TABLE datalab_daily(signguCode, touDivCd, day, touNum)")
con.execute("CREATE TABLE holidays(day, name)")
con.execute("CREATE TABLE moves(week, week_order, direction, category, sido, item, sigungu, outside, inside, total)")
import festival  # noqa: E402
LAST, WEEKS_END = dt.date(2026, 11, 8), dt.date(2026, 12, 6)
d, i = dt.date(2024, 1, 1), 0
while d <= LAST:
    wk = 1.3 if d.weekday() >= 5 else 1.0
    for _, _, c in G:
        con.execute("INSERT INTO datalab_daily VALUES (?,2,?,?)", (c, d.isoformat(), 1000 * wk))
    con.execute("INSERT INTO datalab_daily VALUES ('41110',2,?,?)", (d.isoformat(), 3500 * wk))
    con.execute("INSERT INTO datalab_daily VALUES ('41130',2,?,?)", (d.isoformat(), 2500 * wk))
    d += dt.timedelta(days=1)
mon = dt.date(2024, 1, 1)
while mon <= WEEKS_END:
    wo, _ = festival.week_order(mon)
    lab = f"{wo // 1000}.{wo // 10 % 100:02d}.{wo % 10}주차"
    for k, (sd, sg, _) in enumerate(G):
        con.execute("INSERT INTO moves VALUES (?,?,'유입','시군구',?,?,?,?,0,0)", (lab, wo, sd, sg, sg, 7777 + (i * 37 + k * 11) % 90))
    mon += dt.timedelta(days=7)
    i += 1
con.commit()
con.close()
os.environ["NOWCAST_DB"] = str(tmp)
import regionname  # noqa: E402
import server as S  # noqa: E402

db = S.db
txt = lambda r: json.dumps(r, ensure_ascii=False, default=str)
# ①
for a in (("경기도", "수원시"), ("경기도", "수원"), ("경기", "수원시"), ("경기", "수원")):
    r, _ = regionname.fix_args(db, "analyze_period", {"sido": a[0], "sigungu": a[1]})
    assert (r["sido"], r["sigungu"]) == ("경기도", "수원시"), (a, r)
r, _ = regionname.fix_args(db, "compare_regions", {"regions": ["수원", "경기 수원시", "화천"]})
assert r["regions"] == ["경기도 수원시", "경기도 수원시", "강원특별자치도 화천군"], r
assert regionname.resolve(db, "강원특별자치도", "수원시") is None
L = S.list_regions("수원")
assert L[0]["시군구"] == "수원시" and "시 전체" in L[0] and len(L) == 6, L
assert not any("시 전체" in x for x in S.list_regions("장안구"))
# ② 시 값 3,500(구 합은 4,000)
r = S.analyze_period("경기도", "2026-10-05~2026-10-11", "수원시")
assert "error" not in r, r
assert [x["방문자(관광공사, 명)"] for x in r["data"]] == [3500] * 5 + [4550] * 2, r["data"]
assert "시 전체 안내" in r and r["지역"] == "경기도 수원시 전체"
# 날짜별 결과에는 말하는 법이 붙고(시 전체에 '많음' 판정 없음), 한 주·외국인은 겹쳐 세는 까닭만
SAY = "수원시 전체에는 없다"
assert SAY in r["시 전체 안내"], r["시 전체 안내"]
assert SAY not in S.analyze_period("경기도", "2026.10.2주차", "수원시")["시 전체 안내"]
assert SAY not in S.compare_past_years("경기도", "수원시", "2026-10-07")["시 전체 안내"]
# ③
r = S.analyze_period("경기도", "2026-11-16~2026-11-22", "수원시")
est = [x for x in r["data"] if "추정 아래·위(명)" in x]
assert len(est) == 7, r
lo, hi = est[0]["추정 아래·위(명)"]
assert lo < 3500 < hi, est[0]
for big in ("31108", "31,1", "31234"):
    assert big not in txt(r)
# ④
r = S.analyze_period("경기도", "2026.10.2주차", "수원시")
gu = r["구마다 이동 건수 판정(평소 대비)"]
assert [x["구"] for x in gu] == ["권선구", "영통구", "장안구", "팔달구"] and all("판정" in x for x in gu), gu
assert "판정" not in r and len(r["data"]) == 7
# ⑤
r = S.compare_regions("2026-10-05~2026-10-11", ["경기도 수원시", "강원특별자치도 화천군"])
assert r["지역별"][0]["하루 평균 외지인(관광공사, 명)"] == 3800 and "구마다" in r["지역별"][0]["주마다 평소 대비"], r
assert "구 이름으로" in S.compare_regions("2026-10-05~2026-10-11", ["경기도 수원시"], "인근")["error"]
r = S.compare_past_years("경기도", "수원시", "2026-10-07")
assert [x["하루 평균 외지인(관광공사, 명)"] for x in r["비교한 주"]] == [3800] * 3, r
assert S.describe_region("경기도", "수원시")["평소 하루 외지인(관광공사, 최근 1년)"]["평일 하루 평균(명)"] == 3500
# 나뉘기 전 이동 자료가 남은 시(화성시·부천시): 옛 이동 자료로 낸 칸은 빼고 사람 수·인구만. 구 결과는 그대로
keep = S.analysis.series, S._profile, S.analysis.region_table
wks = [{"wo": 202401 * 10 + 1, "dev": 0.05, "final": 0.04, "verdict": "많음", "hol": 0, "suspect": False, "ratio": 2.5}]
S.analysis.series = lambda *a, **k: [("2024.01.1주차", 2024011, 100.0)]
S._profile = lambda *a: {"주민등록인구(명, 공표)": 700000, S.INTENSITY: 0.46}
S.analysis.region_table = lambda db, sido, *sg: {S.analysis.canon(sido, x): {"weeks": wks} for x in sg}
old_cells = ("달마다 평소 대비(%, 주차 이름의 달, 연휴 주 뺌)", "설·추석 주 평소 대비(%)", "평소보다 많았던 때가 되풀이되는지", "읽는 법")
r = S.describe_region("경기도", "수원시")
assert r["지역 성격"] == {"주민등록인구(명, 공표)": 700000} and not any(k in r for k in old_cells), r
assert "구마다 볼 것" in r["시 전체 안내"] and r["평소 하루 외지인(관광공사, 최근 1년)"], r
r = S.describe_region("경기도", "수원시 장안구")
assert r["지역 성격"][S.INTENSITY] == 0.46 and old_cells[0] in r and "읽는 법" in r, r
S.analysis.series, S._profile, S.analysis.region_table = keep
# ⑥
for r in (S.get_trend("경기도", "수원시"), S.find_peak_periods("경기도", "수원시"), S.get_events("경기도", "수원시", "2026-10"),
          S.forecast_period("경기도", "수원시", period="2027-01-12"), S.get_population("경기도", "수원시", "2026-01", "2026-09")):
    assert "수원시 장안구" in r["error"], r
# 0.9.1: 생활인구는 시 전체도 구마다 추정해 더함
keep_city, seen = S.lifepop.estimate_city, []
S.lifepop.estimate_city = lambda db, sido, sg, gus, a, b: seen.append((sg, list(gus), a, b)) or {"지역": sg}
assert "error" not in S.get_population("경기도", "수원시", "2026-09")
assert seen and seen[0][0] == "수원시" and "수원시 장안구" in seen[0][1] and seen[0][2:] == ("202609", "202609"), seen
S.lifepop.estimate_city = keep_city
# ⑦
r = S.analyze_period("경기도", "2026-10-05~2026-10-11", "수원시 장안구")
assert "시 전체" not in txt(r.get("지역")) and "시 전체 안내" not in r and r["data"][0]["방문자(관광공사, 명)"] == 1000
# ⑧ 축제: 시 이름으로 물어도 열린 구로, 구가 해마다 달라도, 구를 모르면 시 전체 사람 수로
kst_today = S.kst.today
S.kst.today = lambda: dt.date(2026, 12, 18)
r = S.check_festival_visitors("경기도", "수원시", "수원재즈페스티벌")
assert r["지역"] == "경기도 수원시 영통구" and r["본 회차"] == "2026-09-19–2026-09-20" and "수원시 전체 하루 평균" in r["시 전체로 보면"], r
r = S.check_festival_visitors("경기도", "수원시 장안구", "수원재즈페스티벌", "2025")
assert r["지역"] == "경기도 수원시 영통구" and r["본 회차"].startswith("2025-09-19"), r
r = S.check_festival_visitors("경기도", "성남시", "성남페스티벌")
assert r["지역"] == "경기도 성남시 전체" and r["본 회차"] == "2026-10-23–2026-10-25" and len(r["날짜별 외지인"]) == 3, r
assert "성남시 전체에는 없다" in r["시 전체 안내"], r
assert "회차별 이동(주된 주, 평소 대비)" not in r and "2025-09-19–2025-09-28" in txt(r)
r = S.check_festival_visitors("경기도", "성남시 중원구", "성남페스티벌", "2025")
assert r["지역"] == "경기도 성남시 전체" and r["본 회차"].startswith("2025-09-19"), r
r = S.forecast_period("경기도", "성남시", "성남페스티벌")
assert r["예측"] == "하지 않음" and "건" not in txt(r["지난 회차"]), r
assert any("영통구" in x for x in S.forecast_period("경기도", "수원시")["이 지역 축제"])
r = S.check_festival_visitors("경기도", "", "수원재즈페스티벌")
assert r["지역"] == "경기도 수원시 영통구", r
assert "error" in S.check_festival_visitors("경기도", "수원시", "없는이름잔치")
# ⑨ 판정 계산에 쓰는 일정(rows)은 그대로
import festival_data as FD  # noqa: E402
assert not any(x.get("city") for x in FD.rows()) and sum(bool(x.get("city")) for x in FD.lookup_rows()) > 200
# ⑩ 한 구에서 같은 축제가 두 갈래로 걸리지 않음(포항불빛 2026이 예전 북구 줄과 이어짐)
assert len({x["fid"] for x in festival.find("경상북도", "포항시 북구", "불빛축제")}) == 1
bad = [(r["sigungu"], r["name"]) for r in festival.FEST if r.get("city") and
       len({x["fid"] for x in festival.find(r["sido"], r["sigungu"], r["name"])}) > 1]
print("  이름이 다른 축제와도 걸리는 것:", sorted(set(bad)))
# 확인 못 한 시 축제는 일정에 '실제와 다를 수 있음'이 붙고, 확인한 회차·예전 축제엔 안 붙음
w = {x["축제"]: x for x in festival.in_week("경기도", "용인시 처인구", dt.date(2026, 10, 5)) + festival.in_week("경기도", "용인시 처인구", dt.date(2026, 10, 12))}
assert "날짜 근거" in w["포은문화제"] and "날짜 근거" not in w["김량장 페스티벌"], w
assert all("날짜 근거" not in x for x in festival.in_week("강원특별자치도", "화천군", dt.date(2026, 1, 12)))
# ⑪ 끄기 스위치(PAUSE_FEATURES=citywide): 시 전체도 시 축제도 사라지고 구 결과는 그대로
os.environ["PAUSE_FEATURES"] = "citywide"
FD._LOOKUP = None
assert S.citywide.get(S.db, "경기도", "수원시") is None and FD.lookup_rows() == FD.rows()
assert "error" in S.get_datalab_daily("경기도", "수원시", "2026-10-01", "2026-10-03", "외지인")
assert "data" in S.get_datalab_daily("경기도", "수원시 영통구", "2026-10-01", "2026-10-03", "외지인")
os.environ.pop("PAUSE_FEATURES")
FD._LOOKUP = None
assert S.citywide.get(S.db, "경기도", "수원시")
S.kst.today = kst_today
print("시 전체 시험 통과")
