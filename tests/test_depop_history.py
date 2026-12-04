"""0.7.3 인구감소지역 지정 이력(2026-12-01): 순위 지역 범위가 기간 끝 목록을 따르는지, 지역 이력 문장, 개수.
실행: python tests/test_depop_history.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import analysis as A  # noqa: E402
import designation as D  # noqa: E402
import movement as M  # noqa: E402

# 개수: 기간별 고시와 같아야 함
assert D.counts(D.at("2021-12-01")) == (89, 0, 0)
assert D.counts(D.at("2025-07-31")) == (89, 18, 0)
assert D.counts(D.at("2026-10-07")) == (92, 18, 12)
assert D.counts(D.at("2019-01-01")) == (89, 0, 0)          # 지정 전은 첫 지정 목록

# 이동 자료 흉내: 모든 지정 지역 + 지정 안 된 곳 하나, 2025·2026 주
names = {k for k, *_ in D.rows()} | {("경기도", "수원시"), ("인천광역시", "제물포구")}
weeks = [2019031, 2025071, 2025072, 2026082, 2026101, 2026111, 2026112]
mem = {}
for i, k in enumerate(sorted(names)):
    sd, sg = k
    if (sd, sg) == ("인천광역시", "제물포구"):
        ser = [(w, "", 100 + i) for w in weeks if w >= 2026071]
    elif (sd, sg) == ("인천광역시", "동구"):
        ser = [(w, "", 100 + i) for w in weeks if w < 2026071]
    else:
        ser = [(w, "", 100 + i) for w in weeks]
    mem[(sd, sg)] = ser
A._ALL = mem


def ranked(a, b, area="인구감소지역"):
    r = M.rank(None, "유입", a, b, 200, 1, area, lambda *x: None)
    return r, {row["지역"] for row in r.get("순위", [])}


r, got = ranked(2025071, 2025072)                          # 2025년 7월 → 107곳
assert r["지역 수"] == 107, r["지역 수"]
assert "부산광역시 금정구*" in got and not any("예천" in g for g in got)
assert "옛 이름 안내" not in r and "인구활력+" not in "".join(r["표시"])

r, got = ranked(2026111, 2026112)                          # 2026년 11월 → 110곳
assert r["지역 수"] == 110 and "경상북도 예천군*" in got and "부산광역시 금정구" in got
assert "전라남도 영광군+" in got

r, _ = ranked(2026082, 2026112)                            # 2026-10-07을 걸침
assert any("10월 7일" in n for n in r["지역 범위 안내"])

r, got = ranked(2026082, 2026082)                          # 인천 개편 뒤, 재지정 전 → 제물포구를 옛 동구 자리로
assert r["지역 수"] == 107 and any(g.startswith("인천광역시 제물포구*") for g in got)

r, _ = ranked(2019031, 2019031)                            # 지정 전
assert any("지정(2021년 10월 19일) 전" in n for n in r["지역 범위 안내"])

r, _ = ranked(2025071, 2025072, "인구활력+지역")           # 그때 없던 구분
assert "순위" not in r and "처음 생긴 구분" in r["지역 범위"]

r, got = ranked(2026111, 2026112, "인구활력+지역")
assert r["지역 수"] == 12

r, _ = ranked(2025071, 2025072, "전체")
assert r["지역 수"] == len(names) - 1                      # 2025엔 제물포구 자료 없음(기간 끝에 없는 이름은 뺌)

# 지역 이력 문장
assert "89곳에서 빠졌지만" in D.history("전라남도", "영광군")[1]
assert "새로 들어왔어요" in D.history("경상남도", "통영시")[1]
assert "새로 지정됐어요" in D.history("경상북도", "예천군")[0]
assert len(D.history("인천광역시", "제물포구")) == 3 and D.history("인천광역시", "중구") == []
assert D.history("경기도", "수원시") == []
print("인구감소지역 지정 이력 시험 통과: 기간별 개수·순위 범위(2025 107곳, 2026-11 110곳, 걸침·지정 전·활력+ 안내, 제물포구 이음)·지역 이력 문장")
