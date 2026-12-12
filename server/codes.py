"""코드층 C1·C1a·C2 — 기간 붙은 지역 코드(0.8.0 바닥 일).

region_map(받기가 만드는 지역 연결표)과 region_lineage.csv(행정구역이 바뀐 날, 손으로 고치는 표)로
세 표를 만든다. 결과 숫자에는 손대지 않는 바닥 표 — 지금 Tool은 아직 이 표를 읽지 않는다.

- C1 region: 지역 하나 = region_id, 층(전국·시도·시·시군구), 위 지역, 이름, 유효 기간(날짜·주차), 자료별 코드.
  region_id는 지금 행정 코드(region_map reg_pop 첫 값)를 그대로 쓰고, 한 번 정하면 바꾸지 않는다
  (코드가 바뀌어도 같은 곳이면 같은 region_id — 예 군위군 27720, 광주 광산구 12330).
  시도 이름만 바뀐 곳(광주·전남 → 전남광주통합특별시, 군위 경북 → 대구)은 같은 region_id에 이름 줄이 둘.
  '시' 층(일반구를 가진 시)은 구 코드의 끝자리를 0으로 한 코드(수원 41111 → 41110), 시도는 앞 두 자리 + 000, 전국은 00000.
- C1a region_lineage: 옛 지역 → 새 지역, 날짜, 종류(나뉨·합침·소속 바뀜·시도 이름 바뀜). 긴 흐름이 끊기지 않게 잇는 데 씀.
- C2 region_name: 부르는 이름 → region_id(같은 이름이 여러 곳이면 여러 줄, 모호 표시).
- C4 source: 자료 하나 = 단위·최신·들어온 날·받은 시각·실패 여부(받기가 쓰는 source_status·source_arrived) +
  지역 단위·단절 구간·'외국인' 뜻(source_notes.csv, 손으로) + 손 자료의 출처·다음 갱신(manual_sources.json).
- C5 designation: 지역 × 지정 종류(인구감소·관심) × 기간 (depop_regions.csv)
- C6 neighbor: 지역 × 짝 지역 × 관계(비슷한 곳 peer·멀리 떨어진 비슷한 곳 far, 순서) (region_peers.csv)
- C7 station: 지역 → 기상 관측소 (station_map 표)
  C5–C7은 지금 있는 표를 region_id로 옮긴 것 — 이름이 시기에 따라 다른 곳(전남·광주·군위)은 id_of가 다른 표기로도 찾음.
- C3 calendar: 날짜 하루 = 나우캐스트 주차·달·요일·주말·공휴일 이름·연휴(주말·공휴일이 사흘 넘게 이어진 묶음).

나우캐스트는 개편을 주 경계로 끊는다(부천 일반구는 2024-01-01 설치인데 2024.02.1주차부터). 날짜 기간은 lineage의 날짜,
주차 기간은 region_map의 a·b를 그대로 둔다 — 둘이 다를 수 있다는 걸 표가 그대로 보여 준다.
"""
import csv
import datetime as dt
from pathlib import Path

HERE = Path(__file__).resolve().parent
LINEAGE_CSV = HERE / "region_lineage.csv"
NOTES_CSV = HERE / "source_notes.csv"
MANUAL_JSON = HERE / "manual_sources.json"
NATION = "00000"
LEVELS = ("전국", "시도", "시", "시군구")
SIDO_SHORT = {
    "서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구", "인천광역시": "인천", "광주광역시": "광주",
    "대전광역시": "대전", "울산광역시": "울산", "세종특별자치시": "세종", "경기도": "경기", "강원특별자치도": "강원",
    "충청북도": "충북", "충청남도": "충남", "전북특별자치도": "전북", "전라남도": "전남", "경상북도": "경북",
    "경상남도": "경남", "제주특별자치도": "제주", "전남광주통합특별시": "전남광주",
}
# 시도 코드(앞 두 자리). 통합특별시는 새 코드 12, 옛 광주 29·전남 46은 기간이 끝난 시도로 남김
SIDO_CODE = {
    "서울특별시": "11", "부산광역시": "26", "대구광역시": "27", "인천광역시": "28", "광주광역시": "29",
    "대전광역시": "30", "울산광역시": "31", "세종특별자치시": "36", "경기도": "41", "강원특별자치도": "51",
    "충청북도": "43", "충청남도": "44", "전북특별자치도": "52", "전라남도": "46", "경상북도": "47",
    "경상남도": "48", "제주특별자치도": "50", "전남광주통합특별시": "12",
}


def _first(v):
    return (str(v).split(",")[0].strip() if v not in (None, "") else "") or None


def load_lineage(path=LINEAGE_CSV):
    with open(path, encoding="utf-8") as f:
        return [r for r in csv.DictReader(f)]


def _lineage_dates(lineage):
    """(시도, 시군구) → (시작 날짜, 끝 날짜). 바뀐 날이 기록된 곳만. 끝 날짜는 바뀐 날 전날이 아니라 바뀐 날(끝 미포함)."""
    start, end = {}, {}
    for r in lineage:
        d = r["date"]
        if r["from_sigungu"] == "*":
            end[("*", r["from_sido"])] = d
            start[("*", r["to_sido"])] = d
            continue
        end[(r["from_sido"], r["from_sigungu"])] = d
        start[(r["to_sido"], r["to_sigungu"])] = d
    return start, end


def build_rows(region_map_rows, lineage=None):
    """region_map 줄([sido, sigungu, a, b, reg_pop, datalab, life_pop, commute, foreigners, commute_city])로
    (region 줄들, region_name 줄들)을 만든다. DB 없이도 시험할 수 있게 순수 함수로 둔다."""
    lineage = load_lineage() if lineage is None else lineage
    d_start, d_end = _lineage_dates(lineage)
    region, names = [], []
    seen_sido = {}
    cities = {}
    for sd, sg, a, b, rp, dl, lp, cm, fo, cm_city in region_map_rows:
        rid = _first(rp)
        if rid is None:
            raise ValueError(f"지역 코드 없음: {sd} {sg}")
        sd_code = SIDO_CODE[sd] + "000"
        parent = sd_code
        level = "시군구"
        if " " in sg:                                  # 일반구: '수원시 권선구'
            city = sg.split(" ", 1)[0]
            city_id = rid[:4] + "0"
            parent = city_id
            cities.setdefault((sd, city, city_id), []).append((a, b))
        ds = d_start.get((sd, sg)) or d_start.get(("*", sd)) or ""
        de = d_end.get((sd, sg)) or d_end.get(("*", sd)) or ""
        region.append((rid, level, parent, sd, sg, ds, de, a, b, rp, dl, lp, cm, fo))
        seen_sido.setdefault((sd, sd_code), []).append((a, b))
    for (sd, city, cid), spans in sorted(cities.items()):
        a, b = min(s[0] for s in spans), max(s[1] for s in spans)
        ds = d_start.get((sd, city)) or d_start.get(("*", sd)) or ""
        de = d_end.get((sd, city)) or d_end.get(("*", sd)) or ""
        region.append((cid, "시", SIDO_CODE[sd] + "000", sd, city, ds, de, a, b, None, None, None, None, None))
    for (sd, sdc), spans in sorted(seen_sido.items()):
        a, b = min(s[0] for s in spans), max(s[1] for s in spans)
        region.append((sdc, "시도", NATION, sd, "", d_start.get(("*", sd), ""), d_end.get(("*", sd), ""),
                       a, b, None, None, None, None, None))
    allspan = [r[7] for r in region], [r[8] for r in region]
    region.append((NATION, "전국", "", "전국", "", "", "", min(allspan[0]), max(allspan[1]),
                   None, None, None, None, None))

    # C2 부르는 이름 → region_id. 같은 이름이 여러 곳(중구·동구·고성군 등)이면 모두 넣고 모호 표시
    pairs = set()
    single = {r[3] for r in region if r[1] == "시군구" and r[3] == r[4]}
    for r in region:
        rid, level, _p, sd, sg = r[:5]
        if level == "전국":
            pairs.update({("전국", rid)})
            continue
        if level == "시도":
            if sd not in single:                       # 세종처럼 시도 = 시군구 하나인 곳은 시군구 줄로만 부름
                pairs.update({(sd, rid), (SIDO_SHORT[sd], rid)})
            continue
        pairs.update({(f"{sd} {sg}", rid), (f"{SIDO_SHORT[sd]} {sg}", rid), (sg, rid)})
        if level == "시군구" and " " in sg:              # '권선구'만, '수원 권선구'
            city, gu = sg.split(" ", 1)
            pairs.update({(gu, rid), (f"{city[:-1]} {gu}", rid)})
    by_name = {}
    for n, rid in pairs:
        by_name.setdefault(n, set()).add(rid)
    for n in sorted(by_name):
        ids = sorted(by_name[n])
        for rid in ids:
            names.append((n, rid, 1 if len(ids) > 1 else 0))
    return region, names


REGION_COLS = ("region_id", "level", "parent_id", "sido", "sigungu", "start_date", "end_date",
               "start_week", "end_week", "reg_pop", "datalab", "life_pop", "commute", "foreigners")


def build(con, lineage=None):
    """con(service.db 만드는 중인 연결)에 region·region_lineage·region_name 세 표를 만든다."""
    rows = con.execute("SELECT sido, sigungu, a, b, reg_pop, datalab, life_pop, commute, foreigners, commute_city "
                       "FROM region_map").fetchall()
    lineage = load_lineage() if lineage is None else lineage
    region, names = build_rows(rows, lineage)
    con.execute(f"CREATE TABLE c1_region({', '.join(REGION_COLS)})")
    con.executemany(f"INSERT INTO c1_region VALUES({','.join('?' * len(REGION_COLS))})", region)
    con.execute("CREATE INDEX c1_region_k ON c1_region(region_id)")
    con.execute("CREATE INDEX c1_region_n ON c1_region(sido, sigungu)")
    con.execute("CREATE TABLE c1a_lineage(date, kind, from_sido, from_sigungu, to_sido, to_sigungu)")
    con.executemany("INSERT INTO c1a_lineage VALUES(?,?,?,?,?,?)",
                    [(r["date"], r["kind"], r["from_sido"], r["from_sigungu"], r["to_sido"], r["to_sigungu"])
                     for r in lineage])
    con.execute("CREATE TABLE c2_region_name(name, region_id, ambiguous)")
    con.executemany("INSERT INTO c2_region_name VALUES(?,?,?)", names)
    con.execute("CREATE INDEX c2_name_k ON c2_region_name(name)")
    return len(region), len(names)


# ---------- C3 달력 ----------
def week_order(d):
    """나우캐스트 주차(pipeline/common.py week_label과 같은 규칙): 월~일, 그 주 목요일이 속한 달(2022년만 수요일)."""
    mon = d - dt.timedelta(days=d.weekday())
    wed = mon + dt.timedelta(days=2)
    k = wed if wed.year == 2022 else mon + dt.timedelta(days=3)
    return k.year * 1000 + k.month * 10 + (k.day - 1) // 7 + 1


def calendar_rows(holidays, start=dt.date(2019, 1, 1), end=None):
    """holidays: [(day 'YYYY-MM-DD', 이름)] (nowcast.db holidays 표). 날마다 한 줄:
    (date, week_order, ym, dow 0=월, weekend, holiday 이름 또는 '', off(쉬는 날), long_holiday 연휴 이름 또는 '')."""
    names = {}
    for day, name in holidays:
        names.setdefault(day, set()).add(name)
    if end is None:
        end = dt.date(max((int(d[:4]) for d in names), default=start.year), 12, 31)
    days = []
    d = start
    while d <= end:
        k = d.isoformat()
        hol = ",".join(sorted(names.get(k, ())))
        days.append([k, week_order(d), d.year * 100 + d.month, d.weekday(), int(d.weekday() >= 5), hol,
                     int(d.weekday() >= 5 or bool(hol)), ""])
        d += dt.timedelta(days=1)
    i = 0
    while i < len(days):                                   # 쉬는 날이 사흘 넘게 이어지고 공휴일이 끼면 연휴
        if not days[i][6]:
            i += 1
            continue
        j = i
        while j + 1 < len(days) and days[j + 1][6]:
            j += 1
        run = days[i:j + 1]
        hol = sorted({n for r in run for n in r[5].split(",") if n})
        if len(run) >= 3 and hol:
            label = "·".join(hol)
            for r in run:
                r[7] = label
        i = j + 1
    return [tuple(r) for r in days]


def build_calendar(con):
    rows = con.execute("SELECT day, name FROM holidays").fetchall()
    cal = calendar_rows(rows)
    con.execute("CREATE TABLE c3_calendar(date, week_order, ym, dow, weekend, holiday, off, long_holiday)")
    con.executemany("INSERT INTO c3_calendar VALUES(?,?,?,?,?,?,?,?)", cal)
    con.execute("CREATE INDEX c3_calendar_w ON c3_calendar(week_order)")
    return len(cal)


# ---------- C4 자료 설명 ----------
SOURCE_COLS = ("name", "kind", "unit", "latest", "arrived", "fetched_ok", "last_failed",
               "region_level", "breaks", "foreigner", "publisher", "next_update")


def source_rows(status, arrived, notes, manual):
    """status: [(name, unit, latest, fetched_ok, last_failed)] / arrived: {name: arrived} /
    notes: {name: {region_level, breaks, foreigner}} / manual: manual_sources.json 목록. 자동 자료 먼저, 손 자료 뒤."""
    out = []
    for name, unit, latest, ok, failed in status:
        n = notes.get(name, {})
        out.append((name, "자동", unit, latest, arrived.get(name), ok, int(failed or 0),
                    n.get("region_level", ""), n.get("breaks", ""), n.get("foreigner", ""), "", ""))
    for m in manual:
        out.append((m["자료"], "손", "", m.get("받은 날", ""), m.get("받은 날", ""), "", 0, "", "", "",
                    m.get("출처", ""), m.get("다음 갱신", "")))
    return out


def load_notes(path=NOTES_CSV):
    with open(path, encoding="utf-8") as f:
        return {r["name"]: r for r in csv.DictReader(f)}


def build_source(con):
    import json
    status = con.execute("SELECT name, unit, latest, fetched_ok, last_failed FROM source_status").fetchall()
    try:
        arrived = dict(con.execute("SELECT name, arrived FROM source_arrived").fetchall())
    except Exception:  # noqa: BLE001 — 옛 DB엔 없음
        arrived = {}
    manual = json.loads(MANUAL_JSON.read_text(encoding="utf-8"))
    rows = source_rows(status, arrived, load_notes(), manual)
    con.execute(f"CREATE TABLE c4_source({', '.join(SOURCE_COLS)})")
    con.executemany(f"INSERT INTO c4_source VALUES({','.join('?' * len(SOURCE_COLS))})", rows)
    return len(rows)


# ---------- 한 번에 만들기 (servicedb) ----------
TABLES = ("c1_region", "c1a_lineage", "c2_region_name", "c3_calendar", "c4_source", "c5_designation",
          "c6_neighbor", "c7_station")


def build_all(con):
    """service.db 만드는 중에 코드층 표 여덟 개를 만든다(표 이름 c1_…c7_). 서비스는 아직 읽지 않음 — 결과 그대로.
    돌려줌: 표마다 줄 수 + region_id로 못 바꾼 이름."""
    n_region, n_names = build(con)
    region = con.execute("SELECT * FROM c1_region").fetchall()
    out = {"c1_region": n_region, "c2_region_name": n_names, "c3_calendar": build_calendar(con),
           "c4_source": build_source(con)}
    links = build_links(con, region)
    out.update({"c5_designation": links["designation"], "c6_neighbor": links["neighbor"],
                "c7_station": links["station"], "못 바꾼 이름": links["못 바꾼 이름"]})
    return out


# ---------- 이름 → region_id (C5–C7 공통) ----------
_ALT_SIDO = {"전라남도": ("전남광주통합특별시",), "광주광역시": ("전남광주통합특별시",),
             "전남광주통합특별시": ("전라남도", "광주광역시"), "광주": ("광주광역시", "전남광주통합특별시"),
             "경상북도": ("대구광역시",), "대구광역시": ("경상북도",)}


def id_index(region):
    return {(r[3], r[4]): r[0] for r in region if r[1] in ("시군구", "시")}


def id_of(idx, sido, sigungu):
    rid = idx.get((sido, sigungu))
    if rid is None:
        for alt in _ALT_SIDO.get(sido, ()):
            rid = idx.get((alt, sigungu))
            if rid is not None:
                break
    return rid


def designation_rows(idx, path=HERE / "depop_regions.csv"):
    out, miss = [], []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rid = id_of(idx, r["sido"], r["sigungu"])
            (out if rid else miss).append((rid, r["kind"], int(r["vitality_plus"] or 0), r["start"], r["end"])
                                          if rid else (r["sido"], r["sigungu"]))
    return out, miss


def neighbor_rows(idx, path=HERE / "region_peers.csv"):
    out, miss = [], []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            me = id_of(idx, r["sido"], r["sigungu"])
            if me is None:
                miss.append((r["sido"], r["sigungu"]))
                continue
            for rel in ("peer", "far"):
                col = "peers" if rel == "peer" else "far"
                for i, p in enumerate([x for x in (r.get(col) or "").split(";") if x], 1):
                    sd, sg = p.split(" ", 1)
                    pid = id_of(idx, sd, sg)
                    if pid is None:
                        miss.append((sd, sg))
                        continue
                    out.append((me, pid, rel, i))
    return out, miss


def station_rows(idx, rows):
    out, miss = [], []
    for sd, sg, stn, name, how in rows:
        rid = id_of(idx, sd, sg)
        (out if rid else miss).append((rid, stn, name, how) if rid else (sd, sg))
    return out, miss


def build_links(con, region):
    """C5·C6·C7을 만든다. 이름을 region_id로 못 바꾼 줄은 빼고 (시도, 시군구) 목록으로 돌려줌 — 만들기 요약에 남김."""
    idx = id_index(region)
    des, m5 = designation_rows(idx)
    nb, m6 = neighbor_rows(idx)
    try:
        st_src = con.execute("SELECT sido, sigungu, stn, stn_name, how FROM station_map").fetchall()
    except Exception:  # noqa: BLE001
        st_src = []
    st, m7 = station_rows(idx, st_src)
    con.execute("CREATE TABLE c5_designation(region_id, kind, vitality_plus, start_date, end_date)")
    con.executemany("INSERT INTO c5_designation VALUES(?,?,?,?,?)", des)
    con.execute("CREATE TABLE c6_neighbor(region_id, peer_id, relation, rank)")
    con.executemany("INSERT INTO c6_neighbor VALUES(?,?,?,?)", nb)
    con.execute("CREATE TABLE c7_station(region_id, stn, stn_name, how)")
    con.executemany("INSERT INTO c7_station VALUES(?,?,?,?)", st)
    return {"designation": len(des), "neighbor": len(nb), "station": len(st),
            "못 바꾼 이름": sorted(set(m5) | set(m6) | set(m7))}
