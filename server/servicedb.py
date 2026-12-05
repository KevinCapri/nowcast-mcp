"""service.db 만들기(0.7.5 그림자 단계).

nowcast.db(받기가 쓰는 원본)를 그대로 복사하고, 색인·지역 코드표·미리 계산한 결과 표(마트)를 더해
한 파일로 만든다. 0.7.5에서는 서비스가 아직 이 파일을 읽지 않는다 — 만들기 시간·메모리를 앱 안에서 재고,
마트 값이 지금 계산과 같은지 몰래 견주기만 한다(0.7.6에서 읽기를 이 파일로 옮김).

지킬 것
- 결과는 지금 함수를 그대로 불러 값만 저장한다. 칸에 타입을 정하지 않고(값 그대로), 묶음 결과는 JSON 글자로.
- 늘 처음부터 다시 만든다(부분 갱신 안 함).
- 오늘 날짜에 기대는 계산은 마트에 넣지 않는다. 만드는 동안 date.today() 부름을 세어 build_info에 남기고,
  알려진 한 곳(축제 '다음 회차' 줄 — 저장 전에 지움) 밖에서 불리면 만들기 실패로 본다.
- 이동 자료에 지역 코드표에 없는 (시도, 시군구) 이름이 나오면 끼우지 않고 운영 메일.

쓰는 법(받기 일꾼이 새벽 받기 뒤에 따로 된 프로세스로 부름):
  python server/servicedb.py build
결과: /home/data/service.db(보관), /tmp/nowcast_svc/service.db(로컬 복사), /home/data/service_build.json(요약)
"""
import datetime as _dt
import hashlib
import json
import os
import resource
import shutil
import sqlite3
import sys
import time
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = Path("/home/data") if os.environ.get("WEBSITE_SITE_NAME") else ROOT / "data"
SRC = Path(os.environ.get("NOWCAST_SRC_DB", DATA / "nowcast.db"))
LOCAL = Path(os.environ.get("SERVICE_LOCAL_DIR", "/tmp/nowcast_svc"))
KEEP = DATA / "service.db"
SUMMARY = DATA / "service_build.json"
LOCK = DATA / "update.lock"          # 받기(pipeline/update.py)와 같은 잠금 — 받는 도중에 복사하지 않게


def _avail_mb():
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return None


def _peak_mb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024


def fingerprint():
    """마트를 만든 코드와 코드에 딸린 자료 파일의 지문. 바뀌면 켜질 때 다시 만든다."""
    h = hashlib.sha256()
    for p in sorted(list(HERE.glob("*.py")) + list(HERE.glob("*.csv")) + list(HERE.glob("*.json"))):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


def _copy(dst):
    """nowcast.db를 SQLite 백업 기능으로 복사(받는 중이면 끝날 때까지 기다림)."""
    import fcntl
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            src = sqlite3.connect(f"file:{SRC}?mode=ro", uri=True)
            out = sqlite3.connect(dst)
            src.backup(out)
            out.close()
            src.close()
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


# ── 오늘 날짜 부름 세기 ─────────────────────────────────────────
TODAY = {"n": 0, "where": None, "by": {}}


class _CountDate(_dt.date):
    @classmethod
    def today(cls):
        TODAY["n"] += 1
        w = TODAY["where"] or "?"
        TODAY["by"][w] = TODAY["by"].get(w, 0) + 1
        return _dt.date.today()


def _phase(name):
    """지금 만드는 마트 이름을 적고, 그사이 새로 불러온 모듈도 날짜 세기에 넣음."""
    TODAY["where"] = name
    _watch_today()


def _watch_today():
    px = types.ModuleType("datetime_counted")
    px.__dict__.update(_dt.__dict__)
    px.date = _CountDate
    for m in list(sys.modules.values()):
        if getattr(m, "dt", None) is _dt:
            m.dt = px


# ── 마트 ─────────────────────────────────────────────────────
def _j(v):
    return json.dumps(v, ensure_ascii=False)


def _region_code(con):
    """region_map의 (시도, 시군구) 줄마다 지역 코드 하나(지금 행정 코드 = reg_pop 첫 값).
    이름이 바뀐 곳(예: 시도 통합)은 옛 이름 줄과 새 이름 줄이 같은 코드를 가진다."""
    con.execute("CREATE TABLE region_code(sido, sigungu, a, b, code)")
    rows = con.execute("SELECT sido, sigungu, a, b, reg_pop FROM region_map").fetchall()
    out = {}
    for sd, sg, a, b, rp in rows:
        code = (str(rp).split(",")[0].strip() if rp else "") or None
        con.execute("INSERT INTO region_code VALUES(?,?,?,?,?)", (sd, sg, a, b, code))
        out[(sd, sg)] = code
    con.execute("CREATE INDEX region_code_name ON region_code(sido, sigungu)")
    return out


def build():
    t_all = time.time()
    steps, problems = [], []
    LOCAL.mkdir(parents=True, exist_ok=True)
    new = LOCAL / "service_new.db"

    def step(name, t0, rows=None, extra=None):
        s = {"단계": name, "초": round(time.time() - t0, 1), "최대 메모리 MB": _peak_mb(), "남은 메모리 MB": _avail_mb()}
        if rows is not None:
            s["줄"] = rows
        if extra:
            s.update(extra)
        steps.append(s)
        print(f"[servicedb] {name} {s}", flush=True)

    t = time.time()
    _copy(new)
    step("복사", t, extra={"MB": round(new.stat().st_size / 1048576, 1)})

    # 계산 코드는 복사본을 읽게(이 프로세스 안에서만)
    os.environ["NOWCAST_DB"] = str(new)
    sys.path.insert(0, str(HERE))
    import analysis as A
    import daily
    import festival as F
    import lifepop
    import server as S
    import web
    _watch_today()
    db = S.db
    con = sqlite3.connect(new, timeout=120)
    # 만드는 동안 쓰기(마트)와 읽기(계산)가 서로 막지 않게 WAL로, 다 만든 뒤 한 파일(DELETE)로 되돌림
    con.execute("PRAGMA journal_mode=WAL")

    t = time.time()
    con.execute("CREATE INDEX IF NOT EXISTS svc_moves_week ON moves(week)")
    con.execute("CREATE INDEX IF NOT EXISTS svc_tourism_ym ON tourism_monthly(ym)")
    codes = _region_code(con)
    con.commit()
    names = set(con.execute("SELECT DISTINCT sido, sigungu FROM moves WHERE category='시군구'").fetchall())
    missing = sorted(n for n in names if not codes.get(n))
    if missing:
        problems.append(f"지역 코드표에 없는 이름 {len(missing)}곳: {missing[:10]}")
    # 같은 곳 묶음이 지금 계산(canon)과 하나도 안 엇갈리는지
    by_code, by_canon = {}, {}
    for (sd, sg), c in codes.items():
        by_code.setdefault(c, set()).add(A.canon(sd, sg))
        by_canon.setdefault(A.canon(sd, sg), set()).add(c)
    bad = [k for k, v in by_code.items() if len(v) > 1] + [k for k, v in by_canon.items() if len(v) > 1]
    if bad:
        problems.append(f"코드 묶음과 canon 묶음이 엇갈림: {bad[:10]}")
    step("색인·지역 코드표", t, rows=len(codes))

    def code_of(sd, sg):
        return codes.get((sd, sg))

    # M9 지역 성격
    _phase("M9")
    t = time.time()
    lifepop.load_memory(db)
    con.execute("CREATE TABLE m9_profile(code, sido, sigungu, v)")
    regs = sorted(names | set(codes))
    for sd, sg in regs:
        con.execute("INSERT INTO m9_profile VALUES(?,?,?,?)", (code_of(sd, sg), sd, sg, _j(S._profile(sd, sg))))
    con.execute("CREATE INDEX m9_k ON m9_profile(code)")
    con.commit()
    step("M9 지역 성격", t, rows=len(regs))

    # M1 주 판정 — 모든 주(START 전·판정 보류·판정 없음 포함), 주마다 지금 순번
    _phase("M1")
    t = time.time()
    con.execute("CREATE TABLE m1_week(code, sido, sigungu, wo, judged, ratio, verdict, dev, final, s, method, v, base,"
                " hol, com, hol_adj, suspect, start_note, rank_no)")
    memo, rows = {}, []
    for sd, sg in A.all_regions(db):
        P = A.prepare(db, sd, sg, memo)
        if not P:
            continue
        rw = A.new_start(sd, sg)
        fj = A.first_judged(P, rw) if rw else None
        note = A.start_note(fj, rw) if fj else None
        c = code_of(sd, sg)
        for wo in sorted(P["me"]):
            J = A.judge_week(P, wo)
            if not J:
                rows.append([c, sd, sg, wo, 0] + [None] * 13 + [None])
                continue
            rows.append([c, sd, sg, wo, 1, J["ratio"], J["verdict"], J["dev"], J["final"], J["s"], J["method"], J["v"],
                         J["base"], _j(P["hol"].get(wo)), P["com"].get(wo), J["hol_adj"], int(A.is_suspect(sd, sg, wo)),
                         note, None])
    byw = {}
    for r in rows:                      # 한 주 순위와 같은 순서: 이름순으로 불러온 목록을 |배수| 큰 순으로 안정 정렬
        if r[4] and r[5] is not None:
            byw.setdefault(r[3], []).append(r)
    for L in byw.values():
        L.sort(key=lambda x: -abs(x[5]))
        for i, r in enumerate(L, 1):
            r[18] = i
    con.executemany("INSERT INTO m1_week VALUES(%s)" % ",".join("?" * 19), rows)
    con.execute("CREATE INDEX m1_wk ON m1_week(wo, rank_no)")
    con.execute("CREATE INDEX m1_reg ON m1_week(code, wo)")
    con.commit()
    step("M1 주 판정", t, rows=len(rows), extra={"판정 없음 줄": sum(1 for r in rows if not r[4])})

    # M2 같은 주 — 주 짝 + 그 주에 있었던 일(자료 첫 주 ~ 공휴일 표 마지막 날이 든 주)
    _phase("M2")
    t = time.time()
    first = con.execute("SELECT MIN(week_order) FROM moves").fetchone()[0]
    hmax = con.execute("SELECT MAX(day) FROM holidays").fetchone()[0]
    weeks, m = [], A.monday(first)
    end = _dt.date.fromisoformat(str(hmax)[:10])
    while m <= end:
        w = S._wo_of_monday(m)
        if w:
            weeks.append(w)
        m += _dt.timedelta(days=7)
    con.execute("CREATE TABLE m2_pair(wo, k, w, how, tag)")
    for w in weeks:
        tag, L = S._same_weeks(w, 3)
        for k, w2, how in L:
            con.execute("INSERT INTO m2_pair VALUES(?,?,?,?,?)", (w, k, w2, how, tag))
    con.execute("CREATE TABLE m2_events(code, sido, sigungu, wo, v)")
    hol, hd, n_ev = A.holidays(db), S._hol_day_set(), 0
    for sd, sg in regs:
        c = code_of(sd, sg)
        for w in weeks:
            ev = S._same_time(sd, sg, w, hol.get(w), hd)
            if ev:
                con.execute("INSERT INTO m2_events VALUES(?,?,?,?,?)", (c, sd, sg, w, _j(ev)))
                n_ev += 1
    con.execute("CREATE INDEX m2_pair_k ON m2_pair(wo)")
    con.execute("CREATE INDEX m2_ev_k ON m2_events(code, wo)")
    con.commit()
    step("M2 같은 주", t, rows=n_ev, extra={"주": len(weeks), "마지막 주": weeks[-1] if weeks else None})

    # M5 축제 회차 — 축제 이름마다 지금 결과('다음 회차' 줄은 오늘 날짜에 기대므로 빼고 저장, 요청 때 붙임)
    _phase("M5")
    t = time.time()
    import csv
    seen = set()
    for r in csv.DictReader(open(HERE / "festivals.csv", encoding="utf-8")):
        seen.add((r["sido"], r["sigungu"], r["name"]))
    con.execute("CREATE TABLE m5_festival(code, sido, sigungu, name, v)")
    for sd, sg, name in sorted(seen):
        out = F.forecast(db, sd, sg, name)
        if isinstance(out, dict):
            out = {k: v for k, v in out.items() if not k.startswith("다음 회차")}
        con.execute("INSERT INTO m5_festival VALUES(?,?,?,?,?)", (code_of(sd, sg), sd, sg, name, _j(out)))
    con.execute("CREATE TABLE m5_first_time(code, sido, sigungu, v)")
    for sd, sg in regs:
        con.execute("INSERT INTO m5_first_time VALUES(?,?,?,?)", (code_of(sd, sg), sd, sg, _j(F.first_time(db, sd, sg))))
    con.execute("CREATE INDEX m5_k ON m5_festival(code, name)")
    con.commit()
    step("M5 축제 회차", t, rows=len(seen))

    # M8 사이트 목록
    _phase("M8")
    t = time.time()
    con.execute("CREATE TABLE m8_site(k, v)")
    con.execute("INSERT INTO m8_site VALUES('regions', ?)", (_j(web._regions()),))
    con.execute("INSERT INTO m8_site VALUES('weeks', ?)", (_j(web._weeks()),))
    con.commit()
    step("M8 사이트 목록", t)

    # M10 날짜별 방문자 전국 비교표
    _phase("M10")
    t = time.time()
    daily._build_wobble(db)
    wob = daily._WOBBLE.get("v") or {}
    con.execute("CREATE TABLE m10_wobble(sido, sigungu, v)")
    con.executemany("INSERT INTO m10_wobble VALUES(?,?,?)", [(k[0], k[1], v) for k, v in wob.items()])
    con.commit()
    step("M10 비교표", t, rows=len(wob))

    # M11 미공표 지역 생활인구 공식(세 방법)
    _phase("M11")
    t = time.time()
    con.execute("CREATE TABLE m11_fit(method, v)")
    for meth in ("dl", "sub", "nc"):
        try:
            con.execute("INSERT INTO m11_fit VALUES(?,?)", (meth, _j(lifepop._fit_build(db, meth))))
        except Exception as e:
            problems.append(f"M11 {meth} 실패 {e!r}")
    con.commit()
    step("M11 생활인구 공식", t, rows=3)

    # 몰래 대조: 마트 값이 지금 서비스가 쓰는 길(기간 순위 표·지역 성격)과 같은지
    _phase("대조")
    t = time.time()
    diff = 0
    table = A.period_table(db)
    m1 = {(r[0], r[1], r[2]): r for r in con.execute(
        "SELECT sido, sigungu, wo, ratio, verdict, final FROM m1_week WHERE judged=1")}
    n_cmp = 0
    for rec in table.values():
        for w in rec["weeks"]:
            n_cmp += 1
            r = m1.get((rec["sido"], rec["sigungu"], w["wo"]))
            if not r or (r[3], r[4], r[5]) != (w["ratio"], w["verdict"], w["final"]):
                diff += 1
    import random
    rnd = random.Random(0)
    for sd, sg in rnd.sample(regs, min(20, len(regs))):
        saved = con.execute("SELECT v FROM m9_profile WHERE sido=? AND sigungu=?", (sd, sg)).fetchone()[0]
        n_cmp += 1
        if saved != _j(S._profile(sd, sg)):
            diff += 1
    step("몰래 대조", t, extra={"견준 수": n_cmp, "다른 수": diff})
    if diff:
        problems.append(f"몰래 대조 다른 수 {diff}")

    # 오늘 날짜: 알려진 자리(M5 '다음 회차' — 저장 전에 지움) 밖에서 불리면 문제
    other = {k: v for k, v in TODAY["by"].items() if k != "M5"}
    if other:
        problems.append(f"오늘 날짜를 쓴 마트: {other}")

    # build_info
    latest = con.execute("SELECT MAX(week_order) FROM moves").fetchone()[0]
    now = _dt.datetime.now()
    info = {
        "만든 시각(UTC)": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "앱 시계": {"지역 시각": now.isoformat(timespec="seconds"), "시간대": list(time.tzname),
                  "UTC와 차이(초)": -time.timezone},
        "자료 최신 주차": latest,
        "지문": fingerprint(),
        "코드 판": getattr(S, "VERSION", None),
        "오늘 날짜 부름": TODAY["by"],
        "단계": steps,
        "문제": problems,
    }
    con.execute("CREATE TABLE build_info(k, v)")
    con.executemany("INSERT INTO build_info VALUES(?,?)", [(k, _j(v)) for k, v in info.items()])
    con.commit()
    t = time.time()
    con.execute("ANALYZE")
    con.execute("PRAGMA optimize")
    con.commit()
    try:                                   # 계산용 연결을 닫아야 한 파일로 되돌릴 수 있음
        db._con().close()
        db._local.con = None
    except Exception:
        pass
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("PRAGMA journal_mode=DELETE")
    con.close()
    step("ANALYZE", t, extra={"MB": round(new.stat().st_size / 1048576, 1)})

    info["단계"] = steps
    info["전체 초"] = round(time.time() - t_all, 1)
    info["최대 메모리 MB"] = _peak_mb()
    ok = not problems
    if ok:
        # 보관본(/home/data)과 로컬 복사를 바꿔 끼움. 0.7.5는 서비스가 아직 읽지 않음
        tmp = KEEP.with_suffix(".db.part")
        shutil.copyfile(new, tmp)
        os.replace(tmp, KEEP)
        os.replace(new, LOCAL / "service.db")
        info["끼움"] = True
    else:
        info["끼움"] = False
        new.unlink(missing_ok=True)
    SUMMARY.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[servicedb] 끝 {'끼움' if ok else '안 끼움'} 전체 {info['전체 초']}초 최대 {info['최대 메모리 MB']}MB", flush=True)
    if not ok:
        sys.path.insert(0, str(ROOT / "pipeline"))
        try:
            from notify import send
            send("service.db 만들기 문제", "\n".join(problems) + "\n\n" + json.dumps(steps, ensure_ascii=False, indent=1))
        except Exception as e:
            print("[servicedb] 메일 실패", repr(e), flush=True)
    return ok


if __name__ == "__main__":
    if sys.argv[1:2] == ["build"]:
        try:
            sys.exit(0 if build() else 1)
        except Exception as e:
            import traceback
            traceback.print_exc()
            sys.path.insert(0, str(ROOT / "pipeline"))
            try:
                from notify import send
                send("service.db 만들기 실패", repr(e))
            except Exception:
                pass
            sys.exit(2)
    elif sys.argv[1:2] == ["fingerprint"]:
        print(fingerprint())
    else:
        print(__doc__)
