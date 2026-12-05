"""받기 일꾼(0.7.5): 자료 받기·service.db 만들기·주 1회 백업을 답하는 프로세스 밖에서 한다.

server_http.py가 켜질 때 이 파일을 따로 된 프로세스로 띄운다(Azure 시작 명령은 그대로).
같은 컨테이너에서 둘이 돌지 않게 로컬 잠금을 잡고, 못 잡으면 종료 코드 3으로 끝낸다(다시 띄우지 않음).

- 새벽 받기: UPDATE_HOUR시(한국 시간)에 pipeline/update.py. 켜진 직후에는 FIRST_WAIT 뒤 한 번(밀린 단계만 따라잡음)
- 날씨: WEATHER_HOUR시에 pipeline/update.py weather
- 받기가 끝나면(다른 쪽이 받는 중이면 그게 끝날 때까지 기다린 뒤) 신호 파일(SIGNAL)의 시각을 바꾼다
  → 답하는 프로세스가 보고 목록·장날을 다시 읽는다(0.7.4와 같은 일)
- 마지막 백업이 6일 넘게 지났으면 nowcast.db 백업(네 판 보관)
- 그다음(답하는 쪽 다시 계산과 안 겹치게 BUILD_DELAY 뒤) service.db 만들기 — 받기와 따로 된 고리에서,
  마트가 기대는 자료나 코드가 바뀌었을 때만, 따로 된 프로세스로(끝나면 메모리를 돌려줌),
  제한 시간을 넘기면 죽이고 운영 메일
- 다른 쪽이 받는 중이라 받기가 건너뛰어지면(코드 5) 끝나길 기다렸다 한 번 더 받음
"""
import datetime as dt
import fcntl
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import servicedb  # noqa: E402  (가벼운 것만 불러옴 — 무거운 계산은 만들기 프로세스 안에서)

UPDATE = ROOT / "pipeline" / "update.py"
SERVICEDB = HERE / "servicedb.py"
DATA = servicedb.SRC.parent
UPDATE_HOUR = int(os.environ.get("UPDATE_HOUR", 5))
WEATHER_HOUR = int(os.environ.get("WEATHER_HOUR", 11))
FIRST_WAIT = int(os.environ.get("UPDATE_FIRST_WAIT", 900))     # 배포 때 옛 서버가 완전히 내려간 뒤 돌게
BUILD_DELAY = int(os.environ.get("SERVICE_BUILD_DELAY", 900))  # 답하는 쪽이 새 자료로 목록을 다시 계산하는 동안 겹치지 않게
KST = dt.timezone(dt.timedelta(hours=9))
SIGNAL = Path(os.environ.get("UPDATE_SIGNAL", "/tmp/nowcast_update_done"))
WORKER_LOCK = Path("/tmp/nowcast_worker.lock")
BACKUP_DIR = DATA / "backup"
BACKUP_KEEP = 4
BACKUP_EVERY_DAYS = 6
BACKUP_STATUS = DATA / "backup_status.json"
LOCKED_EXIT = 3
SKIPPED = 5                                         # pipeline/update.py: 다른 쪽이 받는 중이라 건너뜀
BUILD_BUSY = Path("/tmp/nowcast_build_busy")        # 만드는 동안만 있음(답하는 쪽이 로그·느린 요청 표시에 씀)


def log(*a):
    print("[worker]", *a, flush=True)


def mail(subject, body):
    sys.path.insert(0, str(ROOT / "pipeline"))
    try:
        from notify import send
        send(subject, body)
    except Exception as e:
        log("메일 실패", repr(e))


def _seconds_to_next_run(hour):
    n = dt.datetime.now(KST)
    t = n.replace(hour=hour, minute=0, second=0, microsecond=0)
    if t <= n:
        t += dt.timedelta(days=1)
    return (t - n).total_seconds()


def _run(args, timeout=None):
    try:
        return subprocess.run([sys.executable, *args], cwd=ROOT, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        return "제한 시간 넘김"


def _owner_dead():
    """'받는 중' 표시의 주인이 이 컨테이너의 죽은 프로세스면 True(다른 컨테이너 것은 모름 → False)."""
    try:
        node, pid = servicedb.RUNNING.read_text().split()[:2]
        if node != os.uname().nodename:
            return False
        os.kill(int(pid), 0)
        return False
    except ProcessLookupError:
        return True
    except (OSError, ValueError):
        return False


def _wait_not_running(limit=4 * 3600):
    """다른 쪽(옛 컨테이너·떨어져 나간 받기)이 받는 중이면 끝날 때까지 기다림. 주인이 죽은 표시면 치움."""
    end = time.time() + limit
    while servicedb.RUNNING.exists() and time.time() < end:
        if _owner_dead():
            text = servicedb.RUNNING.read_text()
            log("주인이 죽은 '받는 중' 표시 치움", text.strip())
            if servicedb.RUNNING.read_text() == text:
                servicedb.RUNNING.unlink(missing_ok=True)
            break
        time.sleep(30)


def _last_backup_age_days():
    olds = sorted(BACKUP_DIR.glob("nowcast_*.db"))
    if not olds:
        return None
    return (time.time() - olds[-1].stat().st_mtime) / 86400


def backup():
    """nowcast.db를 SQLite 백업 기능으로 로컬(/tmp)에 → 온전한지 검사 → /home/data/backup으로 옮김 → 네 판 보관.
    새 판이 검사를 통과했을 때만 가장 오래된 판을 지운다. 실패는 메일 없이 backup_status.json에."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    name = BACKUP_DIR / f"nowcast_{dt.datetime.now(KST):%Y%m%d}.db"
    tmp = Path("/tmp") / ("backup_" + name.name)
    part = name.with_suffix(".part")
    st = {"시각": dt.datetime.now(KST).isoformat(timespec="seconds"), "파일": name.name}
    try:
        servicedb._clean(tmp)
        with servicedb.quiet_data():
            src = sqlite3.connect(f"file:{servicedb.SRC}?mode=ro", uri=True)
            out = sqlite3.connect(tmp)
            src.backup(out)
            src.close()
            out.close()
        out = sqlite3.connect(tmp)
        ok = out.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        out.close()
        if not ok:
            raise RuntimeError("quick_check 실패")
        shutil.copyfile(tmp, part)
        os.replace(part, name)
        olds = sorted(BACKUP_DIR.glob("nowcast_*.db"))
        for p in olds[:-BACKUP_KEEP]:
            p.unlink()
        st.update(결과="성공", 보관=[p.name for p in sorted(BACKUP_DIR.glob("nowcast_*.db"))])
    except Exception as e:
        st.update(결과="실패", 오류=repr(e))
    finally:
        servicedb._clean(tmp)
        part.unlink(missing_ok=True)
    try:
        BACKUP_STATUS.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as e:
        log("백업 상태 쓰기 실패", repr(e))
    log("백업", st.get("결과"), st.get("오류", ""))


BUILD_WANTED = None   # threading.Event — main에서 만듦


def build_loop():
    """받기 고리와 따로: 받기가 만들기를 기다리지 않게(만들기가 길어도 다음 날 받기 시각이 밀리지 않음)."""
    while True:
        BUILD_WANTED.wait()
        BUILD_WANTED.clear()
        try:
            time.sleep(BUILD_DELAY)
            log("service.db 만들기 시작")
            BUILD_BUSY.write_text(str(time.time()))
            try:
                b = _run([str(SERVICEDB), "build", "--if-needed"], timeout=servicedb.BUILD_TIMEOUT)
            finally:
                BUILD_BUSY.unlink(missing_ok=True)
            log(f"service.db 만들기 끝 (코드 {b})")
            if b not in (0, 1, 2, 4):                   # 1·2는 servicedb가 직접 메일, 4는 다른 만들기가 도는 중
                mail("service.db 만들기 멈춤", f"코드 {b} — 제한 시간({servicedb.BUILD_TIMEOUT}초)을 넘겼거나 죽음. "
                     "서비스는 그대로(0.7.5는 service.db를 읽지 않음).")
        except Exception as e:
            log("만들기 고리 오류", repr(e))


def run_update():
    code = _run([str(UPDATE)])
    log(f"받기 끝 (코드 {code})")
    if code == SKIPPED:                                 # 다른 쪽이 받는 중이었음 → 끝나길 기다렸다 한 번 더
        _wait_not_running()
        code = _run([str(UPDATE)])
        log(f"다시 받기 끝 (코드 {code})")
    _wait_not_running()
    SIGNAL.touch()                                      # 답하는 프로세스가 목록·장날을 다시 읽음
    age = _last_backup_age_days()
    if age is None or age > BACKUP_EVERY_DAYS:
        backup()
    BUILD_WANTED.set()


def update_loop():
    time.sleep(FIRST_WAIT)
    while True:
        next_t = time.time() + _seconds_to_next_run(UPDATE_HOUR)   # 일을 하기 전에 다음 시각을 정함
        try:
            log("받기 시작")
            run_update()
        except Exception as e:                          # 한 번 실패해도 다음 날 받기는 돌게
            log("받기 고리 오류", repr(e))
        time.sleep(max(0, next_t - time.time()))


def late_loop():
    while True:
        time.sleep(_seconds_to_next_run(WEATHER_HOUR))
        try:
            log("날씨 시작")
            code = _run([str(UPDATE), "weather"])
            log(f"날씨 끝 (코드 {code})")
        except Exception as e:
            log("날씨 고리 오류", repr(e))


def main():
    lk = open(WORKER_LOCK, "w")
    try:
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("다른 받기 일꾼이 돌고 있어 끝냄")
        sys.exit(LOCKED_EXIT)
    import threading
    global BUILD_WANTED
    BUILD_WANTED = threading.Event()
    threading.Thread(target=late_loop, daemon=True).start()
    threading.Thread(target=build_loop, daemon=True).start()
    update_loop()


if __name__ == "__main__":
    main()
