"""손으로 넣는 자료 파일 검사(2026-11-15).

올리기 전에:  python pipeline/check_manual_data.py
- 형식(날짜·숫자·구장·단계)과 앞뒤(시작 ≤ 끝, 연도 = 날짜의 해)를 본다.
- KBO는 해마다 정규시즌 경기 수·관중 합계를 KBO 페이지 값과 대조한다(새 시즌을 넣으면 KBO_TOTAL에 추가).
- NOWCAST_DB가 있으면 시도·시군구 이름이 이동 자료에 있는지도 본다.
잘못된 줄이 하나라도 있으면 끝 코드 1.
"""
import csv
import datetime as dt
import os
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

S = Path(__file__).resolve().parent.parent / "server"
sys.path.insert(0, str(S))
from baseball import STADIUM  # noqa: E402
from analysis import variants  # noqa: E402
import festival_data  # noqa: E402

# KBO 일자별 관중 현황 페이지의 해마다 정규시즌 (경기 수, 관중 합계)
KBO_TOTAL = {2021: (720, 1228489), 2022: (720, 6076074), 2023: (720, 8100326),
             2024: (720, 10887705), 2025: (720, 12312519), 2026: (720, 12770551)}
STEPS = {"발아", "개화", "만발", "단풍시작", "단풍절정", "첫단풍"}
errs = []


def err(f, i, msg):
    errs.append(f"{f} {i}번째 줄: {msg}")


def d(x):
    return dt.date.fromisoformat(x)


def rows(name):
    with open(S / name, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def kbo():
    tot = defaultdict(lambda: [0, 0])
    for i, r in enumerate(rows("kbo_games.csv"), 2):
        try:
            day = d(r["날짜"])
            if r["구장"] not in STADIUM:
                raise ValueError(f"모르는 구장 {r['구장']}")
            n = int(r["관중수"])
            if n < 0:
                raise ValueError("관중 음수")
            if r["구분"] == "정규시즌":
                tot[day.year][0] += 1
                tot[day.year][1] += n
            elif not r["구분"].startswith("포스트시즌 "):
                raise ValueError(f"구분 {r['구분']}")
        except Exception as e:
            err("kbo_games.csv", i, e)
    for y, (g, n) in sorted(tot.items()):
        want = KBO_TOTAL.get(y)
        mark = "확인" if want == (g, n) else f"KBO 값 {want}와 다름" if want else "KBO_TOTAL에 이 해 값 없음"
        print(f"  KBO {y}: 정규시즌 {g}경기, 관중 {n:,}명 → {mark}")
        if want and want != (g, n):
            errs.append(f"kbo_games.csv {y}: 합계가 KBO 값과 다름")


def kma():
    for i, r in enumerate(rows("kma_season.csv"), 2):
        try:
            day = d(r["날짜"])
            if day.year != int(r["연도"]):
                raise ValueError("연도와 날짜의 해가 다름")
            if r["단계"] not in STEPS:
                raise ValueError(f"모르는 단계 {r['단계']}")
        except Exception as e:
            err("kma_season.csv", i, e)


def ranges(name, s, e, extra=None):
    out = []
    for i, r in enumerate(rows(name), 2):
        try:
            if r.get(s) or r.get(e):
                if d(r[s]) > d(r[e]):
                    raise ValueError("시작이 끝보다 늦음")
            if extra:
                extra(r)
            out.append(r)
        except Exception as ex:
            err(name, i, ex)
    return out


def facilities():
    out = []
    for i, r in enumerate(rows("facilities.csv"), 2):
        try:
            if not (r["open"] or r["close"]):
                raise ValueError("개점일·폐점일 둘 다 없음")
            for k in ("open", "close"):
                if r[k]:
                    d(r[k])
            if r["open"] and r["close"] and d(r["open"]) > d(r["close"]):
                raise ValueError("개점이 폐점보다 늦음")
            if r["area_m2"]:
                int(r["area_m2"])
            if not (r["name"] and r["sido"] and r["sigungu"] and r["source"]):
                raise ValueError("이름·지역·출처 중 빈 칸")
            out.append(r)
        except Exception as ex:
            err("facilities.csv", i, ex)
    return out


def regions(name, rs):
    p = os.environ.get("NOWCAST_DB")
    if not p or not Path(p).exists():
        return
    have = set(sqlite3.connect(p).execute("SELECT DISTINCT sido, sigungu FROM moves WHERE category='시군구'"))
    for r in rs:
        sido = "광주광역시" if r["sido"] == "광주" else r["sido"]     # 축제 목록은 광주를 '광주'로 적음
        if not any(v in have for v in variants(sido, r["sigungu"])):
            errs.append(f"{name}: 이동 자료에 없는 지역 {r['sido']} {r['sigungu']} ({r.get('name')})")


def depop():
    """인구감소지역 목록(0.7.3 기간별): 종류·표시·날짜 값, 기간별 개수(지정·고시와 대조)."""
    rs = rows("depop_regions.csv")
    for i, r in enumerate(rs, 2):
        if r["kind"] not in ("감소", "관심") or r["vitality_plus"] not in ("0", "1"):
            err("depop_regions.csv", i, "kind는 감소·관심, vitality_plus는 0·1")
        try:
            dt.date.fromisoformat(r["start"])
            if r["end"]:
                dt.date.fromisoformat(r["end"])
                if r["end"] < r["start"]:
                    raise ValueError
        except ValueError:
            err("depop_regions.csv", i, "start·end는 YYYY-MM-DD, end는 비우거나 start보다 늦게")
    want = {"2021-10-19": (89, 0, 0), "2022-02-09": (89, 18, 0), "2026-10-07": (92, 18, 12)}   # (감소, 관심, 인구활력+)
    for day, w in want.items():
        on = [r for r in rs if r["start"] <= day and (not r["end"] or day <= r["end"])]
        n = (sum(r["kind"] == "감소" for r in on), sum(r["kind"] == "관심" for r in on), sum(r["vitality_plus"] == "1" for r in on))
        if n != w:
            errs.append(f"depop_regions.csv: {day} 개수 {n}가 고시{w}와 다름 — 재지정이면 이 검사도 고칠 것")
    return rs


def commute():
    rs = rows("commute.csv")
    for i, r in enumerate(rs, 2):
        try:
            if float(r["commute_in"]) <= 0:
                raise ValueError
        except ValueError:
            err("commute.csv", i, "commute_in은 0보다 큰 수")
    for i, r in enumerate(rows("commuters.csv"), 2):
        try:
            if float(r["commute"]) <= 0 or float(r["school"]) < 0:
                raise ValueError
        except ValueError:
            err("commuters.csv", i, "commute는 0보다 큰 수, school은 0 이상")
    for i, r in enumerate(rows("region_pos.csv"), 2):
        if not (33 <= float(r["lat"]) <= 39 and 124 <= float(r["lon"]) <= 132):
            err("region_pos.csv", i, "좌표가 한국 밖")
    return []      # 옛 이름(개편 전 인천 중구 등)도 지난 주 계산에 쓰여 지역 검사는 하지 않음


def festival_fix():
    """festival_fix.csv: 줄마다 계획표에 맞게 들어가는지(festival_data.build와 같은 규칙)."""
    for i, r in enumerate(rows("festival_fix.csv"), 2):
        if not r.get("src"):
            err("festival_fix.csv", i, "출처(src) 없음")
        if r.get("cancel") not in ("0", "1"):
            err("festival_fix.csv", i, "cancel은 0 또는 1")
    _, bad = festival_data.build(rows("festivals.csv"), rows("festival_fix.csv"))
    for x, ex in bad:
        errs.append(f"festival_fix.csv {x.get('fid')} {x.get('y')}: {ex}")


def main():
    print("자료 파일 검사")
    regions("depop_regions.csv", depop())
    commute()
    kbo()
    kma()
    ev = ranges("events.csv", "s", "e")
    fe = ranges("festivals.csv", "s", "e", extra=lambda r: int(r["y"]))
    regions("events.csv", ev)
    regions("festivals.csv", fe)
    fc = ranges("festivals_city.csv", "s", "e", extra=lambda r: int(r["y"]))
    regions("festivals_city.csv", [x for x in fc if " " in x["sigungu"]])      # 시로만 적힌 줄은 시군구가 아니라 뺌
    festival_fix()
    regions("facilities.csv", facilities())
    if errs:
        print(f"잘못된 곳 {len(errs)}개:")
        for x in errs[:50]:
            print("  -", x)
        return 1
    print("이상 없음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
