"""축제 일정 표 하나로 읽기.

- festivals.csv: 문체부 연도별 지역축제 개최 계획(계획 일정)에서 같은 축제를 이어 붙인 표
- festival_fix.csv: 출처(언론 보도·지자체 발표)로 실제 날짜를 확인한 회차
  · plan_s가 있으면 그 회차를 고침 — festivals.csv의 시작일이 plan_s와 같을 때만(다르면 건너뛰고 알림)
    · cancel = 1: 열리지 않은 회차(표에서 뺌)
    · 그 밖: s·e로 날짜를 바꾸고 주된 주(main_mon)를 표와 같은 규칙으로 다시 셈(table_main_week)
  · plan_s가 비어 있으면 계획에 없던 회차를 더함 — 같은 fid의 다른 회차에서 지역·이름을 가져옴(name 칸이 있으면 그 이름)
festival.py·analysis.py·daily.py·servicedb.py가 모두 rows()로 읽어 같은 일정을 본다.
    같은 fid가 표에 아예 없으면(목록에서 빠진 축제) name·sido·sigungu를 모두 넣어야 함
- festival_join.csv: 해마다 이름이 달라 둘로 나뉜 같은 축제 — fid를 to로 바꿔 하나로 이음(고침보다 먼저)
- festivals_city.csv(0.9.0): 일반구가 있는 시의 축제 — 개최 계획에 시로만 적혀 빠졌던 것. 구를 알면 '○○시 ○○구', 모르면 '○○시'.
  찾기·일정에만 쓴다(lookup_rows). 평소 값·판정 계산(rows)에는 넣지 않는다(시험해 보니 넣어도 더 잘 맞지 않음).
"""
import csv
import datetime as dt
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAN = HERE / "festivals.csv"
FIX = HERE / "festival_fix.csv"
CITY = HERE / "festivals_city.csv"
JOIN = HERE / "festival_join.csv"

_ROWS = None
PROBLEMS = []


def main_week(s, e):
    """행사 일수가 가장 많이 든 주(같으면 주말이 많이 든 주)의 월요일."""
    weeks = {}
    d = s
    while d <= e:
        mon = d - dt.timedelta(days=d.weekday())
        a, b = weeks.get(mon, (0, 0))
        weeks[mon] = (a + 1, b + (d.weekday() >= 5))
        d += dt.timedelta(days=1)
    best, key = None, None
    for mon, v in weeks.items():
        if key is None or v > key:
            best, key = mon, v
    return best


def table_main_week(s, e):
    """festivals.csv의 main_mon과 같은 규칙: 주말 일수가 가장 많이 든 주(같으면 행사 일수, 그것도 같으면 앞 주)의 월요일.
    표의 모든 줄이 이 규칙(0.7.8에서 날짜만 나중에 고친 6줄의 main_mon을 맞춤). 고친 회차도 이 규칙으로 다시 셈."""
    weeks = {}
    d = s
    while d <= e:
        mon = d - dt.timedelta(days=d.weekday())
        a, b = weeks.get(mon, (0, 0))
        weeks[mon] = (a + 1, b + (d.weekday() >= 5))
        d += dt.timedelta(days=1)
    return max(weeks, key=lambda m: (weeks[m][1], weeks[m][0], -m.toordinal()))


def _read(p):
    with open(p, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def join(plan, table):
    """이름만 바뀐 같은 축제를 한 fid로. 같은 해가 두 번 생기면 그 줄은 잇지 않음."""
    out = [dict(r) for r in plan]
    for x in table:
        a, b = x["fid"], x["to"]
        ya, yb = ({r["y"] for r in out if r["fid"] == k} for k in (a, b))
        if ya and yb and not ya & yb:
            for r in out:
                if r["fid"] == a:
                    r["fid"] = b
    return out


def build(plan, fix):
    """(고친 표, 못 넣은 줄 [(fix 줄, 까닭)]). plan·fix는 csv 줄(dict) 목록."""
    out = [dict(r) for r in plan]
    idx = {(r["fid"], r["y"]): r for r in out}
    places = {(r["sido"], r["sigungu"]) for r in out}

    def place(x):
        """지역 고침 칸(sido·sigungu): 비면 그대로. 계획표에 축제가 하나라도 있는 지역 이름만 받음."""
        sd, sg = (x.get("sido") or "").strip(), (x.get("sigungu") or "").strip()
        if not sd and not sg:
            return None
        if not (sd and sg):
            raise ValueError("지역 고침은 sido·sigungu를 함께")
        if (sd, sg) not in places:
            raise ValueError(f"계획표에 없는 지역 이름 {sd} {sg}")
        return sd, sg
    drop, add, bad = set(), [], []
    for x in fix:
        k = (x.get("fid", ""), x.get("y", ""))
        try:
            if x.get("plan_s"):
                r = idx.get(k)
                if r is None:
                    raise ValueError("계획표에 그 회차가 없음")
                if r["s"] != x["plan_s"]:
                    raise ValueError(f"계획표 시작일 {r['s']}가 plan_s와 다름")
                if x.get("cancel") == "1":
                    drop.add(k)
                    continue
                s, e = dt.date.fromisoformat(x["s"]), dt.date.fromisoformat(x["e"])
                if s > e:
                    raise ValueError("시작이 끝보다 늦음")
                pl = place(x)
                r["s"], r["e"], r["main_mon"] = s.isoformat(), e.isoformat(), table_main_week(s, e).isoformat()
                if pl:
                    r["sido"], r["sigungu"] = pl
            else:
                base = [r for r in out if r["fid"] == k[0]]
                if not base:                      # 목록에 없던 축제: 이름·지역을 모두 적은 줄만
                    pl = place(x)
                    if not (pl and x.get("name")):
                        raise ValueError("같은 축제(fid)의 다른 회차가 없어 지역·이름을 모름")
                    base = [{"fid": k[0], "y": k[1], "name": x["name"], "sido": pl[0], "sigungu": pl[1]}]
                if k in idx and k not in drop and not any(
                        (f.get("fid"), f.get("y")) == k and f.get("cancel") == "1" for f in fix):
                    raise ValueError("이미 있는 회차 — 고칠 거면 plan_s를 넣을 것")
                s, e = dt.date.fromisoformat(x["s"]), dt.date.fromisoformat(x["e"])
                if s > e:
                    raise ValueError("시작이 끝보다 늦음")
                b = max(base, key=lambda r: r["y"])
                pl = place(x) or (b["sido"], b["sigungu"])
                add.append({**b, "y": k[1], "name": x.get("name") or b["name"], "sido": pl[0], "sigungu": pl[1],
                            "s": s.isoformat(), "e": e.isoformat(), "main_mon": table_main_week(s, e).isoformat()})
        except Exception as ex:
            bad.append((x, ex))
    rows = [r for r in out if (r["fid"], r["y"]) not in drop] + add
    return rows, bad


def rows():
    """고친 축제 일정 표(한 번 읽고 그대로 씀)."""
    global _ROWS
    if _ROWS is None:
        fix = _read(FIX) if FIX.exists() else []
        _ROWS, bad = build(join(_read(PLAN), _read(JOIN) if JOIN.exists() else []), fix)
        PROBLEMS[:] = bad
        if bad:
            try:
                import safe
                for x, ex in bad:
                    safe.bad_row("festival_fix.csv", x, ex)
            except Exception:
                pass
    return _ROWS


_LOOKUP = None


def lookup_rows():
    """찾기·일정용: rows() + 시 축제(city=1 표시). 같은 축제·같은 날이 이미 있으면 더하지 않음."""
    global _LOOKUP
    if _LOOKUP is None:
        base = rows()
        have = {(r["fid"], r["s"]) for r in base}
        import citywide
        extra = _read(CITY) if CITY.exists() and not citywide.paused() else []
        _LOOKUP = base + [{**r, "city": "1"} for r in extra if (r["fid"], r["s"]) not in have]
    return _LOOKUP
