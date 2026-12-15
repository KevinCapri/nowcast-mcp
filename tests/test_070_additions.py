"""0.7.0 덧붙임(2026-11-29, 확정) 시험: 11-28 PlayMCP TEST 고칠 거리.
① 새로 생긴 지역의 첫 8주는 빈칸 대신 '판정 못함(…)'과 하루 평균 건수 ② '할 수 없음' 결과의 칸 이름·옮길 문장
③ Tool 설명 첫 줄 단위 7개 ④ 결과 '답할 때 지킬 것'에 '–' 규칙 ⑤ 축제·날짜별 방문자 안내 문장
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(ROOT))
import feedback
import regioncal

# ① 영종구처럼 2026년에 자료가 시작된 지역: 평소 값(dev)이 없는 주
P = {"rows": [(None, "2026.07.1주차")], "me": {1: ("2026.07.1주차", 291014.4, None, None)},
     "hol": {}, "adj": {}, "raw": {}, "pdev": []}
r = regioncal._inflow(P, 1)
assert r == {"판정": "판정 못함(새로 생긴 지역이라 평소 값을 낼 직전 8주가 아직 없음)", "그 주 하루 평균 유입 건수": 291014}, r
P["rows"] = [(None, "2019.01.1주차")]
assert regioncal._inflow(P, 1)["판정"].startswith("판정 못함(이 지역 자료가 시작된 직후라"), regioncal._inflow(P, 1)
assert regioncal._inflow(P, 2) is None            # 이동 자료에 없는 주는 그대로 None(부르는 쪽이 '이동 자료에 없는 주')

# ② 할 수 없음
d = feedback.cant({"추정": "하지 않음"})
assert "의견 보내기" not in d and "개발자에게 전달해 드릴까요?" in d["답 끝에 물을 것"], d

src = (ROOT / "server.py").read_text(encoding="utf-8")
# ③ Tool 설명 단위 줄(0.7.2부터 첫 문장 다음 줄 '단위: …')
for tag in ("[한 주는 이동 건수(건)·평소 대비 판정 / 날짜는 방문자(명)·평소 같은 요일 대비]", "[그 때를 해마다 · 평소 대비 %끼리 비교]",
            "[한 주 또는 기간 · 이동 건수(건) · 전국 순위]", "[여러 주 흐름 · 하루 평균 이동 건수(건)]",
            "[주별 · 일정 목록 + 그 주 이동 건수(건)]", "[축제 주 · 이동 건수(건) 상승률(%) 참고 범위 · 방문자 수 예측 아님]",
            "[달 · 생활인구 참고 추정(명) · 주민등록인구·등록외국인 공표 값]", "[그해 · 벚꽃·단풍 관측일(날짜)]"):
    assert src.count("    단위: " + tag + "\n") == 1, tag
# ④ '–' 규칙(결과 속), ⑤ 안내 문장
assert "범위·기간은 '~' 대신 '–'로 쓸 것" in src   # 0.8.x 결과 틀: 공통 줄로 줄임(뜻 그대로)
assert "'지난주'·'최근'·'지난 주말'처럼 물었으면 가장 최근 일주일" in src
assert "check_festival_visitors로 그 회차의 날짜별 방문자를 보여 줄 것" in (ROOT / "festival.py").read_text(encoding="utf-8")

# ⑥-2 한 주 분석도 같은 안내(analysis.analyze, 2026-11-29 덧붙임)
import analysis
me = {2026071: ("2026.07.1주차", 291014.4, None, None), 2026084: ("2026.08.4주차", 291014.0, 300000.0, -0.03)}
P2 = {"rows": [(None, "2026.07.1주차")], "me": me, "hol": {}, "adj": {}, "raw": {}, "pdev": [], "peers": []}
e = analysis.analyze(None, "인천광역시", "영종구", 2026071, P=P2)["error"]
assert e.startswith("판정 못함: 새로 생긴 지역이라 평소 값을 낼 직전 8주가 아직 없음(이 지역 이동 자료는 2026.07.1주차부터, 2026.08.4주차부터 판정할 수 있음)"), e
assert "291,014건" in e and "자료가 없다고 말하지 말 것" in e, e
# ⑦ 생활인구 '집' 기준 줄(두 곳), ⑧ 판정 시작 '5월 말쯤'
lp = (ROOT / "lifepop.py").read_text(encoding="utf-8")
assert lp.count("생활인구는 주민등록 주소를 집으로 보고") == 0   # 0.7.1: '답할 때 지킬 것'으로 옮김
assert src.count("생활인구는 주민등록 주소를 집으로 보고") == 1
assert "2023년 6월쯤" not in src and src.count("2023년 5월 말쯤") == 6   # 0.8.0: rank_regions·find_peak_periods 설명에 둘 더

# ⑨ 생활인구 규칙: 가운데 값 하나로 줄이지 말 것 ⑩ 축제 배수 칸 이름 ⑪ 사이트 11/14 줄 ⑫ 지난 24시간 이용 요약
assert "가운데 값 하나(예: '약 5.32만 명')로 줄여 말하지 말 것" in src
assert "지난 회차 평균의 평소 등락 대비 몇 배(이용자가 물을 때만 말함)" in (ROOT / "festival.py").read_text(encoding="utf-8")
html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
assert "MCP 개발 → 시범 운영 → 자료 보완 및 기능 개선" in html and "og.png?v=" in html
import datetime as dt, tempfile, guard
_tmp = Path(tempfile.mkdtemp()) / "usage.db"
guard._db_path = lambda: _tmp
con = guard._con()
now = dt.datetime.now(guard.KST)
for h, cl, se in ((2, "Claude", "s1"), (3, "Claude", "s1"), (5, "ChatGPT", ""), (30, "Claude", "s2"), (1, guard.MONITOR_CLIENT, "s3")):
    con.execute("INSERT INTO usage(at,tool,args,ok,ms,client,session) VALUES(?,?,?,?,?,?,?)",
                ((now - dt.timedelta(hours=h)).isoformat(), "list_regions", "{}", 1, 10, cl, se))
con.commit(); con.close()
l24 = guard.usage_summary((now - dt.timedelta(days=30)).isoformat())["last24"]
assert l24["calls"] == 3 and l24["sessions"] == 1, l24

# ⑭ 날마다 날씨(한 주 분석 7일·지역 일정 31일 안)와 일조 자리(칸이 생기면 저절로 붙음)
import sqlite3, daily
c = sqlite3.connect(":memory:")
c.execute("CREATE TABLE weather_daily(date TEXT, stn INT, ta_avg REAL, ta_max REAL, ta_min REAL, rn_day REAL, sd_max REAL)")
c.execute("INSERT INTO weather_daily VALUES('2026-11-06',105,8,12.1,5.0,12.4,0)")
d0, d1 = dt.date(2026, 11, 2), dt.date(2026, 11, 8)
assert daily.daily_lines(c, 105, d0, d1) == ["2026-11-06(금): 5–12℃, 비 12mm"], daily.daily_lines(c, 105, d0, d1)
c.execute("ALTER TABLE weather_daily ADD COLUMN ss_day REAL"); c.execute("ALTER TABLE weather_daily ADD COLUMN ss_dur REAL")
c.execute("UPDATE weather_daily SET ss_day=2.0, ss_dur=10.0")
assert daily.daily_lines(c, 105, d0, d1) == ["2026-11-06(금): 5–12℃, 비 12mm, 일조율 20%"]
assert "하루 날씨로 그 주 변화를" in daily.DAILY_WX_RULE and "daily.DAILY_WX_RULE" in src
assert "날마다 날씨(기상청 관측, 원인 단정 금지)" in src and "wk[\"날마다 날씨\"]" in (ROOT / "regioncal.py").read_text(encoding="utf-8")
print("0.7.0 덧붙임 시험 통과: 새 지역 첫 8주 판정 못함·할 수 없음 묻기 문장·Tool 첫 줄 단위 7개·'–' 규칙·안내 문장·한 주 분석 새 지역·생활인구 집 기준·판정 시작 5월 말·생활인구 범위·축제 배수 칸·사이트 줄·24시간 이용·날마다 날씨·일조 자리")
