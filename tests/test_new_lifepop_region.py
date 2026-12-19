"""생활인구 공표를 막 시작한 지역: ① KOSIS를 받은 뒤 지역 연결표를 바로 다시 만드는지(날마다 되풀이하지는 않는지)
② 공표된 달이 석 달뿐일 때 나머지 달 추정이 오류로 바뀌지 않고, '공표하지 않는 지역'이라 말하지 않는지."""
import datetime as dt
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["NOWCAST_DB"] = str(Path(tempfile.mkdtemp()) / "t.db")
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "pipeline")]
import update as U  # noqa: E402

U.DATA.mkdir(parents=True, exist_ok=True)
U.STEPS = [("kosis", ["x"], 27, 1), ("region_map", ["x"], 27, 1), ("rhythm", ["x"], 27, 1)]
U.send = U.write_source_status = U.manual_alert = lambda *a: None


def db(linked):
    con = sqlite3.connect(U.DB)
    con.executescript("DROP TABLE IF EXISTS kosis_life_pop; DROP TABLE IF EXISTS region_map;"
                      "CREATE TABLE kosis_life_pop(C1, PRD_DE); CREATE TABLE region_map(life_pop);"
                      "INSERT INTO kosis_life_pop VALUES ('37530','202609'),('37570','202609')")
    con.executemany("INSERT INTO region_map VALUES (?)", [(x,) for x in linked])
    con.commit()
    con.close()


def night(kosis_days, waiting=False, fail=(), st=None):
    """한 번 받기에서 돈 단계들. kosis_days: KOSIS를 며칠 전에 받았나(연결표는 3일 전)."""
    ago = lambda d: (U.now() - dt.timedelta(days=d)).isoformat()
    U.save_status({"kosis": {"last_ok": ago(kosis_days)}, "region_map": {"last_ok": ago(3), **(st or {})}, "rhythm": {"last_ok": ago(3)}})
    ran = []
    U.run_step = lambda name, *a: ran.append(name) or ("실패" if name in fail else None)
    U.lifepop_waiting = lambda: waiting
    sys.argv = ["update.py"]
    U._main()
    return ran


db(["37530"])                                             # 37570이 새로 공표됨
assert night(30) == ["kosis", "region_map"], "새 지역이 있는데 연결표를 안 만듦"
assert night(2, waiting=True) == ["kosis", "region_map"], "공표일 뒤 매일 받기에서 연결표를 안 만듦"
assert night(0) == [], "KOSIS를 안 받은 날에도 연결표를 만듦"
assert night(0, st={"last_error": "x"}) == ["region_map"], "만들다 실패한 다음 날 다시 안 함"
db(["37530,37570"])
assert night(30) == ["kosis"], "새 지역이 없는데 연결표를 만듦"
assert night(0, st={"last_error": "x"}) == [], "이미 이어졌는데 다시 만듦"

# ② 추정
import lifepop as L  # noqa: E402
import server as S  # noqa: E402

NEW, BUSY = ("경상북도", "가군"), ("경상북도", "나군")
LIVE = {"202607": 190000.0, "202608": 200000.0, "202609": 240000.0}
NC = {f"2026{m:02d}": (9000.0, 4) for m in range(1, 11)}
W1, W2 = "과거 둘 중 한 번은 이 범위 안", "과거 열 번 중 여덟 번은 이 범위 안"
L._codes = lambda d, sd, sg, col: ["1"]
L._by_period = lambda d, t, c, extra="": {"kosis_life_pop": LIVE, "kosis_reg_pop": {"202001": 50000.0}, "kosis_foreigners": {"2020": 500.0}}.get(t, {})
L._nc_month = lambda d, sd, sg: dict(NC)
L._lunar_months = lambda d: set()
L.commute_share = lambda d, sd, sg: 40.0 if (sd, sg) == BUSY else 20.0
L._feat = lambda m, *a: None if m != "nc" else ((1.0, 1.0), None)
L._dl_month = lambda *a: {}
L._fit = lambda d, m, wait=True: {"coef": [10.0, 0.5, 0.5], "e50": 0.1, "e80": 0.2, "n_regions": 94}
L.release_info = lambda ym, d=None: {"분기": "x", "공표일": "2099-03-30" if ym > "202609" else "2026-12-29", "근거": "x"}
S.analysis.series = lambda d, sd, sg: [1]
S._as_of = lambda: "시험"

raw = L.estimate_unpublished(None, *NEW, "202610")
r = L.estimate(None, *NEW, "202610")
assert "error" not in r and r[W1] == raw[W1] and r[W2] == raw[W2], r                    # 숫자는 미공표 방법 그대로
assert "2026년 7월분부터 공표" in r["공표"] and "3개월치" in r["공표"], r["공표"]
for bad in ("공표되지 않는 지역", "공표되지 않았다", "실제 값이 한 번도 없"):
    assert bad not in str(r), bad
out = S.get_population(*NEW, "2026-10")
box = out[S.BOX_KEY]
assert "공표 전 추정값입니다" in box and "공표하지 않는 지역" not in box and "2099년 3월 30일" in box, box
assert S.get_population(*NEW, "2026-08")["공표된 생활인구"] == 200000
assert "시작되기 전" in L.estimate(None, *NEW, "202603")["이 달 생활인구 공표"]["공표"]

m = S.get_population(*NEW, "2026-06", end_month="2026-10")
ls = {x["달"]: x for x in m["달마다"]}
assert ls["2026-08"]["공표 값(명)"] == 200000 and "추정 범위(명, 과거 둘 중 한 번)" in ls["2026-10"], m
assert "공표 예정" in ls["2026-10"] and "공표 예정" not in ls["2026-06"], ls
assert m["등급"].startswith("공표를 막 시작한 지역") and "아직 생활인구가 공표되지 않았다" not in str(m), m["등급"]

c = L.estimate(None, *BUSY, "202610")                      # 통근이 많은 곳: 추정은 여전히 안 하고 까닭을 말함
assert c["추정"].startswith("하지 않음") and "7월분부터 공표" in c["공표"], c
m = S.get_population(*BUSY, "2026-09", end_month="2026-10")
assert m["달마다"][0]["공표 값(명)"] == 240000 and m["달마다"][1]["추정"].startswith("하지 않음"), m

hist = S.get_population("경상북도", "예천군", "2026-10")["인구감소지역 지정"]
assert any("2026년 7월분부터 공표돼요" in x for x in hist) and "들어갈 예정" not in str(hist), hist
assert "들어갈 예정" in str(S.designation.history("경상북도", "예천군")), "공표 전 문장이 바뀜"

LIVE.update({f"2026{i:02d}": 200000.0 for i in (4, 5, 6)})   # 여섯 달이 쌓이면 이 지역 방법으로
assert L.estimate(None, *NEW, "202610")["등급"].startswith("A("), "여섯 달이 쌓여도 이 지역 방법으로 안 바뀜"
LIVE.clear()
LIVE.update({f"2025{i:02d}": 200000.0 for i in range(1, 13)})   # 오래 공표된 지역의 공표 시작 전 달은 예전 그대로(못 함)
NC["202412"] = (9000.0, 4)
assert "error" in L.estimate(None, *NEW, "202412")
print("새로 공표한 지역 시험 통과")
