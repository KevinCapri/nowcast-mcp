"""작은 시험 DB 만들기 — 지어낸 값으로, PR 검사에서 옛 코드와 새 코드의 결과를 비교할 때 쓴다(tests/compare_small.py).

  python tests/small_db.py /tmp/small.db
- 값은 모두 정해진 규칙으로 지어낸 것이다(실제 통계가 아님). 같은 코드면 언제 만들어도 같은 값이 나온다.
- 표 이름·칸은 pipeline이 만드는 것과 같게 둔다. 표가 늘거나 칸이 바뀌면 여기도 고칠 것.
- 지역 이름은 server/region_peers.csv, 코드는 server/region_link.csv에서 읽는다.
"""
import csv
import datetime as dt
import json
import math
import random
import sqlite3
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
from common import week_label  # noqa: E402
from build_weather import to_week  # noqa: E402

FIRST, LAST = dt.date(2021, 1, 4), dt.date(2026, 11, 30)       # 주(월요일)
DAY0, DAY1 = dt.date(2024, 1, 1), dt.date(2026, 11, 14)        # 날짜별 방문자
# 날짜별 방문자·생활인구까지 넣는 곳(나머지는 주별 이동과 주민등록인구만)
DAILY = [("강원특별자치도", "화천군"), ("강원특별자치도", "춘천시"), ("강원특별자치도", "강릉시"), ("경기도", "가평군"),
         ("경상북도", "경주시"), ("경상남도", "창원시 진해구"), ("전북특별자치도", "정읍시"), ("전라남도", "함평군"),
         ("서울특별시", "중구"), ("서울특별시", "송파구"), ("부산광역시", "해운대구"), ("충청남도", "공주시"),
         ("경기도", "수원시 팔달구"), ("경기도", "수원시 장안구")]
LIFE = {("강원특별자치도", "화천군"), ("경기도", "가평군"), ("전북특별자치도", "정읍시"), ("전라남도", "함평군"), ("충청남도", "공주시")}
HOL = {  # 실제 공휴일(날짜는 사실, 판정이 연휴 길을 지나게)
    2021: "0101 1월1일,0211 설날,0212 설날,0213 설날,0301 삼일절,0505 어린이날,0519 부처님오신날,0606 현충일,0815 광복절,0920 추석,0921 추석,0922 추석,1003 개천절,1009 한글날,1225 기독탄신일",
    2022: "0101 1월1일,0131 설날,0201 설날,0202 설날,0301 삼일절,0505 어린이날,0508 부처님오신날,0606 현충일,0815 광복절,0909 추석,0910 추석,0911 추석,0912 대체공휴일,1003 개천절,1009 한글날,1225 기독탄신일",
    2023: "0101 1월1일,0121 설날,0122 설날,0123 설날,0124 대체공휴일,0301 삼일절,0505 어린이날,0527 부처님오신날,0529 대체공휴일,0606 현충일,0815 광복절,0928 추석,0929 추석,0930 추석,1003 개천절,1009 한글날,1225 기독탄신일",
    2024: "0101 1월1일,0209 설날,0210 설날,0211 설날,0212 대체공휴일,0301 삼일절,0505 어린이날,0506 대체공휴일,0515 부처님오신날,0606 현충일,0815 광복절,0916 추석,0917 추석,0918 추석,1003 개천절,1009 한글날,1225 기독탄신일",
    2025: "0101 1월1일,0128 설날,0129 설날,0130 설날,0301 삼일절,0303 대체공휴일,0505 어린이날,0506 대체공휴일,0606 현충일,0815 광복절,1003 개천절,1005 추석,1006 추석,1007 추석,1008 대체공휴일,1009 한글날,1225 기독탄신일",
    2026: "0101 1월1일,0216 설날,0217 설날,0218 설날,0301 삼일절,0302 대체공휴일,0505 어린이날,0524 부처님오신날,0525 대체공휴일,0606 현충일,0815 광복절,0817 대체공휴일,0924 추석,0925 추석,0926 추석,1003 개천절,1009 한글날,1225 기독탄신일",
    2027: "0101 1월1일,0206 설날,0207 설날,0208 설날,0209 대체공휴일,0301 삼일절,0505 어린이날,0513 부처님오신날,0914 추석,0915 추석,0916 추석,1003 개천절,1009 한글날,1225 기독탄신일"}
STN = {"강원특별자치도": (101, "춘천"), "서울특별시": (108, "서울"), "경기도": (119, "수원"), "부산광역시": (159, "부산")}


def regions():
    code = {}
    for r in csv.DictReader(open(ROOT / "server" / "region_link.csv", encoding="utf-8-sig")):
        code.setdefault((r["지금 시도"], r["지금 시군구"]), r["지금 코드"][:5])
    out, n = [], 90000
    for r in csv.DictReader(open(ROOT / "server" / "region_peers.csv", encoding="utf-8-sig")):
        k = (r["sido"], r["sigungu"])
        if k not in [x[:2] for x in out]:
            n += 1
            out.append((*k, code.get(k, str(n))))
    have = {x[:2] for x in out}
    for k in DAILY:
        if k not in have:
            n += 1
            out.append((*k, code.get(k, str(n))))
    return out


def holidays():
    return [(f"{y}-{x[:2]}-{x[2:4]}", x[5:]) for y, s in HOL.items() for x in s.split(",")]


def build(path):
    path = Path(path)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    reg = regions()
    hol = holidays()
    lunar = {d for d, n in hol if n in ("설날", "추석")}
    off = {d for d, _ in hol}
    weeks, d = [], FIRST
    while d <= LAST:
        w, wo, _ = week_label(d + dt.timedelta(days=3))
        days = [(d + dt.timedelta(days=i)).isoformat() for i in range(7)]
        weeks.append((w, wo, d, sum(x in lunar for x in days), sum(x in off for x in days[:5])))
        d += dt.timedelta(days=7)

    # 주별 이동: 지역 크기 × 계절 × 명절 × 지역별 출렁임 + 정해 둔 축제 주
    bump = {("화천군", 1): 1.9, ("진해구", 4): 1.8, ("함평군", 5): 1.5, ("정읍시", 11): 1.35, ("경주시", 10): 1.3}
    rows, total = [], {}
    for i, (sd, sg, _) in enumerate(reg):
        rnd = random.Random(f"{sd}{sg}")
        size, amp, phase = math.exp(rnd.uniform(10.5, 14.5)), rnd.uniform(.02, .15), rnd.uniform(0, 6.28)
        noise, fest = rnd.uniform(.01, .05), rnd.uniform(-.1, .5)
        for w, wo, mon, ld, hd in weeks:
            m = (mon + dt.timedelta(days=3)).month
            f = 1 + amp * math.sin(mon.timetuple().tm_yday / 58.1 + phase) + fest * ld / 3 * .6 - .03 * hd + rnd.gauss(0, noise)
            f *= next((v for (n, mm), v in bump.items() if sg.endswith(n) and mm == m and (wo % 10) in (1, 2)), 1)
            o, inn = round(size * max(f, .2)), round(size * 2.2 * (1 + .03 * math.sin(phase + wo % 100 / 16)))
            for di, k in (("유입", 1.0), ("유출", .97)):
                a, b = round(inn), round(o * k)
                rows.append((di, "시군구", sg, sd, sg, w, a, b, a + b, wo // 1000, wo // 10 % 100, wo % 10, wo))
                for key in ((di, "시도", sd, sd), (di, "전국", "계", "전국")):
                    t = total.setdefault((*key, w, wo), [0, 0])
                    t[0] += a
                    t[1] += b
    share = {"성별": {"남성": .53, "여성": .47}, "연령": {"20대 미만": .08, "20대": .16, "30대": .17, "40대": .19, "50대": .19, "60대": .14, "70대 이상": .07},
             "입지유형": {"상업지역": .2, "관광지": .05, "대형아울렛": .02, "사무지역": .25, "레저스포츠": .03, "주거지등": .45}}
    for (di, cat, it, sd, w, wo), (a, b) in total.items():
        part = [(cat, it, 1)] + ([(c, n, s) for c, v in share.items() for n, s in v.items()] if cat == "전국" else [])
        for c, n, s in part:
            x, y = round(a * s), round(b * s)
            rows.append((di, c, n, sd, "", w, x, y, x + y, wo // 1000, wo // 10 % 100, wo % 10, wo))
    pd.DataFrame(rows, columns="direction category item sido sigungu week within outside total year month wk week_order".split()).to_sql("moves", con, index=False)
    con.execute("CREATE INDEX ix ON moves(direction, category, item, sigungu, week_order)")

    # 날짜별 방문자: 1 현지인, 2 외지인, 3 외국인
    rows = []
    for sd, sg, code in reg:
        if (sd, sg) not in DAILY:
            continue
        rnd = random.Random(f"일{sd}{sg}")
        base = math.exp(rnd.uniform(9.5, 12.5))
        d = DAY0
        while d <= DAY1:
            iso = d.isoformat()
            f = (1.35 if d.weekday() >= 5 else 1) * (1.6 if iso in lunar else 1.25 if iso in off else 1) * (1 + rnd.gauss(0, .05))
            for div, k in ((1, 1.8), (2, f), (3, .04 * f)):
                rows.append((code, sg, d.weekday() + 1, div, round(base * k, 1), iso))
            d += dt.timedelta(days=1)
    pd.DataFrame(rows, columns=["signguCode", "signguNm", "daywkDivCd", "touDivCd", "touNum", "day"]).to_sql("datalab_daily", con, index=False)
    con.execute("CREATE INDEX ix_dl ON datalab_daily(signguCode, touDivCd, day)")

    # KOSIS 다섯 표
    months = [f"{y}{m:02d}" for y in range(2023, 2027) for m in range(1, 13) if y * 100 + m <= 202611]
    tb = {k: [] for k in ("reg_pop", "life_pop", "foreigners", "commute", "migration")}
    for sd, sg, code in reg:
        rnd = random.Random(f"인{sd}{sg}")
        pop = round(math.exp(rnd.uniform(10, 13)))
        for j, ym in enumerate(months):
            tb["reg_pop"].append((ym, code, f"{sg}", "T2", "총인구수", str(round(pop * (1 - .0005 * j)))))
            tb["migration"].append((ym, code, sg, "T10", "총전입", str(round(pop * .01))))
            if (sd, sg) in LIFE and "202401" <= ym <= "202606":
                tb["life_pop"].append((ym, code, f"{sd} {sg}", "T001", "생활인구", str(round(pop * (4 + math.sin(int(ym[4:]) / 2) + rnd.gauss(0, .1))))))
        for y in range(2022, 2026):
            tb["foreigners"].append((str(y), code, sg, "T1", "등록외국인", str(round(pop * .02))))
        for p in ("202501", "202502", "202601"):
            tb["commute"] += [(p, code, f"{sd} {sg}", "T10", "취업자", "50.0"), (p, code, f"{sd} {sg}", "T30", "타지역 통근", str(round(rnd.uniform(3, 20), 1)))]
    for t, r in tb.items():
        pd.DataFrame(r, columns=["PRD_DE", "C1", "C1_NM", "ITM_ID", "ITM_NM", "DT"]).to_sql(f"kosis_{t}", con, index=False)
    a, b = weeks[0][1], weeks[-1][1]
    rm = [dict(sido=sd, sigungu=sg, a=a, b=b, sd=sd[:2], reg_pop=c, reg_pop_city=0, datalab=c if (sd, sg) in DAILY else None, datalab_city=0,
               life_pop=c if (sd, sg) in LIFE else None, life_pop_city=0, commute=c, commute_city=0, foreigners=c, foreigners_city=0) for sd, sg, c in reg]
    pd.DataFrame(rm).to_sql("region_map", con, index=False)

    # 날씨·공휴일
    pd.DataFrame([(sd, sg, *STN.get(sd, (143, "대구")), "시험") for sd, sg, _ in reg], columns=["sido", "sigungu", "stn", "stn_name", "how"]).to_sql("station_map", con, index=False)
    rows = []
    for stn in sorted({v[0] for v in STN.values()} | {143}):
        rnd, d = random.Random(stn), dt.date(2023, 1, 1)
        while d <= dt.date(2026, 12, 1):
            t = 12 - 14 * math.cos((d.timetuple().tm_yday - 15) / 58.1) + rnd.gauss(0, 2)
            rows.append((d.isoformat(), stn, round(t, 1), round(t + 5, 1), round(t - 5, 1),
                         round(rnd.expovariate(.12), 1) if rnd.random() < .28 else None, round(rnd.uniform(0, 5), 1) if t < -2 else None))
            d += dt.timedelta(days=1)
    wd = pd.DataFrame(rows, columns=["date", "stn", "ta_avg", "ta_max", "ta_min", "rn_day", "sd_max"])
    wd.to_sql("weather_daily", con, index=False)
    to_week(wd).to_sql("weather_week", con, index=False)
    h = pd.DataFrame([(x, n, dt.date.fromisoformat(x).weekday()) for x, n in hol], columns=["day", "name", "dow"])
    h.to_sql("holidays", con, index=False)
    lab = h["day"].map(lambda x: week_label(dt.date.fromisoformat(x)))
    h["week"], h["week_order"] = lab.str[0], lab.str[1]
    h["weekday_holiday"], h["lunar"] = (h["dow"] < 5).astype(int), h["day"].isin(lunar).astype(int)
    h.groupby(["week", "week_order"]).agg(weekday_holidays=("weekday_holiday", "sum"), lunar_days=("lunar", "sum"),
                                          names=("name", lambda x: ",".join(sorted(set(x))))).reset_index().to_sql("holiday_week", con, index=False)

    # 곁가지 자료
    pd.read_csv(ROOT / "server" / "markets.csv").to_sql("markets", con, index=False)
    prof = json.dumps(dict(zip("월화수목금토일", [.9, .9, .95, .95, 1.0, 1.2, 1.1])), ensure_ascii=False)
    con.execute("CREATE TABLE region_rhythm(sido TEXT, sigungu TEXT, weekend_ratio REAL, dow_profile TEXT, market_amp REAL, market_days TEXT, period TEXT)")
    con.executemany("INSERT INTO region_rhythm VALUES(?,?,?,?,?,?,?)", [(sd, sg, 1.2, prof, 1.02, None, "2025-11-15~2026-11-14") for sd, sg in DAILY])
    con.execute("CREATE TABLE tourism_monthly(ym TEXT, sido TEXT, gungu TEXT, addr_cd TEXT, name TEXT, cnt INTEGER, PRIMARY KEY(ym, addr_cd, name))")
    con.executemany("INSERT INTO tourism_monthly VALUES(?,?,?,?,?,?)",
                    [(ym, sd, sg.split()[0], f"{i:05d}", f"시험관광지{n}", 1000 * (n + 1) + 37 * j) for i, (sd, sg) in enumerate(DAILY) for j, ym in enumerate(months) if ym <= "202609" for n in (1, 2)])
    con.execute("CREATE TABLE tourism_meta(k TEXT PRIMARY KEY, v TEXT)")
    con.executescript("""
    CREATE TABLE kopis_venue(mt10id TEXT PRIMARY KEY, name TEXT, sido TEXT, sigungu TEXT, adres TEXT, la REAL, lo REAL, seats INTEGER, opende TEXT, fetched TEXT);
    CREATE TABLE kopis_perf(mt20id TEXT PRIMARY KEY, name TEXT, s TEXT, e TEXT, mt10id TEXT, venue TEXT, genre TEXT, fetched TEXT);
    CREATE TABLE release_plan(key TEXT PRIMARY KEY, date TEXT, title TEXT, fetched TEXT);
    CREATE TABLE raw_check(sido TEXT, sigungu TEXT, start INT, last INT, sign TEXT, peak REAL, first_seen TEXT);
    CREATE TABLE source_status(name TEXT, unit TEXT, latest TEXT, fetched_ok TEXT, tried TEXT, last_failed INT);
    CREATE TABLE source_arrived(name TEXT PRIMARY KEY, latest TEXT, arrived TEXT);
    INSERT INTO kopis_venue VALUES('FC1','시험체육관','서울특별시','송파구','서울특별시 송파구',37.5,127.1,12000,'1990','2026-11-01');
    INSERT INTO kopis_perf VALUES('PF1','시험공연','2025-04-05','2025-04-06','FC1','시험체육관','대중음악','2026-11-01');""")
    at = "2026-12-01T05:00:00+09:00"
    st = [("나우캐스트 인구이동(유입)", "주 단위", weeks[-1][0]), ("나우캐스트 인구이동(유출)", "주 단위", weeks[-1][0]), ("한국관광 데이터랩 방문자 수", "일 단위", DAY1.isoformat()),
          ("기상청 날씨(ASOS)", "주 단위로 묶음", weeks[-1][0]), ("생활인구(KOSIS)", "월", "202606"), ("주민등록인구(KOSIS)", "월", "202611")]
    con.executemany("INSERT INTO source_status VALUES(?,?,?,?,?,0)", [(*x, at, at) for x in st])
    con.executemany("INSERT INTO source_arrived VALUES(?,?,?)", [(n, l, at) for n, _, l in st])
    con.commit()
    n = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    con.close()
    return n


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/small.db"
    print(out, build(out))
