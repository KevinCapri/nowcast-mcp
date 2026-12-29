"""미공표 지역 생활인구 추정식(0.9.1). 공표 지역에서 배운다. 셈만 하고 자료는 읽지 않는다 — 재료를 모으는 일은 lifepop.py.

공표 지역들의 최근 12달로 두 공식을 맞춘다(계수 다섯).
- 이동:   log(체류인구 − 출근·등교 인원) = 상수 + log(출근·등교 몫을 뺀 이동) + log(주민) + 밖으로 출근하는 비율 + log(들어오는 출근·등교 ÷ 주민)
- 외지인: log(체류인구)                 = 상수 + log(관광공사 외지인)        + log(주민) + 밖으로 출근하는 비율 + log(들어오는 출근·등교 ÷ 주민)
두 값을 반반 섞고(외지인 값이 아직 없는 달은 이동만), 가까운 공표 지역들이 같은 방법으로 빗나간 만큼 체류인구를 옮긴다.
'주민'은 주민등록인구 + 등록외국인.
"""
import math

import numpy as np

W_VISITOR = 0.5
NEAR_KM = 60.0         # 이웃의 무게가 줄어드는 거리
NEAR_PRIOR = 1.5       # 가까운 공표 지역이 적으면 덜 옮기게 하는 값
OUT_MANY = 0.30        # 밖으로 출근하는 비율이 이 이상이면 범위 폭이 다름
# 체류인구 '열 번 중 여덟 번' 범위(배). 이동만 쓴 달(외지인 값이 아직 없는 최근 달)은 더 빗나가 폭이 따로
RANGE = {True: (0.86, 1.20), False: (0.85, 1.15)}
RANGE_MOVE_ONLY = {True: (0.76, 1.39), False: (0.86, 1.18)}


def _x(z, base, out_rate, commute, school):
    return [1.0, z, math.log(base), out_rate, math.log((commute + school) / base)]


def km(a, b):
    """(위도, 경도) 두 곳 사이 거리(km)."""
    p = math.pi / 180
    return 12742 * math.asin(math.sqrt(math.sin((b[0] - a[0]) * p / 2) ** 2 + math.cos(a[0] * p) * math.cos(b[0] * p)
                                       * math.sin((b[1] - a[1]) * p / 2) ** 2))


def _stay(coef, mats, base, out_rate, commute, school, need=None):
    """체류인구(이웃 옮기기 전)와 쓴 재료. mats = lifepop_own.materials()."""
    got = {}
    for q in ("move", "visitor"):
        if q in mats and coef.get(q) is not None and (need is None or q in need):
            z, add = mats[q]
            v = math.exp(float(np.dot(_x(z, base, out_rate, commute, school), coef[q])))
            got[q] = v + add                       # add = 주민(+ 이동이면 출근·등교 인원)
    if "move" not in got:
        return None, ()
    if "visitor" not in got:
        return got["move"] - base, ("move",)
    return math.exp((1 - W_VISITOR) * math.log(got["move"]) + W_VISITOR * math.log(got["visitor"])) - base, ("move", "visitor")


def learn(rows):
    """rows = [{key, live(생활인구), base, mats, out_rate, commute, school}] 공표 지역 × 최근 12달.
    → {"coef": 재료별 계수, "miss": {쓴 재료: {지역: 평균 빗나감(log)}}, 지역 수}"""
    coef = {}
    for q in ("move", "visitor"):
        X, Y = [], []
        for r in rows:
            if q not in r["mats"]:
                continue
            z, add = r["mats"][q]
            left = r["live"] - add
            if left > 0:
                X.append(_x(z, r["base"], r["out_rate"], r["commute"], r["school"]))
                Y.append(math.log(left))
        coef[q] = [float(v) for v in np.linalg.lstsq(np.array(X), np.array(Y), rcond=None)[0]] if len(X) >= 100 else None
    if coef["move"] is None:
        return None
    miss = {}
    for used in (("move", "visitor"), ("move",)):
        acc = {}
        for r in rows:
            v, got = _stay(coef, r["mats"], r["base"], r["out_rate"], r["commute"], r["school"], used)
            if got == used and v > 0 and r["live"] > r["base"]:
                acc.setdefault(r["key"], []).append(math.log((r["live"] - r["base"]) / v))
        miss["+".join(used)] = {k: sum(v) / len(v) for k, v in acc.items()}
    return {"coef": coef, "miss": miss, "n_regions": len({r["key"] for r in rows}), "n_rows": len(rows)}


def predict(fit, mats, base, out_rate, commute, school, pos, positions):
    """미공표 지역 한 달. pos = (위도, 경도), positions = {공표 지역: (위도, 경도)}.
    → {생활인구, 체류인구, 범위(생활인구), 쓴 재료, 이웃 옮김} 또는 None"""
    stay, used = _stay(fit["coef"], mats, base, out_rate, commute, school)
    if stay is None or stay <= 0:
        return None
    top = total = 0.0
    if pos:
        for k, e in fit["miss"]["+".join(used)].items():
            if k in positions:
                w = math.exp(-0.5 * (km(pos, positions[k]) / NEAR_KM) ** 2)
                top, total = top + w * e, total + w
    shift = top / (total + NEAR_PRIOR)
    stay *= math.exp(shift)
    lo, hi = (RANGE if "visitor" in used else RANGE_MOVE_ONLY)[out_rate >= OUT_MANY]
    return {"live": base + stay, "stay": stay, "range": (base + stay * lo, base + stay * hi), "used": used, "shift": shift}
