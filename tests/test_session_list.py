"""운영(12-13): 이용마다 시작·끝 시각과 자동 점검 짐작(빈 입력으로 20초 안에 Tool 셋 이상)."""
import sys, json, datetime as dt
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import guard
K = guard.KST
def at(h, m, s=0): return dt.datetime(2026, 12, 13, h, m, s, tzinfo=K).isoformat()
A = json.dumps({"sido": "강원특별자치도", "sigungu": "화천군"}, ensure_ascii=False)
rows = [
    (at(9, 0, 0), "기타", "", "{}", "get_data_status"), (at(9, 0, 3), "기타", "", "{}", "list_regions"),
    (at(9, 0, 6), "기타", "", "{}", "get_metadata"),                               # 자동 점검 짐작
    (at(10, 0), "Claude", "s1", A, "analyze_period"), (at(10, 2), "Claude", "s1", A, "get_events"),
    (at(11, 0), "기타", "", A, "check_festival_visitors"),                          # 60분 비어 새 이용, 입력 있음
]
ss = guard.session_list(rows)
assert len(ss) == 3, ss
assert ss[0]["scan"] is True and ss[0]["calls"] == 3 and ss[0]["start"] == at(9, 0, 0) and ss[0]["end"] == at(9, 0, 6), ss[0]
assert ss[1]["client"] == "Claude" and ss[1]["scan"] is False and ss[1]["tools"] == ["analyze_period", "get_events"], ss[1]
assert ss[2]["scan"] is False
# daily_usage는 그대로(같은 짐작 규칙)
d = guard.daily_usage([r[:4] for r in rows])
assert {(x["client"], x["sessions"]) for x in d} == {("기타", 2), ("Claude", 1)}, d
print("이용 목록 시험 통과: 시작·끝 시각·자동 점검 짐작·날짜별 수 그대로")
