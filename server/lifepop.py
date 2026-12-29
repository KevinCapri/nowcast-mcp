"""생활인구 참고 추정: 생활인구가 아직 공표되지 않은 달을 이동 자료와 관광공사 외지인으로 가늠한다.

- 생활인구 = 머문 사람(체류인구) + 주민등록인구 + 등록외국인. 체류인구만 추정한다.
- 공표 지역: 그 지역의 과거 공표값에서 배율을 가져온다(lifepop_own.py).
- 미공표 지역: 공표 지역들에서 배운 공식을 쓴다(lifepop_other.py). 서울은 추정하지 않는다.
- 범위는 '열 번 중 여덟 번' 하나만 말한다. 가운데 값은 크게 반올림해 덧붙인다.
이 파일은 자료를 모아 두 식에 넣고, 결과 문장을 만든다.
"""
import csv
import datetime as dt
import threading
import time
from pathlib import Path

import analysis as A
import feedback
import kst
import lifepop_other as other
import lifepop_own as own
import mart

HERE = Path(__file__).resolve().parent
MIN_MONTHS = 6        # 이 지역 배율을 정하려면 공표된 달이 이만큼 있어야 함


# 생활인구 공표 일정(국가데이터처 보도계획, 2026-11-14 확인): 분기마다 '○분기 생활인구 산정 결과'
# 2025년 3분기 → 2026-02-24, 4분기 → 05-28, 2026년 1분기 → 07-30, 2분기 → 10-29, 3분기 → 12-29 (분기 끝나고 3~5개월 뒤)
SCHEDULE_URL = "https://mods.go.kr/newsPln.es?mid=a10305000000&bid="
KNOWN_RELEASES = {"2024Q1": "2024-07-25", "2024Q2": "2024-10-31", "2024Q3": "2025-03-27",   # 지난 공표는 실제 공표일
                  "2025Q1": "2025-09-25", "2025Q2": "2025-12-09",                            # (보도, 2026-11-25 확인)
                  "2025Q3": "2026-02-24", "2025Q4": "2026-05-28", "2026Q1": "2026-07-30", "2026Q2": "2026-10-29",
                  "2026Q3": "2026-12-28"}   # 2026Q3: 보도계획 12월분 12-28(2026-11-25 확인, 전엔 12-29로 적혀 있었음)


ROUGH_RELEASES = {"2024Q4": "2025년 6월 하순"}     # 6-27 보도에 결과가 나옴, 정확한 날은 행안부 게시판으로 확인할 것


def _planned(db, key):
    """국가데이터처 보도계획에서 읽어 둔 공표일(pipeline/load_release_plan.py → release_plan 표). 없으면 None."""
    if db is None:
        return None
    try:
        r = db.execute("SELECT date FROM release_plan WHERE key=?", (key,)).fetchone()
        return r[0] if r else None
    except Exception:
        return None


def release_info(ym, db=None):
    """그 달이 든 분기의 생활인구가 언제쯤 공표되는지(보도계획 → 적어 둔 날짜 → 과거 간격으로 어림)."""
    y, m = int(ym[:4]), int(ym[4:])
    q = (m - 1) // 3 + 1
    key = f"{y}Q{q}"
    plan = _planned(db, key)
    if plan:
        done = plan <= kst.today().isoformat()
        return {"분기": f"{y}년 {q}분기", "공표일": plan,
                "근거": "실제 공표일(행정안전부·국가데이터처 보도)" if done else "국가데이터처 보도계획(바뀔 수 있음)"}
    if key in KNOWN_RELEASES:
        d = KNOWN_RELEASES[key]
        done = d <= kst.today().isoformat()
        return {"분기": f"{y}년 {q}분기", "공표일": d,
                "근거": "실제 공표일(행정안전부·국가데이터처 보도)" if done else "국가데이터처 공표 일정(바뀔 수 있음)"}
    if key in ROUGH_RELEASES:
        return {"분기": f"{y}년 {q}분기", "공표일": ROUGH_RELEASES[key],
                "근거": "실제 공표 시기(보도로 확인, 정확한 날짜는 확인 전)"}
    end = y * 12 + q * 3          # 분기 마지막 달(1부터 센 달 번호)
    a, b = end + 3, end + 5
    fmt = lambda t: f"{(t - 1) // 12}년 {(t - 1) % 12 + 1}월"
    return {"분기": f"{y}년 {q}분기", "공표 예상": f"{fmt(a)}–{fmt(b)} 말경",
            "근거": "지난 공표 간격(분기 끝나고 3–5개월 뒤)으로 어림. 확정 일정은 국가데이터처 보도계획에서 확인",
            "보도계획": SCHEDULE_URL}


def _codes(db, sido, sigungu, col):
    """지역 연결표의 코드. 시도 이름이 바뀐 지역(전남광주통합특별시·군위)은 옛 이름·새 이름 줄을 모두 합친다
    (2026-11-14 시험 E6: 강진을 '전라남도'로 찾으면 7월 이후가 비어 추정이 막혔음)."""
    out = []
    mem = _MEM.get("region_map")
    for sd, sg in A.variants(sido, sigungu):
        if mem is not None and col in mem["cols"]:
            v = mem["rows"].get((sd, sg), {}).get(col)
            r = (v,) if v is not None else None
        else:
            try:
                r = db.execute(f"SELECT {col} FROM region_map WHERE sido=? AND sigungu=?", (sd, sg)).fetchone()
            except Exception:
                r = None
        if r and r[0]:
            out += [c for c in str(r[0]).split(",") if c]
    return sorted(set(out))


# ── KOSIS 표·지역 연결표를 메모리에 (0.6.4, 2026-11-23) ─────────────────────────────────────
# kosis_* 표에는 색인이 없어(pipeline이 to_sql로 통째로 바꿔 씀) 느린 서버 저장소에서는 읽을 때마다 표 전체를 훑는다.
# 인구감소지역 순위(top=100)가 순위 줄마다 주민·외국인 수를 다시 읽어 37~49초, '지역 성격'도 한 번에 2~5초 걸렸음(B.Box 11-23).
# 서버 시작·자동 갱신 뒤(web.refresh_lists) 한 번에 읽어 표 → 지역 코드 → 항목 → {시점: 합계}로 두고, _by_period는 여기서 꺼낸다.
# 값은 DB에서 읽던 것과 같다(같은 SUM을 코드·항목별로 미리 해 둔 것). 아직 안 올라왔거나 모르는 조건이면 전처럼 DB에서 읽는다.
KOSIS_TABLES = ("kosis_life_pop", "kosis_reg_pop", "kosis_foreigners", "kosis_commute", "kosis_migration")
_MEM = {}
_FILLED = None                       # {(코드, 달)} KOSIS에 없어 행정안전부 엑셀 값으로 채운 줄(pipeline/load_kosis.py)
MOIS = "행정안전부 「인구감소지역 생활인구 산정 결과」"


def _read_filled(db):
    try:
        return {(str(c), str(p)) for c, p in db.execute("SELECT C1, PRD_DE FROM kosis_life_pop WHERE ITM_NM LIKE '%행정안전부%'")}
    except Exception:
        return set()


def filled_months(db, sido, sigungu):
    """이 지역에서 행정안전부 값으로 채운 달들."""
    rows = _read_filled(db) if _FILLED is None else _FILLED
    codes = set(map(str, _codes(db, sido, sigungu, "life_pop"))) if rows else ()
    return {p for c, p in rows if c in codes}


def load_memory(db):
    """KOSIS 표 5개와 지역 연결표를 한 번에 읽어 메모리에 둔다. 자료가 바뀌면 다시 부른다. 읽은 표 수를 돌려준다."""
    global _FILLED
    _FILLED = _read_filled(db)
    _fit_mem.clear()                 # 0.6.5: 새 자료로 미공표 지역 공식을 다시 맞추게
    new = {}
    for t in KOSIS_TABLES:
        try:
            agg = {}
            for c1, itm, prd, v in db.execute(f"SELECT C1, ITM_ID, PRD_DE, SUM(CAST(DT AS REAL)) FROM {t} "
                                              "GROUP BY C1, ITM_ID, PRD_DE"):
                if v is not None:
                    agg.setdefault(str(c1), {}).setdefault(str(itm), {})[str(prd)] = v
            new[t] = agg
        except Exception as e:          # 표가 없거나 모양이 다르면 그 표만 DB에서 읽게 둠
            print(f"[lifepop] {t} 메모리 올리기 건너뜀", repr(e), flush=True)
    try:
        cur = db.execute("SELECT * FROM region_map")
        cols = [d[0] for d in cur.description]
        rows = {}
        for r in cur.fetchall():
            d = dict(zip(cols, r))
            rows.setdefault((d.get("sido"), d.get("sigungu")), d)   # DB의 fetchone처럼 처음 줄
        new["region_map"] = {"cols": set(cols), "rows": rows}
    except Exception as e:
        print("[lifepop] region_map 메모리 올리기 건너뜀", repr(e), flush=True)
    _MEM.clear()
    _MEM.update(new)
    return len(new)


def _item_of(extra):
    """_by_period의 extra 조건 → 메모리에서 쓸 항목(None=모든 항목 합). 모르는 조건이면 False(DB에서 읽기)."""
    e = " ".join(extra.split())
    if not e:
        return None
    if e.startswith("AND ITM_ID='") and e.endswith("'") and e.count("'") == 2:
        return e[len("AND ITM_ID='"):-1]
    return False


def _by_period(db, table, codes, extra=""):
    if not codes:
        return {}
    mem, itm = _MEM.get(table), _item_of(extra)
    if mem is not None and itm is not False:
        out = {}
        for c1 in set(map(str, codes)):
            for it, ser in mem.get(c1, {}).items():
                if itm is None or it == itm:
                    for p, v in ser.items():
                        out[p] = out.get(p, 0.0) + v
        return out
    q = (f"SELECT PRD_DE, SUM(CAST(DT AS REAL)) FROM {table} WHERE C1 IN ({','.join('?' * len(codes))}) {extra} "
         "GROUP BY PRD_DE")
    return {str(p): v for p, v in db.execute(q, codes).fetchall() if v is not None}


def _lunar_months(db):
    try:
        rows = db.execute("SELECT day FROM holidays WHERE name LIKE '%설날%' OR name LIKE '%추석%'").fetchall()
    except Exception:
        return set()
    return {str(d[0]).replace("-", "")[:6] for d in rows}


def _latest_le(d, key):
    ks = [k for k in d if k <= key]
    return d[max(ks)] if ks else None


# ---------- 재료(0.9.1): 식은 lifepop_own.py(공표 지역)·lifepop_other.py(미공표 지역), 여기서는 자료를 모아 넣기만 ----------
def _move_month(db, sido, sigungu):
    """{YYYYMM: 바깥에서 들어온 이동의 하루 평균} — 두 달에 걸친 주는 날짜만큼 나눠 넣고, 그 달 날짜가 다 찬 달만."""
    return own.move_by_month([(dt.date.fromisoformat(A.week_dates(wo)[:10]), v) for wo, _, v in A.series(db, sido, sigungu)])


_COMMUTERS = _POS = None


def _commuters(sido, sigungu):
    """(출근, 등교) 다른 지역에서 이 지역으로 오는 사람(명). 없으면 None. commuters.csv(인구총조사, 쓴 해는 표의 src)."""
    global _COMMUTERS
    if _COMMUTERS is None:
        with open(HERE / "commuters.csv", encoding="utf-8") as f:
            _COMMUTERS = {A.canon(r["sido"], r["sigungu"]): (float(r["commute"]), float(r["school"])) for r in csv.DictReader(f)}
    return _COMMUTERS.get(A.canon(sido, sigungu))


def _positions():
    """{canon 지역: (위도, 경도)} 시군구 대표 좌표(어림, 이웃 지역까지 거리에만 씀)."""
    global _POS
    if _POS is None:
        with open(HERE / "region_pos.csv", encoding="utf-8") as f:
            _POS = {A.canon(r["sido"], r["sigungu"]): (float(r["lat"]), float(r["lon"])) for r in csv.DictReader(f)}
    return _POS


def _pos(sido, sigungu):
    p = _positions()
    return p.get(A.canon(sido, sigungu)) or p.get(A.canon(sido, sigungu.split(" ")[0]))


# 등록외국인이 구별로 나오지 않는 새 구: (옛 시·구, 함께 나눌 구). 옛 값을 주민등록인구 비율로 나눈다(어림).
FOREIGN_SPLIT = {
    **{("경기도", f"화성시 {g}"): (("화성시",), tuple(f"화성시 {x}" for x in ("만세구", "효행구", "병점구", "동탄구")))
       for g in ("만세구", "효행구", "병점구", "동탄구")},
    **{("인천광역시", g): (("중구", "동구"), ("제물포구", "영종구")) for g in ("제물포구", "영종구")},
    **{("인천광역시", g): (("서구",), ("서해구", "검단구")) for g in ("서해구", "검단구")},
}


def _reg(db, sido, sigungu):
    jumin = _by_period(db, "kosis_reg_pop", _codes(db, sido, sigungu, "reg_pop"))
    frn = _by_period(db, "kosis_foreigners", _codes(db, sido, sigungu, "foreigners"))
    return jumin, frn


def _residents(db, sido, sigungu):
    """(주민등록인구 {달: 명}, 등록외국인 {해: 명}, 외국인을 어림으로 나눴나)"""
    jumin, frn = _reg(db, sido, sigungu)
    split = FOREIGN_SPLIT.get((sido, sigungu))
    if frn or not split or not jumin:
        return jumin, frn, False
    olds, gus = split
    total = {}
    for o in olds:
        for y, v in _reg(db, sido, o)[1].items():
            total[y] = total.get(y, 0) + v
    each = [_reg(db, sido, g)[0] for g in gus]
    last = max(jumin)
    everyone = sum(x.get(last, 0) for x in each)
    if not total or not everyone:
        return jumin, frn, False
    return jumin, {y: v * jumin[last] / everyone for y, v in total.items()}, True


def _materials(db, sido, sigungu, months, move, jumin, frn, visitor):
    """{달: (주민+외국인, 재료)}. 주민·외국인이나 이동 자료가 없는 달은 뺀다."""
    com = _commuters(sido, sigungu) or (0.0, 0.0)
    out = {}
    for m in months:
        j, f = _latest_le(jumin, m), _latest_le(frn, m[:4])
        if j is None or f is None or m not in move:
            continue
        out[m] = (j + f, own.materials(m, j + f, own.daily_commuters(m, *com), _wd_ratio(db, m), move[m], visitor.get(m)))
    return out


# ---------- 결과 문장 ----------
RANGE_KEY = "추정 범위(명, 과거 열 번 중 여덟 번)"
MID_KEY = "가운데 값(명, 크게 반올림)"
PAST_KEY = "그 전 달까지만 알았다면 냈을 범위(명)"      # 공표된 달에 붙이는 추정(with_estimate) — 주의 상자가 안 붙게 이름을 달리함
SAY_KEY = "이용자에게 할 말"
UNCHECKED = "공표값이 없어 맞는지 확인할 수 없는 추정이에요."
ROUGHER = "다른 달보다 더 빗나갈 수 있어요"


def _man(v):
    """생활인구를 '113만'처럼. 50만 아래는 소수 한 자리."""
    x = v / 10000
    return f"{x:,.0f}만" if x >= 50 else f"{x:.1f}만"


def _mid(v):
    """가운데 값은 앞 두 자리만 남김(약 120만)."""
    k = 10 ** (len(str(int(v))) - 2)
    return int(round(v / k) * k)


def _mid_ko(v):
    x = _mid(v) / 10000
    return f"{x:,.0f}만" if x >= 10 else f"{x:.1f}만"


def _say(rng, est, published, why=None):
    s = (f"약 {_man(rng[0])}–{_man(rng[1])} 명으로 추정돼요. 가운데 값은 약 {_mid_ko(est)} 명이에요. "
         "같은 방법으로 지난 달들을 맞혀 봤더니, 열 번 중 여덟 번은 실제 값이 이런 범위 안에 들었어요.")
    if not published:
        s = s.replace("지난 달들을", "생활인구가 공표된 다른 지역들을") + " " + UNCHECKED
    if why:
        s += f" {why}이라 {ROUGHER}."
    return s


def estimate(db, sido, sigungu, ym, force=False):
    """ym: 'YYYYMM'. force=True면 이미 공표된 달도 그 전 달까지만 알았다고 보고 추정한다(여러 달 보기의 with_estimate)."""
    lp_codes = _codes(db, sido, sigungu, "life_pop")
    if not lp_codes:
        return estimate_unpublished(db, sido, sigungu, ym)
    live = _by_period(db, "kosis_life_pop", lp_codes, "AND ITM_ID='T001'")
    if ym in live and not force:
        return {"지역": f"{sido} {sigungu}", "달": ym, "공표된 생활인구": round(live[ym]), "공표": release_info(ym, db),
                "안내": "이미 공표된 달이라 추정하지 않는다. 공표 값(" + (MOIS if ym in filled_months(db, sido, sigungu) else "국가데이터처 생활인구, KOSIS") + ")을 그대로 쓸 것."}
    if live and len(live) < MIN_MONTHS and not force:
        return _just_started(estimate_unpublished(db, sido, sigungu, ym), min(live), len(live), ym, db)
    move = _move_month(db, sido, sigungu)
    if ym not in move:
        return {"error": _no_move(sido, sigungu, ym)}
    jumin, frn, _ = _residents(db, sido, sigungu)
    known = sorted(m for m in live if m < ym)
    if len(known) < MIN_MONTHS:
        return feedback.cant({"error": "공표된 달이 부족해 비율을 정할 수 없다."}, "공표 달 부족")
    months = known[-(own.WINDOW + 3):] + [ym]         # 배율을 정하는 데 드는 달: 최근 12달, 작년 같은 달과 그 앞뒤
    M = _materials(db, sido, sigungu, months, move, jumin, frn, _dl_month(db, sido, sigungu, months))
    if ym not in M:
        return feedback.cant({"error": "주민등록인구나 등록외국인 자료가 없어 추정할 수 없다."}, "주민·외국인 자료 없음")
    lunar = _lunar_months(db)
    mats = {m: x for m, (_, x) in M.items()}
    r = own.predict(ym, known, mats, own.scales({m: live[m] for m in known}, mats), lunar)
    if r is None:
        return feedback.cant({"error": "공표된 달이 부족해 비율을 정할 수 없다."}, "공표 달 부족")
    est, used, how = r
    base = M[ym][0]
    lo, hi = own.live_range(est, base, used, own.lost_holiday(ym, lunar))
    why = own.rougher(ym, lunar)
    j, f = _latest_le(jumin, ym), _latest_le(frn, ym[:4])
    notes = [f"{why}이라 {ROUGHER}. 범위와 함께 이 점을 말할 것."] if why else []
    if "visitor" not in used and _codes(db, sido, sigungu, "datalab"):
        notes.append(LATER)
    return {
        "지역": f"{sido} {sigungu}",
        "달": ym,
        SAY_KEY: _say((lo, hi), est, True, why),
        RANGE_KEY: [round(lo, -2), round(hi, -2)],
        MID_KEY: _mid(est),
        "머문 사람(체류인구) 추정 범위(명, 비공식)": [round(lo - base, -2), round(hi - base, -2)],
        "범위를 정한 근거": "생활인구가 공표된 지역들의 2025년 1월–2026년 9월을 그 전에 공표된 달만 보고 맞혀 본 결과(열 번 중 여덟 번)",
        "등급": "A(공표 지역의 아직 공표 전 달)",
        "추정 방법": METHOD_OWN[used],
        "추정에 쓴 배율": how,
        "그 달 하루 평균 외부 유입(건)": round(move[ym]),
        "주민등록인구(명, 공표)": round(j),
        "등록외국인(명, 공표, 연)": round(f),
        "보고서용 표기 예": (f"{sido} {sigungu} {ym[:4]}년 {int(ym[4:])}월 생활인구 비공식 참고 추정치 "
                       f"약 {_man(lo)}–{_man(hi)} 명(빅데이터 Insight: 지역별 유입인구 계산, 공표 전 값)"),
        "가장 최근 공표 달": known[-1],
        "이 달 생활인구 공표": release_info(ym, db),
        "주의": notes + [
            "이 값은 서비스가 계산한 비공식 참고 추정치다. 공표된 생활인구가 아니다. 공표되면 공표 값을 쓸 것"
            "('이 달 생활인구 공표'의 날짜를 함께 알려 줄 것).",
            "'신뢰구간'·'오차범위'라고 부르지 말고 '열 번 중 여덟 번은 이런 범위 안'이라고 말할 것.",
            "주민등록인구·등록외국인은 공표 통계, 체류인구 몫만 추정이다. 체류인구를 말할 때도 '참고 추정'이라고 밝힐 것.",
            "일반적인 한계: 잠깐 들르는 이동이 많은 길목 지역은 높게 나올 수 있다(생활인구는 하루 3시간 이상 체류, "
            "나우캐스트는 30분). 이 지역이 그렇다는 뜻은 아니니 지역 사정을 지어내 붙이지 말 것.",
        ],
    }


def first_month(db, sido, sigungu):
    """생활인구가 공표된 첫 달 'YYYYMM'. 공표되지 않은 지역이면 빈 글."""
    codes = _codes(db, sido, sigungu, "life_pop")
    return min(_by_period(db, "kosis_life_pop", codes, "AND ITM_ID='T001'"), default="") if codes else ""


def _started_text(first, n):
    return f"이 지역은 생활인구가 {first[:4]}년 {int(first[4:])}월분부터 공표되어, 아직 {n}개월치뿐이다."


def _just_started(r, first, n, ym, db):
    """공표를 막 시작한 지역(공표된 달이 MIN_MONTHS보다 적음): 이 지역 비율을 못 정하므로, 달이 쌓일 때까지 미공표 지역 방법의
    결과를 쓰고 '공표되지 않은 지역'이라는 말만 사실에 맞게 바꾼다(숫자·범위는 그대로)."""
    if "공표" not in r:                      # 이동 자료가 모자라는 등 그 달을 아예 못 내는 경우
        return r
    out = {**r, "공표": _started_text(first, n)}
    if RANGE_KEY not in r:                   # 추정하지 않는 지역
        return out
    out["등급"] = "공표를 막 시작한 지역(다른 지역에서 배운 공식)"
    out["이 달 생활인구 공표"] = release_info(ym, db) if ym >= first else {"공표": "이 지역의 공표가 시작되기 전 달이라 공표 값이 없음"}
    out[SAY_KEY] = r[SAY_KEY].replace(UNCHECKED, "이 지역은 공표를 막 시작해서 얼마나 맞는지는 아직 알 수 없어요.")
    out["보고서용 표기 예"] = r["보고서용 표기 예"].replace(REPORT_UNPUB, "공표를 막 시작한 지역, 다른 지역에서 배운 공식으로 계산한 추정")
    out["주의"] = ["공표를 막 시작한 지역의 비공식 참고 추정치다. 공표된 달이 적어 이 지역에서 얼마나 맞는지는 아직 알 수 없다."
                 if x.startswith("생활인구가 공표되지 않는 지역의") else x for x in r["주의"]]
    return out


NO_MOVE = "그 달 이동 자료가 아직 다 들어오지 않아 추정할 수 없다(그 달의 모든 날짜가 들어온 뒤에 추정한다)."


def _no_move(sido, sigungu, ym):
    """그 달 이동 자료가 없는 까닭. 구 개편으로 사라진 이름이면 새 이름으로 이끈다(인천 중구·동구·서구, 2026-07부터)."""
    s = A.successor(sido, sigungu)
    y, m = (int(x) for x in s[2].split(".")[:2]) if s else (9999, 1)
    if int(ym[:4]) * 100 + int(ym[4:6]) < y * 100 + m:
        return NO_MOVE
    return (f"{sigungu}는 구 개편으로 {y}년 {m}월부터 {'·'.join(s[1])}(으)로 바뀌어, 그 뒤 달은 새 이름으로만 볼 수 있다. "
            f"이 사정을 말하고 새 이름으로 다시 부를 것: {', '.join(s[1])}.")


LATER = ("관광공사 값이 나오면 더 정확한 방법으로 다시 계산되어 숫자가 달라질 수 있어요"
         "(관광공사 값은 약 한 달 늦게 나옴).")
REPORT_UNPUB = "공표되지 않는 지역, 다른 지역에서 배운 공식으로 계산해 맞았는지 확인할 수 없는 추정"
_COMMON = ("바깥에서 들어온 이동에서 날마다 되풀이되는 출근·등교 몫을 빼고, 출근·등교하는 사람은 한 번만 더한다")
METHOD_OWN = {
    ("move", "visitor"): _COMMON + ". 여기에 한국관광공사 외지인으로 낸 값을 25% 섞는다. 사람 수로 바꾸는 배율은 이 지역의 과거 공표값에서 가져온다. "
                         "생활인구 = 머문 사람(체류인구) + 주민등록인구 + 등록외국인",
    ("move",): _COMMON + ". 사람 수로 바꾸는 배율은 이 지역의 과거 공표값에서 가져온다. 생활인구 = 머문 사람(체류인구) + 주민등록인구 + 등록외국인",
}
METHOD_OTHER = {
    ("move", "visitor"): "이동과 외지인을 반반 섞은 방법",
    ("move",): "이동만 쓴 방법(관광공사 값이 아직 없는 달)",
}
METHOD_OTHER_LONG = ("사람 수로 바꾸는 공식은 생활인구가 공표된 지역들에서 배우고, 가까운 공표 지역들이 같은 방법으로 빗나간 만큼 옮긴다. "
                     "생활인구 = 머문 사람(체류인구) + 주민등록인구 + 등록외국인")


# ---------- 생활인구가 공표되지 않은 지역 ----------
def commute_share(db, sido, sigungu):
    """타지역 통근 비율(%, 지역별고용조사 최근 반기). 없으면 None."""
    codes = _codes(db, sido, sigungu, "commute")
    try:
        cm = _by_period(db, "kosis_commute", codes, "AND ITM_ID='T30'")
        ce = _by_period(db, "kosis_commute", codes, "AND ITM_ID='T10'")
    except Exception:
        return None
    common = set(cm) & set(ce)
    if not common:
        return None
    p = max(common)
    return round(cm[p] / ce[p] * 100, 1) if ce[p] else None


def _wd_ratio(db, ym):
    """그 달 날짜 중 근무일(주말·공휴일 뺌) 몫."""
    import calendar
    import datetime as dt
    try:
        import daily
        hol = daily.holidays(db)
    except Exception:
        hol = {}
    y, m = int(ym[:4]), int(ym[4:])
    n = calendar.monthrange(y, m)[1]
    w = sum(1 for d in range(1, n + 1)
            if dt.date(y, m, d).weekday() < 5 and dt.date(y, m, d) not in hol)
    return w / n


def _dl_month(db, sido, sigungu, months=None):
    """관광공사 외지인 하루 평균(명), 그 달 날짜가 다 찬 달만. {YYYYMM: 값}
    months(YYYYMM 목록)를 주면 그 기간만 읽는다(0.6.5 배포 뒤: 2018년부터 통째로 읽어 첫 추정이 4분 넘게 걸렸음)."""
    import calendar
    codes = _codes(db, sido, sigungu, "datalab")
    if not codes:
        return {}
    try:
        q = (f"SELECT day, SUM(touNum) FROM datalab_daily WHERE signguCode IN "
             f"({','.join('?' * len(codes))}) AND touDivCd=2")
        args = list(codes)
        if months:
            a, b = min(months), max(months)
            q += " AND day >= ? AND day <= ?"
            args += [f"{a[:4]}-{a[4:]}-01", f"{b[:4]}-{b[4:]}-31"]
        agg = {}
        for day, v in db.execute(q + " GROUP BY day", args):
            d = str(day).replace("-", "")
            agg.setdefault(d[:6], []).append(v or 0)
    except Exception:
        return {}
    return {ym: sum(vs) / len(vs) for ym, vs in agg.items()
            if len(vs) == calendar.monthrange(int(ym[:4]), int(ym[4:]))[1]}


_FIT_TTL = 6 * 3600
_fit_mem = {}      # "all" → (시각, 결과). 공표 지역마다 표를 읽어 만드는 일이라 6시간 재사용, 서버 시작·자동 갱신 뒤(load_memory) 비움
_fit_lock = threading.Lock()


def _fit(db):
    """미공표 지역 공식. 마트(M11)에 있으면 그것을, 없으면 지금 맞춘다."""
    m = mart.fit("all")
    if m is not mart.MISS:
        return m
    with _fit_lock:
        hit = _fit_mem.get("all")
        if hit and time.time() - hit[0] < _FIT_TTL:
            return hit[1]
        out = _fit_build(db)
        _fit_mem["all"] = (time.time(), out)
        return out


def warm_fits(db):
    """서버 시작·자동 갱신 뒤 미공표 지역 공식을 미리 맞춰 둠(첫 이용자가 기다리지 않게)."""
    try:
        _fit(db)
    except Exception as e:
        print("[lifepop] 공식 미리 맞추기 실패", repr(e), flush=True)


def _fit_build(db):
    """공표 지역들의 최근 12달로 공식을 맞춘다. 공표된 달이 12달이 안 되는 지역은 뺀다."""
    seen, rows = set(), []
    for sd, sg in db.execute("SELECT sido, sigungu FROM region_map WHERE life_pop IS NOT NULL AND life_pop<>''").fetchall():
        k = A.canon(sd, sg)
        if k in seen:
            continue
        seen.add(k)
        share, com = _share(db, sd, sg)[0], _commuters(sd, sg)
        live = _by_period(db, "kosis_life_pop", _codes(db, sd, sg, "life_pop"), "AND ITM_ID='T001'")
        last12 = sorted(live)[-own.WINDOW:]
        if share is None or not com or len(last12) < own.WINDOW:
            continue
        jumin, frn, _ = _residents(db, sd, sg)
        M = _materials(db, sd, sg, last12, _move_month(db, sd, sg), jumin, frn, _dl_month(db, sd, sg, last12))
        for m, (base, x) in M.items():
            rows.append({"key": "|".join(k), "live": live[m], "base": base, "mats": x, "out_rate": share / 100,
                         "commute": com[0], "school": com[1]})
    if len({r["key"] for r in rows}) < 20:
        return None
    return other.learn(rows)


# 지역별고용조사 시군 표에 없는 곳의 타지역 통근 비율(%)과 출처
SHARE_FALLBACK = {
    ("세종특별자치시", "세종특별자치시"): (32.3, "인구총조사 2020, 다른 시도로 출근"),   # 지역 목록의 이름
    ("세종특별자치시", "세종시"): (32.3, "인구총조사 2020, 다른 시도로 출근"),
    ("인천광역시", "제물포구"): (60.0, "옛 인천 동구 값(지역별고용조사, 2026-07 구 개편 전)"),
    ("인천광역시", "영종구"): (33.0, "옛 인천 중구 값(지역별고용조사, 2026-07 구 개편 전)"),
    ("인천광역시", "서해구"): (50.0, "옛 인천 서구 값(지역별고용조사, 2026-07 구 개편 전)"),
    ("인천광역시", "검단구"): (50.0, "옛 인천 서구 값(지역별고용조사, 2026-07 구 개편 전)"),
}


def _share(db, sido, sigungu):
    """(타지역 통근 비율 %, 출처). 없으면 (None, None)."""
    share = commute_share(db, sido, sigungu)
    if share is not None:
        return share, "지역별고용조사(최근 반기)"
    return next((v for (sd, sg), v in SHARE_FALLBACK.items() if A.canon(sd, sg) == A.canon(sido, sigungu)), (None, None))


def estimate_unpublished(db, sido, sigungu, ym):
    base = {"지역": f"{sido} {sigungu}", "달": ym, "공표": "이 지역은 아직 생활인구가 공표되지 않았다(까닭은 '인구감소지역 지정' 칸)."}
    if sido == "서울특별시":
        return feedback.cant({**base, "추정": "하지 않음(서울)", SAY_KEY: (
            "서울은 아직 생활인구를 추정하지 않아요. 서울에는 생활인구가 공표된 구가 없어서 계산이 맞는지 확인할 수 없고, "
            f"다른 자료와 비교해 보니 구마다 차이가 컸어요. 대신 {sigungu}에 바깥에서 들어온 이동이 평소보다 많았는지는 알려 드릴 수 있어요."),
            "이유": "숫자를 지어내지 말고 '이용자에게 할 말'을 전한 뒤, 이용자가 원하면 analyze_period로 외부 유입의 평소 대비 변화를 보여 줄 것."},
            "서울 추정 안 함")
    share, share_src = _share(db, sido, sigungu)
    com = _commuters(sido, sigungu)
    if share is None or not com:
        return feedback.cant({**base, "추정": "하지 않음",
                "이유": "출퇴근 자료가 없어 추정 공식을 쓸 수 없다. 숫자를 지어내지 말 것."}, "통근 비율 자료 없음")
    move = _move_month(db, sido, sigungu)
    if ym not in move:
        return {"error": _no_move(sido, sigungu, ym)}
    jumin, frn, split = _residents(db, sido, sigungu)
    M = _materials(db, sido, sigungu, [ym], move, jumin, frn, _dl_month(db, sido, sigungu, [ym]))
    if ym not in M:
        return feedback.cant({"error": "주민등록인구나 등록외국인 자료가 없어 추정할 수 없다."}, "주민·외국인 자료 없음")
    F = _fit(db)
    if not F:
        return {"error": "추정 공식을 맞출 공표 지역 자료가 모자란다."}
    r = other.predict(F, M[ym][1], M[ym][0], share / 100, *com, _pos(sido, sigungu), {"|".join(k): v for k, v in _positions().items()})
    if r is None:
        return feedback.cant({"error": "출퇴근 몫을 빼면 남는 이동이 없어 추정할 수 없다."}, "추정값 못 냄")
    lo, hi = r["range"]
    j, f = _latest_le(jumin, ym), _latest_le(frn, ym[:4])
    notes = [
        "생활인구가 공표되지 않는 지역의 비공식 참고 추정치다. 실제 값이 한 번도 없어 맞았는지 확인할 수 없는 추정이다.",
        "공식은 대부분 인구감소지역인 공표 지역에서 배웠다. 인구가 늘거나 도시 성격이 강한 지역은 더 빗나갈 수 있다.",
        "보고서에 '생활인구 ○만 명'으로 쓰지 말 것. 쓰려면 '비공식 참고 추정치'라고 밝히고 범위·계산 방법을 함께 적을 것.",
    ]
    if "visitor" not in r["used"] and _codes(db, sido, sigungu, "datalab"):
        notes.insert(0, LATER)
    if split:
        notes.append("등록외국인은 구별 값이 아직 없어, 나뉘기 전 시·구의 값을 주민등록인구 비율로 나눈 어림값이다.")
    try:
        w = db.execute("SELECT weekend_ratio FROM region_rhythm WHERE sido=? AND sigungu=?", (sido, sigungu)).fetchone()
        if w and w[0] and w[0] >= 1.5:
            notes.insert(1, f"주말 외지인이 평일의 {w[0]:.1f}배인 주말형(관광형) 지역이라 더 빗나갈 수 있다.")
    except Exception:
        pass
    return {
        **base,
        "등급": "B(미공표 지역, 다른 지역에서 배운 공식)",
        SAY_KEY: _say((lo, hi), r["live"], False),
        RANGE_KEY: [round(lo, -2), round(hi, -2)],
        MID_KEY: _mid(r["live"]),
        "머문 사람(체류인구) 추정 범위(명, 비공식)": [round(lo - M[ym][0], -2), round(hi - M[ym][0], -2)],
        "범위를 정한 근거": f"생활인구가 공표된 지역 {F['n_regions']}곳을 한 곳씩 가리고 같은 방법으로 맞혀 본 결과(열 번 중 여덟 번)",
        "추정 방법": METHOD_OTHER[r["used"]] + ". " + _COMMON + ". " + METHOD_OTHER_LONG,
        "쓴 방법": METHOD_OTHER[r["used"]],
        "그 달 하루 평균 외부 유입(건)": round(move[ym]),
        "주민등록인구(명, 공표)": round(j),
        "등록외국인(명" + (", 어림)" if split else ", 공표, 연)"): round(f),
        "타지역 통근 비율(%)": share,
        "통근 비율 출처": share_src,
        "보고서용 표기 예": (f"{sido} {sigungu} {ym[:4]}년 {int(ym[4:])}월 생활인구 비공식 참고 추정치 "
                       f"약 {_man(lo)}–{_man(hi)} 명({REPORT_UNPUB}, 빅데이터 Insight: 지역별 유입인구 계산)"),
        "주의": notes,
    }


# ---------- 구가 있는 시(수원·창원 등): 구마다 + 합계 ----------
CITY_MONTHS = 6       # 구마다 셈하므로 한 번에 볼 달 수를 줄임
CITY_NOTE = "여러 구에 간 사람은 겹쳐 세어진 합계예요."


def estimate_city(db, sido, sigungu, gus, a, b):
    """시 전체: 구마다 추정하고 합계를 붙인다. 생활인구 공표도 지역 값을 그대로 더한다(겹친 사람을 빼지 않음)."""
    out = {"지역": f"{sido} {sigungu}(시 전체)", "공표": "이 시의 구들은 생활인구가 공표되지 않는다."}
    lines, notes, method, why = [], [], set(), ""
    for ym in months_between(a, b):
        each = {g: estimate_unpublished(db, sido, g, ym) for g in gus}
        line, bad = {"달": _dash(ym)}, [g for g, r in each.items() if RANGE_KEY not in r]
        if bad:
            r = each[bad[0]]
            why = str(r.get("error") or r.get("이유") or "자료 부족")
            line["추정"] = f"못 함({why})"
        else:
            lo, hi = (sum(r[RANGE_KEY][i] for r in each.values()) for i in (0, 1))
            mid = sum(r[MID_KEY] for r in each.values())
            line.update({RANGE_KEY: [lo, hi], MID_KEY: _mid(mid),
                         "구마다": {g.split(" ", 1)[1]: f"약 {_man(r[RANGE_KEY][0])}–{_man(r[RANGE_KEY][1])} 명" for g, r in each.items()}})
            say = _say((lo, hi), mid, False).replace("약 ", f"{sigungu}의 구를 모두 더하면 약 ", 1) + " " + CITY_NOTE
            method |= {r["추정 방법"] for r in each.values()}
            notes += [n for r in each.values() for n in r["주의"] if n not in notes]
        lines.append(line)
    if not method:
        return {"error": why}
    if len(lines) == 1:
        out.update({SAY_KEY: say, **lines[0]})
    else:
        out["달마다"], out["비교할 때 지킬 것"] = lines, COMPARE_RULE
    out.update({"등급": "B(미공표 지역, 다른 지역에서 배운 공식)", "합계 읽는 법": CITY_NOTE + " 실제 사람 수보다 커요. 합계를 말할 때 이 문장을 함께 말할 것.",
                "추정 방법": sorted(method), "주의": notes})
    return out


# ---------- 여러 달 한 번에(2026-11-25 확정) ----------
MAX_MONTHS = 36
COMPARE_RULE = ("공표 달과 추정 달을 비교할 때는 한쪽은 공표 값, 한쪽은 추정 범위라고 함께 말할 것. "
                "추정 범위가 비교하는 공표 값을 포함하면 늘었다·줄었다고 단정하지 말 것"
                "(예: 6월 공표 19.0만 vs 7월 추정 17–19만 → 늘었는지 줄었는지 말하기 어려움, 22–25만 → 늘었을 가능성이 큼). "
                "추정 달끼리 비교할 때도 두 범위가 겹치면 늘었다·줄었다고 말하지 말 것(예: 8월 17–19만 vs 9월 16–18만 → 말하기 어려움).")


def months_between(a, b):
    """'YYYYMM' a–b(포함) 달 목록."""
    ya, ma, yb, mb = int(a[:4]), int(a[4:]), int(b[:4]), int(b[4:])
    out = []
    t, end = ya * 12 + ma - 1, yb * 12 + mb - 1
    while t <= end:
        out.append(f"{t // 12}{t % 12 + 1:02d}")
        t += 1
    return out


def _dash(ym):
    return f"{ym[:4]}-{ym[4:]}"


def _when(info):
    return info.get("공표일") or info.get("공표 예상")


def estimate_range(db, sido, sigungu, a, b, with_estimate=False):
    """a–b('YYYYMM') 여러 달을 한 번에. 공통 안내는 맨 위 한 번, 달마다 짧은 줄 하나(왼쪽 공표 값, 오른쪽 추정 범위)."""
    months = months_between(a, b)
    head = {"지역": f"{sido} {sigungu}", "기간": f"{_dash(a)} – {_dash(b)}({len(months)}개월)"}
    codes = _codes(db, sido, sigungu, "life_pop")
    live = _by_period(db, "kosis_life_pop", codes, "AND ITM_ID='T001'") if codes else {}
    started = _started_text(min(live), len(live)) if live and len(live) < MIN_MONTHS else ""    # 공표를 막 시작한 지역
    published = bool(codes) and not started
    lines, notes, basis, how, methods = [], [], set(), set(), {}
    for ym in months:
        r = estimate(db, sido, sigungu, ym)
        line = {"달": _dash(ym)}
        if "공표된 생활인구" in r:
            line["공표 값(명)"] = r["공표된 생활인구"]
            line["공표일"] = _when(r["공표"])
            if with_estimate:
                e = estimate(db, sido, sigungu, ym, force=True)
                if RANGE_KEY in e:
                    line[PAST_KEY] = e[RANGE_KEY]
                    line["그때 냈을 " + MID_KEY] = e[MID_KEY]
                    line["추정과 공표 차이(%)"] = round((e[MID_KEY] / r["공표된 생활인구"] - 1) * 100, 1)
                else:
                    line["추정"] = "못 함(" + str(e.get("error") or e.get("이유") or "자료 부족") + ")"
        elif RANGE_KEY in r:
            line[RANGE_KEY] = r[RANGE_KEY]
            line[MID_KEY] = r[MID_KEY]
            if published:
                line["공표 예정"] = _when(r["이 달 생활인구 공표"])
                basis.add(r["범위를 정한 근거"])
                how.add(r["추정 방법"])
                hard = [n for n in r["주의"] if ROUGHER in n]
                if hard:
                    line["주의"] = hard[0].split(". ")[0]
                notes.extend(n for n in r["주의"] if n not in hard and n not in notes)
            else:
                line["쓴 방법"] = r["쓴 방법"]
                if started and ym >= min(live):
                    line["공표 예정"] = _when(r["이 달 생활인구 공표"])
                methods.setdefault(r["쓴 방법"], r)
                notes.extend(n for n in r["주의"] if n not in notes)
        elif started and str(r.get("추정", "")).startswith("하지 않음"):      # 공표된 달이 섞여 있어 달마다 적음
            line["추정"] = r["추정"]
            notes.extend(x for x in [r["이유"]] if x not in notes)
        elif not published and str(r.get("추정", "")).startswith("하지 않음"):
            # 등급 C·통근 자료 없음: 달마다 같으므로 한 번만 돌려줌(의견 보내기 줄 포함)
            return {**{k: v for k, v in r.items() if k != "달"}, "기간": head["기간"]}
        else:
            line["추정"] = "못 함(" + str(r.get("error", "자료 부족")) + ")"
        lines.append(line)
    out = dict(head)
    if published:
        out["등급"] = "A(공표 지역)"
        if how:
            out["추정 방법"] = sorted(how)
        if basis:
            out["범위를 정한 근거"] = sorted(basis)
    else:
        out["공표"] = started or "이 지역은 아직 생활인구가 공표되지 않았다(까닭은 '인구감소지역 지정' 칸)."
        out["등급"] = ("공표를 막 시작한 지역" + ("(다른 지역에서 배운 공식)" if methods else "")) if started else \
            "B(미공표 지역, 다른 지역에서 배운 공식)"
    if methods:
        out["추정 방법"] = sorted({F["추정 방법"] for F in methods.values()})
        out["범위를 정한 근거"] = sorted({F["범위를 정한 근거"] for F in methods.values()})
        if not started:
            out["공표 값이 없는 지역"] = UNCHECKED
    out["달마다"] = lines
    out["비교할 때 지킬 것"] = COMPARE_RULE
    if with_estimate and published:
        out["추정과 공표 차이 읽는 법"] = ("공표된 달에 붙인 추정은 그 전 달까지만 알았다고 보고 같은 방법으로 낸 값이다. "
                                   "이 차이로 이 지역에서 추정이 얼마나 맞는지 직접 볼 수 있다.")
    out["주의"] = notes
    return out
