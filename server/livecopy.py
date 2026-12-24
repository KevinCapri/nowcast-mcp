"""날씨·자료 현황 표의 로컬 사본(live.db).

이 표들은 service.db를 만드는 사이에도 바뀌어서 nowcast.db를 바로 읽어 왔다. 그런데 /home은 네트워크 저장소라, 다른 컨테이너가
같은 파일을 함께 열면 파일 시스템 캐시가 풀려 읽기가 5–10배 느려지고(평소 0.1초 → 0.6초), 요청이 겹치면 서로 기다려 몇 초가 된다.
→ 받기 일꾼(worker.py)이 nowcast.db가 바뀔 때마다 이 작은 표들만 로컬 디스크로 옮겨 두고, 답하는 프로세스는 그것을 읽는다.

- 값은 그대로 옮긴다(줄 순서까지). 찾기용 색인만 더함.
- 사본이 없거나, nowcast.db가 바뀐 지 STALE초가 지나도록 사본이 그대로면(일꾼이 멈춤·긴 받기 중) 전처럼 nowcast.db를 읽는다.
- 끄기: Azure 앱 설정 PAUSE_FEATURES에 live_copy."""
import os
import sqlite3
import time
from pathlib import Path

LOCAL = Path(os.environ.get("SERVICE_LOCAL_DIR", "/tmp/nowcast_svc")) / "live.db"
TABLES = ("weather_week", "weather_daily", "source_status", "source_arrived", "raw_check")
NEED = ("weather_week", "weather_daily", "source_status")          # 하나라도 없거나 비면 사본을 쓰지 않음
INDEXES = ("CREATE INDEX ix_week ON weather_week(stn, week_order)", "CREATE INDEX ix_daily ON weather_daily(stn, date)")
STALE = 600
CHECK_SEC = 5                  # 답하는 쪽이 파일 상태를 다시 보는 간격
_state = {"at": 0.0, "use": None, "differ": None}


def stamp(p):
    """파일이 바뀌었는지 보는 값(바뀐 시각·크기). 없으면 None."""
    try:
        s = os.stat(p)
        return f"{s.st_mtime_ns}-{s.st_size}"
    except OSError:
        return None


def paused():
    return "live_copy" in {x.strip() for x in os.environ.get("PAUSE_FEATURES", "").split(",")}


def copied(path=None):
    """사본을 만들 때의 nowcast.db 상태 값. 사본이 없거나 못 읽으면 None."""
    path = path or LOCAL
    if not path.exists():
        return None
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return c.execute("SELECT src FROM copy_info").fetchone()[0]
        finally:
            c.close()
    except (sqlite3.Error, TypeError):
        return None


def refresh(src, busy):
    """받기 일꾼이 부름: nowcast.db(src)가 바뀌었으면 사본을 새로 만들어 바꿔 끼운다. busy(): 지금 받는 중인가.
    읽는 동안 파일이 바뀌었거나 받기가 시작됐으면 버린다(네트워크 저장소라 잠금이 먹지 않음). 새로 만들었으면 True."""
    before = stamp(src)
    if paused() or before is None or busy() or copied() == before:
        return False
    LOCAL.parent.mkdir(parents=True, exist_ok=True)
    tmp = LOCAL.with_name(f"live.{os.getpid()}.part")
    tmp.unlink(missing_ok=True)
    ok = False
    try:
        c = sqlite3.connect(f"file:{tmp}", uri=True, isolation_level=None)
        try:
            c.execute("PRAGMA journal_mode=OFF")
            c.execute("PRAGMA synchronous=OFF")
            c.execute("ATTACH ? AS s", (f"file:{src}?mode=ro",))
            c.execute("BEGIN")
            have = {n: q for n, q in c.execute("SELECT name, sql FROM s.sqlite_master WHERE type='table'") if n in TABLES}
            for n in TABLES:
                if n in have:
                    c.execute(have[n])
                    c.execute(f"INSERT INTO main.{n} SELECT * FROM s.{n} ORDER BY rowid")
            for q in INDEXES:
                c.execute(q)
            full = all(c.execute(f"SELECT 1 FROM main.{n} LIMIT 1").fetchone() for n in NEED)
            c.execute("CREATE TABLE copy_info(src TEXT)")
            c.execute("INSERT INTO copy_info VALUES (?)", (before,))
            c.execute("COMMIT")
            ok = full and c.execute("PRAGMA main.quick_check").fetchone()[0] == "ok"
        finally:
            c.close()
        if ok and not busy() and stamp(src) == before:
            os.replace(tmp, LOCAL)                     # 새 inode → 답하는 쪽이 연결을 새로 엶
            return True
        return False
    finally:
        tmp.unlink(missing_ok=True)


def pick(src):
    """답하는 쪽이 부름: 사본을 쓸 수 있으면 (경로, 표지), 아니면 None(전처럼 nowcast.db)."""
    now = time.monotonic()
    if now - _state["at"] < CHECK_SEC:
        return _state["use"]
    use = None
    try:
        s = LOCAL.stat()
        mark = (s.st_ino, s.st_mtime_ns)
        if not paused():
            if copied() == stamp(src):
                _state["differ"] = None
                use = (LOCAL, mark)
            else:                                      # 원본이 막 바뀜(받는 중일 수 있음) → 조금 기다려 주되 오래 묵히지는 않음
                _state["differ"] = _state["differ"] or now
                if copied() is not None and now - _state["differ"] < STALE:
                    use = (LOCAL, mark)
    except OSError:
        pass
    _state.update(at=now, use=use)
    return use
