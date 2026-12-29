"""공표 지역 생활인구 추정식(0.9.1). 셈만 하고 자료는 읽지 않는다 — 재료를 모으는 일은 lifepop.py.

한 달의 체류인구를 두 재료로 따로 셈해 섞는다.
- 이동: 바깥에서 들어온 이동(그 달 날짜만큼 더한 것)에서 날마다 되풀이되는 출근·등교 몫을 빼고, 출근·등교하는 사람은 한 번만 더함
- 외지인: 한국관광공사 하루 평균 외지인(그 달 날짜가 다 찬 달만). 없으면 이동만 씀
배율(체류인구 ÷ 재료)은 그 지역의 과거 공표값으로 정한다.
- 작년 같은 달 90% + 공표된 최근 12달 평균 10%
- 설·추석이 든 달은 명절이 든 달끼리, 아닌 달은 아닌 달끼리(어긋나면 작년 같은 달의 앞뒤 달에서 찾음)
- 작년 같은 달 배율에는 최근 공표 석 달이 그 1년 전과 달라진 만큼을 30% 더함
"""
import calendar
import datetime as dt
import math
from statistics import mean

W_LAST_YEAR = 0.9      # 작년 같은 달의 몫
W_VISITOR = 0.25       # 외지인 재료의 몫
DRIFT = 0.3            # 최근 석 달이 1년 전과 달라진 만큼을 반영하는 몫
WINDOW = 12            # 최근 평균에 쓰는 달 수
# 체류인구 '열 번 중 여덟 번' 범위(배). 외지인 값이 아직 없는 최근 달은 이동만 써서 폭이 따로
RANGE = (0.93, 1.08)
RANGE_MOVE_ONLY = (0.92, 1.09)
# 설·추석이 작년 그 달엔 있었는데 올해는 없는 달: 높게 내는 쪽이라 아래로 넓힘
RANGE_LOST = (0.86, 1.08)
RANGE_LOST_MOVE_ONLY = (0.85, 1.09)
MIN_KNOWN = 3          # 공표된 달이 이만큼은 이어져 있어야 함
# 달마다 등교하는 몫(학기 가운데 달 = 1, 수도권 생활이동으로 잰 값을 0.05로 다듬음)
SCHOOL = dict(zip(range(1, 13), (.55, .55, 1.15, 1.15, 1.05, 1, .65, .65, 1.05, .95, 1, .85)))


def _shift(ym, n):
    t = int(ym[:4]) * 12 + int(ym[4:]) - 1 + n
    return f"{t // 12}{t % 12 + 1:02d}"


def ndays(ym):
    return calendar.monthrange(int(ym[:4]), int(ym[4:]))[1]


def move_by_month(weeks):
    """주마다의 하루 평균 이동 → {달: 하루 평균}. weeks = [(그 주 월요일 date, 하루 평균)].
    주가 두 달에 걸치면 날짜 수만큼 나눠 넣고, 그 달 날짜가 다 찬 달만 돌려준다."""
    total, filled = {}, {}
    for monday, v in weeks:
        if not v:
            continue
        for i in range(7):
            d = monday + dt.timedelta(days=i)
            k = f"{d.year}{d.month:02d}"
            total[k] = total.get(k, 0) + v
            filled[k] = filled.get(k, 0) + 1
    return {k: t / ndays(k) for k, t in total.items() if filled[k] >= ndays(k)}


def daily_commuters(ym, commute, school, factor=None):
    """그 달에 날마다 들어오는 사람(명): 출근 + 등교(달 몫을 곱함)."""
    return commute + school * (factor or SCHOOL)[int(ym[4:])]


def materials(ym, base, commuters, workday, move=None, visitor=None):
    """재료마다 (log 재료, 체류인구 밖에서 더할 사람). base = 주민등록인구 + 등록외국인, workday = 그 달 근무일 몫.
    move·visitor는 하루 평균. 쓸 수 없는 재료는 뺀다."""
    out = {}
    if move:
        left = (move - commuters * workday) * ndays(ym)
        if left > 0:
            out["move"] = (math.log(left), base + commuters)
    if visitor and visitor > 0:
        out["visitor"] = (math.log(visitor * ndays(ym)), base)
    return out


def scales(live, mats):
    """공표된 달마다 재료별 log 배율. live = {달: 생활인구}, mats = {달: materials()}"""
    out = {"move": {}, "visitor": {}}
    for ym, v in live.items():
        for q, (z, add) in mats.get(ym, {}).items():
            if v - add > 0:
                out[q][ym] = math.log(v - add) - z
    return out


def scale_for(ym, known, r, lunar):
    """known(공표된 달, 오름차순)까지만 알 때 ym의 log 배율과 정한 방법. 정할 수 없으면 (None, None)."""
    if len(known) < MIN_KNOWN:
        return None, None
    recent = [r[m] for m in known[-WINDOW:] if m in r]
    if not recent:
        return None, None
    avg = mean(recent)
    ks, ly = set(known), _shift(ym, -12)
    src = []
    if ly in ks:
        src = [ly] if (ym in lunar) == (ly in lunar) else \
            [m for m in (_shift(ym, -11), _shift(ym, -13)) if m in ks and (m in lunar) == (ym in lunar)]
    src = [m for m in src if m in r]
    if not src:
        return avg, "최근 12개월 평균 배율"
    last = mean(r[m] for m in src)
    moved = [r[m] - r[_shift(m, -12)] for m in known[-3:]
             if m in r and _shift(m, -12) in r and (m in lunar) == (_shift(m, -12) in lunar)]
    if moved:
        last += DRIFT * mean(moved)
    how = "작년 같은 달" if src == [ly] else "작년 명절이 든 달" if ym in lunar else "작년 명절이 없던 가까운 달"
    return W_LAST_YEAR * last + (1 - W_LAST_YEAR) * avg, f"{how} 90%와 최근 12개월 평균 10%를 섞은 배율"


def lost_holiday(ym, lunar):
    return ym not in lunar and _shift(ym, -12) in lunar


def live_range(est, base, used, lost=False):
    """생활인구 추정의 범위. 폭은 주민(주민등록인구 + 등록외국인)을 뺀 체류인구에만 준다."""
    if lost:
        lo, hi = RANGE_LOST if "visitor" in used else RANGE_LOST_MOVE_ONLY
    else:
        lo, hi = RANGE if "visitor" in used else RANGE_MOVE_ONLY
    return base + (est - base) * lo, base + (est - base) * hi


def rougher(ym, lunar):
    """다른 달보다 더 빗나갔던 달인지: 설·추석이 작년과 다른 달에 든 달, 5월. 까닭 이름 또는 None."""
    if (ym in lunar) != (_shift(ym, -12) in lunar):
        return "명절이 작년과 다른 달"
    return "5월" if ym[4:] == "05" else None


def predict(ym, known, mats, r, lunar):
    """(생활인구 추정, 쓴 재료들, 배율을 정한 방법). 이동 재료나 배율이 없으면 None."""
    got, how = {}, None
    for q, (z, add) in mats.get(ym, {}).items():
        s, h = scale_for(ym, known, r[q], lunar)
        if s is not None:
            got[q] = math.exp(z + s) + add
            how = h if q == "move" else how
    if "move" not in got:
        return None
    if "visitor" not in got:
        return got["move"], ("move",), how
    est = math.exp((1 - W_VISITOR) * math.log(got["move"]) + W_VISITOR * math.log(got["visitor"]))
    return est, ("move", "visitor"), how
