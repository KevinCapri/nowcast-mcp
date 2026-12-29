"""명절·공휴일 앞날에 지난 해 그날의 하루 값을 붙이는 길(server/holiday_next.py). 작은 시험 DB(지어낸 값)."""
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
import holiday_next as H  # noqa: E402
import kst  # noqa: E402
import server as S  # noqa: E402

kst.today = lambda: dt.date(2026, 12, 20)
fails = []
G, SG = "강원특별자치도", "강릉시"


def check(c, m):
    if not c:
        fails.append(m)


def f(period, **k):
    return S.forecast_period(**{"sido": G, "sigungu": SG, "period": period, **k})


r = f("2027 설")
check([x["때"] for x in r.get(H.KEY, [])] == ["2026년 설 연휴", "2025년 설 연휴", "2024년 설 연휴"], f"설 세 해: {[x['때'] for x in r.get(H.KEY, [])]}")
peak = [[d["날짜"][:10] for d in x["날짜별"] if "그날" in d] for x in r[H.KEY]]
check(peak == [["2026-02-17"], ["2025-01-29"], ["2024-02-10"]], f"설 당일: {peak}")
check(r[H.WHEN_KEY] == "2027년 설 연휴 2월 6일(토)–9일(화), 설 당일 2월 7일(일)", f"물은 때: {r[H.WHEN_KEY]}")
check(f("2027 추석")[H.WHEN_KEY] == "2027년 추석 연휴 9월 14일(화)–16일(목), 추석 당일 9월 15일(수)", "추석 날짜")
check(f("2027-01-01")[H.WHEN_KEY] == "2027년 새해 첫날 1월 1일(금)", "공휴일 날짜")
check(len(r[H.KEY][0]["날짜별"]) == 5, "2026년 설은 주말부터 닷새 모두")
# 하루 값은 analyze_period가 같은 날에 주는 값과 같아야 함
for x in r[H.KEY]:
    a, b = x["날짜별"][0]["날짜"][:10], x["날짜별"][-1]["날짜"][:10]
    A = {d["날짜"]: d for d in S.analyze_period(sido=G, sigungu=SG, period=f"{a}~{b}")["data"]}
    for d in x["날짜별"]:
        y = A[d["날짜"]]
        check(d[H.FLAT] == y[H.FLAT] and (H.PCT not in y or d.get(H.PCT) == y[H.PCT]),      # analyze_period는 800일보다 앞의 날엔 %를 안 냄
              f"{d['날짜']} 값이 다름: {d} / {y}")
check("비교한 주" in r and "요약" in r, "같은 주 판정은 그대로 있음")
check(r["앞날 참고"][0] == H.TIP and S.VERDICT_FIRST_RULE not in r["답할 때 지킬 것"], "하루 값부터 말하라는 안내, 어긋나는 규칙은 뺌")
check(S.OUTSIDER_RULE in r["답할 때 지킬 것"] and "한국관광공사" in r["답 끝에 적을 출처"] and "국가데이터처" in r["답 끝에 적을 출처"], "외지인 규칙과 출처 둘")
check(not any("예측(" in k for k in r), "숫자 예측 없음")

for p, want in (("2027 새해 첫날", "새해 첫날"), ("2027-01-01", "새해 첫날"), ("2026-12-24~2026-12-27", "크리스마스"), ("2027 어린이날", "어린이날"),
                ("다음주", "크리스마스"), ("2027-02-06~2027-02-09", "설")):
    got = f(p).get(H.KEY, [])
    check(got and all(want in x["때"] for x in got), f"{p} → {want}: {[x['때'] for x in got]}")
check(len(f("2027 어린이날")[H.KEY][0]["날짜별"]) == 1, "공휴일은 그날 하루")
for p in ("2027-01", "2027 봄", "2027-01-11~2027-01-13"):
    check(H.KEY not in f(p) and "error" not in f(p), f"{p}: 긴 기간·공휴일 없는 기간에는 안 붙음")
check(H.KEY not in f("2027 설", sido="강원특별자치도", sigungu="철원군") and "비교한 주" in f("2027 설", sigungu="철원군"), "하루 값이 없는 곳은 전처럼")
check(H.KEY not in S.analyze_period(sido=G, sigungu=SG, period="2026 설"), "지난 일 물음은 그대로")
os.environ["PAUSE_FEATURES"] = "holiday_next"
r = f("2027 설")
check(H.KEY not in r and S.VERDICT_FIRST_RULE in r["답할 때 지킬 것"], "끄기 스위치를 켜면 전처럼")

if fails:
    print("실패", *fails, sep="\n - ")
    sys.exit(1)
print("명절·공휴일 앞날 시험 통과")
