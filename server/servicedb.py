"""service.db 만들기(0.7.5 그림자 단계, 0.7.6부터 서비스가 읽음 — server/mart.py).

nowcast.db(받기가 쓰는 원본)를 그대로 복사하고, 색인·지역 코드표·미리 계산한 결과 표(마트)를 더해
한 파일로 만든다. 만드는 동안 마트 값이 지금 계산과 같은지 몰래 비교한다.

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
SRC = Path(os.environ.get("NOWCAST_SRC_DB") or os.environ.get("NOWCAST_DB") or DATA / "nowcast.db")
LOCAL = Path(os.environ.get("SERVICE_LOCAL_DIR", "/tmp/nowcast_svc"))
KEEP = DATA / "service.db"
SUMMARY = DATA / "service_build.json"
LOCK = SRC.parent / "update.lock"     # 받기(pipeline/update.py)와 같은 잠금 — 받는 도중에 복사하지 않게
RUNNING = SRC.parent / "update.running"   # 받기의 '받는 중' 표시(컨테이너 사이에도 먹는 O_EXCL 파일)
BUILD_TIMEOUT = int(os.environ.get("SERVICE_BUILD_TIMEOUT", 3 * 3600))
STALE = 1800                          # pipeline/update.py STALE과 같게
STALE_OLD = 3 * 3600                  # 'hb' 표지가 없는 옛 모양 표시


def stale_after(text):
    """박동 표지(hb)가 있는 표시는 30분, 없는 옛 모양(0.7.4 서버)은 3시간 넘게 시각이 안 바뀌면 죽은 것으로 봄."""
    return STALE if text.rstrip().endswith("hb") else STALE_OLD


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
    import citywide
    if citywide.paused():                     # 끄면 미리 만든 표도 시 축제 없이 다시 만듦
        h.update(b"citywide off")
    return h.hexdigest()[:16]


class quiet_data:
    """nowcast.db를 읽는 동안 받기가 시작되지 않게: update.py와 같은 '받는 중' 표시를 잡고(컨테이너 사이) +
    update.lock(같은 컨테이너). 받는 중이면 최대 wait초 기다리고, 그래도 안 되면 RuntimeError.
    표시는 내가 만든 것일 때만 지운다."""

    def __init__(self, wait=1800):
        self.wait = wait
        self.lk = None
        self.mine = None

    def __enter__(self):
        import fcntl
        end = time.time() + self.wait
        while True:
            try:
                fd = os.open(RUNNING, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                self.mine = f"{os.uname().nodename} {os.getpid()} 읽기 {time.time()} hb\n"
                try:
                    os.write(fd, self.mine.encode())
                finally:
                    os.close(fd)
                if RUNNING.read_text() != self.mine:      # 쓰기가 덜 됐으면 내 것으로 치우고 다시
                    RUNNING.unlink(missing_ok=True)
                    raise OSError("받는 중 표시 쓰기 실패")
                break
            except FileExistsError:
                try:
                    old = RUNNING.read_text()
                    if time.time() - RUNNING.stat().st_mtime > stale_after(old):   # update.py와 같은 기준
                        if time.time() - RUNNING.stat().st_mtime > stale_after(old) and RUNNING.read_text() == old:
                            RUNNING.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.time() > end:
                    raise RuntimeError("받는 중이 오래 이어져 nowcast.db를 읽지 못함")
                time.sleep(30)
        try:
            self.lk = open(LOCK, "a")
            while True:
                try:
                    fcntl.flock(self.lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return self
                except OSError:
                    if time.time() > end:
                        raise RuntimeError("update.lock을 잡지 못함")
                    time.sleep(10)
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *a):
        import fcntl
        if self.lk:
            try:
                fcntl.flock(self.lk, fcntl.LOCK_UN)
            except OSError:
                pass
            self.lk.close()
            self.lk = None
        try:
            if self.mine and RUNNING.read_text() == self.mine:
                RUNNING.unlink(missing_ok=True)
        except OSError:
            pass
        self.mine = None


def _clean(p):
    for suf in ("", "-wal", "-shm", "-journal"):
        Path(str(p) + suf).unlink(missing_ok=True)


def _copy(dst):
    """nowcast.db를 SQLite 백업 기능으로 복사(받는 중이면 끝날 때까지 기다림)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    _clean(dst)
    with quiet_data():
        src = sqlite3.connect(f"file:{SRC}?mode=ro", uri=True)
        out = sqlite3.connect(dst)
        src.backup(out)
        out.close()
        src.close()


NOT_MART = {"weather_daily", "weather_week", "weather_meta", "source_status", "source_arrived", "raw_check",
            "kopis_state", "kopis_backfill", "kopis_unmatched"}   # 마트와 상관없이 날마다 바뀌는 표
SMALL = 60000                                                     # 이보다 작은 표는 내용까지 해시


def data_fingerprint(path=None):
    """마트와 상관없는 표를 뺀 모든 표마다 (줄 수, 가장 큰 rowid, 작은 표는 내용 해시).
    받기는 끝날 때마다 source_status를 다시 써서 파일 시각으로는 늘 '바뀜'이 되므로 표 단위로 본다."""
    con = sqlite3.connect(f"file:{path or SRC}?mode=ro", uri=True, timeout=60)
    out = {}
    try:
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        for t in names:
            if t in NOT_MART or t.startswith("sqlite_"):
                continue
            try:
                n, mx = con.execute(f"SELECT COUNT(*), MAX(rowid) FROM {t}").fetchone()
            except sqlite3.Error:
                out[t] = None
                continue
            h = None
            if n < SMALL:
                hh = hashlib.sha256()
                for row in con.execute(f"SELECT * FROM {t} ORDER BY rowid"):
                    hh.update(repr(row).encode())
                h = hh.hexdigest()[:16]
            out[t] = [n, mx, h]
    finally:
        con.close()
    return out


def needed():
    """만들 필요가 있나: 보관본이 없음 / 지난번에 못 끼움 / 코드 지문이 다름 / 마트가 기대는 자료가 바뀜."""
    try:
        info = json.loads(SUMMARY.read_text(encoding="utf-8"))
    except Exception:
        return True
    if not KEEP.exists() or not info.get("끼움"):
        return True
    if info.get("지문") != fingerprint():
        return True
    try:
        fp = data_fingerprint()
    except Exception:                         # 받는 중이라 못 읽으면 만듦(만들기 안 복사는 받기 잠금을 지킴)
        return True
    if any(v is None for v in fp.values()):
        return True
    return info.get("자료 지문") != fp


def _summary_update(**kv):
    try:
        d = json.loads(SUMMARY.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    d.update(kv)
    _write_summary(d)
    return d


def _write_summary(d):
    SUMMARY.parent.mkdir(parents=True, exist_ok=True)
    tmp = SUMMARY.with_suffix(".json.part")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, SUMMARY)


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
        f = getattr(m, "__file__", "") or ""
        if getattr(m, "dt", None) is _dt and f.startswith(str(HERE)):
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


def shrunk(prev, now):
    """직전에 끼운 것보다 줄 수가 5% 넘게 준 표. m11_fit은 자료가 아니라 계산 방법 수만큼 줄이 있어(0.9.1부터 하나) 견주지 않음
    — 비었는지는 따로 봄."""
    return [f"{t} 줄 수 {prev[t]} → {n}(5% 넘게 줄어듦)" for t, n in now.items()
            if t != "m11_fit" and prev.get(t) and n < prev[t] * 0.95]


def build():
    t_all = time.time()
    steps, problems = [], []
    LOCAL.mkdir(parents=True, exist_ok=True)
    new = LOCAL / "service_new.db"
    # 답하기보다 뒤로: CPU 우선순위를 낮추고, 메모리가 모자라면 이 프로세스가 먼저 죽게
    try:
        os.nice(10)
    except OSError:
        pass
    try:
        Path("/proc/self/oom_score_adj").write_text("800")
    except OSError:
        pass
    low = {"MB": _avail_mb(), "at": None}

    parent = os.environ.get("NOWCAST_ANSWER_PID")

    def rss(pid):
        try:
            for line in open(f"/proc/{pid}/status"):
                if line.startswith("VmRSS"):
                    return int(line.split()[1]) // 1024
        except OSError:
            return None

    def cgroup_mb():
        for f in ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
            try:
                return int(open(f).read().strip()) // 1048576
            except (OSError, ValueError):
                continue
        return None

    def sample():
        while True:
            a = _avail_mb()
            if a is not None and (low["MB"] is None or a < low["MB"]):
                low.update(MB=a, at=round(time.time() - t_all))
            ans, mine = (rss(parent) if parent else None), rss(os.getpid())
            if ans is not None and mine is not None and ans + mine > low.get("답하기+만들기 최대 MB", 0):
                low["답하기+만들기 최대 MB"] = ans + mine
                low["그때 답하기 MB"] = ans
            cg = cgroup_mb()
            if cg is not None and cg > low.get("컨테이너 최대 MB", 0):
                low["컨테이너 최대 MB"] = cg
            time.sleep(1)
    import threading
    threading.Thread(target=sample, daemon=True).start()
    try:
        prev = json.loads(SUMMARY.read_text(encoding="utf-8"))
    except Exception:
        prev = {}
    prev_counts = (prev.get("줄 수") or {}) if prev.get("끼움") else (prev.get("직전 끼운 줄 수") or {})
    _write_summary({"만들기 시작(UTC)": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                    "만드는 중": True, "끼움": None, "직전 끼움": prev.get("끼움"), "직전 끼운 줄 수": prev_counts})

    def step(name, t0, rows=None, extra=None):
        s = {"단계": name, "초": round(time.time() - t0, 1), "최대 메모리 MB": _peak_mb(), "남은 메모리 MB": _avail_mb()}
        if rows is not None:
            s["줄"] = rows
        if extra:
            s.update(extra)
        steps.append(s)
        print(f"[servicedb] {name} {s}", flush=True)

    t = time.time()
    try:
        _copy(new)
    except RuntimeError as e:                  # 받기가 길게 이어짐 → 실패가 아니라 다음 신호 뒤 다시
        _summary_update(**{"만드는 중": False, "끼움": False, "문제": [f"받기에 자리 내줌: {e}"]})
        print("[servicedb] 받기에 자리 내줌", e, flush=True)
        sys.exit(4)
    data_fp = data_fingerprint(new)           # 복사본에서(받기와 같은 시점, 잠금 문제 없음)
    step("복사", t, extra={"MB": round(new.stat().st_size / 1048576, 1)})

    # 계산 코드는 복사본을 읽게(이 프로세스 안에서만)
    os.environ["NOWCAST_DB"] = str(new)
    os.environ["SERVICE_READ"] = "0"            # 마트로 마트를 만들지 않게(계산은 늘 지금 함수로)
    sys.path.insert(0, str(HERE))
    import analysis as A
    import daily
    import festival as F
    import lifepop
    import server as S
    import web
    _watch_today()
    import safe
    side_fail = {}
    code_warn = []                      # 0.8.0 코드층 경고(끼우기를 막지 않음)

    def _no_mail(name, text):
        side_fail[name] = side_fail.get(name, 0) + 1
    safe._notify = _no_mail
    db = S.db
    con = sqlite3.connect(new, timeout=120)
    # 만드는 동안 쓰기(마트)와 읽기(계산)가 서로 막지 않게 WAL로, 다 만든 뒤 한 파일(DELETE)로 되돌림
    con.execute("PRAGMA journal_mode=WAL")

    t = time.time()
    con.execute("CREATE INDEX IF NOT EXISTS svc_moves_week ON moves(week)")
    con.execute("CREATE INDEX IF NOT EXISTS svc_tourism_ym ON tourism_monthly(ym)")
    con.execute("CREATE INDEX IF NOT EXISTS svc_moves_wo ON moves(week_order)")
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

    # 0.8.0 코드층 C1–C7(server/codes.py) — 서비스는 아직 안 읽음. 실패해도 끼우기를 막지 않고 경고로만 남김
    t = time.time()
    code_layer = {}
    try:
        import codes as codelayer
        code_layer = codelayer.build_all(con)
        con.commit()
        if code_layer.get("못 바꾼 이름"):
            code_warn.append(f"코드층: region_id로 못 바꾼 이름 {code_layer['못 바꾼 이름'][:10]}")
    except Exception as e:  # noqa: BLE001
        con.rollback()
        code_warn.append(f"코드층 만들기 실패 {e!r}")
    step("코드층 C1–C7", t, extra={"표": {k: v for k, v in code_layer.items() if k != "못 바꾼 이름"}})

    def code_of(sd, sg):
        """이름 그대로 없으면 같은 곳의 다른 표기(예: 축제 목록의 '광주' → 광주광역시·전남광주통합특별시)."""
        c = codes.get((sd, sg))
        if c is None:
            for v in A.variants(sd, sg):
                c = codes.get(v)
                if c is not None:
                    break
        return c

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
                         J["base"], (None if P["hol"].get(wo) is None else _j(P["hol"].get(wo))), P["com"].get(wo), J["hol_adj"], int(A.is_suspect(sd, sg, wo)),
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
    import gc
    del rows, byw, memo
    gc.collect()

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
    gc.collect()
    step("M2 같은 주", t, rows=n_ev, extra={"주": len(weeks), "마지막 주": weeks[-1] if weeks else None})

    # M5 축제 회차 — 축제 이름마다 지금 결과('다음 회차' 줄은 오늘 날짜에 기대므로 빼고 저장, 요청 때 붙임)
    _phase("M5")
    t = time.time()
    seen = set()
    import festival_data
    for r in festival_data.rows():
        seen.add((r["sido"], r["sigungu"], r["name"]))
    con.execute("CREATE TABLE m5_festival(code, sido, sigungu, name, v)")
    for sd, sg, name in sorted(seen):
        out = F.forecast(db, sd, sg, name)
        if isinstance(out, dict):
            out = {k: v for k, v in out.items() if not k.startswith("다음 회차")}
        con.execute("INSERT INTO m5_festival VALUES(?,?,?,?,?)", (code_of(sd, sg), sd, sg, name, _j(out)))
    _phase("M5-first_time")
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
    con.execute("CREATE TABLE m10_wobble(code, sido, sigungu, v)")
    by_canon_code = {A.canon(sd, sg): c for (sd, sg), c in codes.items()}
    con.executemany("INSERT INTO m10_wobble VALUES(?,?,?,?)", [(by_canon_code.get(k), k[0], k[1], v) for k, v in wob.items()])
    con.commit()
    step("M10 비교표", t, rows=len(wob))

    # M11 미공표 지역 생활인구 공식
    _phase("M11")
    t = time.time()
    con.execute("CREATE TABLE m11_fit(method, v)")
    try:
        con.execute("INSERT INTO m11_fit VALUES(?,?)", ("all", _j(lifepop._fit_build(db))))
    except Exception as e:
        problems.append(f"M11 실패 {e!r}")
    con.commit()
    step("M11 생활인구 공식", t, rows=1)

    # 몰래 대조: 마트 값이 지금 서비스가 쓰는 길(기간 순위 표·지역 성격)과 같은지
    _phase("대조")
    t = time.time()
    diff = 0
    table = A.period_table(db)
    m1 = {(r[0], r[1], r[2]): r for r in con.execute(
        "SELECT sido, sigungu, wo, ratio, verdict, dev, final, s, method, v, hol, com, hol_adj, suspect FROM m1_week"
        " WHERE judged=1 AND wo>=? AND ratio IS NOT NULL AND verdict NOT LIKE '판정 보류%'", (A.START,))}
    n_cmp, seen_keys = 0, set()
    for rec in table.values():
        for w in rec["weeks"]:
            n_cmp += 1
            k = (rec["sido"], rec["sigungu"], w["wo"])
            seen_keys.add(k)
            r = m1.get(k)
            want = (w["ratio"], w["verdict"], w["dev"], w["final"], w["s"], w["method"], w["v"],
                    None if w["hol"] is None else _j(w["hol"]), w["com"], w["hol_adj"], int(w["suspect"]))
            if not r or _j(list(r[3:])) != _j(list(want)):
                diff += 1
    extra = len(set(m1) - seen_keys)              # 마트에만 있는 줄(기간 순위 표에 없어야 할 것이 든 경우)
    diff += extra
    rank_diff = 0
    for (wo,) in con.execute("SELECT DISTINCT wo FROM m1_week WHERE rank_no IS NOT NULL ORDER BY wo DESC LIMIT 4").fetchall():
        live = [r["지역"] for r in A.rank_week(db, wo)]
        mart = [f"{a} {b}" for a, b in con.execute(
            "SELECT sido, sigungu FROM m1_week WHERE wo=? AND rank_no IS NOT NULL ORDER BY rank_no", (wo,))]
        n_cmp += 1
        if live != mart:
            rank_diff += 1
    diff += rank_diff
    import random
    rnd = random.Random(0)
    for sd, sg in rnd.sample(regs, min(20, len(regs))):
        saved = con.execute("SELECT v FROM m9_profile WHERE sido=? AND sigungu=?", (sd, sg)).fetchone()[0]
        n_cmp += 1
        if saved != _j(S._profile(sd, sg)):
            diff += 1
    step("몰래 대조", t, extra={"비교한 수": n_cmp, "다른 수": diff, "마트에만 있는 줄": extra, "순위 다른 주(최근 4주)": rank_diff,
                             "뜻": "같은 계산을 다른 길(기간 순위 표·지역 성격)로 다시 불러 옮겨 적기를 확인 — 데워진 서버와의 글자 대조는 0.7.6 전후 비교"})
    latest = con.execute("SELECT MAX(week_order) FROM moves WHERE direction='유입' AND category='시군구'").fetchone()[0]
    m1_last = con.execute("SELECT MAX(wo) FROM m1_week").fetchone()[0]
    counts = {t_: con.execute(f"SELECT COUNT(*) FROM {t_}").fetchone()[0] for t_ in
              ("m9_profile", "m1_week", "m2_pair", "m2_events", "m5_festival", "m5_first_time", "m8_site", "m10_wobble", "m11_fit")}
    if m1_last != latest:
        problems.append(f"M1 마지막 주 {m1_last} ≠ 자료 최신 주 {latest}")
    empty = [k for k, v in counts.items() if not v]
    if empty:
        problems.append(f"빈 마트: {empty}")
    warnings = list(code_warn)
    if side_fail:
        warnings.append(f"곁가지 실패(지금 서비스와 같은 곁가지 — 안 끼울 까닭은 아님): {side_fail}")
    problems += shrunk(prev_counts, counts)               # 직전보다 크게 줄면 문제
    nulls = {t_: con.execute(f"SELECT COUNT(*) FROM {t_} WHERE code IS NULL").fetchone()[0]
             for t_ in ("m9_profile", "m1_week", "m2_events", "m5_festival", "m5_first_time", "m10_wobble")}
    if nulls.get("m1_week") or nulls.get("m9_profile"):
        problems.append(f"코드 없는 줄: {nulls}")
    if diff:
        problems.append(f"몰래 대조 다른 수 {diff}")

    # 오늘 날짜: 알려진 자리(M5 '다음 회차' — 저장 전에 지움) 밖에서 불리면 문제
    other = {k: v for k, v in TODAY["by"].items() if k != "M5"}
    if other:
        problems.append(f"오늘 날짜를 쓴 마트: {other}")

    # build_info
    now = _dt.datetime.now()
    info = {
        "만든 시각(UTC)": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "앱 시계": {"지역 시각": now.isoformat(timespec="seconds"), "시간대": list(time.tzname),
                  "UTC와 차이(초)": -time.timezone},
        "자료 최신 주차": latest,
        "지문": fingerprint(),
        "코드 판": getattr(S, "VERSION", None),
        "오늘 날짜 부름": TODAY["by"],
        "줄 수": counts,
        "코드 없는 줄": nulls,
        "자료 지문": data_fp,
        "직전 끼운 줄 수": prev_counts,             # 이번에 못 끼우면 다음 비교 기준으로 이어 감
        "경고": warnings,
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
    jm = con.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    con.close()
    if jm != "delete" or Path(str(new) + "-wal").exists():
        problems.append(f"한 파일로 못 되돌림(journal_mode={jm})")
    step("ANALYZE", t, extra={"MB": round(new.stat().st_size / 1048576, 1)})

    info["단계"] = steps
    info["전체 초"] = round(time.time() - t_all, 1)
    info["최대 메모리 MB"] = _peak_mb()
    info["가장 적었던 남은 메모리 MB"] = low
    ru = resource.getrusage(resource.RUSAGE_SELF)
    info["CPU 초"] = round(ru.ru_utime + ru.ru_stime, 1)
    info["문제"] = problems
    info["만드는 중"] = False
    ok = not problems
    if ok:
        # 보관본(/home/data)과 로컬 복사를 바꿔 끼움 — 답하는 쪽은 다음 부름에서 새 파일을 씀(mart.py)
        tmp = KEEP.with_name(f"service.db.{os.uname().nodename}.{os.getpid()}.part")   # 두 컨테이너가 겹쳐도 섞이지 않게
        shutil.copyfile(new, tmp)
        os.replace(tmp, KEEP)
        os.replace(new, LOCAL / "service.db")
        info["끼움"] = True
    else:
        info["끼움"] = False
        _clean(new)
    _write_summary(info)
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
        import fcntl
        LOCAL.mkdir(parents=True, exist_ok=True)
        _blk = open(LOCAL / "build.lock", "w")          # 만들기 둘이 겹치지 않게(떨어져 나간 만들기 포함)
        try:
            fcntl.flock(_blk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("[servicedb] 다른 만들기가 돌고 있음 → 안 만듦", flush=True)
            sys.exit(4)
        if "--if-needed" in sys.argv and not needed():
            _summary_update(**{"마지막 확인(UTC)": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                               "마지막 확인 결과": "바뀐 것 없음 → 안 만듦"})
            print("[servicedb] 바뀐 것 없음 → 안 만듦", flush=True)
            sys.exit(0)
        try:
            sys.exit(0 if build() else 1)
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                _summary_update(**{"만드는 중": False, "끼움": False, "문제": [f"만들기 실패 {e!r}"]})
                _clean(LOCAL / "service_new.db")
            except Exception:
                pass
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
