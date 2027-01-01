"""KOSIS 생활인구 표에 빠진 지역·달을 행정안전부 값으로 채우기: ① 빈 곳만 채우고 KOSIS 값이 오면(이름·코드가 바뀌어 와도) 그 값만 씀
② 다 안 들어온 동안 매일 받기를 이어 감 ③ 답의 출처."""
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["NOWCAST_DB"] = str(Path(tempfile.mkdtemp()) / "t.db")
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "pipeline")]
import pandas as pd  # noqa: E402

import build_region_map as B  # noqa: E402
import load_kosis as K  # noqa: E402
import update as U  # noqa: E402

fill = pd.read_csv(K.FILL, dtype={"PRD_DE": str, "C1": str})
assert len(fill) == 54 and fill["C1"].nunique() == 18 and not fill.duplicated(["PRD_DE", "C1"]).any()
assert None not in K.places(fill).values() and len(set(K.places(fill).values())) == 18

row = lambda p, c, n, v: dict(PRD_DE=p, C1=c, C1_NM=n, C2="0", C2_NM="감소", ITM_ID="T001", ITM_NM="계", DT=v, LST_CHN_DE="2026-12-29")
MONTHS = ("202606", "202607", "202608", "202609")
base = [row(m, "37510", "경상북도 의성군", 1) for m in MONTHS] + [row("202606", "36510", "전라남도 담양군", 377812), row("202606", "24010", "광주광역시 동구", 689933)]


def value(df, m, sd, sg):
    codes = B.from_old(df, True)[(sd, sg)]
    return df[(df.PRD_DE == m) & df.C1.isin(codes)].DT.sum()


df = K.fill_life_pop(pd.DataFrame(base))
assert len(df) == len(base) + 54
assert value(df, "202607", "전남", "담양군") == 379509 and value(df, "202606", "전남", "담양군") == 377812
assert value(df, "202609", "광주", "동구") == 749616 and value(df, "202609", "인천", "제물포구") == 868621

# KOSIS가 나중에 채움: 옛 코드로 오든, 새 코드·새 이름으로 오든 두 번 더하지 않음
for code, name in (("36510", "전라남도 담양군"), ("12710", "전남광주통합특별시 담양군")):
    d2 = K.fill_life_pop(pd.DataFrame(base + [row("202607", code, name, 380000)]))
    assert value(d2, "202607", "전남", "담양군") == 380000, (code, value(d2, "202607", "전남", "담양군"))
    assert value(d2, "202608", "전남", "담양군") == 435164                                   # 아직 없는 달은 채움

# 매일 받기
U.DATA.mkdir(parents=True, exist_ok=True)


def waiting(d, day="2026-12-29"):
    con = sqlite3.connect(U.DB)
    d.to_sql("kosis_life_pop", con, if_exists="replace", index=False)
    con.executescript("DROP TABLE IF EXISTS release_plan; CREATE TABLE release_plan(key, date);")
    con.execute("INSERT INTO release_plan VALUES ('2026Q3', ?)", (day,))
    con.commit()
    con.close()
    return U.lifepop_waiting()


U.now = lambda: U.dt.datetime(2026, 12, 30, 2, tzinfo=U.KST)
full = base + [row(m, c, n, 5) for m in MONTHS[1:] for c, n in (("36510", "전라남도 담양군"), ("24010", "광주광역시 동구"))]
assert waiting(pd.DataFrame(base)) and waiting(df), "빠진 지역이 있는데 받기를 멈춤"
assert not waiting(pd.DataFrame(full)), "다 들어왔는데 계속 받음"
assert not waiting(pd.DataFrame(base), "2027-03-30"), "공표일 전인데 매일 받음"

# 답의 출처
import lifepop as L  # noqa: E402
con = sqlite3.connect(U.DB)
df.to_sql("kosis_life_pop", con, if_exists="replace", index=False)
con.commit()
L._codes = lambda d, sd, sg, col: ["36510"] if sg == "담양군" else ["37510"]
L.release_info = lambda ym, d=None: {}
assert L.filled_months(con, "전남광주통합특별시", "담양군") == set(MONTHS[1:]) and not L.filled_months(con, "경상북도", "의성군")
r = L.estimate(con, "전남광주통합특별시", "담양군", "202607")
assert r["공표된 생활인구"] == 379509 and "행정안전부" in r["안내"], r
assert "KOSIS" in L.estimate(con, "전남광주통합특별시", "담양군", "202606")["안내"]
import server as S  # noqa: E402
S.analysis.series = lambda d, sd, sg: [1]
S.db = con
S._as_of = lambda: "시험"
L.estimate_range = lambda *a: {"지역": "x"}
text = lambda *a: str(S.get_population(*a).get("답 끝에 적을 출처"))
assert "2026-07 생활인구: 행정안전부" in text("전남광주통합특별시", "담양군", "2026-07"), text("전남광주통합특별시", "담양군", "2026-07")
assert "2026-07, 2026-08 생활인구: 행정안전부" in text("전남광주통합특별시", "담양군", "2026-06", "2026-08")
assert "산정 결과" not in text("전남광주통합특별시", "담양군", "2026-06") + text("경상북도", "의성군", "2026-07")
print("생활인구 채우기 시험 통과")
