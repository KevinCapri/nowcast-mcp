"""안내 상자 시험(0.8.3 — 자료 DB 없이): 주의 상자가 걸리는 결과에만 붙는지, 문구·공표일·출처 나눔."""
import datetime as dt
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("NOWCAST_DB", "/tmp/notice_box_none.db")
os.chdir(ROOT / "server")
import kst  # noqa: E402
import server as S  # noqa: E402

kst.today = lambda: dt.date(2026, 12, 18)
KEY, SRC = S.BOX_KEY, "답 끝에 적을 출처"
text = lambda box: [x[2:] for x in box.split("\n") if x != ">"]

# 판정·공표 값만: 주의 상자 없음, 출처만
r = S._answer({"지역": "가", "판정": "평소 수준"}, "judge", S.SOURCE, calc=True)
assert KEY not in r and S.BOX_RULE not in r["답할 때 지킬 것"]
assert text(r[SRC]) == ["📌 **출처**", S.SOURCE.removeprefix("출처: "), S.CALC], r[SRC]
assert all(x.startswith(">") for x in r[SRC].split("\n"))
assert S.CALC not in S._answer({"a": 1}, "nowcast", S.SOURCE)[SRC]
# 자료마다 한 줄, 날씨, 똑같은 줄은 한 번
assert text(S._source_box("출처: 가 / 나 / 가", True, False))[1:] == ["가", "나", "날씨: 기상청 종관기상관측(ASOS) 관측값"]

# ① 공표 전(한 달): 날짜가 정해졌을 때만 마지막 문장
one = {"달": "202609", "등급": "A(공표 지역의 아직 공표 전 달)", "과거 둘 중 한 번은 이 범위 안": [1, 2]}
box = lambda info: text(S._answer({**one, "이 달 생활인구 공표": info}, "lifepop", "가", calc=True)[KEY])
assert box({"공표일": "2026-12-28"}) == [
    "🔎 **공표 전 추정값입니다**",
    "실제 공표값과 다를 수 있으므로 참고용으로만 활용하시기 바랍니다. 9월 값은 12월 28일에 공표될 예정입니다."]
for info in ({"공표 예상": "2027년 3월–2027년 5월 말경"}, {"공표일": "2026-12-18"}):
    assert box(info)[1] == "실제 공표값과 다를 수 있으므로 참고용으로만 활용하시기 바랍니다."
# ① 여러 달: 같은 날 공표는 묶고, 공표된 달만 있으면(추정 비교 포함) 상자 없음
W = "넓은 범위(명, 열 번 중 여덟 번)"
many = {"등급": "A(공표 지역)", "달마다": [{"달": "2026-06", "공표 값(명)": 1}] + [{"달": f"2026-0{m}", W: [1, 2], "공표 예정": "2026-12-28"} for m in (7, 8)]
        + [{"달": "2026-10", W: [1, 2], "공표 예정": "2027년 3월–2027년 5월 말경"}]}
assert text(S._answer(many, "lifepop", "가")[KEY])[1].endswith("7월·8월 값은 12월 28일에 공표될 예정입니다.")
assert KEY not in S._answer({"등급": "A(공표 지역)", "달마다": [{"달": "2026-06", "공표 값(명)": 1, "추정 범위(명, 과거 둘 중 한 번)": [1, 2]}]}, "lifepop", "가")
# ④ 미공표 지역
assert text(S._answer({**one, "등급": "B(미공표 지역, 다른 지역에서 배운 공식)"}, "lifepop", "가")[KEY]) == [
    "🔎 **생활인구를 공표하지 않는 지역의 추정값입니다**",
    "비교할 공표값이 없어 정확도를 확인할 수 없으므로 참고용으로만 활용하시기 바랍니다."]
# ② 축제 예측: 숫자가 있을 때만
assert text(S._answer({"예측(100km 밖 비교 지역 몫 뺀 상승률, %)": 5}, "festival", "가")[KEY]) == [
    "🔎 **지난 축제를 바탕으로 예측한 값입니다**", "날씨나 일정에 따라 실제와 다를 수 있으므로 참고용으로만 활용하시기 바랍니다."]
assert KEY not in S._answer({"예측": "하지 않음"}, "festival", "가")
# ③ 최근 하루 방문자: 날짜별·나누지 않은 주
for x in ({"data": [{"추정 범위(이 서비스, 명)": "1–2"}]}, {"날짜별로 나누지 않은 주": [{"하루 평균 추정 범위(이 서비스, 명)": "1–2"}]}):
    assert text(S._answer(x, "datalab", "가")[KEY]) == [
        "🔎 **최근 날짜는 추정값입니다**",
        "관광공사 자료가 아직 나오지 않아 이 서비스가 계산한 값입니다. 나중에 나올 값과 다를 수 있습니다."]
assert KEY not in S._answer({"data": [{"방문자(관광공사, 명)": 3}]}, "datalab", "가")
# ⑤ 외국인: 결과 안에서 넘을 때 / 다른 시기와 비교할 때
got = text(S._answer({"집계 방식이 바뀐 날": ["2023-04-01"]}, "datalab", "가")[KEY])
assert got == ["🔎 **2023년 4월 앞뒤의 외국인 수는 그대로 비교하기 어렵습니다**",
               "원자료의 집계 방식이 바뀐 것으로 보입니다. 같은 기간 안에서만 비교하시기 바랍니다."]
D = dt.date
b25 = S._foreign_boxes(D(2025, 4, 1), D(2025, 4, 30))
assert list(b25) == ["2020년 2월까지", "2020년 3월부터 2020년 12월까지", "2021년 1월부터 2022년 12월까지",
                     "2023년 1월부터 2023년 2월까지", "2023년 3월"], list(b25)
assert "**2020년 3월·2021년 1월·2023년 1월~4월 앞뒤" in b25["2020년 2월까지"]
assert "**2023년 1월~4월 앞뒤" in b25["2021년 1월부터 2022년 12월까지"]
b22 = S._foreign_boxes(D(2022, 5, 1), D(2022, 5, 31))
assert list(b22) == ["2020년 2월까지", "2020년 3월부터 2020년 12월까지", "2023년 1월부터 2023년 2월까지",
                     "2023년 3월", "2023년 4월부터"], list(b22)
assert "**2023년 1월~4월 앞뒤" in b22["2023년 4월부터"] and "**2021년 1월 앞뒤" in b22["2020년 3월부터 2020년 12월까지"]
assert "**2020년 3월 앞뒤" in S._foreign_boxes(D(2019, 5, 1), D(2019, 5, 2))["2020년 3월부터 2020년 12월까지"]
# 둘 이상이면 한 상자에 이어 씀 / 오류 결과엔 없음 / 결과 속 결과에서 머리말이 빠짐
two = S._answer({**one, "추정 범위(이 서비스, 명)": "1–2"}, "lifepop", "가")
assert two[KEY].count("🔎") == 2 and S.BOX_RULE == two["답할 때 지킬 것"][0]
assert S._answer({"error": "x"}, "lifepop", "가") == {"error": "x"}
assert KEY not in S._strip_head(two) and SRC not in S._strip_head(two)
assert "15101972" in S.get_metadata()["원자료 받는 곳"]
print("안내 상자 시험 통과")
