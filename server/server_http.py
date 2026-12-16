"""server.py의 도구를 인터넷 주소(streamable HTTP, 경로 /mcp)로 띄운다.
안내 페이지(/)와 조회 화면용 주소(/api/...)는 web.py가 맡는다.

포트는 환경변수 PORT(Azure App Service가 넣어 줌)를 쓰고, 없으면 8000.
응답은 SSE 대신 JSON으로 돌려줌(프록시를 거치는 클라이언트와의 호환을 위해).
REQUEST_LOG=1(기본)이면 요청·응답 요약을 로그에 남긴다(연결 문제 진단용, 개인정보 없음).
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import uvicorn

from server import mcp
import server  # noqa: E402  (장날 자료 다시 읽기)
import feedback
import guard
import mart
import timing
import web

# 운영 12-15: 도구 결과는 JSON-RPC 안의 문자열이라 따옴표가 \\"로 바뀐다. 그래서 응답 앞쪽에서 '"error"'만 찾던
# 예전 판정은 {"error": …} 결과(길이 초과·지역 못 찾음 등)를 성공으로 셌다. 결과 글 첫 칸이 error인지 본다.
_ESC = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_ERR_TEXT = re.compile(r'^\s*\{\s*"error"\s*:\s*"((?:[^"\\]|\\.){0,240})')


def _first_text(body, limit=600):
    """응답에서 첫 'text' 문자열 값을 앞에서부터 limit자까지 풀어 돌려준다(뒤가 잘린 응답이어도 됨)."""
    s = (body or b"").decode("utf-8", "ignore")
    m = re.search(r'"text"\s*:\s*"', s)
    if not m:
        return ""
    q = m.end() - 1
    out, i = [], q + 1
    while i < len(s) and len(out) < limit:
        c = s[i]
        if c == '"':
            break
        if c == "\\" and i + 1 < len(s):
            e = s[i + 1]
            if e == "u" and i + 5 < len(s):
                try:
                    out.append(chr(int(s[i + 2:i + 6], 16)))
                except ValueError:
                    pass
                i += 6
                continue
            out.append(_ESC.get(e, e))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def error_reason(body):
    """응답에서 도구 결과가 오류(첫 칸이 error)면 '오류 결과: …'(앞 30자 남짓), 아니면 ''."""
    m = _ERR_TEXT.search(_first_text(body))
    if not m:
        return ""
    try:
        msg = json.loads('"' + m.group(1) + '"')
    except Exception:  # noqa: BLE001
        msg = m.group(1)
    msg = re.sub(r"\s+", " ", msg).strip()
    return ("오류 결과: " + msg)[:40]


PORT = int(os.environ.get("PORT", 8000))
REQUEST_LOG = os.environ.get("REQUEST_LOG", "1") == "1"
# 세션 방식: 기본은 요청마다 독립 처리(stateless). MCP_STATELESS=0이면 세션 ID를 주는 방식
# (2026-11-14 세션 방식으로 바꿔도 커넥터 추가 실패가 같아서 원래대로 되돌림)
STATELESS = os.environ.get("MCP_STATELESS", "1") == "1"
# 자동 갱신: Azure에서는 기본으로 켬(AUTO_UPDATE=0이면 끔). 매일 UPDATE_HOUR시(한국 시간)에 pipeline/update.py 실행
# — 0.7.5부터 받기 일꾼(server/worker.py)이 따로 된 프로세스로 함
# Azure '항상 설정(Always On)'이 꺼져 있으면 요청이 없을 때 서버가 잠들어 갱신도 멈춘다
AUTO_UPDATE = os.environ.get("AUTO_UPDATE", "1" if os.environ.get("WEBSITE_SITE_NAME") else "0") == "1"
KST = dt.timezone(dt.timedelta(hours=9))


WORKER = Path(__file__).resolve().parent / "worker.py"
SIGNAL = Path(os.environ.get("UPDATE_SIGNAL", "/tmp/nowcast_update_done"))


def _after_update():
    """받기가 끝난 뒤 답하는 프로세스가 할 일(전과 같음)."""
    web.warm()                     # 새 자료로 지역·주차 목록 다시 만들기
    try:
        server.reload_markets()    # 새 장날 자료(markets 표)
    except Exception as e:
        print("[update] 장날 자료 다시 읽기 실패", repr(e), flush=True)
    guard.mark_reload()            # 이 직후 느린 요청은 cold로 표시(속도 모니터링)


BUILD_BUSY = Path("/tmp/nowcast_build_busy")


def _worker_loop():
    """0.7.5: 받기는 따로 된 일꾼(worker.py)이 한다. 일꾼을 띄우고, 받기가 끝났다는 신호를 보면 _after_update.
    일꾼이 멈추면 다시 띄운다 — 다른 일꾼이 이미 돌아 잠금 때문에 끝난 경우(코드 3)는 띄우지 않고,
    15분 안에 죽기를 세 번 되풀이하면 운영 메일 한 번 + 다시 띄우는 간격을 10분으로."""
    seen = SIGNAL.stat().st_mtime if SIGNAL.exists() else 0
    svc = mart.ident()                                 # 0.7.6: 새 service.db가 끼워지면 목록·메모리를 그 파일로 다시
    proc, keep, started, quick, mailed, busy, hold = None, True, 0.0, 0, False, False, 0.0

    def _mail(subject, body):
        try:
            pp = str(WORKER.parents[1] / "pipeline")
            if pp not in sys.path:
                sys.path.append(pp)                    # 앞에 넣으면 같은 이름 모듈이 서비스 모듈을 가릴 수 있음
            from notify import send
            send(subject, body)
        except Exception as e:
            print("[update] 메일 실패", repr(e), flush=True)
    while True:
        try:
            if keep and (proc is None or proc.poll() is not None) and time.time() >= hold:
                if proc is not None:
                    if proc.returncode == 3:           # worker.LOCKED_EXIT
                        print("[update] 다른 받기 일꾼이 돌고 있음 → 이 프로세스는 띄우지 않음", flush=True)
                        _mail("받기 일꾼을 띄우지 않음", "같은 컨테이너에 다른 받기 일꾼이 돌고 있어 이 서버 프로세스는 받기 일꾼을 띄우지 않음. "
                              "보통은 생기지 않는 일 — 서버 로그 확인.")
                        keep = False
                    else:
                        print(f"[update] 받기 일꾼 멈춤(코드 {proc.returncode}) → 다시 띄움", flush=True)
                        quick = quick + 1 if started and time.time() - started < 900 else 0
                        started = 0.0                  # 같은 멈춤을 두 번 세지 않게
                        if quick >= 3 and not mailed:
                            mailed = True
                            _mail("받기 일꾼이 거듭 멈춤", f"켜진 지 15분 안에 {quick}번 멈춤(마지막 코드 {proc.returncode}). "
                                  "자료 받기가 돌지 않고 있음 — 서버 로그 확인.")
                        if quick >= 3:
                            hold = time.time() + 600       # 10분 뒤에 다시(감시는 계속 돎)
                if keep and time.time() >= hold:
                    proc = subprocess.Popen([sys.executable, str(WORKER)], cwd=WORKER.parents[1])
                    started = time.time()
            if proc is not None and proc.poll() is None and time.time() - started > 900:
                mailed, quick = False, 0                   # 15분 넘게 살면 회복으로 봄
            m = SIGNAL.stat().st_mtime if SIGNAL.exists() else 0
            if m > seen:
                seen = m
                print("[update] 받기 끝 신호 → 목록 다시 계산", flush=True)
                _after_update()
            now_svc = mart.ident()
            if now_svc != svc:
                svc = now_svc
                print(f"[update] service.db {'바꿔 끼움' if now_svc else '못 씀'} → 목록 다시", flush=True)
                _after_update()
            b = BUILD_BUSY.exists()
            if b != busy:
                busy = b
                print(f"[update] service.db 만들기 {'시작' if b else '끝'}", flush=True)
                if b:
                    guard.mark_reload()                # 만드는 동안의 느린 요청을 가릴 수 있게
        except Exception as e:                         # 감시가 멈추면 목록이 다시 계산되지 않으니 계속 돈다
            print("[update] 받기 감시 오류", repr(e), flush=True)
        time.sleep(30 if (proc is not None and proc.poll() is None) else 60)


def _summary(body: bytes) -> str:
    try:
        j = json.loads(body or b"null")
    except Exception:
        return f"body={body[:120]!r}"
    items = j if isinstance(j, list) else [j]
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        p = it.get("params") or {}
        extra = ""
        if it.get("method") == "initialize":
            extra = f" proto={p.get('protocolVersion')} client={(p.get('clientInfo') or {}).get('name')}"
        out.append(f"{it.get('method', 'response')}{extra}")
    return ",".join(out)


def _db_ok():
    """DB가 열리고 나우캐스트 표가 있으면 정상."""
    try:
        from server import db
        db.execute("SELECT 1 FROM moves LIMIT 1").fetchone()
        return True
    except Exception:
        return False


class RequestLog:
    """요청 본문에서 JSON-RPC 메서드 이름만 기록하고 그대로 넘긴다."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/health":   # Azure 상태 검사용
            ok = _db_ok()
            await send({"type": "http.response.start", "status": 200 if ok else 503,
                        "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
            await send({"type": "http.response.body", "body": b"ok" if ok else b"db error"})
            return
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        hd = {k.decode().lower(): v.decode(errors="replace") for k, v in scope.get("headers", [])}
        ip = (hd.get("x-client-ip") or hd.get("x-forwarded-for", "").split(",")[0]
              or (scope.get("client") or ("",))[0]).split(":")[0].strip()
        tag = feedback.tag_for(ip)          # IP를 알아볼 수 없게 바꾼 값(하루짜리)
        feedback.client_tag.set(tag)

        # 요청 횟수 제한(guard.py)
        why = guard.limiter.check(tag)
        if why:
            body = json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": why}},
                              ensure_ascii=False).encode()
            await send({"type": "http.response.start", "status": 429,
                        "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"retry-after", b"60")]})
            await send({"type": "http.response.body", "body": body})
            return

        if web.handles(scope["path"]):     # 안내 페이지·조회 화면(/, /api/...)
            return await web.app(scope, receive, send)

        chunks, more = [], True
        while more:
            m = await receive()
            chunks.append(m)
            more = m["type"] == "http.request" and m.get("more_body", False)
        body = b"".join(c.get("body", b"") for c in chunks)
        calls = guard.tool_calls(body)
        # 세션 번호(guard.py 설명): 처음 연결이면 새 번호를 응답 헤더로 주고, 아니면 들고 온 번호를 기록에 씀
        new_sid = uuid.uuid4().hex if guard.is_initialize(body) and not hd.get("mcp-session-id") else ""
        session = guard.session_tag(new_sid or hd.get("mcp-session-id", "")) or guard.meta_session(body)
        it = iter(chunks)

        async def replay():
            try:
                return next(it)
            except StopIteration:
                return await receive()

        status, resp = [0], [b""]

        async def capture(m):
            if m["type"] == "http.response.start":
                status[0] = m["status"]
                hs = list(m.get("headers") or [])
                if new_sid and m["status"] == 200 and not any(k.lower() == b"mcp-session-id" for k, _ in hs):
                    hs.append((b"mcp-session-id", new_sid.encode()))
                    m = {**m, "headers": hs}
            elif m["type"] == "http.response.body" and len(resp[0]) < 4000:
                resp[0] += m.get("body", b"")
            await send(m)

        if calls:                          # 도구 요청마다 단계별 시간(timing.py)
            timing.start(calls[0][0], args=calls[0][1])
        t0 = time.time()
        try:
            await self.app(scope, replay, capture)
        finally:
            err = error_reason(resp[0]) if calls else ""
            ok = status[0] == 200 and b'"isError":true' not in resp[0] and b'"error"' not in resp[0][:200] and not err
            rec = timing.end() if calls else None
            if err and rec is not None and not rec.get("cant"):
                rec["cant"] = err
            cl = guard.client_name(hd.get("user-agent", ""))
            guard.record(calls, ok, (time.time() - t0) * 1000, cl, rec,
                         session=session, meta=guard.meta_keys(body), ua=guard.ua_part(hd.get("user-agent", ""), cl))
            if REQUEST_LOG:
                print(f"[req] {scope['method']} {scope['path']} ua={hd.get('user-agent', '')[:60]!r} sid={session[:4] or '-'} {_summary(body)} "
                      f"-> {status[0]} {resp[0][:300]!r}", flush=True)


def build_app():
    kwargs = dict(stateless_http=STATELESS, json_response=True, host="0.0.0.0")
    try:  # mcp 2.x
        from mcp.server.transport_security import TransportSecuritySettings
        kwargs["transport_security"] = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    except ImportError:
        pass
    return mcp.streamable_http_app(**kwargs)


if __name__ == "__main__":
    if AUTO_UPDATE:
        threading.Thread(target=_worker_loop, daemon=True).start()
    web.warm()                         # 지역 목록을 첫 방문 전에 미리 만들어 둠(처음엔 40초 넘게 걸림)
    uvicorn.run(RequestLog(build_app()), host="0.0.0.0", port=PORT, log_level="info", lifespan="on")
