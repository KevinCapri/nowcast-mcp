"""운영자 화면(/admin): 이용 현황과 들어온 의견을 한 화면에서 본다.

- 앱 설정 ADMIN_PW가 없으면 이 주소는 없는 것처럼(404) 답한다
- 비밀번호(ADMIN_PW) 하나만 넣는 로그인 화면. 로그인은 30일 유지(화면을 열 때마다 30일 뒤로 연장), 브라우저를 닫아도 유지, 로그아웃 버튼으로 바로 끝냄
- 검색엔진에 잡히지 않게 noindex. 사이트 어디에도 링크를 두지 않는다
- 보여 주는 것: 기간별 콜 수(MCP 도구 / 사이트 조회), 도구별·연결한 곳별 콜 수와 실패, 많이 물은 지역,
  최근 호출, 들어온 의견. 이름·IP는 원래 남기지 않으므로 보여 줄 것도 없다
"""
import datetime as dt
import hashlib
import hmac
import html
import json
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import parse_qs

from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse

import feedback
import guard

KST = dt.timezone(dt.timedelta(hours=9))
TOOL_KO = {
    "analyze_region_week": "한 주 판정", "find_unusual_regions": "튄 지역 찾기", "get_movement": "이동량 조회",
    "get_datalab_daily": "날짜별 방문자",
    "estimate_life_pop": "생활인구 추정", "forecast_festival": "축제 예측", "get_region_calendar": "지역 일정", "get_bloom_foliage": "벚꽃·단풍", "compare_same_week": "작년 같은 주", "get_metadata": "서비스 안내",
    "check_festival_visitors": "축제 때 방문", "analyze_period": "한 기간 분석", "get_trend": "흐름 보기",
    "compare_past_years": "작년·해마다 비교", "rank_regions": "지역 순위", "find_peak_periods": "몰린 때 찾기",
    "get_events": "그때 있었던 일", "forecast_period": "앞날 참고", "get_national_breakdown": "전국 나눠 보기",
    "get_population": "인구 보기", "compare_regions": "지역 비교", "describe_region": "지역 평소 모습",
    "list_regions": "지역 이름 찾기", "get_data_status": "자료 현황", "report_issue": "문제 신고",
    "web:view": "사이트 지역 조회", "web:fest": "사이트 축제 조회", "web:feedback": "사이트 의견 보내기",
}


# PlayMCP 개발자 콘솔 숫자(적용·누적 사용자 수) — 콘솔은 로그인해야 보여서 서버가 못 가져옴.
# 운영자가 콘솔을 볼 때마다 한 줄씩 넣는 CSV(머리줄 date,applied,cumulative / date는 YYYY-MM-DD, 하루 여러 줄이면 마지막 줄)
PLAYMCP_CSV = (Path("/home/data") if os.environ.get("WEBSITE_SITE_NAME") else Path(__file__).resolve().parent.parent / "data") / "playmcp_users.csv"

COOKIE = "nc_admin"
KEEP_DAYS = 30         # 로그인 유지 기간 — 화면을 열 때마다 이만큼 뒤로 미룸
KEEP_SEC = KEEP_DAYS * 24 * 3600


def _sign(exp: str) -> str:
    return hmac.new(os.environ.get("ADMIN_PW", "").encode(), f"admin|{exp}".encode(), hashlib.sha256).hexdigest()


def _authorized(request: Request) -> bool:
    """로그인 쿠키(만료 시각 + 비밀번호로 만든 서명)가 맞는지. 화면을 열 때마다 만료를 30일 뒤로 미룬다.
    비밀번호를 바꾸면 기존 로그인은 모두 풀린다. 쿠키에 만료 날짜가 있어 브라우저를 닫아도 유지된다."""
    v = request.cookies.get(COOKIE, "")
    exp, _, sig = v.partition(".")
    if not exp.isdigit() or int(exp) < int(time.time()):
        return False
    return hmac.compare_digest(sig, _sign(exp))


def _cookie(r, exp):
    r.set_cookie(COOKIE, f"{exp}.{_sign(exp)}", max_age=KEEP_SEC, httponly=True, secure=True, samesite="strict", path="/admin")


def _login_page(msg=""):
    m = f'<p class="err">{_e(msg)}</p>' if msg else ""
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="robots" content="noindex, nofollow"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/favicon.ico?v=1205" sizes="any"><link rel="apple-touch-icon" href="/apple-touch-icon.png?v=1205">
<title>로그인</title><style>
body{{font-family:Pretendard,'Noto Sans KR',system-ui,sans-serif;background:#f5f6f8;color:#1f2937;margin:0}}
form{{max-width:320px;margin:18vh auto;background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:24px}}
input{{width:100%;box-sizing:border-box;height:42px;border:1px solid #d1d5db;border-radius:8px;padding:0 12px;font:inherit}}
button{{margin-top:12px;width:100%;height:42px;border:0;border-radius:8px;background:#1e3a8a;color:#fff;font:inherit;cursor:pointer}}
.err{{color:#c2410c;font-size:14px;margin:10px 0 0}}
</style></head><body><form method="post" action="/admin">
<input type="password" name="pw" autocomplete="current-password" autofocus required>
<button type="submit"></button>{m}</form></body></html>"""


def _e(x):
    return html.escape(str(x if x is not None else ""))


def _region(args):
    try:
        a = json.loads(args or "{}")
    except Exception:
        return ""
    sd, sg = a.get("sido", ""), a.get("sigungu") or a.get("item", "")
    return (sd + " " + sg).strip() if (sd or sg) else ""


def _bars(rows, width=170):
    """[(이름, 값, 실패)] → 가로 막대 표."""
    if not rows:
        return '<p class="none">기록 없음</p>'
    mx = max(v for _, v, _ in rows) or 1
    out = ['<table class="bars">']
    for name, v, bad in rows:
        w = max(2, int(width * v / mx))
        b = f' <span class="bad">실패 {bad}</span>' if bad else ""
        out.append(f'<tr><td class="k">{_e(name)}</td><td><i style="width:{w}px"></i> {v:,}{b}</td></tr>')
    out.append("</table>")
    return "".join(out)


def _playmcp_rows():
    """playmcp_users.csv → [(날짜, 적용, 누적)] 날짜순, 하루 하나(그날 마지막 줄). 파일이 없거나 깨진 줄은 건너뜀."""
    out = {}
    try:
        lines = PLAYMCP_CSV.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for ln in lines[1:]:
        p = [x.strip() for x in ln.split(",")]
        if len(p) < 3:
            continue
        try:
            out[dt.date.fromisoformat(p[0])] = (int(p[1]), int(p[2]))
        except ValueError:
            continue
    return [(d, a, c) for d, (a, c) in sorted(out.items())]


# 그래프를 누르면 그날 수치를 그래프 위 한 줄로(태블릿·휴대폰은 마우스를 올릴 수 없음). 처음엔 가장 최근 날을 보여 준다.
# 고른 뒤 옮기기(12-21 Kevin): 폰·탭은 그래프 위에서 손가락을 댄 채 좌우로 밀면 손가락 아래 날로, PC는 그래프를 누른 뒤 ← →.
TAP_JS = """<script>
document.querySelectorAll('.tap').forEach(function (card) {
  var line = card.querySelector('.say'), items = Array.prototype.slice.call(card.querySelectorAll('[data-say]'));
  if (!line || !items.length) return;
  var cur = items.length - 1, box = items[0].parentNode, dragging = false;
  function pick(i) {
    cur = Math.max(0, Math.min(items.length - 1, i));
    items.forEach(function (x, j) { x.classList.toggle('on', j === cur); });
    line.textContent = items[cur].getAttribute('data-say');
  }
  function at(x) {
    var best = cur, gap = Infinity;
    items.forEach(function (el, j) {
      var r = el.getBoundingClientRect();
      if (!r.width) return;
      var d = Math.abs((r.left + r.right) / 2 - x);
      if (d < gap) { gap = d; best = j; }
    });
    return best;
  }
  card.setAttribute('tabindex', '0');
  box.style.touchAction = 'pan-y';
  box.addEventListener('pointerdown', function (e) {
    dragging = true; pick(at(e.clientX));
    try { box.setPointerCapture(e.pointerId); } catch (err) {}
  });
  box.addEventListener('pointermove', function (e) { if (dragging) pick(at(e.clientX)); });
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(function (t) {
    box.addEventListener(t, function () { dragging = false; });
  });
  card.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowLeft') { pick(cur - 1); e.preventDefault(); }
    else if (e.key === 'ArrowRight') { pick(cur + 1); e.preventDefault(); }
  });
  pick(cur);
});
</script>"""


def _playmcp_chart(rows, start, end):
    """기간(start~end) 안의 기록으로 선 둘(적용·누적) SVG. 가로축은 위 날짜별 막대와 같은 기간, 기록 안 한 날은 점 없이 건너뜀."""
    rs = [r for r in rows if start <= r[0] <= end]
    if not rs:
        return '<p class="none">이 기간에 적은 기록 없음</p>'
    W, H, L, R, T, B = 1000, 220, 44, 985, 14, 190
    span = max((end - start).days, 1)
    mx = max(c for _, _, c in rs) or 1
    step = 10 ** max(len(str(mx)) - 1, 0)
    top = ((mx + step - 1) // step) * step or 1
    x = lambda d: L + (R - L) * (d - start).days / span
    y = lambda v: B - (B - T) * v / top
    g = []
    for i in range(5):
        v = top * i / 4
        g.append(f'<line x1="{L}" x2="{R}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#e5e7eb"/>'
                 f'<text x="{L-6}" y="{y(v)+4:.1f}" text-anchor="end" font-size="11" fill="#6b7280">{int(v):,}</text>')
    gap = max(span // 6, 1)
    for i in range(0, span + 1, gap):
        d = start + dt.timedelta(days=i)
        g.append(f'<text x="{x(d):.1f}" y="{B+18}" text-anchor="middle" font-size="11" fill="#6b7280">{d.month}/{d.day}</text>')
    for k, col, name in ((1, "#93c5fd", "적용"), (2, "#2563eb", "누적")):
        pts = " ".join(f"{x(r[0]):.1f},{y(r[k]):.1f}" for r in rs)
        g.append(f'<polyline fill="none" stroke="{col}" stroke-width="2.5" points="{pts}"/>')
        g.extend(f'<circle cx="{x(r[0]):.1f}" cy="{y(r[k]):.1f}" r="3.5" fill="{col}"><title>{r[0].isoformat()} {name} {r[k]:,}</title></circle>' for r in rs)
    # 누르는 자리: 기록한 날마다 세로 띠(옆 기록과의 한가운데까지) — 점을 정확히 누르지 않아도 그날 값이 나오게
    xs = [x(r[0]) for r in rs]
    for i, r in enumerate(rs):
        a = (xs[i - 1] + xs[i]) / 2 if i else L
        b = (xs[i] + xs[i + 1]) / 2 if i + 1 < len(rs) else R + 15
        g.append(f'<g class="hit" data-say="{r[0].month}월 {r[0].day}일 · 적용 {r[1]:,} · 누적 {r[2]:,}">'
                 f'<title>{r[0].isoformat()} 적용 {r[1]:,} · 누적 {r[2]:,}</title>'
                 f'<line x1="{xs[i]:.1f}" x2="{xs[i]:.1f}" y1="{T}" y2="{B}"/>'
                 f'<rect x="{a:.1f}" y="0" width="{max(b - a, 1):.1f}" height="{H}"/></g>')
    return f'<p class="say" aria-live="polite"></p><svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="PlayMCP 적용·누적 사용자 수">{"".join(g)}</svg>'


def _page(days):
    con = guard._con()
    since = (dt.datetime.now(KST) - dt.timedelta(days=days)).isoformat()
    rows = con.execute("SELECT at, tool, args, ok, ms, COALESCE(client,''), COALESCE(session,''), COALESCE(cant,''), COALESCE(ua,'') FROM usage WHERE at>=? "
                       "AND COALESCE(client,'')!='측정' ORDER BY at", (since,)).fetchall()
    con.close()
    # 점검 프로그램은 이용 숫자에서 빼고 아래 칸에 따로
    chk = [r for r in rows if r[5] == guard.CHECK_CLIENT]
    rows = [r for r in rows if r[5] not in guard.NOT_USERS]
    allmcp = [r for r in rows if not r[1].startswith("web:")]
    mcp = [r for r in allmcp if r[1] in TOOL_KO]          # 실제 도구 호출만
    probes = len(allmcp) - len(mcp)                        # 없는 도구 이름으로 온 호출(레지스트리·검사기의 점검)
    web = [r for r in rows if r[1].startswith("web:")]

    # 날짜별
    byday = defaultdict(lambda: [0, 0])
    for r in rows:
        byday[r[0][:10]][1 if r[1].startswith("web:") else 0] += 1
    today = dt.datetime.now(KST).date()
    # 30일까지는 하루씩, 90일은 주(월요일 시작)씩, 365일은 달씩 묶음
    if days <= 30:
        unit, key = "일", (lambda d: d)
    elif days <= 90:
        unit, key = "주", (lambda d: d - dt.timedelta(days=d.weekday()))
    else:
        unit, key = "월", (lambda d: d.replace(day=1))
    start = today - dt.timedelta(days=days - 1)
    buckets = []
    for i in range(days):
        k = key(start + dt.timedelta(days=i))
        if not buckets or buckets[-1] != k:
            buckets.append(k)
    agg = defaultdict(lambda: [0, 0])
    for d, (a, b) in byday.items():
        try:
            dd = dt.date.fromisoformat(d)
        except ValueError:
            continue
        if dd >= start:
            k = agg[key(dd)]; k[0] += a; k[1] += b
    mx = max([sum(v) for v in agg.values()] or [1]) or 1
    ttl = {"일": "날짜별", "주": "주별", "월": "달별"}[unit]
    day_html = ['<p class="say" aria-live="polite"></p><div class="days">']
    for k in buckets:
        a, b = agg.get(k, [0, 0])
        ha, hb = int(120 * a / mx), int(120 * b / mx)
        if unit == "일":
            # 30일 보기는 1일·5일 간격만 숫자를 적어 겹치지 않게
            lab = f"{k.day}" if days <= 7 or k.day == 1 or (k.day % 5 == 0 and k.day < 30) else ""   # 30일은 다음 달 1일과 붙어 겹쳐서 뺌
            tip = k.isoformat()
            say = f"{k.month}월 {k.day}일"
        elif unit == "주":
            lab, tip, say = f"{k.month}/{k.day}", f"{k.isoformat()} 주", f"{k.month}월 {k.day}일부터 한 주"
        else:
            lab, tip, say = f"{k.month}월", f"{k.year}년 {k.month}월", f"{k.year}년 {k.month}월"
        day_html.append(f'<div class="d" title="{tip}: MCP {a}, 사이트 {b}" data-say="{say} · MCP {a:,} · 사이트 {b:,}"><div class="col">'
                        f'<i class="w" style="height:{hb}px"></i><i class="m" style="height:{ha}px"></i></div>'
                        f'<span>{lab}</span></div>')
    day_html.append("</div>")

    def group(rs, key):
        c, bad = Counter(), Counter()
        for r in rs:
            k = key(r)
            c[k] += 1
            if not r[3]:
                bad[k] += 1
        return [(k, v, bad[k]) for k, v in c.most_common()]

    tools = group(mcp, lambda r: TOOL_KO.get(r[1], r[1]))
    clients = group(mcp, lambda r: r[5] or "기록 전")
    checkers = group(chk, lambda r: (r[8].split() or ["이름표 없음"])[0])
    webk = group(web, lambda r: TOOL_KO.get(r[1], r[1]))
    regions = Counter(_region(r[2]) for r in rows if _region(r[2]))
    reg_rows = [(k, v, 0) for k, v in regions.most_common(15)]

    def _args(raw):   # {"top": 3, "week": "2025.11.3주차"} → top 3 · week 2025.11.3주차 (휴대폰에서 읽기 쉽게)
        try:
            d = json.loads(raw or "{}")
            return " · ".join(f"{k} {v}" for k, v in d.items()) if isinstance(d, dict) else str(raw)
        except Exception:
            return raw or ""

    def rec_table(rs, n):
        out = ['<table class="list"><tr><th>세션</th><th>시각</th><th>어디서</th><th>도구</th><th>입력</th><th>결과</th><th>걸린 시간</th><th>못 한 이유</th></tr>']
        for at, tool, args, ok, ms, client, sess, cant, ua in rs[-n:][::-1]:
            # 운영(12-13): '기타'는 UA 앞부분을 함께 — 12-16: 첫 낱말만(20자), 전체는 title로(긴 UA가 표를 옆으로 밀어서)
            short = re.split(r"[/ ]", ua, maxsplit=1)[0][:20] if ua else ""
            where = f"{client}({short})" if (client and short) else (client or '–')
            out.append(f"<tr><td>{_e(sess[:4] or '–')}</td><td>{_e(at[5:16].replace('T', ' '))}</td><td title='{_e(ua)}'>{_e(where)}</td>"
                       f"<td>{_e(TOOL_KO.get(tool, tool))}</td><td class='a'>{_e(_args(args)[:120])}</td>"
                       f"<td>{'성공' if ok else '<b class=bad>실패</b>'}</td><td>{ms:,}ms</td><td class='a'>{_e(cant or '–')}</td></tr>")
        out.append("</table>" if rs else '</table><p class="none">기록 없음</p>')
        return "".join(out)
    rec_html = [rec_table(mcp, 50)]
    # 운영(12-13): 이용 목록 — 시작·끝 시각과 자동 점검 짐작(이용 요약과 같은 기준, guard.session_list)
    ss = guard.session_list([(r[0], r[5] or "기록 전", r[6], r[2], r[1]) for r in allmcp])
    ss_html = ['<table class="list"><tr><th>시작–끝</th><th>어디서</th><th>콜</th><th>도구</th><th>짐작</th></tr>']
    for x in ss[-30:][::-1]:
        ss_html.append(f"<tr><td>{_e(x['start'][5:16].replace('T', ' '))}–{_e(x['end'][11:16])}</td><td>{_e(x['client'])}</td>"
                       f"<td>{x['calls']}</td><td class='a'>{_e('·'.join(TOOL_KO.get(t, t) for t in x['tools']))}</td>"
                       f"<td>{'자동 점검' if x['scan'] else '–'}</td></tr>")
    ss_html.append("</table>" if ss else '</table><p class="none">기록 없음</p>')
    rec_web = rec_table(web, 20)

    try:
        fc = feedback._con()
        fb = fc.execute("SELECT id, created, kind, region, period, tool, message, status, COALESCE(link,'') FROM feedback "
                        "WHERE created>=? ORDER BY created DESC LIMIT 50", (since,)).fetchall()
        fb_total = fc.execute("SELECT COUNT(*) FROM feedback WHERE created>=?", (since,)).fetchone()[0]
        fc.close()
    except Exception:
        fb, fb_total = [], 0
    fb_html = ['<table class="list"><tr><th>접수</th><th>시각</th><th>종류</th><th>지역·기간</th><th>내용</th><th>상태</th></tr>']
    for fid, created, kind, region, period, tool, msg, status, link in fb:
        fb_html.append(f"<tr><td>{_e(fid)}</td><td>{_e((created or '')[5:16].replace('T', ' '))}</td><td>{_e(kind)}</td>"
                       f"<td>{_e(' '.join(x for x in (region, period) if x))}</td><td class='a'>{_e(msg)}"
                       + (f"<br><a href='{_e(link)}' rel='noopener noreferrer nofollow' target='_blank'>{_e(link)}</a>" if link else "")
                       + f"</td><td>{_e(status)}</td></tr>")
    fb_html.append("</table>" if fb else '</table><p class="none">고른 기간에 들어온 의견 없음</p>')

    # 원자료 이상 자동 검사(pipeline/check_raw.py) 기록. 운영자 메일만 보내고 이용자 화면에는 붙이지 않음
    rc_html = ['<table class="list"><tr><th>처음 잡힌 날</th><th>지역</th><th>기간</th><th>방향</th><th>최대 차이</th></tr>']
    try:
        import web as _web
        import mart
        rc = mart.live_for(_web._conn()).execute("SELECT sido, sigungu, start, last, sign, peak, first_seen FROM raw_check "
                                 "ORDER BY first_seen DESC LIMIT 30").fetchall()
    except Exception:
        rc = []
    lab = lambda wo: f"{wo // 1000}.{(wo // 10) % 100:02d}.{wo % 10}주차"
    for sd, sg, a_, b_, sgn, pk, fs in rc:
        rc_html.append(f"<tr><td>{_e((fs or '')[:10])}</td><td>{_e(sd)} {_e(sg)}</td><td>{_e(lab(a_))}~{_e(lab(b_))}</td>"
                       f"<td>{'많음' if sgn == '+' else '적음'}</td><td>{_e(pk)}%</td></tr>")
    rc_html.append("</table>" if rc else '</table><p class="none">잡힌 건 없음</p>')

    ok_rate = (sum(r[3] for r in mcp) / len(mcp) * 100) if mcp else 0
    avg_ms = int(sum(r[4] for r in mcp) / len(mcp)) if mcp else 0
    pm_rows = _playmcp_rows()
    pm_card = (f'<div class="c">PlayMCP 누적<b>{pm_rows[-1][2]:,}</b><span class="sub">적용 {pm_rows[-1][1]:,} · {pm_rows[-1][0].month:02d}-{pm_rows[-1][0].day:02d}</span></div>'
               if pm_rows else "")
    pm_chart = _playmcp_chart(pm_rows, start, today)
    sel = "".join(f'<a href="?days={d}"{" class=on" if d == days else ""}>{d}일</a>' for d in (7, 30, 90, 365))
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="robots" content="noindex, nofollow"><meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="/favicon.ico?v=1205" sizes="any"><link rel="apple-touch-icon" href="/apple-touch-icon.png?v=1205">
<title>운영 현황</title><style>
body{{font-family:Pretendard,'Noto Sans KR',system-ui,sans-serif;background:#f5f6f8;color:#1f2937;margin:0}}
.wrap{{max-width:1080px;margin:0 auto;padding:24px 16px 60px}} h1{{font-size:22px;margin:0 0 4px}}
h2{{font-size:16px;margin:0 0 12px}} .sub{{color:#6b7280;font-size:13px}}
.sel a{{display:inline-block;padding:6px 12px;margin:10px 6px 4px 0;border:1px solid #d1d5db;border-radius:8px;color:#374151;text-decoration:none;font-size:14px}}
.sel a.on{{background:#1e3a8a;color:#fff;border-color:#1e3a8a}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:14px 0}}
.c{{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:14px}} .c b{{display:block;font-size:24px;margin-top:4px}}
.card{{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:18px;margin:12px 0;overflow-x:auto}}
.two{{display:grid;grid-template-columns:1fr 1fr;gap:12px}} @media(max-width:760px){{.two{{grid-template-columns:1fr}}}}
.two .card{{margin:0}}
.days{{display:flex;gap:2px;align-items:flex-end;min-height:140px}} .d{{flex:1;min-width:0;text-align:center;font-size:10px;color:#9ca3af;white-space:nowrap;overflow:visible}} .d span{{display:block;height:14px;line-height:14px;margin-top:2px}}
.d .col{{display:flex;flex-direction:column;justify-content:flex-end;height:122px}} .d i{{display:block;width:100%}}
.d .m{{background:#2563eb}} .d .w{{background:#93c5fd}}
.say{{margin:0 0 10px;text-align:center;font-size:15px;font-weight:600;min-height:1.4em}} .tap [data-say]{{cursor:pointer;-webkit-tap-highlight-color:transparent}}
.d.on{{background:#fef3c7}} .d.on span{{color:#1f2937;font-weight:600}} .hit rect{{fill:transparent}} .hit line{{stroke:none}} .hit.on line{{stroke:#f59e0b;stroke-width:2}}
.lg i{{display:inline-block;width:10px;height:10px;margin:0 4px 0 10px;vertical-align:-1px}}
table.bars td{{padding:3px 6px;font-size:14px;white-space:nowrap}} table.bars td.k{{max-width:11em;overflow:hidden;text-overflow:ellipsis}} table.bars td.k{{color:#374151}}
table.bars i{{display:inline-block;height:10px;background:#2563eb;border-radius:2px;vertical-align:0}}
table.list{{border-collapse:collapse;width:100%;font-size:13px}} table.list th,table.list td{{border-bottom:1px solid #eef0f3;padding:6px;text-align:left;vertical-align:top;white-space:nowrap}} table.list td.a{{white-space:normal}}
table.list th{{color:#6b7280;font-weight:500}} td.a{{color:#4b5563;min-width:14em;overflow-wrap:anywhere}} .bad{{color:#c2410c}} .none{{color:#9ca3af;font-size:14px}}
</style></head><body><div class="wrap">
<form method="post" action="/admin" style="float:right;margin:0"><input type="hidden" name="logout" value="1">
<button style="height:34px;padding:0 14px;border:1px solid #d1d5db;border-radius:8px;background:#fff;font:inherit;font-size:14px;cursor:pointer">로그아웃</button></form>
<h1>운영 현황</h1>
<div class="sel">{sel}</div>
<div class="cards">
<div class="c">MCP 콜 수<b>{len(mcp):,}</b></div>
<div class="c">MCP 성공률<b>{ok_rate:.1f}%</b></div>
<div class="c">MCP 평균 응답<b>{avg_ms:,}ms</b></div>
<div class="c">사이트 조회<b>{len(web):,}</b></div>
<div class="c">들어온 의견<b>{fb_total:,}</b></div>
{pm_card}
</div>
<div class="card tap"><h2>{ttl} <span class="lg sub"><i style="background:#2563eb"></i>MCP 콜<i style="background:#93c5fd"></i>사이트 조회</span></h2>{''.join(day_html)}</div>
<div class="card tap"><h2>PlayMCP 사용자 수 <span class="lg sub"><i style="background:#2563eb"></i>누적<i style="background:#93c5fd"></i>적용</span></h2>{pm_chart}</div>
<div class="two">
<div class="card"><h2>도구별 MCP 콜</h2>{_bars(tools)}{f'<p class="sub">외부 점검 호출 {probes:,}건 뺌</p>' if probes else ''}</div>
<div class="card"><h2>어디서 왔나 (MCP)</h2>{_bars(clients)}</div>
<div class="card"><h2>점검 (이용에서 뺌)</h2>{_bars(checkers)}</div>
<div class="card"><h2>사이트 조회</h2>{_bars(webk)}</div>
<div class="card"><h2>많이 물은 지역 (상위 15)</h2>{_bars(reg_rows)}</div>
</div>
<div class="card"><h2>최근 이용 30개(자동 점검 짐작 = 빈 입력으로 20초 안에 Tool 셋 이상)</h2>{''.join(ss_html)}</div>
<div class="card"><h2>최근 MCP 호출 50건</h2>{''.join(rec_html)}</div>
<div class="card"><h2>최근 사이트 조회 20건</h2>{rec_web}</div>
<div class="card"><h2>들어온 의견 (고른 기간, 최근 50건까지)</h2>{''.join(fb_html)}</div>
<div class="card"><h2>원자료 자동 검사 (최근 30건)</h2>{''.join(rc_html)}</div>
</div>{TAP_JS}</body></html>"""


_fails = []          # 비밀번호 틀린 시각(서비스 전체 1분에 5번까지)


async def admin(request: Request):
    if not os.environ.get("ADMIN_PW"):
        return PlainTextResponse("Not Found", status_code=404)
    nohead = {"X-Robots-Tag": "noindex", "Cache-Control": "no-store"}
    if request.method == "POST":
        now = time.time()
        _fails[:] = [t for t in _fails if now - t < 60]
        if len(_fails) >= 5:
            return HTMLResponse(_login_page("잠시 뒤 다시 시도해 주세요."), status_code=429, headers=nohead)
        q = parse_qs((await request.body())[:2000].decode("utf-8", "replace"))
        if q.get("logout"):
            r = HTMLResponse(_login_page("로그아웃했습니다."), headers=nohead)
            r.delete_cookie(COOKIE, path="/admin")
            return r
        pw = (q.get("pw") or [""])[0]
        if not hmac.compare_digest(pw.encode(), os.environ["ADMIN_PW"].encode()):
            _fails.append(now)
            return HTMLResponse(_login_page("비밀번호가 맞지 않습니다."), status_code=401, headers=nohead)
        r = RedirectResponse("/admin", status_code=303, headers=nohead)
        _cookie(r, str(int(now) + KEEP_SEC))
        return r
    if not _authorized(request):
        msg = "오래 쓰지 않아 로그아웃됐습니다." if request.cookies.get(COOKIE) else ""
        r = HTMLResponse(_login_page(msg), headers=nohead)
        if msg:
            r.delete_cookie(COOKIE, path="/admin")
        return r
    try:
        days = int(request.query_params.get("days", "7"))
    except ValueError:
        days = 7
    days = max(1, min(days, 365))
    r = HTMLResponse(_page(days), headers=nohead)
    _cookie(r, str(int(time.time()) + KEEP_SEC))       # 열 때마다 30일 연장
    return r


async def trend_check(request: Request):
    """연도별 흐름 검증 결과(관리자 로그인 필요, JSON). trendcheck.py 참고."""
    if not os.environ.get("ADMIN_PW") or not _authorized(request):
        return PlainTextResponse("Not Found", status_code=404)
    import json
    import trendcheck
    from server import db
    try:
        r = trendcheck.run(db)
    except Exception as e:  # noqa: BLE001
        r = {"오류": f"{type(e).__name__}: {e}"}
    return PlainTextResponse(json.dumps(r, ensure_ascii=False, indent=1),
                             headers={"X-Robots-Tag": "noindex", "Cache-Control": "no-store"})


async def site_check(request: Request):
    """큰 관광지 방문객과 관외 유입 비교(관리자 로그인 필요, JSON). sitecheck.py 참고."""
    if not os.environ.get("ADMIN_PW") or not _authorized(request):
        return PlainTextResponse("Not Found", status_code=404)
    import json
    import sitecheck
    from server import db
    try:
        r = sitecheck.run(db)
    except Exception as e:  # noqa: BLE001
        r = {"오류": f"{type(e).__name__}: {e}"}
    return PlainTextResponse(json.dumps(r, ensure_ascii=False, indent=1),
                             headers={"X-Robots-Tag": "noindex", "Cache-Control": "no-store"})


async def ktx_check(request: Request):
    """KTX 역별 이용객과 관외 유입 비교(관리자 로그인 필요, JSON). ktxcheck.py 참고."""
    if not os.environ.get("ADMIN_PW") or not _authorized(request):
        return PlainTextResponse("Not Found", status_code=404)
    import json
    import ktxcheck
    from server import db
    try:
        r = ktxcheck.run(db)
    except Exception as e:  # noqa: BLE001
        r = {"오류": f"{type(e).__name__}: {e}"}
    return PlainTextResponse(json.dumps(r, ensure_ascii=False, indent=1),
                             headers={"X-Robots-Tag": "noindex", "Cache-Control": "no-store"})
