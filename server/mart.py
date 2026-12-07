"""service.db(미리 계산한 결과, 마트)를 읽는 창구 — 0.7.6.

- 로컬 복사본(SERVICE_LOCAL_DIR/service.db)이 있고, 그 파일의 지문(코드 판 + 표 해시)이 지금 코드와 같을 때만 쓴다.
  아니면 None을 돌려줘 부른 쪽이 지금 함수로 계산한다(결과는 같고 느릴 뿐).
- 받기 일꾼이 새 파일로 바꿔 끼우면(이름 바꾸기 = 새 inode) 다음 부름에서 연결을 새로 연다.
- SERVICE_READ=0이면 끈다(service.db를 만드는 프로세스는 늘 끔 — 마트로 마트를 만들지 않게).
- 마트 값은 지역 이름을 그대로 담고 있어, 들어온 (시도, 시군구) 글자가 저장된 줄과 같을 때만 쓴다.
"""
import json
import os
import sqlite3
import threading
from pathlib import Path

LOCAL = Path(os.environ.get("SERVICE_LOCAL_DIR", "/tmp/nowcast_svc")) / "service.db"
_local = threading.local()
_state = {"ident": None, "ok": None}
_lock = threading.Lock()


def _on():
    return os.environ.get("SERVICE_READ", "1") == "1"


def _ident():
    try:
        st = LOCAL.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _check(con):
    """build_info 지문이 지금 코드와 같은가(다르면 그 파일은 옛 코드로 만든 것 → 안 씀)."""
    try:
        import servicedb
        row = con.execute("SELECT v FROM build_info WHERE k='지문'").fetchone()
        return bool(row) and json.loads(row[0]) == servicedb.fingerprint()
    except Exception as e:
        print("[mart] 지문 확인 실패", repr(e), flush=True)
        return False


def ident():
    """지금 쓸 수 있는 service.db의 표지(캐시 열쇠용). 못 쓰면 None."""
    if not _on():
        return None
    idt = _ident()
    if idt is None:
        return None
    if _state["ident"] != idt:
        with _lock:
            if _state["ident"] != idt:
                ok = False
                try:
                    c = sqlite3.connect(f"file:{LOCAL}?mode=ro", uri=True, timeout=30)
                    try:
                        ok = _check(c)
                    finally:
                        c.close()
                except sqlite3.Error as e:
                    print("[mart] 열기 실패", repr(e), flush=True)
                _state.update(ident=idt, ok=ok)
                print(f"[mart] service.db {'씀' if ok else '안 씀(지문 다름·열기 실패)'} {idt}", flush=True)
    return idt if _state["ok"] else None


def con():
    """스레드마다 읽기 전용 연결. 파일이 바뀌면 새로 연다. 못 쓰면 None."""
    idt = ident()
    if idt is None:
        return None
    c = getattr(_local, "c", None)
    if c is None or getattr(_local, "ident", None) != idt:
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
        c = sqlite3.connect(f"file:{LOCAL}?mode=ro", uri=True, check_same_thread=False, timeout=30)
        c.execute("PRAGMA cache_size=-16000")
        c.execute("PRAGMA mmap_size=268435456")
        _local.c, _local.ident = c, idt
    return c


def path():
    """service.db를 쓸 수 있으면 그 경로(서버 DB 창구용), 아니면 None."""
    return LOCAL if ident() is not None else None


def q(sql, args=()):
    """마트 질의. 못 쓰면 None."""
    c = con()
    if c is None:
        return None
    try:
        return c.execute(sql, args).fetchall()
    except sqlite3.Error as e:
        print("[mart] 질의 실패", repr(e), sql[:80], flush=True)
        return None


def _code(sido, sigungu):
    r = q("SELECT code FROM region_code WHERE sido=? AND sigungu=? LIMIT 1", (sido, sigungu))
    return r[0][0] if r else None


def _by_name(table, sido, sigungu, extra="", args=()):
    """지역 줄을 코드 색인으로 찾고 이름 글자가 같은 줄만."""
    c = _code(sido, sigungu)
    if c is None:
        return q(f"SELECT v FROM {table} WHERE code IS NULL AND sido=? AND sigungu=? {extra}", (sido, sigungu) + args)
    return q(f"SELECT v FROM {table} WHERE code=? AND sido=? AND sigungu=? {extra}", (c, sido, sigungu) + args)


# ── 마트별 ───────────────────────────────────────────────
MISS = object()       # 마트를 못 씀 → 지금 함수로


def profile(sido, sigungu):
    """M9 지역 성격(server._profile 결과)."""
    r = _by_name("m9_profile", sido, sigungu)
    return MISS if not r else json.loads(r[0][0])


def same_weeks(wo, years_back):
    """M2 주 짝(server._same_weeks). 마트는 3년까지 담음."""
    if years_back > 3:
        return MISS
    r = q("SELECT k, w, how, tag FROM m2_pair WHERE wo=? ORDER BY k", (wo,))
    if not r:
        return MISS
    tag = r[0][3]
    return tag, [(k, w, how) for k, w, how, _ in r if k <= years_back]


def has_week(wo):
    """M2 범위(자료 첫 주 ~ 공휴일 표 끝) 안인가 — 범위 안인데 m2_events에 줄이 없으면 '그 주 일 없음'."""
    r = q("SELECT 1 FROM m2_pair WHERE wo=? LIMIT 1", (wo,))
    return bool(r)


def same_time(sido, sigungu, wo):
    """M2 그 주에 있었던 일(server._same_time). 마트 범위(지역·주) 안인데 줄이 없으면 빈 목록."""
    if not has_week(wo) or profile(sido, sigungu) is MISS:
        return MISS                     # 마트 범위 밖(주 또는 이름)
    r = _by_name("m2_events", sido, sigungu, "AND wo=?", (wo,))
    if r is None:
        return MISS
    return json.loads(r[0][0]) if r else []


def festival(sido, sigungu, name):
    """M5 축제 회차(festival.forecast, '다음 회차' 줄 뺀 것)."""
    r = _by_name("m5_festival", sido, sigungu, "AND name=?", (name,))
    return MISS if not r else json.loads(r[0][0])


def first_time(sido, sigungu):
    r = _by_name("m5_first_time", sido, sigungu)
    return MISS if not r else json.loads(r[0][0])


def wobble():
    """M10 날짜별 방문자 전국 비교표 {(canon 시도, 시군구): %}."""
    r = q("SELECT sido, sigungu, v FROM m10_wobble")
    return MISS if not r else {(a, b): v for a, b, v in r}


def fit(method):
    r = q("SELECT v FROM m11_fit WHERE method=?", (method,))
    return MISS if not r else json.loads(r[0][0])


def site(key):
    r = q("SELECT v FROM m8_site WHERE k=?", (key,))
    return MISS if not r else json.loads(r[0][0])


def info(key):
    r = q("SELECT v FROM build_info WHERE k=?", (key,))
    return MISS if not r else json.loads(r[0][0])


def live_for(db):
    """날씨·자료 현황처럼 만들기 사이에도 바뀌는 표를 읽을 창구: 서버의 계산용 DB(service.db)를 받으면 nowcast.db 창구로.
    service.db를 안 쓰는 프로세스(만들기·시험)는 받은 그대로."""
    import sys
    S = sys.modules.get("server")
    if S is not None and _on() and db is getattr(S, "db", None):
        return S.live
    return db
