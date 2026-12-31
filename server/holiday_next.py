"""명절·공휴일의 앞날을 물으면 지난 해들 그날의 하루 값(외지인 수와 평소 같은 요일 대비)을 함께 준다(0.9.3).

왜: 설·추석에는 전국이 함께 움직여, 비교 지역 몫을 뺀 한 주 판정이 '평소 수준'으로 나와도 그날 하루는 평소의 두세 배인 곳이 많다.
한 주 판정만 주면 '설에도 평소 수준일 것'이라는 틀린 답이 된다. 숫자 예측은 하지 않는다(지난 값만).
기능 끄기: 앱 설정 PAUSE_FEATURES에 holiday_next가 있으면 전처럼 같은 주 판정만 답함.
"""
import datetime as dt

import codes
import daily
import period as PD

KEY = "지난 해 그날(하루 값)"
HOW_KEY = "그날 값 읽는 법"
WHEN_KEY = "물은 때"
FLAT = "방문자(관광공사, 명)"
PCT = "평소 같은 요일보다(%, +는 많음, -는 적음)"
NAMES = {"설날": "설", "기독탄신일": "크리스마스", "1월1일": "새해 첫날"}      # 달력 이름 → 말하는 이름
MAX_DAYS = 10                                                               # 이보다 긴 기간(달·계절)은 어느 날을 물은 것인지 몰라 붙이지 않음
YEARS = 3

HOW = ("해마다 비교는 '평소 같은 요일보다' %끼리 할 것. %는 그날 바로 앞 몇 주의 같은 요일과 비교한 것이다. 사람 수를 해마다 그대로 비교해 "
       "'몇 명 늘었다'고 말하지 말 것. %가 없는 날은 앞쪽 자료가 모자라 계산하지 못한 날이니 사람 수만 말할 것.")
TIP = ("'붐빌까?'에는 '지난 해 그날'의 하루 값부터 말하고, 그다음 같은 주 판정을 말할 것. 한 주 판정의 '평소 수준'은 다른 지역도 함께 늘어난 몫을 "
       "빼고 본 것이라 '안 붐볐다'는 뜻이 아니다. 하루 값이 크게 늘었으면 '평소 수준일 것'으로 결론 내지 말 것.")


def asked(p, left, cal):
    """물은 기간에 든 명절·공휴일 [(달력 이름, 그 해)]. left: 아직 자료가 없는 주들."""
    if daily.paused("holiday_next") or (p["끝"] - p["시작"]).days >= MAX_DAYS and p["종류"] != "명절":
        return []
    known = set(PD.HOLIDAY_ALIASES.values())
    if p.get("기준일"):
        a = b = p["기준일"]
    else:
        a, b = p["시작"], p["끝"]
    out = []
    for r in cal:
        if a.isoformat() <= r[0] <= b.isoformat() and codes.week_order(dt.date.fromisoformat(r[0])) in left:
            out += [(k, int(r[0][:4])) for k in (r[5] or "").split(",") if k in known and (k, int(r[0][:4])) not in out]
    return out


def when(hits, cal, today):
    """물은 명절·공휴일이 며칠인지 한 줄. 없으면 AI가 연휴 첫날을 설날이라 부르는 일이 있음."""
    out = []
    for key, year in hits:
        h = PD._holiday(key, year, cal, today)
        if not h:
            continue
        a, b, day = h[2:5]
        name, ko = NAMES.get(key, key), lambda d: f"{d.month}월 {d.day}일({daily.WD[d.weekday()]})"
        if a == b:
            out.append(f"{year}년 {name} {ko(day)}")
        else:
            end = ko(b) if a.month != b.month else f"{b.day}일({daily.WD[b.weekday()]})"
            out.append(f"{year}년 {name} 연휴 {ko(a)}–{end}, {name} 당일 {ko(day)}")
    return " / ".join(out)


def rows(db, sido, sigungu, hits, cal, today):
    """지난 해들의 그날. 설·추석은 이어진 쉬는 날 모두, 공휴일은 그날 하루. 관광공사 값이 있는 해만 최근부터 세 해."""
    want = []
    for key, year in hits:
        for y in range(year - 1, year - 2 - YEARS, -1):
            h = PD._holiday(key, y, cal, today)
            if h:
                want.append((key, y, h[2], h[3], h[4]))
    if not want:
        return []
    R = daily.Region(db, sido, sigungu, since=min(w[2] for w in want) - dt.timedelta(days=200))
    out, n = [], {}
    for key, y, a, b, day in want:
        if day not in R.vis or n.get(key, 0) >= YEARS:
            continue
        n[key] = n.get(key, 0) + 1
        name = NAMES.get(key, key)
        ds = []
        d = a
        while d <= b:
            if d in R.vis:
                row = {"날짜": f"{d.isoformat()}({daily.WD[d.weekday()]})", FLAT: round(R.vis[d])}
                u = R.usual(d)
                if u:
                    k = round((R.vis[d] / u - 1) * 100)
                    row[PCT] = f"+{k}%" if k > 0 else f"{k}%"
                if a != b and d == day:
                    row["그날"] = f"{name} 당일"
                ds.append(row)
            d += dt.timedelta(days=1)
        out.append({"때": f"{y}년 {name}" + (" 연휴" if a != b else ""), "날짜별": ds})
    return out
