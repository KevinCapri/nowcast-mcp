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
