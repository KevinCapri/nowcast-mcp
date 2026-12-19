"""서비스 보호: 요청 횟수 제한과 이용 기록.

요청 횟수 제한
- Claude·ChatGPT 같은 AI 서비스는 여러 이용자의 요청을 같은 서버(IP)에서 보낸다.
  그래서 IP별 제한은 넉넉히 두고(한 곳이 서비스를 독차지하는 것만 막음), 서비스 전체 상한으로 비용·부하를 지킨다.
- RATE_PER_MIN(기본 300): 같은 곳(하루짜리 해시)에서 1분에 보낼 수 있는 요청 수
- RATE_GLOBAL_PER_HOUR(기본 6000): 서비스 전체 1시간 요청 수
- 넘으면 HTTP 429와 '잠시 뒤 다시' 안내. 전체 상한에 처음 걸리면 운영자에게 메일 1번(시간마다)

이용 기록(usage.db, DB와 같은 폴더)
- 도구 호출마다: 시각, 도구 이름, 입력값(지역·기간 등), 결과 상태, 걸린 시간, 연결한 곳(Claude·ChatGPT·PlayMCP·사이트 등
  짧은 이름만), 세션 번호(앞 12자리). IP·접속 정보 원본은 남기지 않는다
- 세션 번호(2026-11-23): 서버는 요청마다 따로 처리(stateless)하지만, 처음 연결(initialize) 응답에 무작위 번호를 붙여 준다.
  AI가 그 번호를 다음 요청 헤더(mcp-session-id)에 들고 오면 기록에 같이 적어, 한 번 이용에서 어떤 Tool을 어떤 순서로
  불렀는지 묶어 볼 수 있다. 서버는 번호를 기억·검사하지 않으므로 재시작·배포해도 연결이 끊기지 않는다
- ChatGPT는 tools/call에 헤더 번호를 다시 보내지 않는다(2026-11-23 확인). 대신 Tool 호출 _meta["openai/session"]
  (OpenAI가 대화 안 요청을 묶으라고 주는 익명 대화 번호)을 한 번 더 뒤섞어(sha256) 앞 12자리를 세션 칸에 쓴다.
  원래 값은 남기지 않고, 사람 단위 번호(openai/subject)·위치 등 다른 _meta는 읽지 않는다
- 꼬리표 이름(임시, 2026-11-23~): Claude 등 다른 AI에도 대화 번호 같은 칸이 있는지 보려고, tools/call _meta의 칸 이름만
  (값은 빼고) usage meta 칸에 적는다. 쓸 칸을 찾으면 이 기록은 뺀다
- 운영자 화면: /admin (앱 설정 ADMIN_PW가 있을 때만 열림, 비밀번호만 넣는 로그인 화면)
- 1년 지난 기록은 지움
- 속도 측정(GitHub Actions, User-Agent에 insight-monitor)의 요청은 연결한 곳을 '측정'으로 남기고, 이용 집계에서는 뺀다

느린 요청(속도 모니터링, 2026-11-21)
- 이용자 요청(측정 제외) 가운데 SLOW_MS(기본 5000ms) 넘게 걸린 것을 usage.db의 slow 표에 따로 남긴다:
  시각, 도구, 입력값, 걸린 시간, 연결한 곳, 단계별 시간(timing.py), 서버가 막 켜졌거나 자료를 다시 읽은 직후인지(cold)
- /api/perf(web.py, MONITOR_KEY가 있을 때만)로 GitHub Actions가 받아 가서 매일 다시 잰다
- 보기: python server/guard.py [일수]   → 도구별·지역별 호출 수
"""
import collections
import datetime as dt
import hashlib
import json
import re
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
RATE_PER_MIN = int(os.environ.get("RATE_PER_MIN", 300))
RATE_GLOBAL_PER_HOUR = int(os.environ.get("RATE_GLOBAL_PER_HOUR", 6000))
KEEP_DAYS = 365
SLOW_MS = int(os.environ.get("SLOW_MS", 5000))
COLD_SEC = 300                      # 서버 시작·자료 다시 읽기 뒤 이 시간 안의 요청은 cold로 표시
MONITOR_CLIENT = "측정"
_started = time.time()
_reloaded = [_started]


def mark_reload():
    """자동 갱신 뒤 자료를 다시 읽을 때 server_http가 부른다(그 직후 느린 요청은 cold로 표시)."""
    _reloaded[0] = time.time()


class Limiter:
    def __init__(self):
        self.per = collections.defaultdict(collections.deque)
        self.glob = collections.deque()
        self.lock = threading.Lock()
        self.alerted_hour = None

    def check(self, tag):
        """허용이면 None, 막으면 이유 문자열."""
        now = time.time()
        with self.lock:
            g = self.glob
            while g and now - g[0] > 3600:
                g.popleft()
            if len(g) >= RATE_GLOBAL_PER_HOUR:
                hour = int(now // 3600)
                if self.alerted_hour != hour:
                    self.alerted_hour = hour
                    _alert(f"요청 전체 상한 도달({RATE_GLOBAL_PER_HOUR}/시간)")
                return "서비스 전체 요청이 많아 잠시 받지 않는다. 몇 분 뒤 다시 시도할 것."
            if tag:
                q = self.per[tag]
                while q and now - q[0] > 60:
                    q.popleft()
                if len(q) >= RATE_PER_MIN:
                    return "같은 곳에서 요청이 너무 많다. 1분쯤 뒤 다시 시도할 것."
                q.append(now)
                if len(self.per) > 5000:          # 오래된 칸 정리
                    for k in [k for k, v in self.per.items() if not v or now - v[-1] > 120]:
                        del self.per[k]
            g.append(now)
        return None


limiter = Limiter()


def _alert(subject):
    def run():
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
            from notify import send
            send(subject, subject)
        except Exception as e:
            print("[guard] 메일 실패", e, flush=True)
    threading.Thread(target=run, daemon=True).start()


def _db_path():
    from server import DB
    return Path(DB).with_name("usage.db")


_wlock = threading.Lock()
_old_fixed = [False]
_client_fixed = [False]


def _con():
    con = sqlite3.connect(_db_path(), timeout=30)
    con.execute("CREATE TABLE IF NOT EXISTS usage(at TEXT, tool TEXT, args TEXT, ok INT, ms INT)")
    if "client" not in [r[1] for r in con.execute("PRAGMA table_info(usage)")]:
        con.execute("ALTER TABLE usage ADD COLUMN client TEXT DEFAULT ''")
    cols = [r[1] for r in con.execute("PRAGMA table_info(usage)")]
    if "session" not in cols:
        con.execute("ALTER TABLE usage ADD COLUMN session TEXT DEFAULT ''")
    if "meta" not in cols:
        con.execute("ALTER TABLE usage ADD COLUMN meta TEXT DEFAULT ''")
    if "cant" not in cols:           # 0.6.5 ④: '할 수 없음'으로 끝난 이유(feedback.cant)
        con.execute("ALTER TABLE usage ADD COLUMN cant TEXT DEFAULT ''")
    if "auto" not in cols:           # 0.7.6: 자동 점검 표시(is_auto) — 이용 집계에서 뺌, 지난 기록도 한 번 표시
        con.execute("ALTER TABLE usage ADD COLUMN auto INT DEFAULT 0")
        for (t,) in con.execute("SELECT DISTINCT tool FROM usage").fetchall():
            if is_auto(t or ""):
                con.execute("UPDATE usage SET auto=1 WHERE tool=?", (t,))
        con.commit()
    if "ua" not in cols:             # 운영(12-13): '기타'로만 남던 호출이 누군지(PlayMCP·Glama·점검) 가리려고 UA 앞부분
        con.execute("ALTER TABLE usage ADD COLUMN ua TEXT DEFAULT ''")
    if not _old_fixed[0]:            # 운영(12-13): 0.8.0 뒤 옛 이름 호출이 자동 점검(auto=1)으로 남은 기록을 한 번 바로잡음
        _old_fixed[0] = True
        q = ",".join("?" * len(OLD_TOOLS))
        con.execute(f"UPDATE usage SET auto=0, cant=CASE WHEN ok=0 AND COALESCE(cant,'')='' THEN ? ELSE cant END "
                    f"WHERE auto=1 AND tool IN ({q})", (OLD_CANT, *sorted(OLD_TOOLS)))
        con.commit()
    if not _client_fixed[0]:         # 지난 '기타' 기록도 남아 있는 이름표로 한 번 다시 나눔(이름표가 없는 기록은 그대로)
        _client_fixed[0] = True
        for (ua,) in con.execute("SELECT DISTINCT ua FROM usage WHERE client='기타' AND COALESCE(ua,'')!=''").fetchall():
            name = client_name(ua)
            if name != "기타":
                con.execute("UPDATE usage SET client=? WHERE client='기타' AND ua=?", (name, ua))
        con.commit()
    con.execute("CREATE TABLE IF NOT EXISTS slow(at TEXT, tool TEXT, args TEXT, ms INT, client TEXT, cold INT, "
                "steps TEXT)")
    return con


CHECK_CLIENT = "점검"          # 이름표에 점검·목록 수집이라고 스스로 밝힌 프로그램(MCP 목록 사이트 등) — 이용 집계에서 빼고 따로 셈
PROGRAM_CLIENT = "프로그램"    # 프로그래밍 도구의 기본 이름표로 온 것(직접 만든 앱·AI 에이전트·자료 받기) — 이용으로 세되 이름을 나눔
TEST_CLIENT = "자체 시험"       # 이 서비스가 돌리는 답변 시험 — 측정처럼 이용 집계에서 뺌
NOT_USERS = (MONITOR_CLIENT, CHECK_CLIENT, TEST_CLIENT)
# 점검 프로그램이 이름표(User-Agent)에 쓰는 말
_CHECK = re.compile(r"bot\b|bot/|crawler|spider|probe|verif|collector|scout|scanner|catalog|mcp-index|agent2tool|toolhub")
# 앱 이름 없이 프로그래밍 도구의 기본 이름표로 온 것
_LIBS = ("python-urllib", "python-httpx", "python-requests", "go-http-client", "curl/", "wget/")


def client_name(user_agent: str) -> str:
    """요청을 보낸 AI 서비스를 짧은 이름으로(원래 문자열은 남기지 않음)."""
    u = (user_agent or "").lower()
    if "insight-monitor" in u:
        return MONITOR_CLIENT
    if "insight-answer-test" in u:
        return TEST_CLIENT
    if _CHECK.search(u):
        return CHECK_CLIENT
    if u.startswith(_LIBS):
        return PROGRAM_CLIENT
    for key, name in (("claude", "Claude"), ("anthropic", "Claude"), ("openai", "ChatGPT"), ("chatgpt", "ChatGPT"),
                      ("playmcp", "PlayMCP"), ("kakao", "PlayMCP"), ("cursor", "Cursor"), ("gemini", "Gemini"),
                      ("google", "Gemini"), ("copilot", "Copilot"), ("vscode", "VS Code")):
        if key in u:
            return name
    return "기타" if u else "알 수 없음"


_SID = re.compile(r"[0-9a-fA-F-]{8,64}")


def session_tag(raw: str) -> str:
    """요청 헤더의 세션 번호를 기록용 앞 12자리로. 번호 모양(16진수)이 아니면 빈칸."""
    raw = (raw or "").strip()
    if not _SID.fullmatch(raw):
        return ""
    return raw.replace("-", "").lower()[:12]


def meta_session(body: bytes) -> str:
    """tools/call의 _meta["openai/session"](ChatGPT 대화 번호)을 뒤섞은 앞 12자리. 없으면 빈칸."""
    try:
        j = json.loads(body or b"null")
    except Exception:
        return ""
    for it in (j if isinstance(j, list) else [j]):
        if isinstance(it, dict) and it.get("method") == "tools/call":
            v = ((it.get("params") or {}).get("_meta") or {}).get("openai/session")
            if isinstance(v, str) and v:
                return "o" + hashlib.sha256(v.encode()).hexdigest()[:11]
    return ""


def meta_keys(body: bytes) -> str:
    """tools/call _meta의 칸 이름만(값 없이) 쉼표로. 임시 진단용."""
    try:
        j = json.loads(body or b"null")
    except Exception:
        return ""
    keys = set()
    for it in (j if isinstance(j, list) else [j]):
        if isinstance(it, dict) and it.get("method") == "tools/call":
            m = (it.get("params") or {}).get("_meta")
            if isinstance(m, dict):
                keys.update(str(k)[:40] for k in m)
    return ",".join(sorted(keys))[:300]


def is_initialize(body: bytes) -> bool:
    """요청 본문이 처음 연결(initialize)인지."""
    try:
        j = json.loads(body or b"null")
    except Exception:
        return False
    return any(isinstance(it, dict) and it.get("method") == "initialize" for it in (j if isinstance(j, list) else [j]))


def tool_calls(body: bytes):
    """요청 본문에서 tools/call의 (도구 이름, 입력값)을 꺼낸다."""
    try:
        j = json.loads(body or b"null")
    except Exception:
        return []
    out = []
    for it in (j if isinstance(j, list) else [j]):
        if isinstance(it, dict) and it.get("method") == "tools/call":
            p = it.get("params") or {}
            args = p.get("arguments") or {}
            if p.get("name") == "report_issue":           # 의견 본문은 이용 기록에 남기지 않음(feedback.db에만)
                args = {k: v for k, v in args.items() if k != "message"}
            out.append((str(p.get("name", ""))[:60], json.dumps(args, ensure_ascii=False)[:500]))
    return out


# 0.8.0에서 없어진 옛 Tool 이름 여덟. 도구 목록을 새로 받지 않은 연결이
# 부르면 MCP 기본 오류('Unknown tool')로 끝나는데, 이건 자동 점검이 아니라 실제 이용자가 실패한 것이라 이용 집계에
# 넣고 '못 한 응답'의 이유로 따로 셈(운영, 결과 그대로).
OLD_TOOLS = frozenset({"analyze_region_week", "get_datalab_daily", "compare_same_week", "estimate_life_pop",
                       "get_region_calendar", "forecast_festival", "find_unusual_regions", "get_movement"})
OLD_CANT = "옛 Tool 이름(도구 목록 새로 고침 전)"


def is_auto(tool: str) -> int:
    """자동 점검으로 보는 호출(0.7.6): 이름이 '__'로 시작하는 연결 검사(__verifymcp_auth_probe… 등)와
    이 서비스에 없는 Tool 이름(아무 글자 시험). 사이트 조회(web:)는 아님. 같은 시각에 Tool 여럿을 부르는 것은
    AI가 질문 하나에 여럿을 한꺼번에 부르는 평소 모습이기도 해서 여기서 가르지 않는다."""
    if tool.startswith("web:"):
        return 0
    if tool.startswith("__"):
        return 1
    if tool in OLD_TOOLS:
        return 0
    try:
        from server import TOOLS
    except Exception:
        return 0
    return int(tool not in TOOLS)


UA_KEEP = 60


def ua_part(user_agent: str, client: str) -> str:
    """이용 기록에 남길 User-Agent 앞부분(운영 12-13): 이름을 못 붙인 '기타'와 '점검'·'프로그램'만 앞 UA_KEEP자. 이름을 아는 곳은 남기지 않음."""
    return (user_agent or "").strip()[:UA_KEEP] if client in ("기타", CHECK_CLIENT, PROGRAM_CLIENT) else ""


def record(calls, ok, ms, client="", steps=None, session="", meta="", ua=""):
    if not calls:
        return
    cold = int(time.time() - _reloaded[0] < COLD_SEC + ms / 1000)
    slow = ms >= SLOW_MS and client not in (MONITOR_CLIENT, TEST_CLIENT)
    cant = str((steps or {}).get("cant", ""))[:40]

    def run():
        try:
            with _wlock:
                con = _con()
                now = dt.datetime.now(KST)
                at = now.isoformat(timespec="seconds")
                con.executemany("INSERT INTO usage(at, tool, args, ok, ms, client, session, meta, cant, auto, ua) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                [(at, t, a, int(ok), int(ms),
                                  client or ("사이트" if t.startswith("web:") else ""), session, meta,
                                  OLD_CANT if (t in OLD_TOOLS and not ok and not cant) else cant, is_auto(t), ua)
                                 for t, a in calls])
                if slow:
                    con.executemany("INSERT INTO slow(at, tool, args, ms, client, cold, steps) VALUES (?,?,?,?,?,?,?)",
                                    [(at, t, a, int(ms), client, cold,
                                      json.dumps((steps or {}).get("steps", []), ensure_ascii=False)) for t, a in calls])
                if now.minute == 0:     # 가끔 오래된 기록 정리
                    old = (now - dt.timedelta(days=KEEP_DAYS)).isoformat()
                    con.execute("DELETE FROM usage WHERE at < ?", (old,))
                    con.execute("DELETE FROM slow WHERE at < ?", (old,))
                con.commit()
                con.close()
        except Exception as e:
            print("[guard] 기록 실패", e, flush=True)
    threading.Thread(target=run, daemon=True).start()


def perf(since_slow, since_monitor):
    """/api/perf용: 느린 이용자 요청과 측정 요청 기록."""
    con = _con()
    try:
        slow = [dict(zip(("at", "tool", "args", "ms", "client", "cold", "steps"), r)) for r in con.execute(
            "SELECT at, tool, args, ms, client, cold, steps FROM slow WHERE at>=? ORDER BY at", (since_slow,))]
        for r in slow:
            r["steps"] = json.loads(r["steps"] or "[]")
        mon = [dict(zip(("at", "tool", "args", "ok", "ms"), r)) for r in con.execute(
            "SELECT at, tool, args, ok, ms FROM usage WHERE client=? AND at>=? ORDER BY at",
            (MONITOR_CLIENT, since_monitor))]
        return {"slow_ms": SLOW_MS, "slow": slow, "monitor": mon}
    finally:
        con.close()


# 2026-11-30: 날짜별 이용 수(아침 브리핑용, 대충 규모를 보는 값). 세션 번호가 있으면 번호로 세고, 없으면 같은 곳(연결한 곳)
# 안에서 시간순으로 짐작한다 — 앞 호출과 SESSION_GAP_MIN분 넘게 비면 새 이용, 덜 비었어도 묻는 지역이 앞과 다르고
# SESSION_SWITCH_MIN분 넘게 비었으면 새 이용. 기준값은 번호 있는 기록으로 나중에 맞춤(시작값)
SESSION_GAP_MIN = 30
SESSION_SWITCH_MIN = 5


def _region(args: str) -> str:
    try:
        a = json.loads(args or "{}")
    except Exception:
        return ""
    if not isinstance(a, dict):
        return ""
    return " ".join(str(a.get(k, "")) for k in ("sido", "sigungu") if a.get(k)).strip()


def _keyed(rows):
    """rows = (at, client, session, args, ...) 시각순 → (row, 이용 번호). 번호 있으면 번호, 없으면 같은 곳 안에서 시간·지역으로 짐작."""
    last = {}          # client → (시각, 지역, 짐작 번호) — 번호 없는 호출끼리만
    seq = collections.Counter()
    for row in rows:
        at, client, session, args = row[:4]
        if session:
            yield row, "s" + session
            continue
        t = dt.datetime.fromisoformat(at)
        rg = _region(args)
        prev = last.get(client)
        new = prev is None
        if prev:
            gap = (t - prev[0]).total_seconds() / 60
            new = gap > SESSION_GAP_MIN or (gap > SESSION_SWITCH_MIN and rg and prev[1] and rg != prev[1])
        if new:
            seq[client] += 1
        n = seq[client]
        last[client] = (t, rg or (prev[1] if prev else ""), n)
        yield row, f"g{n}"


def daily_usage(rows):
    """rows = (at, client, session, args) 시각순. → [{date, client, calls, sessions}] (날짜는 한국 시간 at 앞 10자리)."""
    calls = collections.Counter()
    keys = collections.defaultdict(set)
    for (at, client, *_), k in _keyed(rows):
        day = at[:10]
        calls[(day, client)] += 1
        keys[(day, client)].add(k)
    return [{"date": d, "client": c, "calls": calls[(d, c)], "sessions": len(keys[(d, c)])}
            for d, c in sorted(calls, key=lambda k: (k[0], -calls[k]))]


SCAN_SEC, SCAN_TOOLS = 20, 3     # 자동 점검으로 짐작하는 이용: 20초 안에 Tool 셋 이상, 입력이 모두 비어 있음


def session_list(rows):
    """운영(12-13): rows = (at, client, session, args, tool) 시각순 → 이용마다 [{client, start, end, calls, tools, scan}].
    시작·끝 시각이 있어 운영 쪽 시험 시간대를 빼고 셀 수 있음. scan = 자동 점검으로 짐작(빈 입력으로 Tool 여럿을 훑음)."""
    g = {}
    for (at, client, session, args, tool), k in _keyed(rows):
        x = g.setdefault((client, k), {"client": client, "start": at, "end": at, "calls": 0, "tools": [], "empty": True})
        x["end"] = at; x["calls"] += 1
        if tool not in x["tools"]:
            x["tools"].append(tool)
        if (args or "{}").strip() not in ("{}", ""):
            x["empty"] = False
    out = []
    for x in sorted(g.values(), key=lambda v: v["start"]):
        sec = (dt.datetime.fromisoformat(x["end"]) - dt.datetime.fromisoformat(x["start"])).total_seconds()
        x["scan"] = bool(x.pop("empty") and len(x["tools"]) >= SCAN_TOOLS and sec <= SCAN_SEC)
        out.append(x)
    return out


def usage_summary(since):
    """/api/perf용(2026-11-21): 이용 집계 요약 — MCP 도구별 콜·실패·평균 ms와 연결한 곳별 콜·실패.
    이용자가 아닌 것(NOT_USERS: 측정·점검·자체 시험)과 사이트 조회(web:)는 뺀다.
    점검은 'checkers'에 날짜·이름표 첫 낱말마다 콜·실패로 따로 준다. 지역·입력값·의견은 담지 않는다(관리 화면에만)."""
    con = _con()
    try:
        cond = "at>=? AND COALESCE(client,'') NOT IN (?,?,?) AND tool NOT LIKE 'web:%' AND COALESCE(auto,0)=0"   # 0.7.6: 자동 점검 뺌
        tools = [dict(zip(("tool", "calls", "fail", "avg_ms"), r)) for r in con.execute(
            f"SELECT tool, COUNT(*), COUNT(*)-SUM(ok), CAST(AVG(ms) AS INT) FROM usage WHERE {cond} "
            "GROUP BY tool ORDER BY 2 DESC", (since, *NOT_USERS))]
        clients = [dict(zip(("client", "calls", "fail"), r)) for r in con.execute(
            f"SELECT COALESCE(NULLIF(client,''),'기록 전'), COUNT(*), COUNT(*)-SUM(ok) FROM usage WHERE {cond} "
            "GROUP BY 1 ORDER BY 2 DESC", (since, *NOT_USERS))]
        # 0.6.5 ④: 못 한 응답(최근 7일) — 이유별 횟수와 지역(입력값의 sido·sigungu만). 같은 이유 3번 넘으면 B.Box로(예약 작업)
        since7 = max(since, (dt.datetime.now(KST) - dt.timedelta(days=7)).isoformat())
        cant = {}
        for reason, tool, args in con.execute(
                f"SELECT cant, tool, args FROM usage WHERE {cond} AND COALESCE(cant,'')!=''", (since7, *NOT_USERS)):
            c = cant.setdefault(reason, {"reason": reason, "calls": 0, "tools": {}, "regions": {}})
            c["calls"] += 1
            c["tools"][tool] = c["tools"].get(tool, 0) + 1
            try:
                a = json.loads(args or "{}")
                rg = " ".join(x for x in (a.get("sido", ""), a.get("sigungu", "")) if x)
            except Exception:
                rg = ""
            if rg:
                c["regions"][rg] = c["regions"].get(rg, 0) + 1
        # 0.7.0: 아침 브리핑용 지난 24시간(11-26) — 이용 건수와 이용 수(세션 번호가 있는 것만 셈, 없으면 0)
        since24 = (dt.datetime.now(KST) - dt.timedelta(hours=24)).isoformat()
        c24, s24 = con.execute(f"SELECT COUNT(*), COUNT(DISTINCT NULLIF(session,'')) FROM usage WHERE {cond}",
                               (since24, *NOT_USERS)).fetchone()
        daily = daily_usage(con.execute(f"SELECT at, COALESCE(NULLIF(client,''),'기록 전'), COALESCE(session,''), "
                                        f"COALESCE(args,'') FROM usage WHERE {cond} ORDER BY at",
                                        (since, *NOT_USERS)).fetchall())
        # 0.7.6: 뺀 자동 점검(날짜별·연결한 곳별 콜) — 브리핑 특이사항 '자동 점검 ○번'용
        auto = [dict(zip(("date", "client", "calls"), r)) for r in con.execute(
            "SELECT substr(at,1,10), COALESCE(NULLIF(client,''),'기록 전'), COUNT(*) FROM usage "
            "WHERE at>=? AND COALESCE(auto,0)=1 GROUP BY 1, 2 ORDER BY 1", (since,))]
        chk = collections.Counter(); bad = collections.Counter()
        for at, ua, ok in con.execute("SELECT at, COALESCE(ua,''), ok FROM usage WHERE at>=? AND client=?", (since, CHECK_CLIENT)):
            k = (at[:10], (ua.split() or ["이름표 없음"])[0])
            chk[k] += 1; bad[k] += not ok
        checkers = [{"date": d, "name": n, "calls": chk[(d, n)], "fail": bad[(d, n)]} for d, n in sorted(chk)]
        sessions = session_list(con.execute(f"SELECT at, COALESCE(NULLIF(client,''),'기록 전'), COALESCE(session,''), "
                                            f"COALESCE(args,''), tool FROM usage WHERE {cond} ORDER BY at",
                                            (since7, *NOT_USERS)).fetchall())
        return {"since": since, "tools": tools, "clients": clients, "auto": auto, "checkers": checkers,
                "sessions_since": since7, "sessions": sessions,
                "cant_since": since7, "cant": sorted(cant.values(), key=lambda x: -x["calls"]),
                "last24": {"since": since24, "calls": c24, "sessions": s24},
                "daily_rule": {"gap_min": SESSION_GAP_MIN, "switch_min": SESSION_SWITCH_MIN}, "daily": daily}
    finally:
        con.close()


if __name__ == "__main__":      # 운영자용 요약
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    con = _con()
    since = (dt.datetime.now(KST) - dt.timedelta(days=days)).isoformat()
    print(f"최근 {days}일 도구별 호출(성공/전체, 평균 ms)")
    for row in con.execute("SELECT tool, SUM(ok), COUNT(*), CAST(AVG(ms) AS INT) FROM usage WHERE at>=? AND client NOT IN (?,?,?) "
                           "GROUP BY tool ORDER BY 3 DESC", (since, *NOT_USERS)):
        print(" ", *row)
    print("많이 물은 입력값 상위 15")
    for row in con.execute("SELECT args, COUNT(*) FROM usage WHERE at>=? AND client NOT IN (?,?,?) GROUP BY args ORDER BY 2 DESC "
                           "LIMIT 15", (since, *NOT_USERS)):
        print(" ", row[1], row[0][:150])
