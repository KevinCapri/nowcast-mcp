"""속도 고침이 값을 바꾸지 않는지(0.8.x): ① 지역 하나만 읽은 판정 표 = 전국 표의 그 지역 ② 관광지 방문객 = 시도 전체를 읽고 거른 것
③ 받기 뒤 다시 계산 건너뛰기는 '마트 없음 + 방금 다 계산함 + 들어온 자료 없음'일 때만. 지어낸 값으로만 본다."""
import os
import random
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "tests")]
tmp = tempfile.mkdtemp()
os.environ.update(NOWCAST_DB=f"{tmp}/small.db", SERVICE_LOCAL_DIR=f"{tmp}/none")
import small_db  # noqa: E402
small_db.build(Path(tmp) / "small.db")
import analysis  # noqa: E402
import mart  # noqa: E402
import tourism  # noqa: E402
import web  # noqa: E402

# ① 마트 흉내: M1·지역 코드표만 있는 작은 파일
rnd = random.Random(7)
con = sqlite3.connect(":memory:", check_same_thread=False)
con.execute("CREATE TABLE region_code(sido, sigungu, code)")
con.execute("CREATE TABLE m1_week(code, sido, sigungu, wo, judged, ratio, verdict, dev, final, s, method, v, hol, com, hol_adj, suspect)")
REG = [("강원특별자치도", "화천군", "a"), ("광주광역시", "북구", "b"), ("전남광주통합특별시", "북구", "b"), ("전라남도", "함평군", "c"),
       ("전남광주통합특별시", "함평군", "c"), ("경상북도", "군위군", "d"), ("대구광역시", "군위군", "d"), ("서울특별시", "중구", "e"),
       ("부산광역시", "중구", "f"), ("경기도", "새로생긴구", None)]
for sd, sg, c in REG:
    con.execute("INSERT INTO region_code VALUES(?,?,?)", (sd, sg, c))
for i in range(60):
    for sd, sg, c in REG:
        wo = (2022000 if i < 5 else 2024000) + (i % 12 + 1) * 10 + i % 4 + 1
        con.execute("INSERT INTO m1_week VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (c, sd, sg, wo, int(i % 9 > 0), None if i % 13 == 0 else rnd.gauss(0, 2), "판정 보류(자료 확인)" if i % 11 == 0 else "많음",
                     rnd.gauss(0, 9), rnd.gauss(0, 9), 3.1, "보정", 1000 + i, '["설", 2]' if i % 7 == 0 else None, 0.5, None, i % 2))
calls = []


def q(sql, args=()):
    calls.append(sql)
    return con.execute(sql, args).fetchall()


keep = mart.ident, mart.q
mart.ident, mart.q = (lambda: ("시험", 1)), q
for sd, sg, c in REG:
    analysis._period.pop("mart", None)
    one = analysis.region_table(None, sd, sg)
    if c:
        assert "mart" not in analysis._period, (sd, sg, "전국 표를 만들었음")
    analysis._period.pop("mart", None)
    full = analysis.period_table(None)
    k = analysis.canon(sd, sg)
    assert one == {k: full[k]}, (sd, sg)
    assert analysis.region_table(None, sd, sg) == one, "전국 표가 있을 때도 같아야 함"
analysis._period.pop("mart", None)
two = analysis.region_table(None, "전라남도", "함평군", "없는군")
full = analysis.period_table(None)
assert two == {("전라남도", "함평군"): full[("전라남도", "함평군")]}
analysis._period.pop("mart", None)
span = analysis.judged_span(None)
assert "mart" not in analysis._period and span == analysis.judged_range(full), span
n = len(calls)
assert analysis.judged_span(None) == span and len(calls) == n, "두 번째는 다시 읽지 않음"
mart.ident, mart.q = keep
analysis._period.pop("mart", None)

# ② 관광지 방문객: 전 방식(시도 전체를 읽고 거름)과 같은 줄
t = sqlite3.connect(":memory:")
assert tourism._rows(t, "경기도", "수원시 팔달구")[0] == [], "표가 없으면 빈 값"
t.execute("CREATE TABLE tourism_monthly(ym, sido, gungu, addr_cd, name, cnt)")
for ym in ("202601", "202602", "202603"):
    for sd, gg in (("경기도", "수원특례시"), ("경기도", "수원시"), ("경기도", " 가평군 "), ("경기도", "용인특례시"), ("전라남도", "함평군"),
                   ("전남광주통합특별시", "함평군"), ("경기도", None)):
        for nm in ("가", "나"):
            t.execute("INSERT INTO tourism_monthly VALUES(?,?,?,?,?,?)", (ym, sd, gg, "", nm, rnd.randrange(9999)))
t.execute("CREATE INDEX ix_tourism_sido ON tourism_monthly(sido, gungu)")


def old(sido, sigungu, a=None, b=None):
    sidos, g, _ = tourism._match(sido, sigungu)
    return sorted((ym, n, c) for ym, s, gg, n, c in t.execute("SELECT ym, sido, gungu, name, cnt FROM tourism_monthly")
                  if s in sidos and gg is not None and tourism._norm(gg) == g and (not a or ym >= a) and (not b or ym <= b))


for sd, sg, cnt in (("경기도", "수원시 팔달구", 12), ("경기도", "가평군", 6), ("전라남도", "함평군", 12), ("경기도", "양평군", 0)):
    assert sorted(tourism._rows(t, sd, sg)[0]) == old(sd, sg) and len(old(sd, sg)) == cnt, (sd, sg)
    assert sorted(tourism._rows(t, sd, sg, "202602", "202602")[0]) == old(sd, sg, "202602", "202602")

# ③ 다시 계산 건너뛰기
logs, state = [], [("나우캐스트", "2026.11.4주차")]
web._rlog = lambda *a, **k: logs.append(" ".join(map(str, a)))
web._src_state = lambda: list(state) if state else None


def ran(**k):
    logs.clear()
    web.refresh_lists(**k)
    return not any("건너뜀" in x for x in logs)


assert ran(after_update=True), "처음엔 계산"
assert web._full["src"] == state
assert not ran(after_update=True), "새 자료가 없으면 건너뜀"
assert ran(), "받기 뒤가 아니면(6시간마다·켜질 때) 전처럼 계산"
state[0] = ("나우캐스트", "2026.12.1주차")
assert ran(after_update=True), "새 자료가 들어오면 계산"
good = analysis.load_all
analysis.load_all = lambda db: 1 / 0
assert ran() and web._full["src"] is None, "도중에 멈추면 다 한 것으로 치지 않음"
analysis.load_all = good
assert ran(after_update=True), "멈춘 뒤에는 다시 계산"
state.clear()
assert ran(after_update=True) and ran(after_update=True), "자료 상태를 못 읽으면 늘 계산"
assert not web._lists_lock.locked()
print("속도 고침 시험 통과")
