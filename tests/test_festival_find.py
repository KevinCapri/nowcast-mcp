"""0.8.0 축제 이름 맞추기(핵심어 방식) — 흔히 바꿔 부르는 이름으로도 찾고, 예전 방식으로 찾던 건 늘 함께 찾는지."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import analysis as A  # noqa: E402
import festival as F  # noqa: E402

HP = ("전남광주통합특별시", "함평군")
for q in ("함평나비축제", "나비축제", "함평 나비 축제", "함평나비대축제"):
    got = {r["name"] for r in F.find(*HP, q)}
    assert got and all("함평나비대축제" in n for n in got), (q, got)
assert F.core("함평나비대축제", F._region_words("함평군")) == "나비"
assert F.core("활축제") == "활"                      # 핵심어 한 글자 → 예전 방식으로 찾음
# 예전 방식으로 찾던 것은 하나도 빠지지 않음(목록 전체 원래 이름으로)
for r in F.FEST:
    here = [x for x in F.FEST if A.canon(x["sido"], x["sigungu"]) == A.canon(r["sido"], r["sigungu"])]
    q = F.norm(r["name"])
    old = {x["fid"] for x in here if q and (q in F.norm(x["name"]) or F.norm(x["name"]) in q)}
    new = {x["fid"] for x in F.find(r["sido"], r["sigungu"], r["name"])}
    assert old <= new, (r["sigungu"], r["name"])
print("축제 이름 맞추기 시험 통과")


# 0.8.0 별명 표(festival_alias.csv): 못 찾을 때만 별명으로 — 찾던 결과는 그대로
import festival as _F  # noqa: E402
for _a, _sd, _sg, _want in [("함평국화축제", "전라남도", "함평군", "국향대전"), ("진해벚꽃축제", "경상남도", "창원시 진해구", "진해군항제"),
                            ("보성녹차축제", "전라남도", "보성군", "다향"), ("하회탈축제", "경상북도", "안동시", "탈춤")]:
    _ns = {r["name"] for r in _F.find(_sd, _sg, _a)}
    assert _ns and all(_want in n for n in _ns), (_a, _ns)
assert {r["name"] for r in _F.find("서울특별시", "영등포구", "여름축제")} == {"제3회 영등포구 여름축제 대피서"}
print("별명 표 시험 통과")

