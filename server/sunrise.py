"""해돋이·해맞이를 물으면 축제 회차가 아니라 새해 첫날(12월 31일–1월 1일)로 답하는 길.

왜: 해돋이 행사는 지역축제 개최 계획에 해마다 이어서 오르지 않아, 회차로 답하면 두 해 전을 '가장 최근'이라 하거나
'지난 회차 없음'이 된다. 사람은 행사가 있어서가 아니라 해가 뜨는 새해 첫날에 몰리므로 날짜로 답한다.
기능 끄기: 앱 설정 PAUSE_FEATURES에 sunrise_day가 있으면 전처럼 축제 회차로 답함.
"""
import datetime as dt
import re

import daily
import festival

NAME = re.compile(r"해돋이|해맞이|일출(?:제|축제|행사|$)")
# 일반구가 있는 시로 물었을 때 해돋이 장소가 있는 구(구를 되묻지 않게)
PLACE = {("경상북도", "포항시"): ("경상북도", "포항시 남구", "호미곶")}
FLAT = "방문자(관광공사, 명)"
PCT = "평소 같은 요일보다(%, +는 많음, -는 적음)"


def _newyear(r):
    """축제 목록의 한 줄이 새해 첫날 앞뒤(12-29–1-3)에 걸치는지."""
    s, e = dt.date.fromisoformat(r["s"]), dt.date.fromisoformat(r["e"])
    return any(s <= dt.date(y, 1, 3) and e >= dt.date(y - 1, 12, 29) for y in (s.year, s.year + 1))


def asked(sido, sigungu, name):
    """해돋이를 물은 것인지. 이름은 비슷해도 다른 철에 열리는 축제면 아니다."""
    if not name or daily.paused("sunrise_day") or not NAME.search(re.sub(r"\s", "", name)):
        return False
    return all(_newyear(r) for r in festival.find(sido, sigungu, name) if r.get("s") and r.get("e"))


def place(sido, sigungu, name):
    hit = PLACE.get((sido, sigungu))
    if hit and hit[2] in name:
        return hit[0], hit[1], f"{hit[2]}은 {hit[1]}에 있어 그 구로 보았다."
    return sido, sigungu, None


def past_day(p, today):
    """지난 새해 첫날: 기간을 안 말했으면 가장 최근, 말했으면 그 기간에 든 1월 1일(없으면 12월 31일 다음 날)."""
    if not p:
        return dt.date(today.year, 1, 1)
    years = range(p["시작"].year, p["끝"].year + 2)
    inside = [d for y in years if p["시작"] <= (d := dt.date(y, 1, 1)) <= p["끝"]]
    eve = [dt.date(y, 1, 1) for y in years if p["시작"] <= dt.date(y - 1, 12, 31) <= p["끝"]]
    past = [d for d in inside or eve if d <= today]
    return max(past) if past else (max(inside or eve) if inside or eve else None)


def next_day(today):
    return today if (today.month, today.day) == (1, 1) else dt.date(today.year + 1, 1, 1)


def days(db, sido, sigungu, upto, n=3):
    """지난 새해 첫날들(최근 n해)의 외지인과 평소 같은 요일 대비. 관광공사 값이 있는 해만."""
    R = daily.Region(db, sido, sigungu, since=dt.date(upto.year - n, 8, 1))
    st = daily.station(db, sido, sigungu)
    out = []
    for y in range(upto.year, upto.year - n, -1):
        d = dt.date(y, 1, 1)
        if d not in R.vis:
            continue
        row = {"날짜": f"{d.isoformat()}({daily.WD[d.weekday()]})", FLAT: round(R.vis[d])}
        u = R.usual(d)
        if u:
            k = round((R.vis[d] / u - 1) * 100)
            row[PCT] = f"+{k}%" if k > 0 else f"{k}%"
        wx = daily.weather_days(db, st[0], d, d) if st and not daily.paused("weather_attach") else {}
        if d in wx:
            row["날씨"] = wx[d]
        out.append(row)
    return out


def events(sido, sigungu, day):
    """그 새해 첫날 앞뒤로 축제 목록에 있는 해돋이 행사 안내 한 줄."""
    names = sorted({f"{r['name']}({r['s']}–{r['e']})" for r in festival.find(sido, sigungu, "")
                    if r.get("s") and r.get("e") and NAME.search(re.sub(r"\s", "", r["name"]))
                    and r["s"] <= f"{day.year}-01-03" and r["e"] >= f"{day.year - 1}-12-29"})
    if names:
        return "축제 목록에 있는 그때의 행사: " + ", ".join(names) + ". 개최 계획을 옮긴 것이라 실제로 열렸는지는 확인되지 않았다."
    return "이 서비스의 축제 목록에는 그때의 해돋이 행사가 없다. 행사가 없었다는 뜻이 아니니 '행사가 없었다'고 말하지 말 것."


WHOLE = "외지인 수는 시군구 전체에 온 사람이다. 해돋이 장소 한 곳에 모인 사람 수로 말하지 말 것."
ROWS_KEY = "지난 새해 첫날(해마다)"
ROWS_HOW = ("'작년보다?'에는 '평소 같은 요일보다' %끼리 비교해 답할 것(예: 두 해 모두 평소보다 크게 많았다). %는 그 새해 바로 앞 몇 주와 비교한 것이라 "
            "관광공사 값이 높게 나온 기간이 끼어도 비교할 수 있다. 사람 수를 해마다 그대로 비교해 '몇 명 늘었다'고 말하지 말 것.")


def span(day):
    a = day - dt.timedelta(days=1)
    return a, f"{a.year}년 {daily.date_ko(a)}–{day.year}년 {daily.date_ko(day)}"
