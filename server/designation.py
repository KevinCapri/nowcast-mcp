"""인구감소지역·인구감소관심지역 지정 이력(0.7.3, 2026-12-01 확정).

목록은 depop_regions.csv 한 곳에만 두고(시작일·끝일 칸), get_movement 순위와 estimate_life_pop·get_metadata가 함께 읽는다.
- 2021-10-19(2021-10-18 고시) 인구감소지역 89곳 첫 지정
- 2022-02-09 지방소멸대응기금 배분 기준 고시로 인구감소관심지역 18곳(2025-12-31 행정안전부·산업통상부가 같은 기준 — 2021년 10월 인구감소지수 상위 18곳 — 으로 법정 고시. 18곳 명단 원문은 아직 못 봄)
- 2026-10-07 재지정·고시: 인구감소지역 92곳·관심지역 18곳, 그중 여건이 나아진 12곳은 인구활력+지역(지위·지원 5년 유지)
옛 목록 = 2026 목록에서 바뀐 6곳(금정·동두천·통영 관심→감소, 부산 북구·예천·칠곡 관심 신규)을 되돌린 것.
2022-02 보도(관심 18곳 명단)와 하나하나 대조함."""
import csv
from pathlib import Path

import analysis

HERE = Path(__file__).resolve().parent
FIRST, GWANSIM, REDESIGNATED = "2021-10-19", "2022-02-09", "2026-10-07"
CHANGES = (GWANSIM, REDESIGNATED)          # 목록이 바뀐 날(효력 시작)
LIFEPOP_START = "202401"                    # 생활인구 공표 시작 달(감소 89 + 관심 18)
SOURCES = {FIRST: "행정안전부 2021-10-18 인구감소지역 지정·고시",
           GWANSIM: "행정안전부 2022-02-09 지방소멸대응기금 배분 기준 고시(인구감소관심지역)",
           REDESIGNATED: "행정안전부 2026-10-07 인구감소지역·인구감소관심지역 재지정·고시"}
_ROWS = None
INCHEON = {("인천광역시", "동구"), ("인천광역시", "제물포구")}


def rows():
    """[(canon, 종류 '감소'·'관심', 인구활력+ 여부, 시작일, 끝일 또는 '')]"""
    global _ROWS
    if _ROWS is None:
        out = []
        try:
            with open(HERE / "depop_regions.csv", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    out.append((analysis.canon(r["sido"], r["sigungu"]), r["kind"], r["vitality_plus"] == "1",
                                r["start"], r["end"]))
        except OSError:
            pass
        _ROWS = out
    return _ROWS


def at(day):
    """그 날(YYYY-MM-DD)에 효력이 있던 목록 {canon: (종류, 인구활력+)}. 첫 지정 전이면 첫 지정 목록."""
    day = max(day, FIRST)
    return {k: (kind, plus) for k, kind, plus, s, e in rows() if s <= day and (not e or day <= e)}


def source_at(day):
    day = max(day, FIRST)
    return SOURCES[max(d for d in SOURCES if d <= day)]


def counts(lst):
    g = sum(v[0] == "감소" for v in lst.values())
    return g, len(lst) - g, sum(v[1] for v in lst.values())


def lookup(key, lst):
    """key가 그 목록에서 쓰는 이름(개편 앞뒤 이름을 이어 줌: 인천 동구 ↔ 제물포구) → (목록의 이름, 안내) 또는 (None, None)."""
    if key in lst:
        return key, None
    sc = analysis.successor(*key)                    # 데이터는 옛 이름, 목록은 새 이름
    if sc:
        for g in sc[1]:
            k2 = analysis.canon(key[0], g)
            if k2 in lst:
                return k2, f"지금 {'·'.join(sc[1])}"
    for old, (_wo, news, _t) in analysis.SUCCESSOR.items():   # 데이터는 새 이름, 목록은 옛 이름
        if key[1] in news and old[0] == key[0] and analysis.canon(*old) in lst:
            return analysis.canon(*old), f"그때 {old[1]}"
    return None, None


def _ko(d):
    y, m, dd = d.split("-")
    return f"{y}년 {int(m)}월 {int(dd)}일"


def history(sido, sigungu, first=""):
    """그 지역의 지정 이력 문장들(없으면 빈 목록). first: 생활인구가 공표된 첫 달 'YYYYMM'(아직 없으면 빈 글). estimate_life_pop의 '인구감소지역 지정' 칸."""
    key = analysis.canon(sido, sigungu)
    same = INCHEON if key in INCHEON else {key}     # 옛 인천 동구와 제물포구만 이어 봄(옛 중구는 지정된 적 없음)
    mine = [(s, kind, plus) for k, kind, plus, s, e in rows() if k in same]
    if not mine:
        return []
    mine.sort()
    old = [m for m in mine if m[0] < REDESIGNATED]
    new = [m for m in mine if m[0] >= REDESIGNATED]
    name = {"감소": "인구감소지역", "관심": "인구감소관심지역"}
    out = []
    if old:
        s, kind, _ = old[0]
        out.append(f"{_ko(s)}부터 {name[kind]}" + ("(2025년 12월 31일 같은 기준(2021년 10월 인구감소지수 상위 18곳)으로 법정 고시)" if kind == "관심" else "") + "이었어요.")
    if new:
        _, kind, plus = new[0]
        was = old[0][1] if old else None
        if plus:
            core = "인구감소지역 89곳에서 빠졌지만" if kind == "감소" else "관심지역에서 빠졌지만"
            out.append(f"2026년 10월 7일 재지정 기준으로는 {core}, 여건이 나아진 '인구활력+지역'이라 {name[kind]} 지위와 지원을 5년간 그대로 이어 받아요.")
        elif kind == was:
            out.append(f"2026년 10월 7일 재지정에서도 {name[kind]}이에요.")
        elif kind == "감소":
            out.append("2026년 10월 7일 재지정에서 인구감소지역(기준상 89곳)으로 새로 들어왔어요.")
        else:
            out.append("2026년 10월 7일 인구감소관심지역으로 새로 지정됐어요. " + (
                f"생활인구는 {first[:4]}년 {int(first[4:])}월분부터 공표돼요." if first else
                "생활인구는 앞으로 국가데이터처 공표에 들어갈 예정이에요."))
    if key in INCHEON:
        out.append("2026년 7월 1일 인천 구 개편으로 옛 동구가 제물포구(옛 중구 내륙 포함)가 되어, 개편 앞뒤 값은 범위가 달라 바로 비교하지 않아요.")
    return out


SUMMARY = {
    "지정 날짜": ["2021-10-19: 인구감소지역 89곳 첫 지정(2021-10-18 고시)",
               "2022-02-09: 인구감소관심지역 18곳(지방소멸대응기금 배분 기준 고시)",
               "2025-12-31: 인구감소관심지역 지정 고시(행정안전부·산업통상부) — 같은 기준(2021년 10월 인구감소지수 상위 18곳)으로 법적 근거 마련",
               "2026-10-07: 5년 만의 재지정 — 인구감소지역 92곳·인구감소관심지역 18곳, 그중 12곳은 인구활력+지역"],
    "인구활력+지역": "재지정 기준으로는 빠지지만 여건이 나아진 곳이라 지위와 지원을 5년간 유지하는 곳. 감소 3곳(영광군·부산 동구·대구 서구), "
                "관심 9곳(광주 동구·인천 제물포구·대전 대덕구·동구·중구·강릉·속초·인제·경주).",
    "기준상 인구감소지역 89곳 비교(2021 → 2026)": ["새로 들어옴: 부산 금정구·경기 동두천시·경남 통영시(셋 다 옛 관심지역)",
                                       "빠짐: 영광군·부산 동구·대구 서구(인구활력+지역이라 지위는 유지)",
                                       "92곳 = 기준상 89곳 + 인구활력+ 3곳"],
    "관심지역 변화": "새로 지정: 부산 북구·경북 예천군·경북 칠곡군. 지위를 잃은 지역은 감소·관심 모두 없음.",
    "생활인구 공표": "2024년 1월분부터 감소 89곳 + 관심 18곳. 새 지정 반영 시기는 국가데이터처 공표를 따름.",
    "행정구역": "인천 동구(관심)는 2026-07-01부터 제물포구(옛 중구 내륙 포함) — 개편 앞뒤 값은 바로 비교하지 않음.",
    "출처": "; ".join(list(SOURCES.values()) + ["행정안전부·산업통상부 2025-12-31 인구감소관심지역 지정 고시"]),
}
