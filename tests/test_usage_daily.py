"""날짜별 이용 수(2026-11-30, 확정) 시험: 번호 있으면 번호로, 없으면 시간·지역으로 짐작. 측정은 빠짐."""
import sys, json, tempfile, datetime as dt
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import guard

K = guard.KST
def at(d, h, m):
    return dt.datetime(2026, 11, d, h, m, tzinfo=K).isoformat()
def a(sg=""):
    return json.dumps({"sido": "강원특별자치도", "sigungu": sg} if sg else {}, ensure_ascii=False)

rows = [
    (at(28, 9, 0), "Claude", "s1", a("화천군")), (at(28, 9, 2), "Claude", "s1", a("춘천시")),   # 번호 하나 → 1
    (at(28, 9, 1), "기타", "", a("화천군")), (at(28, 9, 3), "기타", "", a("화천군")),            # 2분 → 같은 이용
    (at(28, 9, 20), "기타", "", a()),                                                      # 지역 없음, 17분 → 같은 이용
    (at(28, 9, 30), "기타", "", a("강릉시")),                                               # 지역 바뀜 + 10분 → 새 이용
    (at(28, 9, 32), "기타", "", a("강릉시")),
    (at(28, 11, 0), "기타", "", a("강릉시")),                                               # 88분 → 새 이용
    (at(29, 1, 0), "ChatGPT", "o1", a()),
]
rows.sort()
d = {(r["date"], r["client"]): r for r in guard.daily_usage(rows)}
assert d[("2026-11-28", "Claude")] == {"date": "2026-11-28", "client": "Claude", "calls": 2, "sessions": 1}, d
assert d[("2026-11-28", "기타")]["calls"] == 6 and d[("2026-11-28", "기타")]["sessions"] == 3, d
assert d[("2026-11-29", "ChatGPT")]["sessions"] == 1

# 같은 이용이 자정을 넘으면 두 날짜에 한 번씩
r2 = guard.daily_usage([(at(28, 23, 50), "기타", "", a()), (at(29, 0, 5), "기타", "", a())])
assert [x["sessions"] for x in r2] == [1, 1], r2

# usage_summary에 daily가 들어가고 측정은 빠짐
tmp = Path(tempfile.mkdtemp()) / "usage.db"
guard._db_path = lambda: tmp
con = guard._con()
for t, cl, se, ar in rows + [(at(28, 9, 5), guard.MONITOR_CLIENT, "", a())]:
    con.execute("INSERT INTO usage(at,tool,args,ok,ms,client,session) VALUES(?,?,?,?,?,?,?)", (t, "list_regions", ar, 1, 10, cl, se))
con.commit(); con.close()
u = guard.usage_summary(at(1, 0, 0))
assert u["daily_rule"] == {"gap_min": 30, "switch_min": 5}
assert sum(x["calls"] for x in u["daily"]) == len(rows), u["daily"]
assert all(x["client"] != guard.MONITOR_CLIENT for x in u["daily"])

# 0.7.6: 자동 점검(이름이 '__'로 시작·없는 Tool 이름)은 표시되고 집계에서 빠짐
assert guard.is_auto("__verifymcp_auth_probe_1__") == 1 and guard.is_auto("__mcp_index_nonexistent__") == 1
assert guard.is_auto("apple") == 1 and guard.is_auto("list_regions") == 0 and guard.is_auto("web:regions") == 0
con = guard._con()
for t in ("__mcp_index_nonexistent__", "apple"):
    con.execute("INSERT INTO usage(at,tool,args,ok,ms,client,session,auto) VALUES(?,?,?,?,?,?,?,?)",
                (at(28, 9, 6), t, "{}", 0, 5, "기타", "", guard.is_auto(t)))
con.commit(); con.close()
u2 = guard.usage_summary(at(1, 0, 0))
assert sum(x["calls"] for x in u2["daily"]) == len(rows), u2["daily"]
assert u2["auto"] == [{"date": "2026-11-28", "client": "기타", "calls": 2}], u2["auto"]
assert all(t["tool"] not in ("apple", "__mcp_index_nonexistent__") for t in u2["tools"])
print("날짜별 이용 수 시험 통과: 번호·시간·지역 짐작, 자정 넘김, 측정 빠짐, 자동 점검 빠짐")
