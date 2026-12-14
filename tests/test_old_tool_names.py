"""운영(12-13): 0.8.0에서 없어진 옛 Tool 이름 호출은 자동 점검이 아니라 이용자 실패로 셈 — 이용 집계에 들어가고 '못 한 응답' 이유로."""
import sys, json, tempfile, time, datetime as dt
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import guard

# is_auto: 옛 이름 0, '__' 연결 검사 1, 사이트 0
assert guard.is_auto("get_datalab_daily") == 0
assert guard.is_auto("__verifymcp_auth_probe_x__") == 1
assert guard.is_auto("web:view") == 0
assert len(guard.OLD_TOOLS) == 8

tmp = Path(tempfile.mkdtemp()) / "usage.db"
guard._db_path = lambda: tmp
guard._old_fixed[0] = False
con = guard._con()   # 표 만들기
# 0.8.0 배포 뒤 이미 auto=1로 남은 옛 이름 기록 둘(실패) + 진짜 자동 점검 하나
now = dt.datetime.now(guard.KST).isoformat(timespec="seconds")
for tool, ok in (("get_datalab_daily", 0), ("forecast_festival", 0), ("__mcp_index_nonexistent__", 0)):
    con.execute("INSERT INTO usage(at,tool,args,ok,ms,client,session,meta,cant,auto) VALUES(?,?,?,?,?,?,?,?,?,1)",
                (now, tool, "{}", ok, 5, "Claude", "", "", ""))
con.commit(); con.close()
guard._old_fixed[0] = False
guard._con().close()  # 한 번 바로잡기
con = guard._con()
r = dict((t, (a, c)) for t, a, c in con.execute("SELECT tool, auto, cant FROM usage"))
con.close()
assert r["get_datalab_daily"] == (0, guard.OLD_CANT), r
assert r["forecast_festival"] == (0, guard.OLD_CANT), r
assert r["__mcp_index_nonexistent__"][0] == 1, r

# 새로 기록하는 옛 이름 실패도 같은 이유
guard.record([("compare_same_week", "{}")], False, 7, "ChatGPT")
time.sleep(0.5)
con = guard._con()
row = con.execute("SELECT auto, cant FROM usage WHERE tool='compare_same_week'").fetchone()
con.close()
assert row == (0, guard.OLD_CANT), row

# 이용 요약: 옛 이름은 들어가고 '__'는 빠짐, 못 한 응답에 옛 이름 이유
u = guard.usage_summary((dt.datetime.now(guard.KST) - dt.timedelta(days=1)).isoformat())
tools = {x["tool"] for x in u["tools"]}
assert "get_datalab_daily" in tools and "compare_same_week" in tools and "__mcp_index_nonexistent__" not in tools, tools
reasons = {c["reason"]: c["calls"] for c in u["cant"]}
assert reasons.get(guard.OLD_CANT) == 3, reasons
print("ok")

# 운영(12-13): '기타'만 User-Agent 앞부분을 남김
assert guard.ua_part("Mozilla/5.0 (X11) SomeBot/1.2 " + "x" * 100, "기타").startswith("Mozilla/5.0") and len(guard.ua_part("y" * 100, "기타")) == guard.UA_KEEP
assert guard.ua_part("Claude-User/1.0", "Claude") == ""
guard.record([("list_regions", "{}")], True, 3, "기타", ua=guard.ua_part("playmcp-test/0.1", "기타"))
row = None
for _ in range(60):          # 기록은 따로 도는 일꾼이 씀(is_auto가 server를 불러오느라 몇 초 걸릴 수 있음)
    time.sleep(0.5)
    con = guard._con()
    row = con.execute("SELECT ua FROM usage WHERE tool='list_regions'").fetchone()
    con.close()
    if row:
        break
assert row == ("playmcp-test/0.1",), row
print("ok ua")
