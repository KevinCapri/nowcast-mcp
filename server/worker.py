"""받기 일꾼(0.7.5): 자료 받기·service.db 만들기·주 1회 백업을 답하는 프로세스 밖에서 한다.

server_http.py가 켜질 때 이 파일을 따로 된 프로세스로 띄운다(Azure 시작 명령은 그대로).
같은 컨테이너에서 둘이 돌지 않게 로컬 잠금을 잡고, 못 잡으면 바로 끝낸다.

- 새벽 받기: UPDATE_HOUR시(한국 시간)에 pipeline/update.py. 켜진 직후에는 15분 뒤 한 번(밀린 단계만 따라잡음)
- 날씨: WEATHER_HOUR시에 pipeline/update.py weather
- 받기가 끝나면 신호 파일(SIGNAL)의 시각을 바꾼다 → 답하는 프로세스가 보고 목록·장날을 다시 읽는다(지금과 같은 일)
- 그다음(답하는 쪽 다시 계산과 겹치지 않게 15분 뒤) service.db 만들기(server/servicedb.py, 따로 된 프로세스 — 끝나면 메모리를 돌려줌)
- 일요일 받기가 성공하면 nowcast.db 백업(네 판 보관)
"""
import datetime as dt
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
UPDATE = ROOT / "pipeline" / "update.py"
SERVICEDB = HERE / "servicedb.py"
DATA = Path("/home/data") if os.environ.get("WEBSITE_SITE_NAME") else ROOT / "data"
UPDATE_HOUR = int(os.environ.get("UPDATE_HOUR", 5))
WEATHER_HOUR = int(os.environ.get("WEATHER_HOUR", 11))
FIRST_WAIT = int(os.environ.get("UPDATE_FIRST_WAIT", 900))   # 배포 때 옛 서버가 완전히 내려간 뒤 돌게(11-25 DB 손상)
BUILD_DELAY = int(os.environ.get("SERVICE_BUILD_DELAY", 900))  # 답하는 쪽이 새 자료로 목록을 다시 계산하는 동안 겹치지 않게
KST = dt.timezone(dt.timedelta(hours=9))
SIGNAL = Path(os.environ.get("UPDATE_SIGNAL", "/tmp/nowcast_update_done"))
WORKER_LOCK = Path("/tmp/nowcast_worker.lock")
BACKUP_DIR = DATA / "backup"
BACKUP_KEEP = 4
BACKUP_STATUS = DATA / "backup_status.json"


def log(*a):
    print("[worker]", *a, flush=True)


def _seconds_to_next_run(hour):
    n = dt.datetime.now(KST)
    t = n.replace(hour=hour, minute=0, second=0, microsecond=0)
    if t <= n:
        t += dt.timedelta(days=1)
    return (t - n).total_seconds()


def _run(args):
    return subprocess.run([sys.executable, *args], cwd=ROOT).returncode


def backup():
    """nowcast.db를 SQLite 백업 기능으로 /home/data/backup에 → 온전한지 검사 → 네 판 보관.
    다섯 번째 판이 검사를 통과했을 때만 가장 오래된 판을 지운다. 실패는 메일 없이 backup_status.json에."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    name = BACKUP_DIR / f"nowcast_{dt.datetime.now(KST):%Y%m%d}.db"
    st = {"시각": dt.datetime.now(KST).isoformat(timespec="seconds"), "파일": name.name}
    try:
        tmp = name.with_suffix(".part")
        src = sqlite3.connect(f"file:{DATA / 'nowcast.db'}?mode=ro", uri=True)
        out = sqlite3.connect(tmp)
        src.backup(out)
        src.close()
        ok = out.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        out.close()
        if not ok:
            tmp.unlink(missing_ok=True)
            raise RuntimeError("quick_check 실패")
        os.replace(tmp, name)
        olds = sorted(BACKUP_DIR.glob("nowcast_*.db"))
        for p in olds[:-BACKUP_KEEP]:
            p.unlink()
        st.update(결과="성공", 보관=[p.name for p in sorted(BACKUP_DIR.glob("nowcast_*.db"))])
    except Exception as e:
        st.update(결과="실패", 오류=repr(e))
    BACKUP_STATUS.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    log("백업", st.get("결과"), st.get("오류", ""))


def update_loop():
    time.sleep(FIRST_WAIT)
    while True:
        log("받기 시작")
        code = _run([str(UPDATE)])
        log(f"받기 끝 (코드 {code})")
        SIGNAL.touch()                                  # 답하는 프로세스가 목록·장날을 다시 읽음
        if code == 0 and dt.datetime.now(KST).weekday() == 6:
            backup()
        time.sleep(BUILD_DELAY)
        log("service.db 만들기 시작")
        b = _run([str(SERVICEDB), "build"])
        log(f"service.db 만들기 끝 (코드 {b})")
        time.sleep(_seconds_to_next_run(UPDATE_HOUR))


def late_loop():
    while True:
        time.sleep(_seconds_to_next_run(WEATHER_HOUR))
        log("날씨 시작")
        code = _run([str(UPDATE), "weather"])
        log(f"날씨 끝 (코드 {code})")


def main():
    lk = open(WORKER_LOCK, "w")
    try:
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("다른 받기 일꾼이 돌고 있어 끝냄")
        return
    import threading
    threading.Thread(target=late_loop, daemon=True).start()
    update_loop()


if __name__ == "__main__":
    main()
