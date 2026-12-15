"""응답 길이 제한(0.5.2, 2026-11-20 확정).

카카오 PlayMCP는 도구 응답이 24,000자를 넘으면 에러로 처리한다. 다른 연결(Claude·ChatGPT)에서도 긴 결과는
대화 공간을 차지해 답이 느려지거나 앞 내용을 잊게 만든다. 그래서 실제로 전송되는 응답 길이(JSON으로 바뀐 형태,
결과 글자 수보다 약 12% 김)가 LIMIT을 넘으면 결과 대신 '무엇을 얼마로 줄여 다시 물을지' 안내를 돌려준다.
짧은 결과는 그대로 나간다(결과 칸 이름·모양도 그대로).

0.8.2 결과 틀(모의 결과 읽기 시험에서 틀린 답이 15 → 11 → 8로 줄어 정함): 결과를 들여쓰기 없는 JSON 글 하나로 보낸다(to_text).
Tool 함수는 dict 그대로 두고 여기 바깥 한 겹에서만 바꾼다(안쪽 호출 — check_festival_visitors가 get_datalab_daily를
부르는 것처럼 — 은 dict를 그대로 받음). 길이도 보내는 모양(들여쓰기 없음) 그대로 잰다.

줄일 것: 기간이 있는 도구는 기간, rank_regions·find_peak_periods는 top(기간은 그대로 — 전체 기간 순위가 핵심),
compare_past_years는 years_back, 둘 다 없는 도구는 '결과가 너무 길다'만(서버 기록에 남김).
"""
import datetime as dt
import functools
import json
import math
import re

import pydantic_core

LIMIT = 20000          # PlayMCP 24,000자에 여유를 둔 값(운영하며 조정)
MARGIN = 0.9           # 권장 값은 여유를 두고 계산

# 도구 → (줄일 것 종류, 시작 인자, 끝 인자)
# 0.8.0: 'any'는 시작·끝 칸이 날짜·주차·달 아무것이나, 'period'는 한 칸에 'A~B'(또는 하나)
PERIOD = {
    "get_trend": ("any", "start", "end"),
    "get_events": ("period", "period", None),
    "analyze_period": ("period", "period", None),
    "get_national_breakdown": ("period", "period", None),
    "compare_regions": ("period", "period", None),
    "get_population": ("month", "year_month", "end_month"),
}
COUNT = {
    "rank_regions": "top",
    "find_peak_periods": "top",
    "compare_past_years": "years_back",
}


COMPACT = True   # 0.8.x: 들여쓰기 없이 보냄. False면 SDK 기본(indent=2, 목록은 항목마다 글 하나)


def to_text(result):
    """보낼 글: SDK와 같은 변환(pydantic_core.to_json, 날짜 등은 str)에서 들여쓰기만 뺀 JSON 글 하나(목록도 하나로)."""
    if isinstance(result, str):
        return result
    return pydantic_core.to_json(result, fallback=str).decode()


def wire_length(result):
    """보내는 모양대로 글로 바꾼 뒤, JSON-RPC 안에 들어갈 때 따옴표·줄바꿈이 바뀌는 만큼까지 센 길이.
    COMPACT면 글 하나(to_text), 아니면 SDK 기본(indent=2, 목록은 항목마다 따로 바뀌므로 더함)."""
    if COMPACT:
        return len(json.dumps(to_text(result), ensure_ascii=False))
    items = result if isinstance(result, (list, tuple)) else [result]
    n = 0
    for it in items:
        text = it if isinstance(it, str) else pydantic_core.to_json(it, fallback=str, indent=2).decode()
        n += len(json.dumps(text, ensure_ascii=False))
    return n


def _week_date(s):
    """'YYYY.MM.N주차' → 그 주 대략의 날짜(길이 계산용)."""
    m = re.match(r"\s*(\d{4})\.(\d{1,2})\.(\d)\s*주차", str(s or ""))
    if not m:
        return None
    y, mo, n = map(int, m.groups())
    try:
        return dt.date(y, mo, 1) + dt.timedelta(days=7 * (n - 1))
    except ValueError:
        return None


def _date(s):
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def _month(s):
    m = re.match(r"\s*(\d{4})\D?(\d{1,2})", str(s or ""))
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), 1)
    except ValueError:
        return None


def _any(s):
    return _week_date(s) or (_date(s) if re.match(r"\s*\d{4}\D\d{1,2}\D\d{1,2}", str(s or "")) else None) or _month(s)


def advice(name, kwargs, length):
    """넘었을 때 돌려줄 안내."""
    ratio = LIMIT / length * MARGIN
    out = {"error": f"결과가 너무 길다({length:,}자, 한 번에 {LIMIT:,}자까지). ",
           "결과 길이(자)": length, "한도(자)": LIMIT}
    if name in PERIOD:
        kind, a, b = PERIOD[name]
        if kind == "period":
            x, _, y = str(kwargs.get(a) or "").replace("–", "~").partition("~")
            d0, d1 = _any(x), _any(y or x)
            kind, b = ("week" if "주차" in x else "date"), a
        else:
            conv = {"week": _week_date, "month": _month, "any": _any}.get(kind, _date)
            d0, d1 = conv(kwargs.get(a)), conv(kwargs.get(b))
            if kind == "any":
                kind = "week" if "주차" in f"{kwargs.get(a)}{kwargs.get(b)}" else "date"
        if d0 and d1 and d1 >= d0:
            days = (d1 - d0).days + (7 if kind == "week" else 1)
            if kind == "month":
                months = (d1.year - d0.year) * 12 + d1.month - d0.month + 1
                n = max(1, math.floor(months * ratio))
                want = f"{n}개월"
            elif kind == "week":
                n = max(1, math.floor(days / 7 * ratio))
                want = f"{n}주"
            else:
                n = max(1, math.floor(days * ratio))
                want = f"{n}일"
            out["error"] += f"기간을 {want} 이하로 줄여 나눠서 다시 물을 것."
            out["줄일 것"] = f"기간({a}–{b})" if a != b else f"기간({a})"
            out["권장"] = want + " 이하"
        else:
            out["error"] += "기간을 지금의 절반 이하로 줄여 나눠서 다시 물을 것."
            out["줄일 것"] = f"기간({a}–{b})"
        return out
    if name == "compare_past_years":   # 0.8.x 결과 틀(설계 8장): 길이는 주 수가 정함 — 'years_back을 줄여'는 실제 원인을 못 가리킴
        x, _, y = str(kwargs.get("period") or "").replace("–", "~").partition("~")
        d0, d1 = _any(x), _any(y or x)
        if d0 and d1 and d1 >= d0:
            if not y and re.match(r"\s*\d{4}\D\d{1,2}\s*$", x):      # 달 하나('2025-10')는 그 달 끝까지
                d1 = (d0.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
            weeks = max(1, math.ceil(((d1 - d0).days + 1) / 7))
        else:
            weeks = 1
        if weeks > 1:                     # 한 주(주차·명절·하루)면 아래 years_back 안내 그대로
            n = max(1, math.floor(weeks * ratio))
            out["error"] += (f"기간이 약 {weeks}주라 길다. 한 주나 명절로 묻거나, 기간을 {n}주 이하로 나눠서 다시 물을 것"
                             "(years_back을 줄여도 주마다 길이는 그대로다).")
            out["줄일 것"] = "기간(period)"
            out["권장"] = f"{n}주 이하"
            return out
    if name in COUNT:
        p = COUNT[name]
        cur = kwargs.get(p)
        if isinstance(cur, int) and cur > 1:
            n = max(1, math.floor(cur * ratio))
            out["error"] += f"{p}를 {n} 이하로 줄여 다시 물을 것." + (" 기간은 그대로 둘 것." if p == "top" else "")
            out["권장"] = f"{p} {n} 이하"
        else:
            out["error"] += f"{p}를 줄여 다시 물을 것."
        out["줄일 것"] = p
        return out
    out["error"] = out["error"].strip()
    return out


def guard(name, fn, log=print, on_over=None):
    """도구 함수를 감싸 길이를 재고, 넘으면 안내로 바꾼다. 결과 안의 어떤 칸도 바꾸지 않는다.
    on_over: 넘었을 때 부를 함수(운영 12-15: 이용 기록 '못 한 이유'에 '결과가 너무 김'을 남기려고 — 그 전엔 기록에 안 남았다)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        result = fn(*args, **kwargs)
        try:
            n = wire_length(result)
        except Exception as e:  # noqa: BLE001 — 재다 실패하면 결과를 그대로 보냄
            log(f"[size_guard] {name} 길이 재기 실패: {e!r}")
            return result
        if n <= LIMIT:
            return result
        log(f"[size_guard] {name} 결과 {n:,}자 — 한도 넘음 {kwargs}")
        if on_over:
            try:
                on_over()
            except Exception:  # noqa: BLE001 — 기록 실패로 답을 막지 않음
                pass
        return advice(name, kwargs, n)
    return wrapper


def compact(fn):
    """바깥 한 겹: 결과(또는 길이 안내)를 들여쓰기 없는 JSON 글로(COMPACT일 때만)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        result = fn(*args, **kwargs)
        return to_text(result) if COMPACT else result
    return wrapper


def install(tool_manager, log=print, on_over=None):
    """등록된 도구마다 guard를 씌운다(그 바깥에 들여쓰기 없이 보내기). 비동기 도구는 건너뛴다(지금은 없음)."""
    done = []
    for name, t in tool_manager._tools.items():
        if getattr(t, "is_async", False):
            continue
        t.fn = compact(guard(name, t.fn, log, on_over))
        done.append(name)
    return done
