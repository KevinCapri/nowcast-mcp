"""자료 자동 갱신: 단계마다 '마지막 성공'에서 정해진 날짜가 지났으면 다시 돌린다.

- 나우캐스트: 매일 확인(파일 이름이 바뀌었을 때만 받으므로 가벼움)
- 데이터랩(최근 3개월 다시 받기): 6일마다 / 날씨: 매일 오전 WEATHER_HOUR시 뒤에만
- KOPIS: 매일, 새벽 정기 받기에서만(NIGHT_ONLY, 11-25 afterdate 방식)
- KOSIS·공휴일·지역 연결표·전통시장 장날: 27일마다(KOSIS는 보도계획의 생활인구 공표일부터 새 달이 들어올 때까지 매일,
  지역 연결표는 새로 공표를 시작한 지역이 들어오면 바로)
- 생활인구 공표일(국가데이터처 보도계획): 매일
- 날짜가 아니라 '마지막 성공'을 기준으로 하므로, 서버가 꺼져 하루 건너뛰어도 다음 실행 때 따라잡는다.
- 결과는 /home/data/update_status.json(단계별 마지막 시도·성공·오류)에 남고, 출력은 update.log에 쌓인다.
- 여러 개가 동시에 돌지 않게 '받는 중' 표시 파일(update.running, O_EXCL)과 잠금 파일을 쓴다(11-25: 배포 때 두 서버가 같이 써서 DB 손상).
- 실패한 단계가 있으면 운영자에게 메일(notify.py).
- 단계가 종료 코드 3(PARTIAL)으로 끝나면 '일부만 함'(KOPIS 샘플 받기): 성공으로 치지 않아 다음 실행 때 다시 돌고,
  실패도 아니라 메일을 보내지 않는다. 직전 실패 기록(last_error)은 전체가 성공할 때까지 그대로 둔다.
- 나우캐스트를 그날 새로 받았으면 원자료 이상 자동 검사(check_raw.py, 운영자 메일만)를 이어서 돌린다.

쓰는 법:
  python pipeline/update.py            # 때가 된 단계만
  python pipeline/update.py --all      # 모두
  python pipeline/update.py datalab    # 이름을 준 단계만
  python pipeline/update.py --status   # 자료별 최신 시점 표(source_status)만 다시 계산
"""
import datetime as dt
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import sqlite3

from common import DB
from notify import send

HERE = Path(__file__).resolve().parent
DATA = DB.parent
STATUS = DATA / "update_status.json"
LOG = DATA / "update.log"
LOCK = DATA / "update.lock"
KST = dt.timezone(dt.timedelta(hours=9))
PARTIAL = 3     # 단계가 '일부만 함'으로 끝났을 때의 종료 코드(load_kopis.py 샘플 받기)

# (이름, 실행할 명령, 며칠마다, 제한 시간(초))
STEPS = [
    ("nowcast", ["fetch_nowcast.py"], 1, 3600),
    ("datalab", ["load_datalab.py"], 6, 3600),
    ("weather", ["build_weather.py"], 1, 3600),  # 11-25: 매일, 오전 WEATHER_HOUR시 뒤에만(LATE_ONLY)
    ("holidays", ["load_holidays.py"], 27, 600),
    ("release_plan", ["load_release_plan.py"], 1, 300),   # 11-25: 생활인구 공표일(국가데이터처 보도계획)
    ("kosis", ["load_kosis.py"], 27, 3600),     # 생활인구 공표일부터 새 달이 들어올 때까지는 매일(lifepop_waiting)
    ("region_map", ["build_region_map.py"], 27, 3600),
    ("rhythm", ["build_rhythm.py"], 27, 3600),
    ("markets", ["load_markets.py"], 27, 600),  # 11-25: 전국전통시장표준데이터 API(장날)
    ("kopis", ["load_kopis.py"], 1, 7200),       # 11-25 afterdate 방식: 매일, 새벽 정기 받기에서만(NIGHT_ONLY)
    ("tourism", ["load_tourism.py"], 1, 7200),   # 스스로 판단: 최근 달 27일마다, 빈 옛 달은 매일 조금씩
]

# 잠깐 멈출 단계(Azure 앱 설정 PAUSE_STEPS, 쉼표로 여럿). 원천이 우리 서버를 막았을 때처럼
# 다시 받아 봐야 헛도는 동안 쓴다. 멈춘 단계는 시도하지 않으므로 실패 메일도 가지 않는다.
PAUSED = {s.strip() for s in os.environ.get("PAUSE_STEPS", "").split(",") if s.strip()}

# 새벽 정기 받기(UPDATE_HOUR시)에서만 돌 단계. 배포로 서버가 다시 켜질 때 도는 받기에서는 건너뜀
# (11-25 KOPIS: 조회형 API라 하룻밤 정해진 만큼만 천천히 부름. 낮에 배포가 이어지면 또 부르게 되므로)
NIGHT_ONLY = {"kopis"}
UPDATE_HOUR = int(os.environ.get("UPDATE_HOUR", 5))
NIGHT_HOURS = range(UPDATE_HOUR, UPDATE_HOUR + 4)

# 오전 WEATHER_HOUR시(한국 시간) 뒤에만 돌 단계(11-25 확정). 기상청 일자료는 전날 값이 오전에 채워져서
# 새벽 정기 받기(UPDATE_HOUR시, 지금 02시)에서는 건너뛰고, 서버가 매일 WEATHER_HOUR시에 이 단계만 따로 돌린다(server/worker.py late_loop).
# 배포로 다시 켜질 때 도는 받기에서도 그 시각 전이면 건너뜀.
LATE_ONLY = {"weather"}
WEATHER_HOUR = int(os.environ.get("WEATHER_HOUR", 11))


def now():
    return dt.datetime.now(KST)


def load_status():
    try:
        return json.loads(STATUS.read_text())
    except Exception:
        return {}


def save_status(st):
    tmp = STATUS.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1))
    tmp.replace(STATUS)


# 정해진 시각보다 이만큼 일찍 받았어도 '그날 몫은 받음'으로 침(11-28). 2시간이던 것을 늘림 — 받는 시각을 05시에서
# 02시로 당긴 첫날(직전 성공 21시간 전)과 배포로 낮에 받은 다음 날(06:51 → 02:00, 19시간)에 매일 단계가 건너뛰어졌음.
# 12시간이면 밤 10시 배포 뒤 받기(22:15) 다음 새벽 02:00(3.75시간)은 건너뛰고(방금 받음), 그 밖엔 매일 돈다.
EARLY = dt.timedelta(hours=12)


def due(st, name, days):
    ok = (st.get(name) or {}).get("last_ok")
    if not ok:
        return True
    return now() - dt.datetime.fromisoformat(ok) >= dt.timedelta(days=days) - EARLY


def lifepop_waiting():
    """보도계획의 생활인구 공표일이 지났는데 그 분기 마지막 달이 아직 KOSIS 표에 없으면 True(11-25 확정).
    KOSIS 표는 보도 다음 날쯤 갱신됨(2026Q2: 보도 10-29, KOSIS 10-30). 표가 없거나 읽기 실패면 False.
    새 달이 들어왔어도 앞 분기에 있던 지역이 다 안 들어왔으면 계속 True(2026Q3에 107곳 중 89곳만 들어옴)."""
    try:
        con = sqlite3.connect(DB, timeout=30)
        try:
            plans = con.execute("SELECT key, date FROM release_plan WHERE date <= ?",
                                (now().date().isoformat(),)).fetchall()
            latest = con.execute("SELECT MAX(PRD_DE) FROM kosis_life_pop").fetchone()[0]
            missing = latest and lifepop_missing(con, str(latest))
        finally:
            con.close()
    except Exception:
        return False
    for k, _ in plans:
        y, q = int(k[:4]), int(k[-1])
        if str(latest or "") < f"{y}{q * 3:02d}":
            return True
    return bool(plans and missing)


def lifepop_missing(con, latest):
    """가장 늦은 달에 KOSIS가 준 지역 수가 석 달 전보다 적으면 True. 우리가 채운 줄(load_kosis.FILLED)은 KOSIS가 준 것으로 안 침."""
    t = int(latest[:4]) * 12 + int(latest[4:]) - 1 - 3
    named = "ITM_NM" in {c[1] for c in con.execute("PRAGMA table_info(kosis_life_pop)")}
    n = lambda m, extra="": con.execute(f"SELECT COUNT(DISTINCT C1) FROM kosis_life_pop WHERE PRD_DE=?{extra}", (m,)).fetchone()[0]
    return n(latest, " AND ITM_NM NOT LIKE '%행정안전부%'" if named else "") < n(f"{t // 12}{t % 12 + 1:02d}")


def new_lifepop_region():
    """생활인구 표에 있는데 지역 연결표에 아직 안 이어진 지역이 있으면 True. 새로 공표를 시작한 지역은 연결표를
    다시 만들 때(27일마다)까지 '미공표'로 보이므로, KOSIS를 받은 뒤 바로 다시 만든다. 표가 없거나 읽기 실패면 False."""
    try:
        con = sqlite3.connect(DB, timeout=30)
        try:
            have = {str(c) for c, in con.execute("SELECT DISTINCT C1 FROM kosis_life_pop")}
            linked = {c for v, in con.execute("SELECT life_pop FROM region_map WHERE life_pop IS NOT NULL")
                      for c in str(v).split(",")}
        finally:
            con.close()
    except Exception:
        return False
    return bool(have - linked)


def run_step(name, cmd, timeout, log):
    log.write(f"\n===== {now():%Y-%m-%d %H:%M} {name} =====\n")
    log.flush()
    try:
        r = subprocess.run([sys.executable, "-u", str(HERE / cmd[0]), *cmd[1:]], stdout=log,
                           stderr=subprocess.STDOUT, timeout=timeout, cwd=HERE.parent)
        if r.returncode == PARTIAL:
            return PARTIAL
        return None if r.returncode == 0 else f"종료 코드 {r.returncode}"
    except subprocess.TimeoutExpired:
        return f"{timeout}초 넘어 멈춤"


def tail(path, n=5):
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-n:])
    except Exception:
        return ""


# 자료별 최신 시점: (이름, 단계, 설명, 최신 시점을 구하는 SQL). 단계 이름은 STEPS와 같게(받아 온 날을 붙이려고)
SOURCES = [
    ("나우캐스트 인구이동(유입)", "nowcast", "주 단위", "SELECT week FROM moves WHERE direction='유입' ORDER BY week_order DESC LIMIT 1"),
    ("나우캐스트 인구이동(유출)", "nowcast", "주 단위", "SELECT week FROM moves WHERE direction='유출' ORDER BY week_order DESC LIMIT 1"),
    ("한국관광 데이터랩 방문자 수", "datalab", "일 단위, 약 한 달 늦게 나오고 최근 값은 소급 수정될 수 있음",
     "SELECT MAX(day) FROM datalab_daily"),
    ("기상청 날씨(ASOS)", "weather", "주 단위로 묶음", "SELECT week FROM weather_week ORDER BY week_order DESC LIMIT 1"),
    ("공휴일(한국천문연구원)", "holidays", "날짜", "SELECT MAX(day) FROM holidays"),
    ("생활인구(KOSIS)", "kosis", "월", "SELECT MAX(PRD_DE) FROM kosis_life_pop"),
    ("주민등록인구(KOSIS)", "kosis", "월", "SELECT MAX(PRD_DE) FROM kosis_reg_pop"),
    ("등록외국인(KOSIS)", "kosis", "연", "SELECT MAX(PRD_DE) FROM kosis_foreigners"),
    ("타지역 통근(KOSIS 지역별고용조사)", "kosis", "반기", "SELECT MAX(PRD_DE) FROM kosis_commute"),
    ("전입전출(KOSIS)", "kosis", "월", "SELECT MAX(PRD_DE) FROM kosis_migration"),
    ("주요 유료관광지 방문객(한국문화관광연구원)", "tourism",
     "월, 약 5개월 늦게 나옴. latest는 관광지가 대부분 들어온 마지막 달이고, 그 뒤 달은 일부만 있을 수 있음",
     lambda con: tourism_latest(con)),
    ("전통시장 장날(소상공인시장진흥공단 전국전통시장표준데이터)", "markets", "연(기관 자료를 매월 초 합쳐 올림)",
     "SELECT MAX(base_date) FROM markets"),
    ("큰 공연장 공연(KOPIS)", "kopis",
     "날짜, 발권 기준. latest는 받아 온 날까지 시작한 공연 가운데 가장 늦은 시작일(예정 공연은 따로 있음)",
     "SELECT MAX(s) FROM kopis_perf WHERE s <= date('now', 'localtime')"),
]


def tourism_latest(con):
    """관광지가 대부분 들어온 마지막 달: 관광지 수가 최근 12개월 중앙값의 절반 이상인 달 중 가장 최근.
    늦게 들어오는 관광지가 많아 그냥 MAX(ym)이면 몇 곳만 들어온 달이 최신으로 잡힌다."""
    rows = con.execute("SELECT ym, COUNT(*) FROM tourism_monthly GROUP BY ym ORDER BY ym").fetchall()
    if not rows:
        return None
    recent = sorted(n for _, n in rows[-12:])
    half = recent[len(recent) // 2] / 2
    return next((ym for ym, n in reversed(rows) if n >= half), None)


def write_source_status(st):
    """자료별 최신 시점을 작은 표 source_status에 적는다(서버 도구는 이 표만 읽어 빠름).
    데이터랩처럼 큰 표는 훑는 데 오래 걸리므로 갱신 뒤 여기서 한 번만 계산한다."""
    con = sqlite3.connect(DB, timeout=60)
    rows = []
    for name, step, unit, sql in SOURCES:
        try:
            latest = sql(con) if callable(sql) else con.execute(sql).fetchone()[0]
        except Exception:
            latest = None
        s = st.get(step) or {}
        rows.append((name, unit, None if latest is None else str(latest), s.get("last_ok"), s.get("last_try"),
                     1 if s.get("last_error") else 0))
    con.execute("CREATE TABLE IF NOT EXISTS source_status(name TEXT, unit TEXT, latest TEXT, fetched_ok TEXT, "
                "tried TEXT, last_failed INT)")
    con.execute("DELETE FROM source_status")
    con.executemany("INSERT INTO source_status VALUES (?,?,?,?,?,?)", rows)
    # 0.7.0 A3: '새 자료가 들어온 날' — 최신 시점(latest)이 바뀐 받기의 시각. source_status에 칸을 더하지 않고 따로 둠
    # (옛 코드로 되돌려도 source_status INSERT가 깨지지 않게, E6). 처음엔 그때의 받기 성공 시각으로 채움.
    con.execute("CREATE TABLE IF NOT EXISTS source_arrived(name TEXT PRIMARY KEY, latest TEXT, arrived TEXT)")
    old = {n: (l, a) for n, l, a in con.execute("SELECT name, latest, arrived FROM source_arrived")}
    for name, _unit, latest, ok, _try, _fail in rows:
        if latest is None:
            continue
        prev = old.get(name)
        if prev is None or prev[0] != latest:
            con.execute("INSERT OR REPLACE INTO source_arrived VALUES (?,?,?)", (name, latest, ok or now().isoformat(timespec="seconds")))
    con.commit()
    con.close()


def manual_alert(st):
    """손으로 넣는 자료의 '다음 갱신 예상'이 지났으면 일주일에 한 번 메일(server/manual_sources.json)."""
    sys.path.insert(0, str(HERE.parent / "server"))
    import manual
    due_ = [s for s in manual.status() if s["갱신 시점 지남"]]
    last = st.get("manual_alert", {}).get("last")
    if not due_ or (last and (now() - dt.datetime.fromisoformat(last)).days < 7):
        return
    send("손으로 넣는 자료 확인할 때 됨: " + ", ".join(s["자료"] for s in due_),
         "\n".join(f"- {s['자료']}: 다음 갱신 예상 {s['다음 갱신 예상']} ({s['갱신 때']}), 출처 {s['출처']}, "
                   f"지금 자료 기준 {s['자료 기준(가장 늦은 날짜)']}" for s in due_)
         + "\n\n받아서 넣은 뒤 server/manual_sources.json의 '받은 날'·'다음 갱신'을 고칠 것. "
           "올리기 전 python pipeline/check_manual_data.py")
    st["manual_alert"] = {"last": now().isoformat(timespec="seconds")}
    save_status(st)


RUNNING = DATA / "update.running"
MINE = f"{os.uname().nodename} {os.getpid()} {dt.datetime.now(KST).isoformat(timespec='seconds')} hb\n"   # hb: 5분마다 시각을 새로 하는 표시
STALE_OLD = 3 * 3600  # 'hb'가 없는 옛 모양 표시(0.7.4 이전 서버)는 옛 기준으로만 죽음 판정


def stale_after(text):
    return STALE if text.rstrip().endswith("hb") else STALE_OLD
SKIPPED = 5          # 다른 쪽이 받는 중이라 건너뜀(0.7.5: 받기 일꾼이 끝나기를 기다렸다 다시 부름)
STALE = 1800         # 이보다 오래 시각이 안 바뀐 '받는 중' 표시는 죽은 것으로 보고 치움(받는 동안 5분마다 시각을 새로 함)


def acquire():
    """'받는 중' 표시 파일을 새로 만들어 잡는다(11-25 DB 손상 뒤).
    Azure 저장소(/home)에서는 fcntl 잠금이 서버(컨테이너) 사이에 먹지 않아, 배포 때 옛 서버·새 서버가 같은 DB에
    동시에 써서 weather_week가 깨졌음. 파일을 '없을 때만 만들기'(O_EXCL)는 둘이 동시에 해도 한쪽만 성공한다."""
    for _ in range(2):
        try:
            fd = os.open(RUNNING, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, MINE.encode())
            except OSError:
                os.close(fd)
                RUNNING.unlink(missing_ok=True)
                raise
            os.close(fd)
            return True
        except FileExistsError:
            try:
                age = dt.datetime.now().timestamp() - RUNNING.stat().st_mtime
            except FileNotFoundError:
                continue
            try:
                limit = stale_after(RUNNING.read_text())
            except OSError:
                limit = STALE_OLD
            if age < limit:
                return False
            print(f"오래된 '받는 중' 표시({int(age // 60)}분) 치움", flush=True)
            try:
                old = RUNNING.read_text()
                if time.time() - RUNNING.stat().st_mtime >= stale_after(old) and RUNNING.read_text() == old:
                    RUNNING.unlink(missing_ok=True)
            except OSError:
                pass
    return False


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    if not acquire():
        try:
            who = RUNNING.read_text().strip()
        except Exception:
            who = "?"
        print(f"다른 서버·갱신이 받는 중({who}) → 건너뜀", flush=True)
        return SKIPPED
    import threading
    stop = threading.Event()

    def beat():                       # 5분마다 표시 시각을 새로 함(긴 단계 중에도 살아 있음을 알림)
        while not stop.wait(300):
            alive()
    threading.Thread(target=beat, daemon=True).start()
    try:
        return _main()
    finally:
        stop.set()
        release()


def release():
    """내가 만든 '받는 중' 표시일 때만 지움(다른 쪽이 막 만든 표시를 지우지 않게)."""
    try:
        if RUNNING.read_text() == MINE:
            RUNNING.unlink(missing_ok=True)
    except OSError:
        pass


def alive():
    """단계마다 '받는 중' 표시의 시각을 새로 해 살아 있음을 알림(오래 걸리는 받기가 죽은 것으로 치워지지 않게)."""
    try:
        os.utime(RUNNING)
    except OSError:
        pass


def _main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    with open(LOCK, "w") as lk:
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("다른 갱신이 돌고 있음 → 건너뜀")
            return SKIPPED
        if LOG.exists() and LOG.stat().st_size > 5_000_000:      # 로그가 너무 커지면 하나만 남기고 새로
            LOG.replace(LOG.with_suffix(".log.1"))
        st, failed, ran_ok = load_status(), [], []
        if "--status" in sys.argv:
            write_source_status(st)
            print("source_status 다시 계산함")
            return 0
        with open(LOG, "a") as log:
            for name, cmd, days, timeout in STEPS:
                alive()
                if args and name not in args:
                    continue
                if name in PAUSED:
                    log.write(f"\n===== {now():%Y-%m-%d %H:%M} {name} 멈춤(PAUSE_STEPS) =====\n")
                    continue
                if not args and "--all" not in sys.argv and not due(st, name, days):
                    if name == "kosis" and due(st, name, 1) and lifepop_waiting():
                        why = "kosis 생활인구 공표일이 지나 매일 받기"
                    # KOSIS를 받은 때에만(또는 지난번에 만들다 실패했으면) — 이름을 못 이은 지역이 있어도 날마다 되풀이하지 않게
                    elif name == "region_map" and ("kosis" in ran_ok or (st.get(name) or {}).get("last_error")) and new_lifepop_region():
                        why = "region_map 생활인구를 새로 공표한 지역이 있어 바로 다시 만듦"
                    else:
                        continue
                    log.write(f"\n===== {now():%Y-%m-%d %H:%M} {why} =====\n")
                if not args and name in NIGHT_ONLY and now().hour not in NIGHT_HOURS:
                    log.write(f"\n===== {now():%Y-%m-%d %H:%M} {name} 건너뜀(새벽 정기 받기에서만) =====\n")
                    continue
                if not args and name in LATE_ONLY and now().hour < WEATHER_HOUR:
                    log.write(f"\n===== {now():%Y-%m-%d %H:%M} {name} 건너뜀(오전 {WEATHER_HOUR}시 뒤에만) =====\n")
                    continue
                s = st.setdefault(name, {})
                s["last_try"] = now().isoformat(timespec="seconds")
                err = run_step(name, cmd, timeout, log)
                if err == PARTIAL:                       # 일부만 함: 성공도 실패도 아님(다음 실행 때 다시)
                    s["last_partial"] = s["last_try"]
                    save_status(st)
                    print(name, "일부만 함(다음 실행 때 이어서)", flush=True)
                    continue
                if err:
                    log.flush()
                    s["last_error"] = f"{err}\n{tail(LOG)}"
                    failed.append(name)
                else:
                    s["last_ok"] = s["last_try"]
                    s.pop("last_error", None)
                    ran_ok.append(name)
                save_status(st)
                print(name, "실패: " + err if err else "성공", flush=True)
            # 이번에 나우캐스트 단계가 성공했으면 원자료 이상 자동 검사(운영자 메일만, check_raw.py)
            if "nowcast" in ran_ok:
                err = run_step("check_raw", ["check_raw.py"], 1800, log)
                c = st.setdefault("check_raw", {})
                c["last_try"] = now().isoformat(timespec="seconds")
                if err:
                    log.flush()
                    c["last_error"] = f"{err}\n{tail(LOG)}"
                    failed.append("check_raw")
                else:
                    c["last_ok"] = c["last_try"]
                    c.pop("last_error", None)
                save_status(st)
        try:
            write_source_status(st)
        except Exception as e:
            print("source_status 계산 실패:", e, flush=True)
        try:
            manual_alert(st)
        except Exception as e:
            print("손 자료 갱신 알림 확인 실패:", e, flush=True)
        if failed:
            send(f"자료 갱신 실패: {', '.join(failed)}",
                 "\n\n".join(f"[{n}] 마지막 성공 {(st[n].get('last_ok') or '기록 없음')[:16].replace('T', ' ')}"   # 운영(12-13): 며칠째인지 바로 보이게
                              f"\n{st[n].get('last_error', '')}" for n in failed)
                 + f"\n\n상태 파일: {STATUS}\n로그: {LOG}")
        return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
