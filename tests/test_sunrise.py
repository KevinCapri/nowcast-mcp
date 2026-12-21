"""해돋이 물음은 축제 회차가 아니라 새해 첫날로(server/sunrise.py). 작은 시험 DB(지어낸 값)로 날짜 고르기·두 Tool 길을 본다."""
import datetime as dt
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
import kst  # noqa: E402
import server as S  # noqa: E402
import sunrise  # noqa: E402

fails = []
G, SG = "강원특별자치도", "강릉시"


def check(c, m):
    if not c:
        fails.append(m)


def at(day):
    kst.today = lambda: dt.date.fromisoformat(day)


def past(**k):
    return S.check_festival_visitors(sido=G, sigungu=SG, festival_name="해돋이", **k)


at("2026-12-25")
r = past()
days = [x["날짜"][:10] for x in r.get("data", [])]
check(days == ["2025-12-31", "2026-01-01"], f"기간을 비우면 가장 최근 새해 첫날: {days}")
check([x["날짜"][:4] for x in r[sunrise.ROWS_KEY]] == ["2026", "2025", "2024"], "지난 새해 첫날 세 해")
check(r[sunrise.ROWS_KEY][0][sunrise.PCT] == r["data"][1][sunrise.PCT], "해마다 줄의 %가 날짜별 값과 같음")
for k, want in (("2025", "2025-01-01"), ("2025-12", "2026-01-01"), ("2025-12-31", "2026-01-01"), ("2025-01-01", "2025-01-01")):
    got = [x["날짜"][:10] for x in past(period=k).get("data", [])][-1:]
    check(got == [want], f"period {k} → {want}: {got}")
check("error" in past(period="2026-05") and "error" in past(period="2027-01-01"), "그 날이 없는 기간·앞날은 안내로")
check("2025 해돋이 행사" in past(period="2025")["행사 안내"], "목록에 있는 해는 행사 이름")
check("없었다는 뜻이 아니" in r["행사 안내"], "목록에 없는 해는 '행사가 없었다'고 말하지 않게")
for today, want in (("2026-12-25", "2027년 1월 1일"), ("2026-12-31", "2027년 1월 1일"), ("2027-01-01", "2027년 1월 1일"), ("2027-01-02", "2028년 1월 1일")):
    at(today)
    f = S.forecast_period(sido=G, sigungu=SG, festival_name="정동진 해돋이")
    check(want in f["물음을 본 방식"] and len(f[sunrise.ROWS_KEY]) >= 2, f"앞날({today}) → {want}")
    check(not any("예측(" in k for k in f), "숫자 예측을 내지 않음")
at("2027-01-05")
r = past()
check("아직 자료가 없어" in r["물음을 본 방식"] and r["data"][-1]["날짜"][:10] == "2026-01-01", "새해 첫날이 지났는데 자료가 없으면 앞 해로, 그렇게 밝힘")
at("2026-12-25")
check("본 회차" in S.check_festival_visitors(sido=G, sigungu="화천군", festival_name="산천어"), "다른 축제는 전처럼 회차로")
check(sunrise.place("경상북도", "포항시", "호미곶 해맞이")[1] == "포항시 남구", "포항시로 물은 호미곶은 남구로")
check(not sunrise.asked(G, SG, "일출봉 유채꽃 잔치") and not sunrise.asked(G, SG, ""), "해돋이가 아닌 이름")
os.environ["PAUSE_FEATURES"] = "sunrise_day"
check("본 회차" in past(), "끄기 스위치를 켜면 전처럼 회차로")

if fails:
    print("실패", *fails, sep="\n - ")
    sys.exit(1)
print("해돋이 길 시험 통과")
