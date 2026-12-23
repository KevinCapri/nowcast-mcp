"""받기 일꾼(0.7.5): 자료 받기·service.db 만들기·주 1회 백업을 답하는 프로세스 밖에서 한다.

server_http.py가 켜질 때 이 파일을 따로 된 프로세스로 띄운다(Azure 시작 명령은 그대로).
같은 컨테이너에서 둘이 돌지 않게 로컬 잠금을 잡고, 못 잡으면 종료 코드 3으로 끝낸다(다시 띄우지 않음).

- 새벽 받기: UPDATE_HOUR시(한국 시간)에 pipeline/update.py. 켜진 직후에는 FIRST_WAIT 뒤 한 번(밀린 단계만 따라잡음)
- 날씨: WEATHER_HOUR시에 pipeline/update.py weather
- 받기가 끝나면(다른 쪽이 받는 중이면 그게 끝날 때까지 기다린 뒤) 신호 파일(SIGNAL)의 시각을 바꾼다
  → 답하는 프로세스가 보고 목록·장날을 다시 읽는다(0.7.4와 같은 일)
- 마지막 백업이 6일 넘게 지났으면 nowcast.db 백업(네 판 보관, 만들기 고리에서)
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
import livecopy  # noqa: E402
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
    """다른 쪽(옛 컨테이너·떨어져 나간 받기)이 받는 중이면 끝날 때까지 기다림.
    주인이 이 컨테이너의 죽은 프로세스이거나, 시각이 STALE 넘게 안 바뀐(받는 쪽은 5분마다 새로 함) 표시는 치움."""
    end = time.time() + limit
    while servicedb.RUNNING.exists() and time.time() < end:
        try:
            text = servicedb.RUNNING.read_text()
            age = time.time() - servicedb.RUNNING.stat().st_mtime
        except OSError:
            continue
        if _owner_dead() or age > servicedb.stale_after(text):
            log("죽은 '받는 중' 표시 치움", text.strip(), f"{int(age)}초")
            try:
                if servicedb.RUNNING.read_text() == text:
                    servicedb.RUNNING.unlink(missing_ok=True)
            except OSError:
                pass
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
    for p in BACKUP_DIR.glob("*.part"):                 # 지난번에 죽어 남은 찌꺼기
        p.unlink(missing_ok=True)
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
BUILD_PROC = None     # 도는 만들기(받기가 시작되면 자리를 내주게)
UPDATING = None       # threading.Event — 받는 동안 켜짐(그동안 만들기를 시작하지 않음)


def build_loop():
    """받기 고리와 따로: 받기가 만들기를 기다리지 않게(만들기가 길어도 다음 날 받기 시각이 밀리지 않음).
    백업(cifs 복사)도 여기서 — 받기 고리가 멈추지 않게."""
    global BUILD_PROC
    while True:
        BUILD_WANTED.wait()
        BUILD_WANTED.clear()
        try:
            time.sleep(BUILD_DELAY)                     # 답하는 쪽 목록 다시 계산과 겹치지 않게(백업도 이 뒤)
            if UPDATING.is_set():                       # 그사이 받기가 시작됨 → 받기 끝 신호가 다시 부름
                log("받는 중이라 이번 백업·만들기는 건너뜀")
                continue
            age = _last_backup_age_days()
            if age is None or age > BACKUP_EVERY_DAYS:
                backup()
            if UPDATING.is_set():
                continue
            log("service.db 만들기 시작")
            BUILD_BUSY.write_text(str(time.time()))
            env = dict(os.environ, NOWCAST_ANSWER_PID=str(os.getppid()))
            BUILD_PROC = subprocess.Popen([sys.executable, str(SERVICEDB), "build", "--if-needed"], cwd=ROOT, env=env)
            try:
                b = BUILD_PROC.wait(timeout=servicedb.BUILD_TIMEOUT)
            except subprocess.TimeoutExpired:
                BUILD_PROC.kill()
                BUILD_PROC.wait()
                b = "제한 시간 넘김"
            finally:
                BUILD_PROC = None
                BUILD_BUSY.unlink(missing_ok=True)
            log(f"service.db 만들기 끝 (코드 {b})")
            if b == -15:                                # 받기에 자리 내줌(아래 run_update) — 다음 신호 뒤 다시 만듦
                servicedb._summary_update(**{"만드는 중": False, "끼움": False, "문제": ["받기가 시작돼 자리 내줌"]})
            elif b not in (0, 1, 2, 4):                 # 1·2는 servicedb가 직접 메일, 4는 다른 만들기가 도는 중
                mail("service.db 만들기 멈춤", f"코드 {b} — 제한 시간({servicedb.BUILD_TIMEOUT}초)을 넘겼거나 죽음. "
                     "서비스는 마지막으로 끼운 service.db(없으면 지금 계산)로 답함.")
        except Exception as e:
            log("만들기 고리 오류", repr(e))


def _yield_build():
    p = BUILD_PROC
    if p is not None and p.poll() is None:
        log("받기가 시작돼 도는 만들기를 멈춤")
        p.terminate()


def run_update():
    UPDATING.set()
    try:
        _run_update()
    finally:
        UPDATING.clear()
    BUILD_WANTED.set()


def _run_update():
    _yield_build()                                      # 받기·답하는 쪽 다시 계산과 만들기가 겹치지 않게
    code = _run([str(UPDATE)])
    log(f"받기 끝 (코드 {code})")
    if code == SKIPPED:                                 # 다른 쪽이 받는 중이었음 → 끝나길 기다렸다 한 번 더
        _wait_not_running()
        code = _run([str(UPDATE)])
        log(f"다시 받기 끝 (코드 {code})")
    _wait_not_running()
    SIGNAL.touch()                                      # 답하는 프로세스가 목록·장날을 다시 읽음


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
            if code == SKIPPED:
                _wait_not_running()
                code = _run([str(UPDATE), "weather"])
                log(f"날씨 다시 끝 (코드 {code})")
        except Exception as e:
            log("날씨 고리 오류", repr(e))


LIVE_SEC = 20


def _writing():
    """nowcast.db에 쓰는 중인가. service.db 만들기도 같은 표시를 잡지만 읽기만 하므로(표시에 ' 읽기 ') 그때는 옮겨도 된다."""
    try:
        return " 읽기 " not in servicedb.RUNNING.read_text()
    except FileNotFoundError:
        return False
    except OSError:
        return True


def live_loop():
    """날씨·자료 현황 표의 로컬 사본(livecopy.py)을 nowcast.db가 바뀔 때마다 새로 만든다. 받는 동안은 기다림."""
    while True:
        try:
            t = time.time()
            if livecopy.refresh(servicedb.SRC, _writing):
                log(f"날씨·자료 현황 사본 새로 만듦({time.time() - t:.1f}초)")
        except Exception as e:                          # 실패하면 답하는 쪽은 전처럼 nowcast.db를 읽음
            log("날씨·자료 현황 사본 오류", repr(e))
        time.sleep(LIVE_SEC)


def restore_local():
    """0.7.6: 컨테이너가 새로 켜지면 /tmp가 비어 있음 → 보관본(/home/data/service.db)이 지금 코드로 만든 것이면
    로컬로 복사·검사해 바로 쓰게 함(다르면 아래 만들기가 새로 만듦, 그동안 서비스는 지금 계산)."""
    local = servicedb.LOCAL / "service.db"
    if local.exists() or not servicedb.KEEP.exists():
        return
    try:
        info = json.loads(servicedb.SUMMARY.read_text(encoding="utf-8"))
        if not info.get("끼움") or info.get("지문") != servicedb.fingerprint():
            log("보관 service.db는 다른 코드로 만든 것 → 새로 만들 때까지 지금 계산")
            return
        servicedb.LOCAL.mkdir(parents=True, exist_ok=True)
        tmp = servicedb.LOCAL / f"restore.{os.getpid()}.part"
        shutil.copyfile(servicedb.KEEP, tmp)
        c = sqlite3.connect(tmp)
        ok = c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        c.close()
        if not ok:
            tmp.unlink(missing_ok=True)
            log("보관 service.db quick_check 실패 → 새로 만들 때까지 지금 계산")
            BUILD_WANTED.set()
            return
        os.replace(tmp, local)
        log("보관 service.db를 로컬로 복사함")
    except Exception as e:
        log("보관 service.db 복사 실패", repr(e))


def main():
    lk = open(WORKER_LOCK, "w")
    try:
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("다른 받기 일꾼이 돌고 있어 끝냄")
        sys.exit(LOCKED_EXIT)
    BUILD_BUSY.unlink(missing_ok=True)                 # 지난번 만들기가 죽어 남은 표시
    import threading
    global BUILD_WANTED, UPDATING
    BUILD_WANTED = threading.Event()
    UPDATING = threading.Event()
    restore_local()
    threading.Thread(target=late_loop, daemon=True).start()
    threading.Thread(target=live_loop, daemon=True).start()
    threading.Thread(target=build_loop, daemon=True).start()
    update_loop()


if __name__ == "__main__":
    main()
