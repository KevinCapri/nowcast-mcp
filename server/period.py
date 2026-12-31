"""0.8.0 공통 '기간' 입력 — 날짜·주차·달·명절·계절 이름을 날짜 범위와 주차 목록으로 바꾼다.

달력은 코드층 C3(service.db `c3_calendar`)를 읽고, 없으면 nowcast.db `holidays`로 같은 규칙(codes.calendar_rows)을 만들어 쓴다.
돌려주는 것: {"종류", "이름", "시작", "끝"(date), "주차"(week_order 목록, 시간순), "기준일"(명절·공휴일이면 그날)} 또는 {"error"}.
"""
import datetime as dt
import re

import codes

KINDS = ("주", "날", "기간", "달", "명절", "공휴일", "계절")

# 계절·철 이름 → (시작 월일, 끝 월일). 끝이 시작보다 앞이면 다음 해로 넘어감. 대략의 때이고 공식 정의가 아님.
SEASONS = {
    "봄": ((3, 1), (5, 31)), "여름": ((6, 1), (8, 31)), "가을": ((9, 1), (11, 30)), "겨울": ((12, 1), (2, 28)),
    "벚꽃철": ((3, 25), (4, 15)), "꽃놀이철": ((3, 25), (4, 15)),
    "휴가철": ((7, 21), (8, 15)), "여름휴가철": ((7, 21), (8, 15)), "여름휴가": ((7, 21), (8, 15)), "피서철": ((7, 21), (8, 15)),
    "단풍철": ((10, 10), (11, 10)),
    "연말": ((12, 20), (12, 31)), "연말연시": ((12, 24), (1, 2)),
}
# 명절·공휴일 이름의 다른 표기 → 달력 공휴일 이름에 들어 있는 말
HOLIDAY_ALIASES = {
    "설": "설날", "구정": "설날", "설날": "설날", "추석": "추석", "한가위": "추석",
    "성탄절": "기독탄신일", "크리스마스": "기독탄신일", "기독탄신일": "기독탄신일",
    "석가탄신일": "부처님오신날", "부처님오신날": "부처님오신날", "초파일": "부처님오신날",
    "신정": "1월1일", "새해": "1월1일", "새해첫날": "1월1일", "1월1일": "1월1일",
    "삼일절": "삼일절", "3·1절": "삼일절", "3.1절": "삼일절", "어린이날": "어린이날", "현충일": "현충일",
    "광복절": "광복절", "개천절": "개천절", "한글날": "한글날", "제헌절": "제헌절", "노동절": "노동절", "근로자의날": "노동절",
}
LUNAR = ("설날", "추석")          # 연휴 묶음 전체를 기간으로 봄

_cache = {"key": None, "cal": None}


def calendar(db, key=None):
    """[(date, week_order, ym, dow, weekend, holiday, off, long_holiday)] — key가 같으면 다시 읽지 않음."""
    if key is not None and _cache["key"] == key and _cache["cal"]:
        return _cache["cal"]
    rows = None
    try:
        rows = db.execute("SELECT date, week_order, ym, dow, weekend, holiday, off, long_holiday "
                          "FROM c3_calendar ORDER BY date").fetchall()
    except Exception:
        rows = None
    if not rows:
        try:
            hol = db.execute("SELECT day, name FROM holidays").fetchall()
        except Exception:
            hol = []
        rows = codes.calendar_rows(hol)
    cal = [tuple(r) for r in rows]
    _cache.update(key=key, cal=cal)
    return cal


def weeks_of(start, end):
    out, d = [], start
    while d <= end:
        w = codes.week_order(d)
        if not out or out[-1] != w:
            out.append(w)
        d += dt.timedelta(days=1)
    return out


def weeks_thu(start, end):
    """달·연도처럼 달력 단위 기간: 그 주 목요일이 기간 안에 드는 주만(주차 이름의 달과 같은 규칙). 앞뒤에 하루 이틀만 걸친 주는 뺀다."""
    if start.day == 1 and (end + dt.timedelta(days=1)).day == 1:     # 달·연도: 주차 이름의 달로
        lo, hi = (start.year, start.month), (end.year, end.month)
        out = [w for w in weeks_of(start, end) if lo <= (w // 1000, (w // 10) % 100) <= hi]
    else:                                                          # 계절·철: 목요일이 기간 안에 드는 주
        out, d = [], start
        while d <= end:
            if d.weekday() == 3:
                out.append(codes.week_order(d))
            d += dt.timedelta(days=1)
    return out or weeks_of(start, end)


def _span(kind, name, start, end, anchor=None, thu=False):
    return {"종류": kind, "이름": name, "시작": start, "끝": end,
            "주차": weeks_thu(start, end) if thu else weeks_of(start, end), "기준일": anchor, **({"_thu": True} if thu else {})}


def _date(s):
    m = re.fullmatch(r"(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})\s*일?", s.strip())
    if not m:
        return None
    try:
        return dt.date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def _week_span(wo):
    for d0 in range(1, 32):
        y, mth = wo // 1000, (wo // 10) % 100
        try:
            d = dt.date(y, mth, d0)
        except ValueError:
            break
        if codes.week_order(d) == wo:
            mon = d - dt.timedelta(days=d.weekday())
            return mon, mon + dt.timedelta(days=6)
    return None


def _year_hint(text, today):
    m = re.search(r"(\d{4})\s*년?", text)
    if m:
        return int(m[1]), text.replace(m[0], " ")
    for word, k in (("재작년", -2), ("작년", -1), ("지난해", -1), ("올해", 0), ("금년", 0), ("내년", 1)):
        if word in text:
            return today.year + k, text.replace(word, " ")
    if text.strip().startswith("올") and len(text.strip()) > 1:      # '올여름'·'올 추석'
        return today.year, text.strip()[1:]
    return None, text


def _holiday(key, year, cal, today):
    """명절·공휴일: 그해(해를 안 주면 오늘까지 가장 가까운 해) 그날. 설·추석은 이어진 쉬는 날 묶음 전체.
    이름은 달력 공휴일 이름과 똑같을 때만('대체공휴일(설날)'은 설날로 안 셈)."""
    hits = [r for r in cal if key in (r[5] or "").split(",")]
    if not hits:
        return None
    if year is None:
        past = [r for r in hits if r[0] <= today.isoformat()]
        year = int((past[-1] if past else hits[0])[0][:4])
    hits = [r for r in hits if int(r[0][:4]) == year]
    if not hits:
        return None
    if key not in LUNAR:
        d = dt.date.fromisoformat(hits[0][0])
        return ("공휴일", f"{d.year} {key}", d, d, d)
    day = hits[len(hits) // 2]                         # 설·추석 사흘 중 가운데 = 그날
    i = next(i for i, r in enumerate(cal) if r[0] == day[0])
    a = b = i
    while a > 0 and cal[a - 1][6]:
        a -= 1
    while b + 1 < len(cal) and cal[b + 1][6]:
        b += 1
    return ("명절", f"{year} {'설' if key == '설날' else '추석'} 연휴",
            dt.date.fromisoformat(cal[a][0]), dt.date.fromisoformat(cal[b][0]), dt.date.fromisoformat(day[0]))


def _season(name, year, today):
    (m1, d1), (m2, d2) = SEASONS[name]
    def make(y):
        s = dt.date(y, m1, d1)
        e_year = y + 1 if (m2, d2) < (m1, d1) else y
        e = dt.date(e_year, m2, 29 if (m2 == 2 and d2 == 28 and e_year % 4 == 0) else d2)
        return s, e
    if year is None:
        y = today.year
        s, e = make(y)
        if s > today:
            s, e = make(y - 1)
    else:
        s, e = make(year)
    return s, e


def resolve(text, db, today=None, key=None):
    """기간 이름 → 날짜 범위. today: 한국 날짜(앞날·'지난주' 같은 말을 풀 때)."""
    today = today or dt.date.today()
    s = (text or "").strip()
    if not s:
        return {"error": "기간이 비었다. 날짜('2025-10-03'), 주차('2025.10.1주차'), 달('2025-10'), 명절('2025 추석'), "
                         "계절·철('2025 단풍철') 중 하나로."}
    t = s.replace("~", "–").replace("∼", "–")
    m = re.fullmatch(r"(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d)\s*주차", t)
    if m:
        wo = int(m[1]) * 1000 + int(m[2]) * 10 + int(m[3])
        sp = _week_span(wo)
        if not sp:
            return {"error": f"'{s}'라는 주차는 없다(주차는 그 주 목요일이 속한 달로 셈)."}
        return _span("주", f"{m[1]}.{int(m[2]):02d}.{m[3]}주차", *sp)
    if "–" in t:
        a, _, b = t.partition("–")
        wa, wb = resolve(a, db, today, key), resolve(b, db, today, key) if b.strip() else None
        if wb and "error" not in wa and "error" not in wb:          # 주차·달·명절 등 무엇끼리든 '앞의 시작 ~ 뒤의 끝'
            if wa["시작"] > wb["끝"]:
                return {"error": f"'{s}'의 시작이 끝보다 늦다."}
            return _span("기간", f"{wa['이름']}–{wb['이름']}", wa["시작"], wb["끝"], thu=bool(wa.get("_thu") and wb.get("_thu")))
        da, db_ = _date(a), _date(b)
        if da and db_ and da <= db_:
            return _span("기간", f"{da}–{db_}", da, db_)
    d = _date(t)
    if d:
        return _span("날", d.isoformat(), d, d)
    m = re.fullmatch(r"(\d{4})\s*년?", t)
    if m:
        y = int(m[1])
        return _span("기간", f"{y}년", dt.date(y, 1, 1), dt.date(y, 12, 31), thu=True)
    m = re.fullmatch(r"(\d{4})\s*[-./년]\s*(\d{1,2})\s*월?", t)
    if m and 1 <= int(m[2]) <= 12:
        y, mo = int(m[1]), int(m[2])
        e = (dt.date(y + (mo == 12), mo % 12 + 1, 1) - dt.timedelta(days=1))
        return _span("달", f"{y}-{mo:02d}", dt.date(y, mo, 1), e, thu=True)
    compact = re.sub(r"\s+", "", t)
    days = {"오늘": 0, "어제": -1, "그제": -2, "그저께": -2}
    if compact in days:
        d0 = today + dt.timedelta(days=days[compact])
        return _span("날", d0.isoformat(), d0, d0)
    rel = {"지난주": -7, "저번주": -7, "이번주": 0, "금주": 0, "다음주": 7, "요즘": 0, "최근": 0, "지금": 0}
    if compact in rel:
        base = today + dt.timedelta(days=rel[compact])
        mon = base - dt.timedelta(days=base.weekday())
        return _span("주", compact, mon, mon + dt.timedelta(days=6))
    if compact == "다음달":
        s0 = (today.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        e = (dt.date(s0.year + (s0.month == 12), s0.month % 12 + 1, 1) - dt.timedelta(days=1))
        return _span("달", f"{s0.year}-{s0.month:02d}", s0, e, thu=True)
    if compact in ("지난달", "저번달", "이번달"):
        base = today.replace(day=1) - (dt.timedelta(days=1) if compact != "이번달" else dt.timedelta(0))
        s0 = base.replace(day=1)
        e = (dt.date(s0.year + (s0.month == 12), s0.month % 12 + 1, 1) - dt.timedelta(days=1))
        return _span("달", f"{s0.year}-{s0.month:02d}", s0, e, thu=True)
    year, rest = _year_hint(t, today)
    word = re.sub(r"\s+", "", rest)
    if year is not None and not word:                  # '올해'·'작년'만
        return _span("기간", f"{year}년", dt.date(year, 1, 1), dt.date(year, 12, 31), thu=True)
    for w in ("연휴", "명절", "당일", "기간", "때"):
        word = word.replace(w, "") if word.replace(w, "") else word
    cal = None
    if word in HOLIDAY_ALIASES:
        cal = calendar(db, key)
        h = _holiday(HOLIDAY_ALIASES[word], year, cal, today)
        if h:
            return _span(h[0], h[1], h[2], h[3], h[4])
        return {"error": f"'{s}'의 날짜를 달력에서 찾지 못했다(공휴일 자료가 있는 해인지 확인)."}
    if word in SEASONS:
        a, b = _season(word, year, today)
        return _span("계절", f"{a.year} {word}", a, b, thu=True)
    return {"error": f"기간 '{s}' — 읽지 못했다. 날짜('2025-10-03'), 날짜 범위('2025-10-03~2025-10-09'), 주차('2025.10.1주차'), "
                     f"달('2025-10'), 명절·공휴일('2025 추석', '광복절'), 계절·철('2025 단풍철', '휴가철') 중 하나로."}


def main_week(p):
    """기간 하나를 '그 기간을 대표하는 한 주'로: 명절·공휴일은 그날이 든 주, 한 주짜리는 그 주, 나머지는 None."""
    if p.get("기준일"):
        return codes.week_order(p["기준일"])
    if len(p["주차"]) == 1:
        return p["주차"][0]
    return None
