"""앞날 기간이 자료 끝 주에 걸쳐 있을 때(이번 달 등): 막지 않고 남은 주로 답하는지(0.8.6). 작은 시험 DB(지어낸 값)."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import small_db  # noqa: E402

db = Path(tempfile.mkdtemp()) / "small.db"
small_db.build(db)
os.environ.update(NOWCAST_DB=str(db), SERVICE_READ="0")
sys.path.insert(0, str(ROOT / "server"))
os.chdir(ROOT / "server")
import analysis  # noqa: E402
import server as S  # noqa: E402

fails = []
G, SG = "강원특별자치도", "강릉시"


def check(c, m):
    if not c:
        fails.append(m)


latest = analysis.latest_inflow_week(S.db)
y, m, k = latest // 1000, (latest // 10) % 100, latest % 10
this_month = f"{y}-{m:02d}"
p = S._period(this_month)
left = [w for w in p["주차"] if w > latest]

r = S.forecast_period(sido=G, sigungu=SG, period=this_month)
if left:                                   # 자료 끝 주가 그 달의 마지막 주가 아니면: 걸친 기간
    check("error" not in r, f"걸친 달 {this_month}이 막힘: {str(r)[:120]}")
    notes = " ".join(r.get("주의", []))
    check("이미 자료가 있다" in notes, "걸친 기간 주의 줄이 없음")
    check("analyze_period" in notes, "지난 주 안내가 없음")
else:                                      # 마지막 주면 다 지난 달
    check("이미 지난 때다" in r.get("error", ""), "다 지난 달이 안 막힘")

py, pm = (y, m - 2) if m > 2 else (y - 1, m + 10)   # 두 달 전: 다 지난 기간은 그대로 막음
r = S.forecast_period(sido=G, sigungu=SG, period=f"{py}-{pm:02d}")
check("이미 지난 때다" in r.get("error", ""), "다 지난 달이 안 막힘")

ny, nm = (y, m + 2) if m < 11 else (y + 1, m - 10)  # 두 달 뒤: 온전히 앞날이면 걸친 기간 주의 없음
r = S.forecast_period(sido=G, sigungu=SG, period=f"{ny}-{nm:02d}")
check("error" not in r, f"앞날 달이 막힘: {str(r)[:120]}")
check("이미 자료가 있다" not in " ".join(r.get("주의", [])), "온전한 앞날에 걸친 기간 주의가 붙음")

if fails:
    print("실패:", *fails, sep="\n  ")
    sys.exit(1)
print(f"통과 — 자료 끝 {S._label(latest)}, 걸친 달 {this_month}(남은 주 {len(left)})")
