"""0.9.1 생활인구 추정식 시험(자료 DB 없이, 지어낸 값).

① 두 달에 걸친 주를 날짜만큼 나눔 ② 공표 지역: 정해 둔 배율을 되찾는지, 설·추석이 옮겨 간 달, 최근 달라진 만큼, 범위 폭
③ 미공표 지역: 공표 지역에서 배운 관계를 되찾는지, 외지인 값이 없는 달, 이웃이 빗나간 만큼 옮김, 통근 많은 곳의 폭
④ 결과: 한 범위만, 서울 문장, 화성·인천 새 구의 외국인 나눔, 자료 표
"""
import csv
import datetime as dt
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "server"
sys.path.insert(0, str(HERE))
import lifepop as L  # noqa: E402
import lifepop_other as other  # noqa: E402
import lifepop_own as own  # noqa: E402

near = lambda a, b, tol=1e-9: abs(a / b - 1) <= tol

# ① 2026-06-29(월)–07-05 주는 7월에 닷새. 날짜가 다 안 찬 달은 안 나옴
weeks = [(dt.date(2026, 6, 29) + dt.timedelta(7 * i), v) for i, v in enumerate((100, 200, 300, 400, 500))]
m = own.move_by_month(weeks)
assert set(m) == {"202607"} and near(m["202607"], (5 * 100 + 7 * 200 + 7 * 300 + 7 * 400 + 5 * 500) / 31), m

# ② 배율이 계절마다 다른 지역
ALL = L.months_between("202401", "202612")
SEASON = lambda ym: 1.0 + 0.1 * math.sin(int(ym[4:]))
BASE, MOVE = 50000, 9000
mats = {ym: own.materials(ym, BASE, 1000, 0.7, MOVE, 7000) for ym in ALL}
live = {ym: math.exp(mats[ym]["move"][0]) * SEASON(ym) + mats[ym]["move"][1] for ym in ALL}
known = [ym for ym in ALL if ym <= "202609"]
only_move = {ym: {"move": x["move"]} for ym, x in mats.items()}
r = own.scales({ym: live[ym] for ym in known}, only_move)
est, used, how = own.predict("202611", known, only_move, r, set())
avg = sum(r["move"][ym] for ym in known[-12:]) / 12
want = math.exp(only_move["202611"]["move"][0] + 0.9 * r["move"]["202511"] + 0.1 * avg) + BASE + 1000
assert used == ("move",) and near(est, want), (est, want)
assert own.predict("202611", known, mats, own.scales({ym: live[ym] for ym in known}, mats), set())[1] == ("move", "visitor")
# 추석이 2025-10 → 2026-09: 2026-10은 작년 9·11월을 봄, 2026-09는 작년 10월을 봄
lunar = {"202510", "202609"}
s, how = own.scale_for("202610", known[:-1], r["move"], lunar)
assert near(s, 0.9 * (r["move"]["202509"] + r["move"]["202511"]) / 2 + 0.1 * sum(r["move"][x] for x in known[-13:-1]) / 12, 1e-6) and "명절이 없던" in how, how
assert "명절이 든" in own.scale_for("202609", known[:-1], r["move"], lunar)[1]
# 올해 들어 배율이 10% 커졌으면 그 30%를 더함
up = {ym: v + (0.1 if ym >= "202601" else 0) for ym, v in r["move"].items()}
assert near(own.scale_for("202611", known, up, set())[0] - own.scale_for("202611", known, {**up, **{x: r["move"][x] for x in ("202607", "202608", "202609")}}, set())[0],
            0.9 * 0.3 * 0.1 + 0.1 * 0.1 * 3 / 12, 1e-6)
assert own.live_range(150000, 50000, ("move", "visitor")) == (50000 + 100000 * 0.93, 50000 + 100000 * 1.08)
assert own.lost_holiday("202610", lunar) and not own.lost_holiday("202609", lunar)
assert own.live_range(150000, 50000, ("move",), True) == (50000 + 100000 * 0.85, 50000 + 100000 * 1.09)
assert [bool(own.rougher(x, lunar)) for x in ("202605", "202608", "202609", "202610", "202611")] == [True, False, True, True, False]

# ③ 지어낸 공표 지역 40곳
random.seed(3)
rows, POS = [], {}
for i in range(40):
    base, com, sch, out = random.uniform(2e4, 2e5), random.uniform(1e3, 9e3), random.uniform(0, 2e3), random.uniform(0.05, 0.6)
    POS[str(i)] = (35 + i * 0.05, 128.0)
    for ym in L.months_between("202510", "202609"):
        z = {"move": math.log(random.uniform(1e5, 3e6)), "visitor": math.log(random.uniform(1e5, 3e6))}
        if i % 2:
            z["visitor"] = z["move"]
        x = lambda q: 1.2 + 0.7 * z[q] + 0.2 * math.log(base) - 0.4 * out + 0.1 * math.log((com + sch) / base)
        z["visitor"] = z["move"]                      # 두 재료가 같은 답을 내게
        stay = math.exp(x("move"))
        rows.append(dict(key=str(i), live=stay + base, base=base, out_rate=out, commute=com, school=sch,
                         mats={"move": (z["move"], base), "visitor": (z["visitor"], base)}))
F = other.learn(rows)
assert F["n_regions"] == 40 and near(F["coef"]["move"][1], 0.7, 1e-6) and near(F["coef"]["move"][3], -0.4, 1e-6), F["coef"]
t = rows[5]
p = other.predict(F, t["mats"], t["base"], t["out_rate"], t["commute"], t["school"], POS["0"], POS)
assert near(p["live"], t["live"], 1e-6) and p["used"] == ("move", "visitor")
q = other.predict(F, {"move": t["mats"]["move"]}, t["base"], 0.5, t["commute"], t["school"], None, POS)
assert q["used"] == ("move",) and near(q["range"][1] - t["base"], q["stay"] * 1.39, 1e-9)
G = {**F, "miss": {k: {"0": 0.2} for k in F["miss"]}}
near0 = other.predict(G, t["mats"], t["base"], t["out_rate"], t["commute"], t["school"], POS["0"], POS)["shift"]
far = other.predict(G, t["mats"], t["base"], t["out_rate"], t["commute"], t["school"], (33.0, 126.0), POS)["shift"]
assert near(near0, 0.2 / 2.5, 1e-9) and far < 0.001, (near0, far)

# ④ 결과
L._codes = lambda db, sd, sg, col: [] if col == "life_pop" else [(sd, sg)]
L._move_month = lambda *a: {"202611": 200000.0}
L._dl_month = lambda *a: {}
L._wd_ratio = lambda *a: 0.7
L.commute_share = lambda db, sd, sg: None if sg.startswith("세종") else 45.0
L._fit = lambda db: F
frn = {"화성시": 60000.0}
L._reg = lambda db, sd, sg: ({"202611": {"화성시 동탄구": 400000.0}.get(sg, 200000.0)}, {} if sg.startswith("화성시 ") else {"2025": frn.get(sg, 1000.0)})


class DB:
    def execute(self, q, args=()):
        raise RuntimeError("없음")


r = L.estimate_unpublished(DB(), "부산광역시", "북구", "202611")
assert r["등급"].startswith("B(") and L.UNCHECKED in r[L.SAY_KEY] and "–" in r[L.SAY_KEY] and "둘 중 한 번" not in str(r), r
assert r["주의"][0] == L.LATER and "이동만" in r["쓴 방법"]
r = L.estimate_unpublished(DB(), "서울특별시", "강남구", "202611")
assert r["추정"].startswith("하지 않음") and "대신 강남구에" in r[L.SAY_KEY] and L.RANGE_KEY not in r, r
r = L.estimate_unpublished(DB(), "세종특별자치시", "세종특별자치시", "202611")
assert L.RANGE_KEY in r and r["통근 비율 출처"].startswith("인구총조사"), r
r = L.estimate_unpublished(DB(), "경기도", "화성시 동탄구", "202611")
assert r["등록외국인(명, 어림)"] == 24000 and any("어림값" in x for x in r["주의"]), r      # 60,000 × 40만/100만
assert "error" in L.estimate_unpublished(DB(), "부산광역시", "북구", "202612")
assert (L._man(1125884), L._man(260000), L._mid_ko(1194844), L._mid(64321)) == ("113만", "26.0만", "120만", 64000)

assert "서해구, 검단구" in L._no_move("인천광역시", "서구", "202607") and L._no_move("인천광역시", "서구", "202606") == L.NO_MOVE
assert L._no_move("부산광역시", "해운대구", "202612") == L.NO_MOVE
c = L.estimate_city(DB(), "경상남도", "창원시", ["창원시 의창구", "창원시 진해구"], "202611", "202611")
one = [L.estimate_unpublished(DB(), "경상남도", g, "202611")[L.RANGE_KEY] for g in ("창원시 의창구", "창원시 진해구")]
assert c[L.RANGE_KEY] == [one[0][0] + one[1][0], one[0][1] + one[1][1]] and L.CITY_NOTE in c[L.SAY_KEY] and set(c["구마다"]) == {"의창구", "진해구"}, c
c = L.estimate_city(DB(), "경상남도", "창원시", ["창원시 의창구", "창원시 진해구"], "202611", "202612")
assert len(c["달마다"]) == 2 and c["달마다"][1]["추정"].startswith("못 함"), c
assert "error" in L.estimate_city(DB(), "경상남도", "창원시", ["창원시 의창구"], "202612", "202612")

rs = list(csv.DictReader(open(HERE / "commuters.csv", encoding="utf-8")))
old = {(r["sido"], r["sigungu"]) for r in csv.DictReader(open(HERE / "commute.csv", encoding="utf-8"))}
assert {(r["sido"], r["sigungu"]) for r in rs} == old and all(float(r["commute"]) > 0 and float(r["school"]) >= 0 for r in rs)
assert not [k for k in old if k[0] != "서울특별시" and not L._pos(*k) and k[1] not in ("중구", "동구", "서구", "부천시")]
print("0.9.1 생활인구 추정식 시험 통과")
