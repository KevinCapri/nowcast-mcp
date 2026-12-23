"""날씨·자료 현황 로컬 사본(livecopy.py): 값·순서가 같은지, 언제 쓰고 언제 안 쓰는지, 이 창구로 읽는 표가 사본에 다 있는지."""
import os
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
T = Path(tempfile.mkdtemp())
SRC = T / "nowcast.db"
os.environ.update(NOWCAST_DB=str(SRC), SERVICE_LOCAL_DIR=str(T / "svc"))
sys.path.insert(0, str(ROOT / "server"))
import livecopy as L  # noqa: E402

con = sqlite3.connect(SRC)
con.executescript("""CREATE TABLE weather_week(stn INT, week TEXT, week_order INT, rn_sum REAL);
CREATE TABLE weather_daily(date TEXT, stn INT, rn_day REAL, PRIMARY KEY(date, stn));
CREATE TABLE source_status(name TEXT, latest TEXT); CREATE TABLE source_arrived(name TEXT PRIMARY KEY, latest TEXT, arrived TEXT);
CREATE TABLE moves(x INT);""")
con.executemany("INSERT INTO weather_week VALUES (?,?,?,?)", [(s, "w", w, s * w / 7) for s in (3, 1, 2) for w in (5, 4, 6)])
con.executemany("INSERT INTO weather_daily VALUES (?,?,?)", [(f"2026-01-0{d}", s, None if d == 2 else d / 3) for d in (3, 1, 2) for s in (2, 1)])
con.executemany("INSERT INTO source_status VALUES (?,?)", [("나", "1"), ("가", "2")])
con.commit()


def fresh():
    L._state.update(at=0.0)
    return L.pick(SRC)


L.time.monotonic = lambda c=[1000.0]: c[0]

free, busy = (lambda: False), (lambda: True)

assert fresh() is None, "사본이 없는데 씀"
assert L.refresh(SRC, busy) is False and not L.LOCAL.exists(), "받는 중인데 만듦"
assert L.refresh(SRC, free) is True and L.refresh(SRC, free) is False, "한 번만 만들어야 함"
use = fresh()
assert use and use[0] == L.LOCAL
c = sqlite3.connect(L.LOCAL)
for t in ("weather_week", "weather_daily", "source_status", "source_arrived"):
    q = f"SELECT * FROM {t}"
    assert c.execute(q + " ORDER BY rowid").fetchall() == con.execute(q + " ORDER BY rowid").fetchall(), t
assert "ix_week" in str(c.execute("EXPLAIN QUERY PLAN SELECT * FROM weather_week WHERE stn=1 AND week_order IN (4,5)").fetchall())

con.execute("INSERT INTO weather_week VALUES (9,'w',9,9)")     # 원본이 바뀜
con.commit()
os.utime(SRC, (time.time() + 5, time.time() + 5))

L.time.monotonic.__defaults__[0][0] += 10
assert fresh() == use, "막 바뀌었을 때는 조금 기다려 줌"
L.time.monotonic.__defaults__[0][0] += L.STALE + 1
assert fresh() is None, "사본이 오래 묵었는데 씀"
assert L.refresh(SRC, free) is True
L.time.monotonic.__defaults__[0][0] += 10
new = fresh()
assert new and new != use, "새 사본으로 안 바뀜"
assert sqlite3.connect(L.LOCAL).execute("SELECT COUNT(*) FROM weather_week WHERE stn=9").fetchone()[0] == 1

os.utime(SRC, (time.time() + 50, time.time() + 50))            # 읽는 사이 받기가 시작되면 버림
calls = iter([False, True])
before = L.LOCAL.stat().st_ino
assert L.refresh(SRC, lambda: next(calls)) is False and L.LOCAL.stat().st_ino == before
assert not list(L.LOCAL.parent.glob("*.part")), "찌꺼기 파일"
con.execute("DELETE FROM source_status")                       # 꼭 있어야 할 표가 비면 바꿔 끼우지 않음
con.commit()
os.utime(SRC, (time.time() + 90, time.time() + 90))
assert L.refresh(SRC, free) is False and L.LOCAL.stat().st_ino == before
os.environ["PAUSE_FEATURES"] = "a, live_copy"
L.time.monotonic.__defaults__[0][0] += 10
assert fresh() is None, "껐는데 씀"

used = set()                                                   # 이 창구로 읽는 표는 모두 사본에 있어야 함
for p in (ROOT / "server").glob("*.py"):
    s = p.read_text(encoding="utf-8")
    for m in re.finditer(r"(?:\blive\.execute|live_for\([^\n]*?\)+\.execute)\(", s):
        q = re.match(r"f?\"[^\n]*?FROM (\w+)", s[m.end():])       # 질의가 바로 적혀 있거나, 앞에서 변수로 만들어 넘기거나
        used.add(q.group(1) if q else re.findall(r"FROM (\w+)", s[max(0, m.start() - 500):m.start()])[-1])
used |= set(re.findall(r"FROM (weather_\w+)", "".join(p.read_text(encoding="utf-8") for p in (ROOT / "server").glob("*.py"))))
assert used <= set(L.TABLES), used - set(L.TABLES)
print("로컬 사본 시험 통과", sorted(used))
