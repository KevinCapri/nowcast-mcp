"""0.8.3 문구: 비가 안 온 날의 날씨 줄, 인용할 때 적을 출처 상자."""
import datetime as dt
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

p = Path(tempfile.mkdtemp()) / "t.db"
c = sqlite3.connect(p)
c.execute("CREATE TABLE weather_daily(date TEXT, stn INT, ta_avg REAL, ta_max REAL, ta_min REAL, rn_day REAL, sd_max REAL)")
c.executemany("INSERT INTO weather_daily VALUES(?,1,0,?,?,?,?)", [
    ("2026-07-01", 30, 20, 0.0, 0.0), ("2026-07-02", 30, 20, 0.4, 0.0), ("2026-07-03", 30, 20, 12.0, 0.0),
    ("2026-01-01", 2, -6, 0.0, 0.0), ("2026-01-02", 2, -6, 0.0, 5.0), ("2026-07-04", 30, 20, None, None)])
c.commit()
os.environ["NOWCAST_DB"] = str(p)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import daily  # noqa: E402

w = {d.isoformat(): t for d, t in daily.weather_days(c, 1, dt.date(2026, 1, 1), dt.date(2026, 7, 4)).items()}
assert w["2026-07-01"] == "20–30℃, 비 기록 없음", w
assert w["2026-07-02"] == "20–30℃, 비 0.4mm(1mm 안 됨)", w
assert w["2026-07-03"] == "20–30℃, 비 12mm", w
assert w["2026-01-01"] == "-6–2℃, 비·눈 기록 없음", w
assert w["2026-01-02"] == "-6–2℃, 눈 쌓임 5.0cm", w          # 눈이 쌓인 날에 '눈 기록 없음'이라 하지 않음
assert w["2026-07-04"] == "20–30℃", w                        # 값이 빈 날은 비 얘기를 하지 않음

import server  # noqa: E402

m = server.get_metadata()
q = m["인용할 때 적을 출처"]
for k in ("이동 건수와 평소 대비 판정", "날짜별 외지인 방문자 수"):
    assert q[k].startswith(">") and server.CALC in q[k], q[k]
assert "SK텔레콤" in q["이동 건수와 평소 대비 판정"] and "한국관광공사" in q["날짜별 외지인 방문자 수"]
assert "공표 값은 보여 줌" not in server.LIST_UNIT_NOTE
print("통과")
