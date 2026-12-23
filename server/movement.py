"""get_movement 0.6.0(2026-11-22): 주별 흐름 + 나눠 보기(옛 get_breakdown) + 시군구 '많이 오는 곳' 순위 + 지역 범위(인구감소지역 등).
기능 끄기: Azure 앱 설정 PAUSE_FEATURES에 movement_rank가 있으면 시군구 순위를 내지 않음."""
import csv
from pathlib import Path
from statistics import mean

import analysis
import designation

HERE = Path(__file__).resolve().parent
FLOW_WEEKS = 52          # 주 단위 흐름은 한 번에 1년
RANK_DEFAULT, RANK_MAX = 10, 100   # 0.7.0: 순위는 10개씩
AREAS = ("전체", "인구감소지역", "인구활력+지역")   # 인구감소지역은 관심지역 포함(2026-11-22). 옛 값 '인구감소관심지역'도 같은 범위로 받음
# 0.7.3(2026-12-01): 지정 목록은 기간 끝 주에 효력이 있던 것(designation.py, depop_regions.csv 시작일·끝일)
DEPOP_SOURCE = designation.SOURCES[designation.REDESIGNATED]   # 지금 목록의 출처(바깥에서 쓰던 이름, 순위 결과는 '지역 범위'에 그때 출처)


def depop(day=None):
    """그 날 효력이 있던 목록 canon → (종류 '감소'·'관심', 인구활력+지역 여부). 날을 비우면 지금 목록."""
    return designation.at(day or "9999-12-31")


def area_key(key, lst=None):
    """목록에서 쓰는 이름(개편 앞뒤 이름을 이어 줌, 0.7.0 A1④: 인천 개편 전 기간을 고르면 옛 동구가 빠져 109곳이던 것)."""
    lst = depop() if lst is None else lst
    k, note = designation.lookup(key, lst)
    return (k, note) if k else (key, None)


def in_area(key, area, lst=None):
    if area == "전체":
        return True
    lst = depop() if lst is None else lst
    d = lst.get(area_key(key, lst)[0])
    if not d:
        return False
    if area in ("인구감소지역", "인구감소관심지역"):
        return True
    return d[1]


def area_info(area, a, b):
    """기간(주차 a–b)의 지역 범위: (목록, 이름, 표시 안내, 출처, 덧붙일 안내들). 인구활력+가 그때 없던 구분이면 목록 None."""
    day0, day = analysis.week_dates(a).split("–")[0], analysis.week_dates(b).split("–")[1]
    lst = designation.at(day)
    g, j, p = designation.counts(lst)
    notes = []
    if area == "인구활력+지역":
        if day < designation.REDESIGNATED:
            return None, None, None, None, ["인구활력+지역은 2026년 10월 7일 재지정 때 처음 생긴 구분이라 그 전 기간에는 없어요. "
                                            "인구감소지역(area='인구감소지역')으로 볼까요?(이용자에게 이렇게 물을 것)"]
        name = f"인구활력+지역({p}곳)"
    else:
        name = f"인구감소지역(관심지역 포함 {g + j}곳)" if j else f"인구감소지역({g}곳)"
    marks = []
    if j:
        marks.append(f"*는 인구감소관심지역({j}곳), 표시 없는 곳은 인구감소지역({g}곳)이에요.")
    if p:
        marks.append(f"+는 인구활력+지역({p}곳)이에요. 재지정 기준으로는 빠졌지만 여건이 나아져 지위와 지원을 5년간 이어 받는 곳이에요.")
    if day < designation.FIRST:
        notes.append("고른 기간은 인구감소지역 지정(2021년 10월 19일) 전이라, 첫 지정 목록으로 셌어요.")
    for c in designation.CHANGES:
        if day0 < c <= day:
            notes.append(f"기간 중 {c[:4]}년 {int(c[5:7])}월 {int(c[8:])}일에 지정 목록이 바뀌어, 기간 끝의 목록({name})으로 셌어요.")
    return lst, name, marks, designation.source_at(day), notes


ORDERS = ("하루 평균 유입 건수", "(주민 1명당) 하루 평균 유입 건수",   # 0.7.0 A1④
          "하루 평균 유입 건수 적은 순", "(주민 1명당) 하루 평균 유입 건수 적은 순")   # 0.8.0: 적게 오는 곳


def month_of(wo):
    return wo // 10            # 주차 이름의 달(YYYYMM)


def month_ko(m):
    return f"{m // 100}년 {m % 100}월"


def split_month(rows_wo):
    """주차 번호 목록 → 달별로 묶음(최근 달이 마지막)."""
    out = {}
    for wo in rows_wo:
        out.setdefault(month_of(wo), []).append(wo)
    return out


def breakdown(db, direction, category, a, b):
    """항목을 비운 나눠 보기: 한 번에 한 달(주차 이름의 달). 더 긴 기간은 최근 달 + 기간 요약 + 다음 달 안내."""
    rows = db.execute("SELECT week, week_order, item, within, outside, total FROM moves WHERE direction=? AND category=? "
                      "AND week_order BETWEEN ? AND ? ORDER BY week_order, total DESC", (direction, category, a, b)).fetchall()
    if not rows:
        return None
    by_wo = {}
    for wk, wo, it, wi, ou, to in rows:
        by_wo.setdefault(wo, (wk, []))[1].append((it, wi, ou, to))
    months = split_month(sorted(by_wo))
    ms = sorted(months)
    show = ms[-1]
    out = {"단위": "일평균 이동 건수", "기준": f"{category}별", "보여 준 달": month_ko(show) + "(주차 이름의 달 기준)"}
    data = []
    for wo in months[show]:
        wk, its = by_wo[wo]
        s = sum(t for _, _, _, t in its) or 1
        data.append({"week": wk, "dates": analysis.week_dates(wo),
                     "항목": [{"item": it, "관내 이동": wi, "관외 " + direction: ou, "합계": to, "합계 비중(%)": round(to / s * 100, 1)}
                            for it, wi, ou, to in its]})
    out["data"] = data
    if len(ms) > 1:
        prev = ms[-2]
        out["한 번에 보여 주는 길이"] = (f"자료가 많아서 나눠 보기는 한 번에 한 달씩만 돼요. {month_ko(ms[0])}–{month_ko(show)} 중 "
                                f"{month_ko(show)}을 먼저 보여 드렸어요. 이어서 {month_ko(prev)}을 보여 드릴까요?(이용자에게 이렇게 물을 것)")
        share = {}
        for m in ms:
            acc = {}
            for wo in months[m]:
                its = by_wo[wo][1]
                s = sum(t for _, _, _, t in its) or 1
                for it, _, _, t in its:
                    acc.setdefault(it, []).append(t / s * 100)
            share[m] = {it: mean(v) for it, v in acc.items()}
        items = sorted({it for m in ms for it in share[m]})
        avg = {it: round(mean(share[m][it] for m in ms if it in share[m]), 1) for it in items}
        ch = sorted(((share[ms[-1]].get(it, 0) - share[ms[0]].get(it, 0), it) for it in items), key=lambda x: -abs(x[0]))
        out["기간 요약"] = {
            "기간 평균 비중(%)": dict(sorted(avg.items(), key=lambda x: -x[1])),
            "비중이 가장 크게 바뀐 항목": [f"{it}: {month_ko(ms[0])} → {month_ko(ms[-1])} {d:+.1f}%p" for d, it in ch[:3]],
        }
    return out


def rank(db, direction, a, b, top, rank_from, area, pop_of, order=ORDERS[0]):
    """시군구 '많이 오는 곳': 그 기간 관외 이동 하루 평균 건수 순(또는 주민 1명당 순).
    pop_of(sido, sigungu, a, b) → 그 기간 주민 수(주민등록인구 + 등록외국인)."""
    mem = analysis._ALL if direction == "유입" else analysis._ALL_OUT
    if mem is not None:
        # 서버 저장소가 느려 긴 기간을 DB에서 읽으면 2분이 넘음 → 메모리에 올려 둔 관외 유입·유출을 씀(유출은 2026-11-23부터)
        rows = [(sd, sg, wo, v) for (sd, sg), ser in mem.items() for wo, _wk, v in ser if a <= wo <= b]
    else:
        rows = db.execute("SELECT sido, item, week_order, outside FROM moves WHERE direction=? AND category='시군구' "
                          "AND week_order BETWEEN ? AND ?", (direction, a, b)).fetchall()
    if not rows:
        return None
    acc, names, weeks = {}, {}, set()
    for sd, sg, wo, v in rows:
        if v is None:
            continue
        k = analysis.canon(sd, sg)
        acc.setdefault(k, {})[wo] = v
        names[k] = (sd, sg)
        weeks.add(wo)
    n_weeks = len(weeks)
    last = max(weeks)
    lst_area, area_name, marks, area_src, area_notes = (area_info(area, a, b) if area != "전체"
                                                       else (None, "전체", [], None, []))
    if area != "전체" and lst_area is None:
        return {"지역 범위": area_notes[0]}
    lst, gone, via_old = [], [], []
    for k, wv in acc.items():
        if last not in wv:          # 기간 끝에 자료가 없는 이름(개편으로 없어진 옛 이름 등)은 순위에서 뺌
            gone.append(k)
            continue
        if not in_area(k, area, lst_area):
            continue
        if area != "전체" and area_key(k, lst_area)[1]:
            via_old.append(k)
        lst.append((mean(wv.values()), k, len(wv)))
    pops = {}
    per_pop, low = order.startswith("(주민 1명당)"), order.endswith("적은 순")
    if per_pop:
        for _, k, _ in lst:
            pops[k] = pop_of(names[k][0], names[k][1], a, b)
        lst = [x for x in lst if pops.get(x[1])]
        lst.sort(key=lambda x: x[0] / pops[x[1]], reverse=not low)
    else:
        lst.sort(key=lambda x: x[0], reverse=not low)
    top = max(1, min(int(top or RANK_DEFAULT), RANK_MAX))
    start = max(1, int(rank_from or 1))
    part = lst[start - 1:start - 1 + top]
    dp = lst_area or {}
    out_rows = []
    for i, (v, k, nw) in enumerate(part, start):
        sd, sg = names[k]
        mark = ""
        ak, now = area_key(k, lst_area) if area != "전체" else area_key(k)
        if area != "전체":
            kind, plus = dp.get(ak, (None, False))
            mark = ("*" if kind == "관심" else "") + ("+" if plus else "")
        word = "유입" if direction == "유입" else "유출"
        row = {"순위": i, "지역": f"{sd} {sg}{mark}" + (f"({now})" if now else ""), f"하루 평균 {word} 건수": round(v)}
        p = pops[k] if k in pops else pop_of(sd, sg, a, b)
        if p:
            row[f"(주민 1명당) 하루 평균 {word} 건수"] = round(v / p, 2)
        if nw < n_weeks:
            row["자료 있는 주"] = f"{nw}/{n_weeks}주(행정구역 개편 등으로 일부 기간만 있음)"
        out_rows.append(row)
    many = "적은" if low else "많은"
    noun = f"외부에서 들어오는 이동이 {many} 곳" if direction == "유입" else f"다른 지역으로 나가는 이동이 {many} 곳"
    out = {
        "이름": noun,
        "순위 방식": f"이 순위는 '{order}' 순서예요." + (" 주민 수는 고른 기간의 달별 주민등록인구 평균과 그해 등록외국인이에요."
                                                   if per_pop else ""),
        "지역 범위": area_name + (f"({area_src})" if area != "전체" else ""),
        "읽는 법": [("적게" if low else "많이") + " 오는 곳은 지역 크기와 주변 인구에 따라 정해지는 면이 커요. 좋고 나쁨을 뜻하지 않아요.",
                 "지역이 작게 나뉜 곳(구)일수록 옆 지역에서 온 이동까지 들어가 크게 잡혀요. 넓은 시·군과 바로 비교할 때는 이 점을 함께 봐 주세요.",
                 f"이 순위는 이동이 '{many}' 곳이다. 평소보다 '늘어난·줄어든' 곳은 rank_regions(basis '평소 대비')로 따로 본다."],
        "지역 수": len(lst),
        "순위": out_rows,
    }
    if area != "전체":
        out["표시"] = marks
        if area_notes:
            out["지역 범위 안내"] = area_notes
    if via_old:   # 0.7.0 A1④: 개편 전 기간의 옛 이름을 지금 이름에 이어 범위에 넣음(전엔 빠져 109곳)
        olds = sorted(f"{names[k][0][:2]} {names[k][1]}({area_key(k, lst_area)[1]})" for k in via_old)
        out["옛 이름 안내"] = (f"행정구역 개편 앞뒤 이름 {', '.join(olds)}을 그 기간 지정 목록의 이름으로 이어 범위에 넣었어요. "
                          "옛 이름 둘이 지금 한 곳으로 합쳐졌으면 지역 수가 목록 수보다 하나 많을 수 있어요.")
    if gone:
        olds = sorted({names[k][1] if names[k][1].endswith("시") else f"{names[k][0][:2]} {names[k][1]}" for k in gone})
        out["행정구역이 바뀐 곳"] = (f"기간 중 행정구역이 바뀐 곳은 기간 끝의 이름만 넣었어요(빠진 옛 이름: {', '.join(olds)}). "
                             "옛 이름은 그 이름으로 흐름을 따로 볼 수 있어요.")
    if start - 1 + top < len(lst):
        nxt = start + top
        out["이어서"] = (f"{len(lst)}곳 가운데 {start}–{start - 1 + len(part)}위를 보여 드렸어요. 이어서 {nxt}–{min(nxt + top - 1, len(lst))}위를 "
                       f"보여 드릴까요?(이용자가 원하면 rank_from={nxt}로 다시 부를 것)")
    return out


def strong_weeks(table, sido, sigungu, a, b, n=5):
    """판정 기간 안에서 평소보다 특히 많았던 주(연휴 주·원자료 확인 구간 뺌) 상위 n개."""
    r = table.get(analysis.canon(sido, sigungu))
    if not r:
        return []
    ws = [w for w in r["weeks"] if a <= w["wo"] <= b and not w.get("suspect") and not analysis.is_long_holiday(w["hol"])
          and w["ratio"] is not None and w["ratio"] > 0 and analysis.real_dir(w["ratio"], w["dev"])]
    return sorted(ws, key=lambda w: -w["ratio"])[:n]


# ── 0.7.0 A5(2026-11-28 "월 먼저 보여 주고 주를 보여 주면 그나마 낫더라"): 석 달 이상이면 달별로 먼저 ─────────
MONTHLY_MIN_WEEKS = 13
EVENT_ORDER = ("축제", "대형 행사", "프로야구", "큰 공연장", "대형 시설", "벚꽃", "단풍", "공휴일")
MONTH_PROMPT = ("주마다 자세히 볼까요? 몇 월을 볼지 말씀해 주시면 그 달만 다시 불러 주별로 보여 드려요"
                "(이용자에게 이렇게 물을 것. 그 달만 다시 부르면 석 달보다 짧아 주별로 나옴)")
MONTH_NOTE = ("달은 나우캐스트 주차 이름의 달(그 주 목요일이 속한 달)로 묶었어요. 그래서 달 경계와 날짜가 어긋날 수 있어 '날짜'를 함께 적었어요. "
              "달 값은 그 달 주들의 하루 평균이에요(월 합계가 아님). '앞 달 대비'는 같은 해 안에서만 보여 줘요(해마다 바탕이 달라 해를 넘겨 원값을 비교하지 않음).")


def _short_verdict(v):
    return (v or "").split("(")[0]


def month_rows(items, value_name):
    """items: [{"label": 'YYYY.MM.N주차', "mon": date, "val": float|None, "verdict": str|None, "ratio": float|None,
    "dev": float|None, "events": [str]}] (시간 순). 달마다 날짜·주 수·하루 평균·같은 해 앞 달 대비·판정 개수·가장 튄 주·큰 일정."""
    import datetime as dt
    by = {}
    for it in items:
        ym = int(it["label"][:4]) * 100 + int(it["label"][5:7])
        by.setdefault(ym, []).append(it)
    out, prev = [], None
    for ym in sorted(by):
        ws = by[ym]
        a, b = ws[0]["mon"], ws[-1]["mon"] + dt.timedelta(days=6)
        if a.year != b.year:
            span = f"{a.year}년 {a.month}월 {a.day}일–{b.year}년 {b.month}월 {b.day}일"
        elif a.month != b.month:
            span = f"{a.month}월 {a.day}일–{b.month}월 {b.day}일"
        else:
            span = f"{a.month}월 {a.day}일–{b.day}일"
        row = {"달": month_ko(ym), "날짜": span, "주 수": len(ws)}
        vals = [w["val"] for w in ws if w.get("val") is not None]
        avg = mean(vals) if vals else None
        if avg is not None:
            row[value_name] = round(avg)
            if prev and prev[0] // 100 == ym // 100 and prev[0] == ym - 1 and prev[1]:   # 같은 해 바로 앞 달만(E5)
                row["앞 달 대비 증감률(%)"] = round((avg / prev[1] - 1) * 100, 1)
        prev = (ym, avg)
        vs = [w for w in ws if w.get("verdict")]
        if vs:
            cnt = {}
            for w in vs:
                k = _short_verdict(w["verdict"])
                cnt[k] = cnt.get(k, 0) + 1
            order = ["아주 많음", "많음", "조금 많음", "평소 수준", "조금 적음", "적음", "아주 적음"]
            parts = [f"{k} {cnt[k]}" for k in order if k in cnt] + [f"{k} {n}" for k, n in cnt.items() if k not in order]
            row["판정(주마다 센 것)"] = f"{len(vs)}주 중 " + "·".join(parts)
            hot = [w for w in vs if w.get("ratio") is not None and abs(w["ratio"]) > 1
                   and analysis.real_dir(w["ratio"], w.get("dev") or 0)]
            if hot:
                h = max(hot, key=lambda w: abs(w["ratio"]))
                row["가장 튄 주"] = f"{analysis.date_ko_mon(h['mon'])} {_short_verdict(h['verdict'])}"
        evs = [e for w in ws for e in w.get("events", [])]
        if evs:
            uniq = list(dict.fromkeys(evs))
            uniq.sort(key=lambda e: next((i for i, k in enumerate(EVENT_ORDER) if e.startswith(k)), len(EVENT_ORDER)))
            row["큰 일정"] = uniq[:5] + ([f"외 {len(uniq) - 5}건"] if len(uniq) > 5 else [])
        out.append(row)
    return out
