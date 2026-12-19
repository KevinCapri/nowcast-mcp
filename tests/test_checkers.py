"""점검 프로그램을 이용과 나눠 세는지(집계만 — 결과는 그대로)."""
import datetime as dt
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
os.environ["NOWCAST_DB"] = str(Path(tempfile.mkdtemp()) / "none.db")
import guard  # noqa: E402

C, T, P = guard.CHECK_CLIENT, guard.TEST_CLIENT, guard.PROGRAM_CLIENT
for ua, want in {
    "Toolhub-Crawler/1.0": C, "agent2tool-verify/1.0": C, "FaceabotProbe/1.0": C, "ProngBot/1.0 (+https://x)": C, "kitscout/0.1": C,
    "mcp-index/1.0": C, "fansachat-catalog-check/1 (one read call per app)": C, "python-requests/2.32.5": P, "AgentValCon-collector": C, "Googlebot/2.1": C, "Python-urllib/3.12": P, "python-httpx/0.28.1": P,
    "Go-http-client/2.0": P, "insight-answer-test/1.0": T, "insight-monitor/1.0 regression": "측정",
    "Claude-User": "Claude", "openai-mcp/1.0.0 (ChatGPT)": "ChatGPT", "PlayMCP/1.0": "PlayMCP", "Cursor/1.2": "Cursor",
    "google-genai-sdk/1.0": "Gemini", "okhttp/5.3.2": "기타", "lb-a2cn": "기타", "mcp/1.0.0": "기타", "": "알 수 없음",
}.items():
    assert guard.client_name(ua) == want, (ua, guard.client_name(ua), want)
assert guard.ua_part("Toolhub-Crawler/1.0", C) and guard.ua_part("okhttp/5", "기타") and not guard.ua_part("Claude-User", "Claude")

now = dt.datetime.now(guard.KST) - dt.timedelta(minutes=5)
at = now.isoformat(timespec="seconds")
con = guard._con()
put = lambda tool, args, ok, client, ua="", cant="": con.execute(
    "INSERT INTO usage(at,tool,args,ok,ms,client,session,meta,cant,auto,ua) VALUES (?,?,?,?,5,?,'','',?,0,?)", (at, tool, args, ok, client, cant, ua))
put("analyze_period", '{"sido":"test"}', 0, "기타", "Toolhub-Crawler/1.0", "x")     # 나누기 전 기록
put("get_metadata", "{}", 1, C, "agent2tool-verify/1.0")
put("get_metadata", "{}", 1, T)
put("analyze_period", "{}", 1, "기타", "python-requests/2.32.5")                       # 이용으로 세되 이름만 나눔
put("analyze_period", "{}", 1, "기타", "okhttp/5.3.2")
put("analyze_period", "{}", 1, "기타")                                              # 이름표가 없는 옛 기록은 그대로
put("analyze_period", "{}", 1, "Claude")
con.commit(); con.close()
guard._client_fixed[0] = False                                                       # 서버가 다시 켜진 때
r = guard.usage_summary((now - dt.timedelta(days=1)).isoformat())
assert {x["client"]: x["calls"] for x in r["clients"]} == {"기타": 2, "Claude": 1, "프로그램": 1}, r["clients"]
assert r["cant"] == [] and r["last24"]["calls"] == 4 and sum(x["calls"] for x in r["daily"]) == 4, r
assert [(x["name"], x["calls"], x["fail"]) for x in r["checkers"]] == [("Toolhub-Crawler/1.0", 1, 1), ("agent2tool-verify/1.0", 1, 0)], r["checkers"]
assert all(x["client"] in ("기타", "Claude", "프로그램") for x in r["sessions"])
import admin  # noqa: E402
html = admin._page(7)
assert "점검 (이용에서 뺌)" in html and "Toolhub-Crawler/1.0" in html

# 그래프를 누르면 그날 수치가 나오게(태블릿) — 막대·선마다 읽을 글이 있고, 선 그래프는 적용·누적을 함께
for d in (7, 30, 90, 365):
    h = admin._page(d)
    assert h.count('class="say"') >= 1 and admin.TAP_JS in h and " · MCP " in h, d
D = dt.date
svg = admin._playmcp_chart([(D(2026, 12, 18), 219, 259), (D(2026, 12, 19), 231, 1272)], D(2026, 12, 13), D(2026, 12, 19))
assert 'data-say="12월 19일 · 적용 231 · 누적 1,272"' in svg and svg.count('class="hit"') == 2
assert admin._playmcp_chart([(D(2026, 12, 19), 1, 2)], D(2026, 12, 19), D(2026, 12, 19)).count('class="hit"') == 1
print("점검·프로그램 나누기·그래프 누르기 시험 통과")
