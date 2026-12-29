"""0.9.2: 빠졌던 회차 · 이름이 똑같으면 하나로 · 이름만 바뀐 축제 잇기 · 광역시 옆 구에서 찾기. python tests/test_festival_missing.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import festival as F  # noqa: E402
import festival_data as FD  # noqa: E402

assert not FD.PROBLEMS, FD.PROBLEMS
days = lambda *a: sorted((r["s"], r["e"]) for r in F.find(*a))
# 빠졌던 회차
assert ("2026-11-07", "2026-11-07") in days("부산광역시", "수영구", "부산불꽃축제")
want = [("2023-11-23", "2023-11-26"), ("2024-11-28", "2024-12-01"), ("2025-11-20", "2025-11-23"), ("2026-11-19", "2026-11-22")]
for q in ("방어축제", "최남단 방어축제", "모슬포 방어축제"):
    assert days("제주특별자치도", "서귀포시", q) == want, q
# 이름이 똑같으면 하나로. 똑같은 이름이 없으면 전처럼 여럿
for q, n in (("고양행주한우 숯불구이축제", 1), ("고양행주문화제", 1), ("행주문화제", 1), ("행주축제", 2)):
    assert len(F.find_city("경기도", "고양시", q)) == n, q
# 이름만 바뀐 축제: 한 묶음에 해마다 한 줄
for sd, sg, q, ys in (("경상북도", "김천시", "연화지 벚꽃축제", {"2025", "2026"}), ("서울특별시", "강북구", "강북페스타", {"2023", "2024"}),
                      ("서울특별시", "서대문구", "서대문독립축제", {"2023", "2025", "2026"}), ("전북특별자치도", "장수군", "쿨밸리", {"2024", "2025"})):
    rs = F.find(sd, sg, q)
    assert len({r["fid"] for r in rs}) == 1 and {str(r["y"]) for r in rs} == ys and len(rs) == len(ys), (q, rs)
# 자기 이름을 정확히 말했는데 여럿에 걸리는 축제가 없음
for r in F.FEST:
    assert len({x["fid"] for x in F.find(r["sido"], r["sigungu"], r["name"])}) == 1, r
    if r.get("city") or " " in r["sigungu"]:
        assert len(F.find_city(r["sido"], r["sigungu"], r["name"])) == 1, r
# 광역시 옆 구: 핵심어가 똑같을 때만, 그 구에 있으면 안 옮김, 도의 시군은 안 봄
assert F.find_metro("부산광역시", "해운대구", "부산불꽃축제") == ("부산광역시", "수영구")
for a in (("부산광역시", "해운대구", "불꽃축제"), ("부산광역시", "해운대구", "벚꽃축제"), ("부산광역시", "수영구", "부산불꽃축제"),
          ("경기도", "수원시", "부산불꽃축제"), ("부산광역시", "해운대구", "")):
    assert F.find_metro(*a) is None, a
metro = [r for r in F.FEST if r["sido"].endswith(("특별시", "광역시"))]
gus = sorted({(r["sido"], r["sigungu"]) for r in metro})
for sd, n, sg in sorted({(r["sido"], r["name"], r["sigungu"]) for r in metro})[::7]:
    for g in [g for s, g in gus if s == sd and g != sg][:4]:
        assert F.find_metro(sd, g, n) in (None, (sd, sg)), (sd, g, n)
# 표에 없는 축제는 이름·지역을 모두 적은 줄만
bad = FD.build([], [{"fid": "가도 나군|봄축제", "y": "2026", "plan_s": "", "s": "2026-04-04", "e": "2026-04-05", "name": "봄축제", "sido": "", "sigungu": ""}])[1]
assert len(bad) == 1
print("빠진 축제 시험 통과")
