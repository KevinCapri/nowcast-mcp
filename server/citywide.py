"""0.9.0 '시 전체' — 일반구가 있는 시(수원시·청주시 등)를 시 이름으로 물었을 때.

원칙: 시 전체는 사람 수(한국관광공사 시 값)로 답하고, 이동 건수의 구 합계는 내지 않는다
(같은 시 다른 구에서 온 이동이 섞여 부풀고, 얼마나 부푸는지 모름). 건수 판정은 구마다만.
관광공사 자료에는 시 전체 코드(구 코드 끝자리 0, 수원 41110)가 따로 있어, 구를 더하지 않고 그 값을 쓴다.
최근 한 달 추정의 계산 안에서만 구 이동 합계를 쓴다(Backtest: 보통 주 오차 4.0%, 구와 같은 범위 폭).
기능 끄기: Azure 앱 설정 PAUSE_FEATURES에 citywide가 있으면 시 전체와 시 축제(festivals_city.csv)를 모두 쓰지 않음(0.9.0 전처럼).
"""
import os
import threading

import analysis

NOTE = ("{city} 전체를 한 번에 센 사람 수예요. 구마다 나온 사람 수를 더하면 같은 사람이 여러 구에서 겹쳐 세어져 "
        "이 값보다 커지니 더하지 말 것.")
# 날짜별 % 를 보고 AI가 시 전체에 구 판정 이름('많음')을 붙이는 일이 있어, 대신 할 말을 함께 적음
SAY = (" 평소와 견줄 때는 '평소 같은 요일보다 ○% 많았다'처럼 날짜와 %로 말할 것. '많음·적음' 판정은 이동 건수로 구마다 내는 것이라 "
       "{city} 전체에는 없다. 이용자가 '많음이었어?'라고 물으면 시 전체로는 그 판정을 내지 않는다고 먼저 말하고 %를 보여 줄 것. "
       "구의 판정으로 시 전체를 짐작하지 말 것.")
WHY = "구마다의 이동 건수를 더하면 같은 시 안에서 오간 이동까지 섞여 부풀어요"
_cache = {"key": None, "map": {}}
_lock = threading.Lock()


def paused():
    return "citywide" in {s.strip() for s in os.environ.get("PAUSE_FEATURES", "").split(",")}


def _build(db):
    out = {}
    for sd, sg, dl in db.execute("SELECT sido, sigungu, datalab FROM region_map"):
        if " " not in (sg or ""):
            continue
        city = sg.split(" ", 1)[0]
        c = out.setdefault((sd, city), {"gus": [], "codes": set()})
        c["gus"].append(sg)
        c["codes"].update(x.strip()[:4] + "0" for x in (dl or "").split(",") if x.strip())
    return {k: {"gus": sorted(set(v["gus"])), "codes": sorted(v["codes"])} for k, v in out.items()}


def cities(db):
    """(시도, 시) → {'gus': 구 이름들, 'codes': 관광공사 시 전체 코드들}."""
    if paused():
        return {}
    try:
        key = (id(db), analysis.latest_week(db))
    except Exception:                   # 이동 자료 표가 없는 곳(작은 시험 DB)
        key = (id(db), None)
    if _cache["key"] != key:
        with _lock:
            if _cache["key"] != key:
                try:
                    m = _build(db)
                except Exception:       # 표가 없으면 시 전체 없이 전처럼
                    m = {}
                _cache.update(map=m, key=key)
    return _cache["map"]


def get(db, sido, sigungu):
    if not sigungu or " " in sigungu or not sigungu.endswith("시"):
        return None
    return cities(db).get((sido, sigungu))


def short(gus):
    return "·".join(g.split(" ", 1)[1] for g in gus)


def note(sigungu):
    return NOTE.format(city=sigungu)


def note_daily(sigungu):
    """날짜별 결과용: 겹쳐 세는 까닭 + 평소와 견주어 말하는 법."""
    return (NOTE + SAY).format(city=sigungu)


def guide(db, sido, sigungu, what, why=WHY):
    """시 전체로는 하지 않는 것(what: '흐름은'처럼 조사까지)을 물었을 때의 안내. 시가 아니면 None."""
    c = get(db, sido, sigungu)
    if not c:
        return None
    return (f"{sigungu} 전체로는 {what} 하지 않아요({why}). "
            f"구 이름으로 다시 부를 것: {', '.join(c['gus'])}. "
            f"{sigungu} 전체에 사람이 얼마나 왔는지는 analyze_period에 '{sigungu}'와 날짜 범위를 넣으면 볼 수 있어요.")
