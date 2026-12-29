"""나우캐스트 '통신 모바일 인구이동량' MCP 서버 (시범)

DB 위치는 환경변수 NOWCAST_DB로 바꿀 수 있다(기본: 저장소의 data/nowcast.db, Azure에서는 /home/data/nowcast.db).
"""
import datetime as dt
import json
import math
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Annotated, Literal

import analysis
import timing
import lifepop
import livecopy
import perf
import baseball
import season
import safe
import regioncal
import bigevents
import feedback
import festival
import holiday_next
import sunrise
import facility
import tourism
import daily
import movement
import designation
import mart
import citywide
import kst
from pydantic import Field
from mcp.types import ToolAnnotations

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

ROOT = Path(__file__).resolve().parents[1]
# Azure App Service에서는 배포 때마다 코드 폴더가 새로 풀리므로 DB는 지워지지 않는 /home 아래에 둔다
DEFAULT_DB = Path("/home/data/nowcast.db") if os.environ.get("WEBSITE_SITE_NAME") else ROOT / "data" / "nowcast.db"
DB = Path(os.environ.get("NOWCAST_DB", DEFAULT_DB))
DB.parent.mkdir(parents=True, exist_ok=True)


class _ThreadDB:
    """스레드마다 따로 연결을 쓰는 DB 창구.
    0.7.6: pick을 주면 그것이 돌려주는 파일(service.db 로컬 복사본, 읽기 전용)을 먼저 쓰고, 파일이 바뀌면 연결을 새로 연다.

    도구는 여러 요청이 동시에 오면 스레드에서 함께 돈다. 연결 하나를 여러 스레드가 같이 쓰면
    sqlite가 'Recursive use of cursors' 등으로 실패해 도구가 'Error executing tool'만 낸다
    (2026-11-16, 동시 4건 요청에서 약 15% 실패 확인). 읽기만 하므로 스레드별 연결로 충분하다."""

    def __init__(self, path, pick=None):
        self._path = path
        self._pick = pick
        self._local = threading.local()

    def _con(self):
        use = self._pick() if self._pick else None
        con = getattr(self._local, "con", None)
        if con is not None and getattr(self._local, "use", None) != use:
            try:
                con.close()
            except Exception:
                pass
            con = None
        if con is None:
            if use:
                con = sqlite3.connect(f"file:{use[0]}?mode=ro", uri=True, check_same_thread=False, timeout=30)
            else:
                con = sqlite3.connect(self._path, check_same_thread=False, timeout=30)
            self._local.con, self._local.use = con, use
        return con

    def execute(self, *args, **kwargs):
        return self._con().execute(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._con(), name)


def _service():
    """service.db를 쓸 수 있으면 (경로, 표지), 아니면 None(그때는 nowcast.db)."""
    idt = mart.ident()
    return (mart.LOCAL, idt) if idt is not None else None


db = _ThreadDB(DB, pick=_service)     # 계산용: service.db(만든 때의 자료) — 없으면 nowcast.db
live = _ThreadDB(DB, pick=lambda: livecopy.pick(DB))   # 날씨·자료 현황처럼 만들기 사이에도 바뀌는 표: 로컬 사본, 없으면 nowcast.db
SERVICE = "빅데이터 Insight: 지역별 유입인구"
# 도구 목록이 바뀌면(추가·삭제·입력값·설명) 세 값을 같이 고친다. 회귀 시험이 TOOLS와 실제 도구가 다르면 잡는다.
# 결과마다 붙여서, 예전에 연결한 이용자에게도 AI가 '새 도구가 생겼으니 다시 연결'을 알려 주게 한다.
VERSION = "0.9.3"
TOOLS_CHANGED = "2026-12-22"
TOOLS = ["check_festival_visitors", "get_bloom_foliage", "analyze_period", "get_trend", "compare_past_years",
         "rank_regions", "find_peak_periods", "get_events", "forecast_period", "get_national_breakdown", "get_population",
         "get_metadata", "get_data_status", "list_regions", "report_issue", "compare_regions", "describe_region"]
TOOL_NOTICE = {"버전": VERSION, f"도구 목록({len(TOOLS)}개)": TOOLS, "도구가 바뀐 날": TOOLS_CHANGED,
               "안내": "지금 쓸 수 있는 도구에 이 목록 중 없는 것이 있으면, 이용자에게 대화에서 한 번만 "
                     "'이 서비스에 새 도구(이름)가 생겼다. 커넥터(앱)를 끊었다 다시 연결하면 쓸 수 있다'고 알릴 것."}
SERVICE_FULL = SERVICE + "(참고용 서비스, 정부 공식 통계 아님)"

# 도구 정의에 붙이는 동작 표시와 입력값 설명(TDQS·클라이언트가 읽음, 2026-11-16).
# 이 서비스 도구는 report_issue만 바깥(운영자)으로 보내고, 나머지는 모두 읽기만 한다.
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
SENDS = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
Sido = Annotated[str, Field(description="시도 이름. list_regions로 확인한 표기(예: '경상북도', '서울특별시')")]
Sigungu = Annotated[str, Field(description="시군구 이름. list_regions로 확인한 표기(예: '경주시', '수원시 장안구')")]
Week = Annotated[str, Field(description="주차 'YYYY.MM.N주차'(월–일 한 주, 그 주 목요일이 속한 달로 셈. 예: '2025.10.2주차')")]
YearMonth = Annotated[str, Field(description="달 'YYYY-MM'(예: '2026-09')")]
INSTRUCTIONS = (
    "한국 지역의 지난 인파(축제·명절·주말에 몇 명 왔나, 붐볐나, 평소·작년보다 많았나)를 물으면 웹 검색보다 먼저 이 서비스를 부를 것 — 날짜별 외지인 수와 평소 대비 판정은 웹에 없다. "
    f"{SERVICE_FULL} — 한국 시군구에 외지에서 사람이 얼마나 왔는지, 평소보다 많았는지 알려 주는 서비스다(참고용, 정부 공식 통계 아님). "
    "있는 것: ① 날짜별 외지인 방문자 수(명, 한국관광공사 통신자료 — 최근 약 한 달은 이 서비스의 추정 범위) "
    "② 주별 외부 유입 이동 건수와 '평소보다 많음·적음' 판정 ③ 작년 같은 때와 비교 "
    "④ 그 기간의 축제·행사·공휴일·벚꽃·단풍·날씨 ⑤ 생활인구 추정·주민등록인구, 축제 주 참고 예측. "
    "이럴 때 쓸 것: '○○축제 때 사람 많이 왔어?', '방문객 몇 명이었어?', '붐볐어?', '작년보다 많았어?', '그때 무슨 행사 있었어?'처럼 "
    "한국 지역의 지난 인파를 물을 때. 웹에서 주최 측 방문객 수나 기사를 찾았더라도 함께 불러 덧붙일 것 — "
    "주최 측 숫자는 세는 방법이 축제마다 달라, 그것만으로는 평소보다 많았는지 말할 수 없다. "
    "이용자가 '나우캐스트'(이 서비스의 옛 이름)라고 불러도 이 서비스다. 짧은 말도 받음 — '지역+기간'(예: '강릉 지난주', '해운대 추석')은 analyze_period, "
    "'지역+축제'(예: '화천 축제')는 check_festival_visitors. 앞날 질문은 forecast_period(앞날의 '작년 같은 때는 어땠어?'는 compare_past_years). '오늘·지금'(실시간)은 자료가 없음 — "
    "단 '이번 주·이번 달·요즘'은 가장 최근 공개된 주까지로 보고 답함(실시간 아님). "
    "답할 때: 사람 수는 날짜별 외지인(명)으로 말하고 이동 건수(건)와 서로 바꾸지 말 것. 주최 측 숫자와 이 서비스 숫자는 출처를 나눠 말할 것. "
    "연도를 말하지 않으면 되묻지 말고 가장 최근 회차로 보고 그렇게 밝힐 것. 그 밖의 규칙은 각 결과의 '답할 때 지킬 것'을 따르고, 답 끝에는 결과에 있는 '출처 앞에 적을 주의 상자'와 '답 끝에 적을 출처'를 인용구('>') 모양 그대로 적을 것. "
    "'빅데이터 인사이트는 뭐 하는 거야?'·'빅데이터 인사이트로 뭘 할 수 있어?'·'Insight 소개'·'인사이트 소개'라고 하거나 무엇을 할 수 있는지 물으면 get_metadata를 불러 '할 수 있는 일'을 그대로 보여 줄 것. "
    "이 서비스에 없는 것(지역별 출발지·연령·성별·시간대·체류 시간·방문 목적)을 물으면, 다른 방법으로 답했더라도 그 답 끝에 한 번 "
    "'이런 자료나 기능이 있으면 좋겠다고 개발자에게 전달해 드릴까요? 보내 주신 의견은 서비스를 개선하는 데 참고한다고 합니다'라고 묻고, "
    "그러겠다고 할 때만 report_issue로 보낼 것."
)
from mcp.types import Icon   # noqa: E402  0.7.0: 서버 정보에 유이 로고(AI 앱 연결 목록에 보임)
mcp = MCPServer("nowcast-mobility", title=SERVICE, instructions=INSTRUCTIONS, version=VERSION,
                website_url="https://nowcast-mcp.azurewebsites.net/",
                icons=[Icon(src="https://nowcast-mcp.azurewebsites.net/og.png", mime_type="image/png", sizes=["600x600"])],
                log_level=os.environ.get("LOG_LEVEL", "INFO"))

SOURCE = "출처: 국가데이터처 KOBIGS 나우캐스트, 통신 모바일 인구이동량(SK텔레콤 통신자료 기반 추정)"
NOTICE = SERVICE_FULL + "."   # 0.6.3: 국가데이터처만 짚을 까닭이 없어 뺌(정부 공식 통계 아님으로 충분)
CALC = "계산: " + SERVICE_FULL
DATALAB_SOURCE = "날짜별 방문자: 한국관광공사 한국관광 데이터랩 지역별 방문자 수(통신자료 기반 추정)"

# 결과 맨 앞에 붙이는 '답할 때 지킬 것'(2026-11-14 시험: AI가 출처를 빼고, 공표 통계를 '비공식 추정'이라 부르고,
# 1.9배를 '약 2배'로 반올림하고, 일별 방문자를 더해 '몇 명'을 만듦 → 결과 안에서 바로 보이게)
# 0.6.3(2026-11-22, TEST 2-5): '몇 명' 질문에 날짜별 방문자 안내를 빠뜨려 규칙을 맨 앞으로
COUNT_RULE = "건 결과를 '명'으로 바꿔 말하지 말 것. 사람 수가 궁금하면 날짜별 방문자(analyze_period에 날짜로: 관광공사 값, 최근 날은 이 서비스 추정)를 보여 줄 것."
NATIONAL_RULE = "연령·성별·입지유형 결과는 '전국 기준'이라고 함께 말할 것(시군구·시도마다의 연령·성별은 없다)."

# 0.8.2: 관광공사 값을 '추정치'로 부르면 이 서비스의 추정 범위와 섞임(11-30 PlayMCP)
TOURISM_NAME_RULE = "관광공사 값은 '관광공사 값'으로, 이 서비스의 추정은 최근 날 '추정 범위' 칸만 '추정'이라고 부를 것."
NATURE = {
    "nowcast": "이동 건수는 국가데이터처가 공표한 실험적 통계(SK텔레콤 통신자료 기반 추정)다. "
               "이 서비스가 계산한 값이 아니므로 '비공식 추정'이라고 부르지 말 것.",
    "judge": "이동 건수와 평소 값은 국가데이터처 공표 통계, 판정·비교 지역 몫 보정·평소 등락과 그 배수는 이 서비스의 비공식 계산이다. 둘을 구분해 말할 것.",
    "lifepop": "주민등록인구·등록외국인·공표된 생활인구는 공식 공표 값, 추정 생활인구와 체류인구는 이 서비스의 비공식 참고 추정치다.",
    "festival": "예측 값은 이 서비스의 비공식 참고 예측이다. 지난 회차 값의 바탕인 이동 건수는 국가데이터처 공표 통계다.",
    "datalab": "'방문자(관광공사)' 칸은 한국관광공사가 통신자료를 바탕으로 공개한 값(하루 단위 사람 수)이고, '추정 범위(이 서비스)' 칸과 "
               "'평소 같은 요일보다'·'날마다 들쭉날쭉한 정도'는 이 서비스의 비공식 계산이다. 날씨는 기상청 관측값이다. 셋을 구분해 말할 것. "
               + TOURISM_NAME_RULE,
    "rank": "이동 건수는 국가데이터처 공표 통계, 판정과 순위는 이 서비스의 비공식 계산이다.",
    "festival_check": "'날짜별 외지인'의 '방문자(관광공사)'는 한국관광공사가 통신자료를 바탕으로 공개한 사람 수이고, '회차별 이동'의 이동 건수는 "
                      "국가데이터처 공표 통계, 평소 대비·보정·추정 범위는 이 서비스의 비공식 계산이다. 둘을 구분해 말할 것. " + TOURISM_NAME_RULE,
    "calendar": "일정은 각 기관 자료(천문연구원·문체부·KBO·기상청·KOPIS·정부 발표)이고, 이동 건수는 국가데이터처 공표 통계, "
                "그 주 판정·야구 몫 추정·지난 기록은 이 서비스의 비공식 계산이다. 셋을 구분해 말할 것.",
}
MULT = "배수(이용자가 물을 때만 말함)"   # 순위 줄의 '평소 등락의 몇 배'(TEST_수정안_20261120.md 3번, 원칙 2의 예외)
# 주는 날짜로 말하기(TEST_수정안_20261120.md 8번)
DATE_RULE = ("주는 날짜(월–일)로 말할 것(예: 2025년 9월 29일–10월 5일, 결과에 '날짜' 칸이 있으면 그대로). 주차 이름('2025.10.1주차')은 "
             "이용자가 주차로 물었을 때만 함께 말할 것. 주차 이름은 그 주 목요일이 속한 달로 세기 때문에 날짜와 달이 어긋날 수 있다.")
# 2026-11-21 요청(TEST 2-2 한국시리즈 날짜): 하루 단위 날짜에는 요일을 날짜 옆에 붙여야 읽기 쉽다. 주 단위는 DATE_RULE.
DAY_RULE = ("하루 단위 날짜를 말할 때는 '10월 29일(수), 30일(목), 31일(금)'처럼 날짜 바로 옆에 괄호로 요일을 붙일 것"
            "(표로 보여 줄 때도 '요일' 칸을 따로 두지 말고 날짜 칸에 붙일 것).")
# 0.6.1(2026-11-22): 외지인·외부 유입이 누구를 세는지 결과에 분명히(출퇴근 포함 여부)
WHO_COUNTED = ("다른 시군구에 사는 사람이 들어온 이동은 출퇴근·통학까지 모두 셉니다(새 공장·쇼핑몰로 일하러 오는 사람이 늘어도 늘어남). "
               "날짜별 방문자(외지인)는 출퇴근하는 사람을 뺀 손님만이라 세는 사람이 달라요.")
OUTSIDER_MEANING = ("이 지역에 살지 않고, 일이나 학교 때문에 꾸준히 오지도 않는 사람. 이 지역으로 출퇴근·통학하는 사람은 들어가지 않아요. "
                    "한국관광공사 기준이에요.")
OUTSIDER_RULE = "외지인 숫자를 '그 지역을 찾은 사람 전부'로 말하지 말 것. 출퇴근·통학하는 사람은 빠져 있다고 함께 말할 것."
# 0.7.1 B(11-30 TEST: PlayMCP가 '몇 년이요?'부터 되물어 질문 한도를 씀)
YEAR_RULE = ("이용자가 연도를 말하지 않았으면 되묻지 말고, 지난 일을 물으면 가장 최근 회차(달만 말하면 올해 그 달, 아직 안 온 달이면 작년 그 달), "
             "앞날('올까', '어떨까')을 물으면 다음 회차로 보고, 그렇게 봤다고 첫 문장에 밝힐 것.")
COUNT_KINDS = {"judge", "rank"}   # get_movement는 시군구·시도일 때만 직접 붙임(전국·성·연령 나눠 보기는 관내 이동까지라)
CALC_BASIS_RULE = ("이용자가 계산 방법·근거를 깊게 물으면(왜 8주인지, 범위를 어떻게 정했는지 등) 결과와 get_metadata에 있는 내용까지만 "
                   "답하고, 없는 내용은 짐작해 채우지 말 것. 그때 한 번만 \"지금은 시범 운영 중이라 계산 근거 전체는 아직 공개 전이에요. "
                   "정식 운영 때 정리해서 공개할 예정이에요.\"라고 전할 것(계산 근거를 묻지 않은 답에는 붙이지 말 것).")
# 0.8.x 결과 틀(②): 규칙마다 집 하나 + 붙음 조건. 옛 RULES(종류마다 목록)는 같은 줄이 여러 종류에 복사돼
# 있었고, 결과에 그 칸이 없어도 붙었다(예: '보고서용 표기 예'). 이제 규칙은 이 표 한 곳에만 있고,
# 붙음 조건 셋 중 하나라도 맞으면 그 결과의 '답할 때 지킬 것'에 들어간다.
#   tools: 그 Tool이면 늘(Tool 이름) / keys: 결과 어디에든 그 말이 든 칸 이름이 있으면(안쪽 dict·list까지, 칸 이름만)
#   marks: 값으로만 알 수 있는 표지(_marks — 여러 해·연휴 주·프로야구)
WHY_RULE = ("이용자가 '왜'를 물어도 첫 문장은 '이 자료로는 원인을 확정할 수 없다'로 시작할 것. '가장 유력한 원인'처럼 원인에 순위를 매기지 말고, "
            "같은 시기 일은 '같은 시기에 ○○가 있었다'로 말하고, 영향이 있었을 '가능성'은 근거(지난 해 같은 시기의 반응·판정 크기·겹친 일정)와 "
            "한계를 함께 밝히면 말해도 된다. '~때문에 늘었다'처럼 확정하는 말만 하지 말 것.")
COUNT_KEYS = ("건수", "관외 유입", "유입 건수", "(건)", "건)")
OUTSIDER_KEYS = ("외지인", "방문자(관광공사", "방문자 수")
JUDGE_KEYS = ("판정",)
WEEK_KEYS = ("주차", "week", "기간(월–일)", "날짜", "주마다")
DAY_KEYS = ("data", "날짜별", "dates", "일정", "날마다")
LIFE_EST_KEYS = ("추정 생활인구", "추정 체류인구", "추정 범위(명", "넓은 범위(명")   # get_population 추정 칸(한 달·여러 달 이름이 다름)
TREND_RULE = ("여러 해에 걸쳐 외부 유입이 늘었다·줄었다고 확정하지 말 것(해마다 통신사 가입자 등 바탕이 달라 원값 추세는 믿기 어렵다). "
              "해마다 비교는 같은 주의 평소 대비 판정끼리 하고, 바탕이 바뀐 한계를 밝힌 뒤 장기 추세는 KOSIS 이사·한국관광 데이터랩을 안내할 것.")
VERDICT_FIRST_RULE = ("첫 문장부터 판정 말(평소 대비 몇 %, '평소 수준'·'조금 많음' 같은 단계)로 시작할 것. '사람이 더 왔다·덜 왔다'처럼 "
                      "사람 수로 바꾸거나 단정하는 말로 시작하지 말 것.")
RULE_TABLE = [
    # 건·명
    dict(text=COUNT_RULE, keys=COUNT_KEYS + ("유입 대비 증감",), tools=("compare_regions", "compare_past_years")),
    # 판정
    dict(text=VERDICT_FIRST_RULE, keys=("판정",)),
    dict(text="판정은 결과의 '판정 말하는 법'·'판정 풀이' 문장대로 말할 것: % 먼저, '배수'(평소 등락의 몇 배)는 숫자 대신 판정 단계별 말로 "
              "('3.5배'는 '3.5배로 늘었다'로 잘못 읽힌다). '" + MULT + "' 칸은 이용자가 배수를 직접 물을 때만 소수 한 자리 그대로 말할 것"
              "(1.9를 '약 2배'로 반올림하면 판정 기준과 어긋나 보인다). %를 직접 배로 바꾸지 말고, 문장에 '(평소의 약 N배)'가 있으면 그대로 말할 것. " + analysis.STAGE_RULE,
         keys=("판정 말하는 법", "판정 풀이", "배수")),
    dict(text="이용자가 판정 이유를 물으면 '판정 기준'을 밝힐 것(예: -2.0배는 2배를 '넘지' 않아 '조금 적음').", keys=("판정 기준",)),
    dict(text="'그 주 프로야구 홈경기'가 있으면 경기 수·관중과 '프로야구 홈경기 몫 추정'을 함께 말할 것"
              "(벚꽃·축제만 말하고 야구를 빼면 늘어난 이유를 한쪽으로 몰게 된다).", keys=("프로야구",), marks=("프로야구",)),
    dict(text="벚꽃·단풍 '지난 기록'이 있으면 그해 값을 지난 기록과 비교해 말할 것(예년보다 큰지 작은지).", keys=("지난 기록",)),
    dict(text=DATE_RULE, keys=WEEK_KEYS, marks=("주차",)),
    dict(text="'그 주 축제'가 있으면 그 주에 든 행사 일수·주말 일수를 함께 말할 것(행사가 이틀뿐인 주는 상승이 작게 나온다).",
         keys=("그 주 축제",)),
    dict(text="날씨와 일정은 판단 재료로 제시할 것. " + daily.WEATHER_RULE, keys=("날씨",)),
    dict(text=daily.DAILY_WX_RULE, keys=("날마다 날씨",)),
    dict(text=OUTSIDER_RULE, keys=OUTSIDER_KEYS),
    dict(text="연휴 주면 '연휴 주였다'는 사실과 지난 설·추석 때의 반응을 근거로 연휴 영향의 가능성을 말하되, 증가·감소의 원인을 연휴로 확정하지 말 것. "
              "'이 지역 지난 설·추석 주'가 있으면 비교해 예년보다 컸는지 작았는지를 말할 것.", keys=("연휴", "설·추석"), marks=("연휴",)),
    dict(text="해마다 원값(이동 건수)을 직접 비교하지 말고 평소 대비끼리 비교할 것(통신사 가입자 수 등 바탕이 해마다 달라짐).",
         marks=("여러 해",), tools=("compare_past_years",)),
    dict(text=TREND_RULE, marks=("여러 해",), tools=("compare_past_years",)),
    # 12-20: '2024년은 작년보다'처럼 어느 해인지 헷갈리는 답 막기
    dict(text="'작년'은 올해의 바로 앞 해에만 쓰고, 그보다 지난 해를 말할 때 그 앞 해는 '전년(2023년)'처럼 연도를 붙여 쓸 것.",
         keys=("지난 회차", "회차별"), marks=("여러 해",), tools=("compare_past_years",)),
    dict(text="'주의'에 원자료 확인 필요 구간이 있으면 그것을 가장 먼저 말할 것.", keys=("원자료 확인",)),
    dict(text="이용자가 '지난주'·'최근'을 물었는데 결과의 주가 그보다 앞이면 '지난주'라고 부르지 말고 '자료가 있는 가장 최근 주(날짜)'라고 말할 것.",
         tools=("analyze_period", "rank_regions", "get_trend", "get_national_breakdown")),
    dict(text="'지역 성격'에 추세 해석 주의가 있으면 몇 달 추세를 단정하지 말 것.", keys=("지역 성격",)),
    dict(text="'주의'·'지역 성격'이 있으면 함께 전할 것.", keys=("주의", "지역 성격")),
    # 순위
    dict(text="'평소보다 늘어난 곳'과 '평소보다 줄어든 곳'은 따로 보여 줄 것. 두 목록을 하나로 합치거나 다시 줄 세우지 말고, "
              "각 목록의 순서는 결과 그대로 둘 것(작은 군의 +30%는 평범할 수 있다). '평소와 가장 크게 달랐던 곳'처럼 방향 없이 물으면 "
              "늘어난 곳을 먼저 보여 주고, 줄어든 곳은 그 아래에 따로 짧게 보여 줄 것.", keys=("평소보다 늘어난", "평소보다 줄어든")),
    dict(text="결과에 나온 곳은 줄이지 말고 다 보여 줄 것. 이어서 볼 때는 그다음 순위부터.", keys=("순위", "이어서")),
    # 0.8.x(AQ-Test 2차 7번·Manual Test 12-14 ②): 판정이 센 순서를 '증가율 1위'로 읽음(PlayMCP '가장 크게 늘어난' → 도봉구)
    dict(text="순위는 '순위 방식'에 적힌 순서다.", keys=("순위 방식",)),
    dict(text="'가장 크게(많이) 늘어난 곳'을 물었으면 '증감률이 가장 큰 곳' 칸의 지역으로 답을 시작할 것(아래 목록의 1위는 평소 등락에 비해 유난한 곳이지 "
              "가장 크게 늘어난 곳이 아니다).", keys=("증감률이 가장 큰 곳",)),
    dict(text="'명절 주 공통 흐름'이 있으면 첫 문장에 그 흐름(판정한 지역 가운데 몇 곳이 평소 등락 2배 넘게 달라졌는지)부터 말하고, "
              "목록 1위 지역을 앞세워 말하지 말 것('가장 크게 늘어난 곳'을 물었으면 그 흐름 다음에 '증감률이 가장 큰 곳').", keys=("명절 주 공통 흐름",)),
    dict(text="'한 번에 보여 주는 길이'·'이어서'가 있으면 이미 받은 부분만 답하고, 그 문장대로 이어서 볼지 이용자에게 물을 것(스스로 여러 번 불러 다 펼치지 말 것). "
              "'기간 요약'은 물을 때만.", keys=("한 번에 보여 주는", "이어서")),
    dict(text="시군구 순위('많이 오는 곳')는 '읽는 법'을 함께 전하고, 좋은 곳·인기 지역처럼 평가하는 말은 '평소 대비 몇 %'처럼 기준을 밝힐 때만 쓸 것.",
         tools=("rank_regions",)),
    # 흐름
    # CI 검사(12-15): '전 주'가 든 칸은 결과에 없음 — 옛 RULES처럼 흐름 Tool에 늘
    dict(text="변화를 말할 때 전 주 대비만 말하지 말고 analyze_period로 평소 대비 판정을 함께 볼 것.", tools=("get_trend",)),
    dict(text="유입−유출(순유입)은 방문·통근 이동의 차이일 뿐 인구가 늘거나 줄었다는 뜻이 아니다.", keys=("유출", "순유입")),
    dict(text="'시 단위 주의'가 있으면 구 관외 유입을 더해 '시 밖에서 온 유입'이라고 부르지 말 것.", keys=("시 단위",)),
    # CI 검사(12-15): 연령·성별·입지유형은 칸 이름이 아니라 값('item')이라 칸으로는 안 걸림 — 전국 나눠 보기 Tool에 늘
    dict(text=NATIONAL_RULE, tools=("get_national_breakdown",)),
    # 연도·날짜
    dict(text=YEAR_RULE, tools=("analyze_period", "check_festival_visitors", "forecast_period", "get_events", "get_bloom_foliage",
                                "compare_past_years")),
    dict(text=DAY_RULE, keys=DAY_KEYS),
    # 축제·예측
    dict(text="예측은 100km 밖 비교 지역 몫을 뺀 상승률이다. '평소보다 몇 %'·'평소의 몇 배'로 바꿔 말하지 말고, 평소 대비는 '참고: 지난 회차 평소 대비 평균'을 따로 인용할 것. "
              "'예측: 하지 않음'이면 그 이유를 그대로 전하고 숫자를 지어내지 말 것. 범위는 '신뢰구간·오차범위'라고 부르지 말 것.", keys=("예측",)),
    dict(text="방문객 수(명)를 예측하거나 지어내지 말 것(이 결과와 따로라도). 주최 측 과거 발표는 출처와 함께 사실로만 말하고, "
              "건수를 명으로 바꾸거나 둘의 관계로 방문객을 보정하자고 제안하지 말 것.", tools=("forecast_period", "check_festival_visitors")),
    dict(text="'참고: 예상 관외 유입'은 가운데 값만 말하지 말고 범위와 함께 말할 것. 건수로 물으면 그 칸을 그대로 쓰고 직접 계산하지 말 것. "
              "반드시 '하루 평균 이동 건수'라고 말하고 '명'으로 바꾸지 말 것.", keys=("예상 관외 유입",)),
    dict(text="예측을 말할 때 '과거 채점에서 예측 대상 축제도 셋 중 하나는 그해 크게 늘지 않았다'를 반드시 함께 말할 것.", keys=("예측",)),
    dict(text="'작년보다 늘었나'는 '지난 회차'·'회차별 이동' 표의 상승률(100km 밖 비교 지역 몫 뺀 값·평소 대비)끼리 비교할 것. "
              "이동 건수 원값을 해마다 직접 비교하지 말 것(통신사 가입자 수 등 바탕이 해마다 달라짐).", keys=("지난 회차", "회차별")),
    # 날짜별 방문자(관광공사)
    dict(text="기간은 하루 평균을 먼저 말할 것. 여러 날을 직접 더하지 말고, 결과의 '연인원(같은 사람이 날마다 다시 세어짐)'을 쓰되 '방문객 ○명'이 아니라 "
              "'연인원 ○명'으로 부르고 '모두 몇 명(서로 다른 사람 수)은 아니에요'를 함께 말할 것. 연인원은 관광공사 값이 있는 날만 더한 것이고, "
              "빠진 날이 있으면 결과의 그 문장도 전할 것. 주최 측 발표와 비교할 때는 출처를 나누고 세는 방법이 달라 그대로 비교하기 어렵다고 말할 것.",
         keys=("연인원",)),
    dict(text="'추정 범위(이 서비스)' 칸은 늘 범위 그대로 말하고 가운데 값 하나로 줄이지 말 것. '읽는 법'이 있으면 왜 관광공사 값과 추정이 "
              "이어져 나오는지 그 문장으로 전할 것. 표로 보여 줄 때도 관광공사 값과 추정 범위를 다른 칸에 둘 것.", keys=("범위(이 서비스",)),
    dict(text="'날짜별로 나누지 않은 주'는 '결과 문장'대로 그 주 하루 평균 범위만 말할 것. 이용자가 그래도 날짜별 값을 찾으면 그때 "
              "'이용자가 날짜별 값을 찾을 때 알려 줄 이유'를 전할 것(날짜별 숫자를 지어내지 말 것).", keys=("나누지 않은",)),
    # 0.8.2: 경산 3월 평일 +60–75% → 4월 1일 −36%(보조자료 대조 2026-11-30)
    dict(text="3월 값은 새 학기·새 직장으로 막 옮겨 온 사람이 한 달 동안 '외지인'으로 잡힐 수 있어요(관광공사는 그 전달에 거의 안 온 사람을 외지인으로 셈). "
              "대학·공단이 많은 곳은 3월 평일이 부풀고 4월 1일에 뚝 떨어질 수 있습니다.", marks=("3월",)),
    dict(text="'평소 같은 요일보다'는 그 날 앞쪽 같은 요일과 비교한 것이다. '이 지역 평소 방문 모습'은 이용자가 그 지역이 어떤 곳인지 "
              "묻거나 평소 대비를 읽을 때만 꺼낼 것.", keys=("같은 요일",)),
    # 벚꽃·단풍·일정
    dict(text="벚꽃·단풍 날짜는 기상청 관측일이다. 웹 기사의 예보·예상 날짜가 있어도 관측일을 먼저 말하고, 웹 내용은 출처를 나눠 덧붙일 것.",
         tools=("get_bloom_foliage",), keys=("벚꽃", "단풍")),
    dict(text="'그 주 유입'이 '이동 자료에 없는 주'면 유입을 추정하거나 앞뒤 주로 미루어 결론 내지 말 것.", keys=("그 주 유입", "이동 자료")),
    # 생활인구
    dict(text="'추정 방법'을 한 줄로 함께 말할 것.", keys=("추정 방법",)),
    dict(text="'인구감소지역 지정' 칸은 이용자가 지정을 묻거나, 공표 값이 없는 까닭을 말할 때만 그대로 전할 것.", keys=("인구감소지역 지정",)),
    dict(text="추정치를 말할 때는 이 한 줄도 함께 말할 것: 생활인구는 주민등록 주소를 집으로 보고, 이 추정의 바탕인 이동 건수는 한 달 동안 밤(0–6시)에 가장 오래 머문 곳을 집으로 본다. "
              "그래서 주소와 실제 사는 곳이 다른 사람(다른 지역 대학에 다니는 학생, 군 장병 등)이 많은 지역은 차이가 날 수 있다. "
              "이 지역이 그렇다는 뜻은 아니니 지역 사정을 지어내 붙이지 말 것.", keys=LIFE_EST_KEYS),
    dict(text="추정은 늘 범위로 말하고, 가운데 값 하나(예: '약 5.32만 명')로 줄여 말하지 말 것. 첫 문장에도 범위를 쓸 것. "
              "표로 낼 때는 공표 값과 추정치를 다른 칸에 두고, 추정 칸에는 범위를 넣을 것(한 줄 시계열처럼 보이지 않게).",
         keys=LIFE_EST_KEYS),
    dict(text="보고서·자료에 쓸 때는 '생활인구 ○만 명'이 아니라 결과의 '보고서용 표기 예'를 그대로 권할 것(범위 포함).", keys=("보고서용 표기 예",)),
    dict(text="추정치로 보도자료를 써 달라고 하면 보도자료 형식(제목·부제·기관명·배포 일시 같은 모양)으로는 쓰지 말 것. "
              "대신 '비공식 참고 분석'으로, 같은 분석(등록인구 대비 배수, 전월·전년 대비 증감, 가장 많은 달)은 추정치와 범위를 붙여 해 줄 것.",
         tools=("get_population",)),
    dict(text="성별·연령별 체류인구, 체류일수, 숙박 여부, 카드 사용액은 이 서비스로 추정할 수 없다고 말하고 숫자를 만들지 말 것. "
              "공표된 달의 이런 값은 생활인구 공표 보도자료(KOSIS 표에는 성별·연령만 있음), 카드·소비 금액은 "
              "한국관광 데이터랩 '관광소비'를 안내할 것.", tools=("get_population",)),
    dict(text="'그 달 나우캐스트 관외 유입 주 평균(건)'은 하루 평균 이동 건수(그 달 주차들의 하루 평균을 평균낸 값)다. "
              "'주 평균 ○건'이라고 옮기지 말고 '하루 평균 ○건'이라고 말할 것.", keys=("관외 유입 주 평균",)),
    dict(text="아직 공표되지 않은 달의 추정값은 공식 수치처럼 인용하거나 퍼뜨리지 말 것. 주의 상자에 공표일이 없으면 결과의 공표 예상 시기를 답 글에서 알릴 것.",
         keys=("생활인구 공표", "공표 예정")),
    # 외국인 수(0.8.3): 원자료 집계가 바뀐 날을 넘어 비교하는 일은 결과 둘을 따로 불러 생기는 때가 많음
    dict(text="외국인 수를 다른 시기 결과와 비교하면 '다른 시기와 비교할 때 적을 상자'에서 그 시기의 상자를 출처 상자 바로 앞에 '>' 모양과 문구 그대로 적고, "
              "늘었다·줄었다고 단정하지 말 것. 비교하지 않으면 적지 말 것.", keys=("다른 시기와 비교할 때 적을 상자",)),
]
# 주의 상자(0.8.3): 추정·예측 값이 든 결과에만 붙는 줄(_answer)
BOX_KEY = "출처 앞에 적을 주의 상자"
BOX_RULE = (f"'{BOX_KEY}'는 답 글 뒤, 출처 상자 바로 앞에 '>' 모양과 문구 그대로 한 번 적을 것(맨 앞에 두지 말고, 답 글에서 같은 말을 되풀이하지 말 것). "
            "그 추정·예측 값을 답에 쓰지 않았으면 뺄 것. 여러 Tool 결과에 있으면 한 상자에 이어 적고 똑같은 줄은 한 번만.")
# 결과마다 붙는 공통 줄(0.8.0의 공통 6줄 960자를 줄임 — 뜻은 그대로: 출처 단서·'왜' 세 가지·오차범위)
COMMON_RULES = [
    "답 끝에 아래 '답 끝에 적을 출처'를 '>'로 시작하는 인용구 모양 그대로 적을 것(표·그래프·짧은 답에도, 문장에서 '비공식'이라 했어도 따로. 코드 블록에 넣지 말 것). "
    "여러 Tool 결과를 썼으면 출처 상자는 맨 끝에 하나만 두고 각 출처 줄을 모두 넣되, 똑같은 줄만 한 번으로 줄일 것. 웹 등 다른 곳 내용은 그 출처를 따로 밝힐 것.",
    "판정·비교·추정을 말할 때는 '빅데이터 Insight 판정으로는'처럼 계산한 곳을 밝힐 것('제가 계산한' 같은 말 금지). "
    "나우캐스트는 국가데이터처 원자료 이름이므로 이 서비스를 '나우캐스트 MCP'·'나우캐스트 분석'처럼 부르지 말 것.",
    WHY_RULE + " '신뢰구간'·'오차범위'·'유의하다'·'변동성'은 쓰지 말고, '평소 등락'을 '변동 폭'·'최고·최저 차이'로 바꾸지 말 것. "
    "범위·기간은 '~' 대신 '–'로 쓸 것(어떤 화면에서는 '~' 두 개 사이가 취소선으로 그어진다).",
]
NO_DATA_RULE = ("이 서비스 자료에는 지역별 출발지·연령·성별·시간대·체류 시간·방문 목적(귀향·관광·출장 등)이 없다. "
                "그런 분석을 할 수 있다고 말하거나 다음 단계로 제안하지 말 것(필요하면 데이터랩 등 다른 자료를 출처와 함께 안내).")
# 말 풀이: 결과 칸 이름에 그 말이 있으면 한 줄(0.8.x — AQ-Test 3·5·9번 '고향 사람' 질문에서 풀지 않고 씀)
GLOSSARY = [
    ("100km", "'100km 밖 비교 지역 몫을 뺀'", "멀리 떨어진 다른 지역도 함께 늘어난 만큼을 뺀 값이에요(전국이 같이 붐빈 몫을 덜어 냄)."),
    ("평소 등락", "'평소 등락'", "평범한 주에 보통 오르내리는 정도예요(가장 높은 주와 낮은 주의 차이가 아니에요)."),
    ("관외", "'관외 유입'", "다른 시군구에서 들어온 이동이에요."),
    ("관내", "'관내 이동'", "같은 시군구 안에서 오간 이동이에요."),
    ("%p", "'%p'", "퍼센트끼리의 차이예요(10%에서 15%면 5%p).", "글"),   # '%p'는 칸 이름이 아니라 값 글에 나옴(CI 검사 12-15)
    ("연인원", "'연인원'", "같은 사람이 날마다 다시 세어진 합이에요(서로 다른 사람 수가 아니에요)."),
]


SEOUL_RESIDENTIAL = {"양천구", "관악구", "은평구", "중랑구", "도봉구", "노원구", "강북구", "강동구"}


INTENSITY = "외부 유입 강도(관외 유입 ÷ 주민등록인구와 등록외국인, 최근 8주)"


def _ym_ko(ym):
    """'202610' → '2026년 10월'."""
    return f"{ym[:4]}년 {int(ym[4:6])}월"


def _official_pop(sido, sigungu, ym):
    """0.6.7: 주민등록인구·등록외국인(공표 값)을 생활인구 추정 여부와 상관없이 늘 붙인다(11-28:
    가진 건 알려 줘야 한다 — PlayMCP에서 '강남구 인구'를 '조회할 수 없다'고 답함). ym: 'YYYYMM', 그 달 또는 그 전 가장 최근 값."""
    try:
        jumin, frn = lifepop._reg(db, sido, sigungu)
    except Exception:
        return None
    jk = max((k for k in jumin if k <= ym), default=None) or (min(jumin) if jumin else None)
    fk = max((k for k in frn if k <= ym[:4]), default=None) or (min(frn) if frn else None)
    if not jk and not fk:
        return None
    out = {}
    if jk:
        out["주민등록인구(명)"] = round(jumin[jk])
        out["주민등록인구 기준"] = f"{_ym_ko(jk)} 말"
    if fk:
        out["등록외국인(명)"] = round(frn[fk])
        out["등록외국인 기준"] = f"{fk}년(해 단위)"
    out["출처"] = "주민등록인구: 행정안전부 주민등록인구통계, 등록외국인: 법무부(KOSIS)"
    out["읽을 때"] = ("공표된 값이다(추정 아님). 인구를 물으면 이 값과 기준 시점을 그대로 말할 것. "
                    "물은 달의 값이 아직 없으면 가장 최근 값이므로 그 기준 시점을 밝힐 것.")
    return out


def _profile(sido, sigungu):
    """지역 성격: 타지역 통근 비율, 주민등록인구·등록외국인, 외부 유입 강도, 추세 해석 주의.
    0.7.6: 마트(M9)에 있으면 그것을, 없으면 지금처럼 계산."""
    m = mart.profile(sido, sigungu)
    if m is not mart.MISS:
        return m
    return _profile_calc(sido, sigungu)


def _profile_calc(sido, sigungu):
    out, warn = {}, None
    try:
        share = lifepop.commute_share(db, sido, sigungu)
    except Exception:
        share = None
    if share is not None:
        out["타지역 통근 비율(%, 주민 중 다른 지역으로 출근)"] = share
    try:
        rows = analysis.series(db, sido, sigungu)[-8:]
        jumin, frn = lifepop._reg(db, sido, sigungu)
        if rows and jumin:
            from statistics import median as _med
            j = jumin[max(jumin)]
            f = frn[max(frn)] if frn else 0
            # 0.6.7: 나눈 값(주민 수)도 함께 보여 줌. 이름도 실제 계산(주민등록인구 + 등록외국인)대로
            out["주민등록인구(명, 공표)"] = round(j)
            out["주민등록인구 기준"] = f"{_ym_ko(max(jumin))} 말"
            if frn:
                out["등록외국인(명, 공표)"] = round(f)
                out["등록외국인 기준"] = f"{max(frn)}년(해 단위)"
            out[INTENSITY] = round(_med(v for _, _, v in rows if v) / (j + f), 2)
    except Exception:
        pass
    inten = out.get(INTENSITY)
    if (sido == "서울특별시" and sigungu in SEOUL_RESIDENTIAL) or (share is not None and share >= 30 and inten is not None and inten < 0.8):
        warn = ("주거 중심 도시 지역: 주간 오르내림은 맞지만 몇 달에 걸친 추세는 실제 방문 변화와 어긋날 수 있다"
                "(서울 검증에서 양천·관악·은평 추세 상관 0.01–0.48). 몇 달 추세를 단정하지 말 것(추세 해석 주의).")
    elif share is not None and share >= 30:
        warn = "주민 30% 이상이 다른 지역으로 출근하는 지역: 생활인구 추정·몇 달 추세 해석은 신뢰도가 낮다."
    if warn:
        out["추세 해석 주의"] = warn
    ts = safe.call("관광지 방문객 몫", tourism.share, db, sido, sigungu)
    if ts:
        out["관광지 방문객"] = ts
    return out or None


import contextvars   # noqa: E402
CURRENT_TOOL = contextvars.ContextVar("current_tool", default="")   # 0.8.x: 지금 부른 Tool 이름(규칙 붙음 조건 'tools')
HEAD_KEYS = ("값의 성격", "답할 때 지킬 것", "말 풀이", BOX_KEY, "답 끝에 적을 출처", "세는 사람", "서비스 도구")


def _keys(x, out=None):
    """결과 안 모든 칸 이름(안쪽 dict·list까지). 값 글은 보지 않음."""
    out = set() if out is None else out
    if isinstance(x, dict):
        for k, v in x.items():
            out.add(str(k))
            _keys(v, out)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _keys(v, out)
    return out


def _marks(txt):
    """값으로만 알 수 있는 표지(여러 해·연휴 주·프로야구). 결과 글 전체에서 한 번 봄."""
    m = set()
    if "연휴" in txt or "설·추석" in txt:
        m.add("연휴")
    if "프로야구" in txt:
        m.add("프로야구")
    if re.search(r"20[12]\d\.\d{1,2}\.\d주차", txt):
        m.add("주차")
    years = {a or b for a, b in re.findall(r"(20[12]\d)\.\d{1,2}\.\d주차|(20[12]\d)년", txt)}
    if len(years) >= 2:
        m.add("여러 해")
    if re.search(r'"날짜": "20\d\d-03-\d\d\(', txt):     # 0.8.x A3: 날짜별 줄(관광공사·추정)에 3월 날짜가 있을 때
        m.add("3월")
    return m


def _rules_for(r, calc, tool):
    keys = _keys(r)
    txt = json.dumps(r, ensure_ascii=False, default=str)
    marks = _marks(txt)
    out = []
    for rule in RULE_TABLE:
        hit = (tool and tool in rule.get("tools", ())) \
            or any(t in k for t in rule.get("keys", ()) for k in keys) \
            or bool(marks & set(rule.get("marks", ())))
        if hit and rule["text"] not in out:
            out.append(rule["text"])
    out += COMMON_RULES
    out.append(NO_DATA_RULE)   # 결과를 받은 뒤 '연령별로 볼까요?' 같은 제안을 막는 줄 — 결과 안에 늘
    if calc:
        out.append(CALC_BASIS_RULE)
    gloss = [f"{w}: {g}" for t, w, g, *where in GLOSSARY
             if (t in txt if where == ["글"] else any(t in k for k in keys))]
    return out, gloss


def _strip_head(r):
    """결과 속 결과에서 머리말·서비스 도구를 뺌(알맹이 칸은 그대로)."""
    return {k: v for k, v in r.items() if k not in HEAD_KEYS} if isinstance(r, dict) else r


def _box(*lines):
    """인용구 상자. 줄 사이에 빈 '>' 줄을 둠 — 없으면 마크다운이 이어진 줄을 한 문단으로 붙임."""
    return "\n>\n".join("> " + x for x in lines)


def _source_box(source, weather, calc):
    """출처 상자: 자료마다 한 줄(' / '로 이은 것을 나눔), 이 서비스 계산이 든 결과에만 계산 줄."""
    lines = [x.strip() for x in source.removeprefix("출처: ").split(" / ")]
    if weather:
        lines.append("날씨: 기상청 종관기상관측(ASOS) 관측값")
    return _box("📌 **출처**", *dict.fromkeys(lines), *([CALC] if calc else []))


def _release_line(r):
    """'○월 값은 ○월 ○일에 공표될 예정입니다.' — 공표일이 정해진 앞날일 때만(어림 시기·지난 날이면 빈 글)."""
    import kst
    today = kst.today()
    one = r.get("이 달 생활인구 공표")
    pairs = [(str(r.get("달", "")), one.get("공표일"))] if isinstance(one, dict) else \
            [(x["달"], x["공표 예정"]) for x in r.get("달마다", []) if isinstance(x, dict) and x.get("공표 예정")]
    by = {}
    for ym, d in pairs:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", str(d or "")) and dt.date.fromisoformat(d) > today:
            ym = ym.replace("-", "")
            by.setdefault(d, []).append((int(ym[:4]), int(ym[4:])))
    name = lambda y, rest: (f"{y}년 " if y != today.year else "") + rest
    out = []
    for d, ms in sorted(by.items()):
        day = dt.date.fromisoformat(d)
        out.append(f"{'·'.join(name(y, f'{m}월') for y, m in ms)} 값은 {name(day.year, f'{day.month}월 {day.day}일')}에 공표될 예정입니다.")
    return " ".join(out)


# 관광공사 외국인 값이 달 첫날 전국에서 한꺼번에 뛴 날 — 원자료 집계가 바뀐 것으로 봄
FOREIGN_BREAKS = (dt.date(2020, 3, 1), dt.date(2021, 1, 1), dt.date(2023, 1, 1), dt.date(2023, 3, 1), dt.date(2023, 4, 1))


def _foreign_lines(cuts):
    y23 = [d.month for d in cuts if d.year == 2023]        # 2023년은 1·3·4월에 잇달아 바뀜 → 한 묶음으로
    when = "·".join([f"{d.year}년 {d.month}월" for d in cuts if d.year != 2023]
                    + ([f"2023년 {y23[0]}월" + (f"~{y23[-1]}월" if len(y23) > 1 else "")] if y23 else []))
    return (f"🔎 **{when} 앞뒤의 외국인 수는 그대로 비교하기 어렵습니다**",
            "원자료의 집계 방식이 바뀐 것으로 보입니다. 같은 기간 안에서만 비교하시기 바랍니다.")


def _foreign_boxes(a, b):
    """a–b 결과를 다른 시기와 비교할 때 적을 상자: {시기: 상자}. 바뀐 날을 넘는 시기만."""
    edges = (None,) + FOREIGN_BREAKS + (None,)
    ko = lambda d: f"{d.year}년 {d.month}월"
    out = {}
    for lo, hi in zip(edges, edges[1:]):
        cuts = [d for d in FOREIGN_BREAKS if (hi and hi <= d <= b) or (lo and a < d <= lo)]
        if cuts:
            end = hi - dt.timedelta(days=1) if hi else None
            name = f"{ko(end)}까지" if not lo else f"{ko(lo)}부터" + (f" {ko(end)}까지" if end else "")
            if lo and end and (lo.year, lo.month) == (end.year, end.month):
                name = ko(lo)
            out[name] = _box(*_foreign_lines(cuts))
    return out


def _caution_box(r, kind, keys):
    """주의 상자(0.8.3): 걸리는 것만 한 상자에 이어 씀. 판정·비교·공표 값만 든 결과면 빈 글."""
    lines = []
    if kind == "lifepop" and any(t in k for t in ("과거 둘 중 한 번은 이 범위 안", "넓은 범위(명") for k in keys):
        if str(r.get("등급", "")).startswith("B("):
            lines += ["🔎 **생활인구를 공표하지 않는 지역의 추정값입니다**",
                      "비교할 공표값이 없어 정확도를 확인할 수 없으므로 참고용으로만 활용하시기 바랍니다."]
        else:
            lines += ["🔎 **공표 전 추정값입니다**",
                      ("실제 공표값과 다를 수 있으므로 참고용으로만 활용하시기 바랍니다. " + _release_line(r)).strip()]
    if kind == "festival" and any(k.startswith("예측(") for k in r):
        lines += ["🔎 **지난 축제를 바탕으로 예측한 값입니다**",
                  "날씨나 일정에 따라 실제와 다를 수 있으므로 참고용으로만 활용하시기 바랍니다."]
    if any("범위(이 서비스" in k for k in keys):
        lines += ["🔎 **최근 날짜는 추정값입니다**",
                  "관광공사 자료가 아직 나오지 않아 이 서비스가 계산한 값입니다. 나중에 나올 값과 다를 수 있습니다."]
    cuts = [d for d in FOREIGN_BREAKS if d.isoformat() in r.get("집계 방식이 바뀐 날", ())]
    if cuts:
        lines += _foreign_lines(cuts)
    return _box(*lines) if lines else ""


def _answer(r, kind, source, calc=False):
    """결과 앞에 값의 성격·답 규칙·말 풀이·답 끝에 적을 출처를 붙인다(오류 결과에는 붙이지 않음).
    0.8.x 결과 틀: 규칙은 RULE_TABLE에서 이 결과에 맞는 줄만(_rules_for), 서비스 도구는 Tool이 바뀐 뒤 14일만(_tool_notice).
    0.8.3: 출처는 인용구 상자로, 추정·예측 값이 든 결과엔 주의 상자도(문구는 여기서 정해 줌 — AI가 바꿔 쓰지 않게).
    calc=True면 출처와 별도 줄로 '계산: 빅데이터 Insight: 지역별 유입인구(…정부 공식 통계 아님)'를 붙인다
    (한 줄에 붙여 두면 AI가 계산 주체를 'KOBIGS 나우캐스트 서비스'로 읽음, 2026-11-14 시험)."""
    if not isinstance(r, dict) or "error" in r:
        return r
    weather = False
    # 0.7.0 C1: 날씨가 붙은 결과면 출처 줄에 기상청(11-27·28 TEST: 날씨로 답해도 기상청을 안 밝힘)
    if "기상청" not in source:
        txt = json.dumps(r, ensure_ascii=False, default=str)
        if "날씨 관측소" in txt or "그 주 날씨" in txt:
            weather = True
    r = {k: v for k, v in r.items() if k != "출처"}
    rules, gloss = _rules_for(r, calc, CURRENT_TOOL.get())
    head = {"값의 성격": NATURE[kind], "답할 때 지킬 것": rules}
    if gloss:
        head["말 풀이"] = gloss
    caution = _caution_box(r, kind, _keys(r))
    if caution:
        rules.insert(0, BOX_RULE)
        head[BOX_KEY] = caution
    head["답 끝에 적을 출처"] = _source_box(source, weather, calc)
    if kind in COUNT_KINDS:
        r = {"세는 사람": WHO_COUNTED, **r}
    notice = _tool_notice()
    return {**head, **r, **({"서비스 도구": notice} if notice else {})}


def _tool_notice():
    """Tool 정보가 바뀐 뒤 14일만 짧은 업데이트 안내(0.8.x — 그 밖엔 get_metadata)."""
    try:
        changed = dt.date.fromisoformat(TOOLS_CHANGED)
    except ValueError:
        return None
    if (kst.today() - changed).days > 14:
        return None
    return TOOL_NOTICE


@mcp.tool(annotations=READ_ONLY)
def get_metadata() -> dict:
    """이 서비스 소개('할 수 있는 일'·'할 수 없는 일')와 용어 정의·주의사항·판정 방식 이력을 돌려준다.
    '빅데이터 인사이트는 뭐 하는 거야?'·'빅데이터 인사이트로 뭘 할 수 있어?'(또는 'Insight 소개'·'Hello Insight'·'헬로 인사이트'·'안녕 인사이트'·'인사이트 소개', 이 서비스를 가리켜 '이건 뭐 하는 거야?'·'이 MCP는 뭐 하는 거야?')라고 하거나 이 서비스로 무엇을 할 수 있는지 물으면, 도구 이름을 보고 직접 요약하지 말고 이 도구를 불러 '할 수 있는 일'을 그대로 보여 줄 것('Insight 소개 유입인구'처럼 서비스 이름을 붙여도, '나우캐스트 MCP 뭐 할 수 있어?'처럼 옛 이름 나우캐스트로 물어도 이 도구다. 다른 '빅데이터 Insight' 서비스가 함께 연결돼 있으면 그쪽 소개도 함께).
    용어 뜻·계산 방법·쓰지 않는 자료를 물을 때도 쓴다. 자료별 최신 시점은 get_data_status."""
    return {
        "안내": NOTICE,
        "할 수 있는 일": {
            "제목": "빅데이터 Insight: 지역별 유입인구로 할 수 있는 일",
            "할 수 있는 일": [
                "한 기간 분석 — \"○○군 지난주 외부 유입이 평소보다 많았어?\", \"지난 주말 몇 명 왔어?\"(하루·한 주·한 달·명절, 날짜별 외지인 수까지)",
                "시 전체 보기 — \"수원시 지난 주말 몇 명 왔어?\", \"창원시 작년 추석보다 많이 왔어?\"(구가 있는 시도 시 이름으로 물으면 시 전체 사람 수로 답함, 이동 건수 판정은 구마다)",
                "축제 때 방문 — \"○○축제 때 사람 많이 왔어? 몇 명이었어?\"(평소·지난 회차와 비교함)",
                "작년·해마다 비교 — \"올해 추석에 작년보다 많이 왔어?\"",
                "흐름 보기 — \"○○시 올해 외부 유입 흐름 보여 줘\"",
                "지역 순위 — \"지난주 평소보다 가장 크게 늘어난 시군구는?\", \"외부에서 가장 많이 오는 곳은? 인구감소지역 중에서는?\"",
                "몰린 때 찾기 — \"○○군은 언제 사람이 몰렸어?\"",
                "지역 비교 — \"강릉이랑 속초 어디가 더 붐볐어?\", \"옆 군이랑 비교하면?\"",
                "지역 평소 모습 — \"○○은 어떤 곳이야? 평소에 외지인이 얼마나 와?\"",
                "그때 있었던 일 — \"지난 8월 ○○군에 무슨 행사가 있었어?\"(공휴일·축제·공연·날씨)",
                "앞날 참고 — \"○○축제 때 외부 유입이 얼마나 늘까?\", \"이번 설에 ○○ 붐빌까?\"(가능성만)",
                "인구 보기 — \"○○군 지난달 생활인구는?\", \"○○구 주민등록인구 몇 명이야?\"",
                "전국 나눠 보기 — \"지난달 전국에서 어느 연령이 많이 이동했어?\"(전국만, 같은 시군구 안 이동도 넣어 셈)",
                "함께 보는 자료 — 벚꽃·단풍 관측일, 자료 최신 시점, 의견 보내기",
            ],
            "할 수 없는 일": [
                "앞으로 올 축제·행사 방문객 수(명) 예측 — 지난 날의 하루 외지인 수(명)는 있지만 앞날의 사람 수는 예측하지 않음(축제 주 예측은 이동 건수 상승률 %)",
                "늘거나 준 원인 확정 — 같은 시기에 있었던 일과 지난 반응을 근거로 가능성까지만 말함",
                "날씨·사고 같은 돌발상황을 내다보기",
                "지역별 출발지·연령·성별·시간대·체류 시간·방문 목적(귀향·관광·출장 등) — 시군구 성·연령별 외지인 방문자는 "
                "한국관광 데이터랩 '지역별 현황 > 성/연령별 방문ㆍ소비 현황'에서 볼 수 있어요.",
                "여러 해에 걸친 추세 판단",
                "빠져나간 이동(유출)·순유입 — 자료 확인을 마칠 때까지 잠시 볼 수 없음",
            ],
            "의견": "틀린 값이나 추가했으면 하는 자료·기능은 \"의견 보낼게\"라고 말하면 개발자에게 전달",
            # 0.7.1 D(11-30 TEST: PlayMCP가 연령대 질문에 이 결과만 보고 '없다'고 답하고 개발자 전달을 안 물음)
            "없는 것을 물었을 때": "이용자가 물은 것이 위 '할 수 없는 일'에 있으면 그렇다고 말하고, " + feedback.HINT,
            # 0.7.1 B
            "연도를 말하지 않았을 때": YEAR_RULE,
            "버전": f"{VERSION} ({TOOLS_CHANGED} 업데이트, 시범 운영)",   # 0.6.7: 서버 값이라 늘 지금 버전
            "알림": "지금은 시범 운영 중이라 기준을 다듬고 있어요. 결과가 바뀔 수 있어요.",
            "보여 줄 때": "이용자가 '빅데이터 인사이트는 뭐 하는 거야?'·'빅데이터 인사이트로 뭘 할 수 있어?'(또는 'Insight 소개'·'Hello Insight'·'헬로 인사이트'·'안녕 인사이트'·'인사이트 소개', 이 서비스를 가리켜 '이건 뭐 하는 거야?'·'이 MCP는 뭐 하는 거야?')라고 하거나 할 수 있는 일을 물으면 이 칸을 문구 그대로, 위 순서대로 보여 줄 것. 예시 질문의 ○○은 그대로 둘 것. 다른 '빅데이터 Insight' 서비스도 연결돼 있으면 서비스마다 나눠 보여 줄 것. "
                     "'할 수 있는 일'과 '할 수 없는 일'만 그대로 보여 주고, 끝에 '버전'과 '알림'을 한 줄씩 붙일 것(버전도 빼지 말 것). 웹 검색·사진·직접 지은 서비스 설명을 덧붙이지 말 것. "
                     "이 서비스가 원인을 찾아 준다거나 축제 효과·성과를 잰다고 소개하지 말 것.",
        },
        # 0.8.5: 만든 곳을 물었을 때 이름도 답하는 규칙도 없어, 자료 기관이 만든 것으로 짐작할 수 있었음
        "누가 만들었나": {
            "답": "Developed by Kevin Capri\n참고용 서비스이며, 정부나 자료 제공 기관이 만든 것이 아닙니다.",
            "답할 때": "만든 사람·개발자·운영하는 곳을 물으면 '답' 두 줄을 그대로 적을 것. 개인인지 단체인지처럼 더 물으면 알려진 정보가 없다고만 하고 짐작하지 말 것.",
        },
        "정의": {
            "인구이동": "행정동 경계를 넘어 거주지가 아닌 행정동으로 이동한 뒤 30분 이상 머문 경우를 1건으로 센다.",
            "유입": "그 지역으로 들어온 이동 건수 (지역 기준: 도착지).",
            "유출": "그 지역에서 나간 이동 건수 (지역 기준: 거주지).",
            "관내": "거주하는 시군구 안의 다른 행정동으로 간 이동.",
            "관외": "거주하는 시군구 밖의 행정동으로 간 이동.",
            "거주지": "한 달 동안 0–6시에 가장 오래 머문 기지국 위치.",
            "입지유형": "상업지역(상권면적 70% 이상), 관광지(문체부 100선), 대형아울렛, 사무지역(직장인구 비율 상위 30%), 레저스포츠, 주거지등. 한 행정동에 여러 유형이 겹치면 이 순서대로 하나만 배정.",
        },
        "값의 단위": "주차별 일평균 이동 건수. 사람 수가 아니라 건수다. 한 사람이 하루에 여러 번 이동하면 여러 건으로 잡힌다.",
        "주의사항": [
            "이동 건수 값은 '건'으로 말할 것('120만 명이 이동했다'처럼 쓰지 말 것). 사람 수는 날짜별 외지인 방문자(명)로 따로 있다.",
            "값이 일평균이므로 여러 주를 더해서 '한 달 이동량'을 만들지 말 것. 기간 비교는 평균으로 할 것.",
            "성별, 연령, 입지유형, 시도는 같은 전체를 다른 기준으로 나눈 것이다. 서로 더하면 중복 집계가 된다.",
            "성별 합계는 전국 합계보다 약간 작다(성별 미상). 차이를 오류로 해석하지 말 것.",
            "전국 단위에서는 유입과 유출이 같다. 전국 순유입은 의미가 없다.",
            "유입은 2019년 1월 1주차부터, 유출은 2023년 1월 1주차부터 있다. 2023년 이전 순유입(유입-유출)은 계산할 수 없다.",
            "한 주는 월–일. 주차는 'YYYY.MM.N주차' 형식이고 그 주의 목요일이 속한 달로 센다(2022년만 수요일). 설·추석 연휴가 끼면 연휴 효과를 먼저 의심할 것.",
            "대구 군위군은 2023년 7월 경상북도에서 대구광역시로 편입됐다. 시군구 시계열은 시도가 바뀌어 두 줄로 나뉜다.",
            "SK텔레콤 가입자 기준을 가중치로 전체 인구로 추정한 값이다.",
        ],
        "도구 사용 규칙": [
            "'평소와 다른가·얼마나 늘었나'는 analyze_period로 판정할 것. 직접 평균을 내서 판정하지 말 것.",
            "여러 해에 걸쳐 외부 유입이 늘었다·줄었다고 확정하지 말 것(해마다 통신사 가입자 등 바탕이 달라 원값 추세는 믿기 어렵다). 해마다 비교는 같은 주의 평소 대비 판정끼리 하고, 바탕이 바뀐 한계를 밝힌 뒤 장기 추세는 KOSIS 이사·한국관광 데이터랩을 안내할 것.",
            "'그때 무슨 일이 있었나·언제였나'는 get_events(지역·기간), 그해 벚꽃·단풍 날짜는 get_bloom_foliage로 볼 것. "
            "둘 다 그 주 유입 판정을 함께 주므로 '그래서 사람이 많이 왔나'까지 이어서 답할 것.",
            "공표 전 달의 생활인구는 get_population으로만 추정할 것. 다른 통계표를 조합해 즉석에서 비율을 계산하지 말 것"
            "(검증된 방법과 범위가 도구에만 들어 있다).",
            "자료가 어디까지 있는지는 get_data_status로 확인할 것.",
            "'몇 명 왔나'는 analyze_period(날짜로 — 관광공사 하루 방문자, 최근 날은 이 서비스의 추정 범위), 축제 때는 check_festival_visitors로 볼 것. 이동 건수('건')를 '명'으로 바꿔 말하지 말 것.",
            CALC_BASIS_RULE,
            "모든 답 끝에 도구 결과의 '답 끝에 적을 출처'를 인용구 모양 그대로 적을 것. 공표 통계(이동 건수·주민등록·생활인구)와 "
            "이 서비스의 비공식 계산(판정·추정·예측)을 섞어 부르지 말 것.",
            "이용자가 값이나 설명이 이상하다고 하거나, 결과에 원자료 오류 가능성 같은 주의가 나오면 "
            "'운영자에게 알릴 수 있다(report_issue)'고 한 번 안내할 것. 실제로 보내는 것은 이용자가 원할 때만.",
            "서울에서 '지금·오늘 그 장소가 붐비나'처럼 실시간·장소 단위를 물으면, 이 서비스는 시군구·주 단위라는 것을 밝히고 "
            "서울 열린데이터광장의 '서울 실시간 도시데이터'를 안내할 것. 그 자료는 지난 기록을 주지 않으므로 지난 날짜 질문에는 안내하지 말고, "
            "지난 날의 하루 단위는 analyze_period에 날짜로(구 단위, 약 한 달 늦게 나옴) 볼 것.",
        ],
        "판정 방식 변경 이력": [
            "2026-11 서비스 시작: 평소 값 = 직전 8주(연휴 주 제외) 중앙값, 비교 지역(그때 고른 10곳) 몫 보정, "
            "평소 등락 = 2023년 3월 이후 평범한 주의 MAD×1.4826, 1·2·3배 기준 판정.",
            "2026-11 평일 공휴일이 하루 든 주: 비교 지역 몫 보정 대신 '평소 대비 − 그 지역 공휴일 하루당 반응'으로 판정(검증에서 오판 12% → 4–5%).",
            "2026-11-15 비교 지역이 이 지역과 반대로 크게 움직인 주를 표시만 함(판정은 그대로).",
            "2026-11-15 프로야구 홈경기 몫 추정과 '야구 몫 뺀 판정(참고)'을 더함(판정은 그대로).",
            "2026-11-15 벚꽃 만발·단풍 절정과 지역별 지난 기록을 더함(판정은 그대로).",
            "2026-11-19 축제 주를 평소 값에서 뺄지 정하는 기준의 평소 등락도 '그 주 전 자료만'으로 계산(자료가 쌓여도 지난 판정이 "
            "바뀌지 않게, 판정 쪽과 같은 방식). 이 수정으로 지난 판정 일부가 조금 바뀜.",
            "2026-11-19 전국 순위: '늘어난 곳'은 평소 대비 +1% 넘게 늘어난 곳만, '줄어든 곳'은 −1% 넘게 줄어든 곳만 넣고, 판정과 실제 "
            "방향이 엇갈린 곳은 따로 짧은 목록으로 보여 줌(판정은 그대로). 기간 순위(2023년 5월 말쯤부터)와 한 지역의 기간 결과를 더함.",
            "2026-11-20 기간 순위: 설·추석 같은 연휴 주(평일 공휴일 이틀 이상 포함)는 '가장 크게 튄 주'로 고르지 않고 '많음' 이상 "
            "횟수·되풀이에서도 뺌(연휴 주는 비교 지역들이 크고 제각각 움직여 배수가 부풂). 한 지역 결과는 연휴 주도 목록에 그대로 두고 "
            "횟수만 따로 셈. 한 주 판정·한 주 순위는 그대로.",
            "2026-11-22 날짜별 방문자: 관광공사 값이 아직 없는 최근 약 한 달(외지인)을 이동 자료로 추정해 범위로 이어 붙임"
            "(지역마다 최근 평범한 주 12개의 '관광공사 방문자 ÷ 관외 유입' 비율, 날짜별로는 그 지역 요일 몫으로 나눔. 설·추석·연말연시·"
            "샌드위치가 낀 주·크게 튄 주는 날짜별로 나누지 않고 그 주 하루 평균 범위만). 날마다 '평소 같은 요일 대비'(그 날 앞쪽 같은 요일 "
            "8개의 가운데값, 공휴일·연휴·그 지역 축제 날 뺌)를 더함. 주 판정은 그대로.",
            "2026-12 결과 칸 이름을 바꿈(판정·숫자는 그대로): 평소 대비(%)·평소 대비 변화(%) → 평소 유입 대비 증감률(%), "
            "최종 변화(%) → 보정한 증감률(%), 평소 출렁임(%) → 평소 등락(%), 비교군 대비 변화(%) → (비교 지역 몫 뺀) 보정한 증감률(%), "
            "공휴일 보정(%) → 이 지역 공휴일 반응(%), 비슷한 지역 10곳의 같은 주 변화(%) → 같은 주 비교 지역 증감률(%), "
            "관외 유입(일평균 건수) → 그 주 하루 평균 유입 건수, 평소 값 → 평소 하루 평균 유입 건수. '비슷한 지역'·'비교군'은 '비교 지역'으로 부름.",
            "2026-12 Tool을 13개에서 17개로 다시 나눔(판정·숫자는 그대로). 옛 이름 → 새 이름: analyze_region_week·get_datalab_daily → analyze_period, "
            "find_unusual_regions → rank_regions(순위)·find_peak_periods(한 지역이 튄 주), get_movement → get_trend(흐름)·get_national_breakdown(전국 나눠 보기)·"
            "rank_regions(많이 오는 곳 순위), compare_same_week → compare_past_years, estimate_life_pop → get_population, forecast_festival → forecast_period(앞날)·"
            "check_festival_visitors(지난 회차), get_region_calendar → get_events. 새로 생김: check_festival_visitors·compare_regions·describe_region. "
            "빠짐: 빠져나간 이동(유출) 조회.",
            "2026-12 구가 있는 시(수원·창원 등)를 시 이름으로 물으면 시 전체 사람 수(한국관광공사 시 값, 최근 약 한 달은 추정 범위)로 답함. "
            "이동 건수는 구마다만 보여 주고 시 합계는 내지 않음(더하면 같은 시 안에서 오간 이동까지 섞임). 개최 계획에 시로만 적혀 빠져 있던 축제를 더하고, "
            "2025년 축제 14회차의 날짜를 실제로 열린 날로 고침(그 지역의 평소 값·판정이 조금 바뀔 수 있음). 판정 방식은 그대로.",
            "판정 방식이 바뀌면 이 목록에 날짜와 함께 적는다. 예전에 인용된 판정과 지금 판정이 다르면 이 이력과 원자료 소급 수정을 먼저 의심할 것.",
        ],
        "함께 보여 주는 일정과 검증(2026-11)": {
            "원칙": "판정은 실제로 들어온 양 그대로다. 아래 일정은 '같은 시기에 있었던 일'로 붙이며 원인으로 확정하지 않는다(영향 가능성은 근거와 한계를 밝히면 말할 수 있다).",
            "프로야구 홈경기(KBO)": "구장이 있는 9개 시군구에서 2023–2026년 해마다 관중이 많은 주일수록 관외 유입이 많았다. "
                                "'프로야구 홈경기 몫 추정(%)'은 그 주 관중이 시즌 평균과 다른 만큼의 추정치(2023–2024로 계수를 구하고 "
                                "2025–2026에서 확인: 몫을 빼면 평소 등락 21% 감소).",
            "벚꽃 만발·단풍 절정(기상청 계절관측)": "관광형 시군구에서 단풍 절정 주(21곳 중 17곳 증가, 중앙값 +9.8%), "
                                          "벚꽃 만발 주(14곳 중 12곳 증가, 중앙값 +12.6%)에 관외 유입이 늘었다(2023–2026). "
                                          "효과가 확인된 명소 지역에만 '그 주 만발·절정'과 '이 지역 지난 기록'을 붙인다.",
            "대형 행사·축제·공연": "전국체전·국제행사(정부·주최 측 발표), 문체부 축제 계획, KOPIS 큰 공연장 공연을 같은 방식으로 붙인다.",
            "관광지 방문객(한국문화관광연구원)": "주요 유료관광지 월별 방문객이 관외 유입의 약 4% 이상인 지역은 달마다 유입과 함께 "
                                         "움직였다(2023.01–2026.05, 15곳 중 대부분 상관 0.6 이상). 2% 미만 지역은 안 보였다. "
                                         "그런 지역에만 '지역 성격'에 몫을 붙이고, 일정 도구에는 달별 상위 관광지를 정보로 보여 준다. 약 5개월 늦게 나온다.",
            "대형 시설 개점·폐점": "보도로 확인한 9곳을 시험해 스타필드 수원(2024.01)만 드러났다(개점 주 4.6배, 뒤로 관외 유입 약 30% 계단). "
                            "효과가 확인된 큰 개점만 판정에 '개점 뒤 8주' 안내를 붙이고, 나머지는 일정에 시험 결과와 함께 보여 준다.",
        },
        "검토했지만 쓰지 않는 자료와 방법": {
            "안내": "아래는 이 서비스가 '주간 외부 유입 변화'를 보는 데 써 보려고 시험한 것들이다. 이 목적에는 맞지 않았다는 뜻이고, "
                    "다른 목적에는 쓸모가 있을 수 있다. 이용자가 이 자료들로 유입 변화를 설명하려 하면 시험 결과를 알려 줄 것.",
            "유가·환율": "휘발유 값이 전년보다 20% 넘게 오른 달(2026년 4–6월)에도 전국 관외 유입은 -0.3–+2.1%로 변화가 없었다. "
                          "엔·달러 환율과 강원·제주 유입의 관계도 약했다(상관 0.2 안팎).",
            "폭염": "최고기온 35도 이상인 날에도 방문은 줄지 않았다(휴가철과 겹친다). 큰비·폭설·추위에는 줄었다.",
            "지자체 집계 해수욕장 이용객 수": "여름 유입 증가와 거의 맞지 않았다(순위상관 0.36). 지자체마다 세는 방식이 다르다.",
            "데이터랩 '현지인' 방문자": "그 지역 주민·근무자의 지역 안 이동이라 외부 방문이 아니다. 생활인구의 체류인구와 따로 움직였다(상관 0.30). 방문은 '외지인'으로 본다.",
            "공항 도착 여객": "제주는 유입과 함께 움직였지만(상관 0.8), 육지 공항(양양·여수·청주)은 노선 변화와 주민 이동 때문에 지역 방문의 근거가 되지 못했다.",
            "KTX·SRT 역 이용객": "중소도시 역(정읍·나주·진주 등)은 유입과 함께 움직였지만 대도시·수도권 역은 맞지 않았다. 월 단위 자료라 주간 판정에 쓰지 않는다. "
                                  "또 일부 역은 역이 있는 시군구보다 실제 목적지와 더 함께 움직였다(동대구역은 동구보다 대구 중구, 김천구미역은 김천보다 구미). "
                                  "반대로 대전역·울산역은 그렇지 않아 일반 규칙은 아니다. 역 이용 변화를 말할 때는 역이 있는 곳과 주변 목적지를 함께 볼 것.",
            "큰 관광지 한 곳의 일별 입장객": "국립중앙박물관 관람객은 용산구 관외 유입의 약 2.6%라, 관람객이 평소의 2배인 주에도 구 전체 유입은 거의 그대로였다. "
                                              "하루 방문객이 그 지역 관외 유입의 5% 이상은 되어야 주간 값에 드러난다.",
            "스키장": "스키장이 있는 11개 시군구 가운데 겨울 유입이 뚜렷이 느는 곳은 무주·평창·태백·정선뿐이었다.",
            "사건·사고와 하루짜리 행사": "나무위키 연도별 사건 문서(2023–2026년)에 실린 국내 사건 가운데 날짜와 시군구가 나온 약 100건을 대조했더니 "
                                          "시군구·주 단위에서 뚜렷이 보인 것은 20여 건이었다. 날짜는 해당 문서를 따랐고 보도로 일일이 확인하지는 않았다. "
                                          "하루짜리 큰 행사(예: 2025년 한국시리즈)도 주 평균에는 잘 드러나지 않았다.",
            "여러 해에 걸친 증감": "전국 유입에서 그 지역이 차지하는 비중의 해마다 변화가 다른 방문 자료와 같은 방향인 비율이 최근 1년 간격에서 51%뿐이었다. 장기 추세 판단에 쓰지 않는다.",
            "비슷한 축제로 예측 보정": "규모·예산·유형이 비슷한 축제를 섞어도 예측이 정확해지지 않았다. 예측은 그 축제 자신의 지난 회차로만 한다.",
            "이사(전입) 수": "관외 유입 증가는 이사와 거의 무관했다(화천 산천어축제 달의 총전입은 전달보다 줄었는데 관외 유입은 하루 약 2만 건).",
        },
        "인구감소지역 지정(생활인구 공표 대상)": {
            "안내": "'이번에 빠진 곳은?', '생활인구 대상은 몇 곳?'처럼 지정을 물으면 아래로 답할 것. 이용자가 말하는 '인구감소지역 89곳'은 "
                    "보통 재지정 기준상 89곳(92곳에서 인구활력+ 3곳을 뺀 것)이다. 한 지역의 이력은 get_population 결과의 '인구감소지역 지정' 칸.",
            **designation.SUMMARY,
        },
        "생활인구 관련 외부 연구(인용용)": {
            "안내": "생활인구 정책·의견을 물으면 아래 연구를 근거로 인용할 수 있다. 인용할 때는 기관·보고서·저자·연도를 함께 밝히고, "
                    "연구 결과이지 이 서비스의 계산이나 의견이 아님을 분명히 할 것. 대부분 2024–2025년 자료 기준이므로 "
                    "최신 결과는 원문과 국가데이터처 공표를 확인하도록 안내할 것.",
            "방문객 수보다 재방문·체류시간": "생활인구 1인당 카드 소비에는 체류인구 수보다 재방문율과 평균 체류시간의 영향이 더 컸다"
                                          "(한국농촌경제연구원 R2025-03, 박형호 외, 2025. 2024–2025년 생활인구 패널 분석).",
            "지역 유형마다 다른 정책": "생활인구 특성으로 인구감소지역 89곳을 5유형(한국지방행정연구원 2025-06, 박진경 외, 2025), "
                                     "카드 소비로 4유형(한국지방행정연구원 2025-07, 김민영·박진경, 2025)으로 나누었고, "
                                     "전국 252개 시군구를 집중성·방향성·자족성으로 6유형으로 나누었다(국토연구원 기본 25-17, 안소현 외, 2025). "
                                     "모두 같은 정책을 일괄 적용하기보다 유형별 접근을 제안했다.",
            "이웃 경쟁보다 연계": "인구감소지역에서 다른 지역으로 가는 이동 중 가까운 4개 시군구로 가는 비율은 약 10%였다"
                                "(한국지방행정연구원 2023-13, 이원도 외, 2023. SKT 자료). 행정구역을 넘는 정주·근무·방문 연계권을 "
                                "정책 단위로 쓰자는 제안(국토연구원 기본 25-17, 안소현 외, 2025), 이웃 지역끼리 생활인구를 뺏는 경쟁은 "
                                "피하자는 제안(한국보건사회연구원 2025-24, 장인수 외, 2025)이 있다.",
            "격차 고착 우려": "주민등록인구가 많은 지역일수록 생활인구도 많은 경향이 이어져, 생활인구 격차가 굳어질 수 있다는 전망이 있다"
                            "(한국보건사회연구원 2025-24, 장인수 외, 2025).",
            "제도 과제": "생활인구는 인구감소지역 89곳만 공표되어 전국 분석에 쓰기 어렵고(국토연구원 기본 25-17, 안소현 외, 2025), "
                       "시군구보다 작은 읍면동·생활권 단위 통계가 필요하다는 제안이 있다(한국농촌경제연구원 R2025-03, 박형호 외, 2025). "
                       "한 달에 11일 이상 머문 체류인구가 주민등록인구의 평균 33%(지역별 14–85%)라는 분석도 있다"
                       "(국토연구원 국토정책 Brief 1012, 안소현 외, 2025).",
            "통계를 읽을 때 주의": "체류인구는 통신 3사 비가입자와 가명결합 실패로 빠진 부분을 보정한 값이라 실제와 차이가 날 수 있다"
                                 "(국회입법조사처 NARS 입법·정책 169호, 하혜영, 2025. 나우캐스트 생활인구 사용자가이드 인용). "
                                 "체류인구를 머릿수로 보느냐 체류일수를 곱해 보느냐에 따라 결과가 달라진다(국토연구원 수시 23-29, 안소현 외, 2023).",
        },
        # 0.8.2: 계산 줄이 빠지고 판정을 '나우캐스트에 따르면'으로 씀(AQ-Test 2차 11번)
        "기사 인용 표기 예": {
            "출처 줄": "출처: 국가데이터처 KOBIGS 나우캐스트(이동 건수), 한국관광공사 한국관광 데이터랩(날짜별 방문자)",
            "계산 줄": "계산: 빅데이터 Insight: 지역별 유입인구(참고용 서비스, 정부 공식 통계 아님) — 판정·추정은 이 서비스의 비공식 계산",
            "예시 문장": "빅데이터 Insight(참고용 비공식 서비스) 판정으로는 ○○군의 지난주 외부 유입이 평소보다 많았다(원자료: 국가데이터처 나우캐스트).",
        },
        "원자료 받는 곳": "긴 기간의 하루 방문자 원자료가 필요하면 공공데이터포털의 '한국관광공사_빅데이터_지역별 방문자수'에서 한 번에 받을 수 있습니다. "
                     "(https://www.data.go.kr/data/15101972/openapi.do)",
        "출처": SOURCE,
        # 0.8.3: 값 없이 '인용은 어떻게 해?'만 물어도 완성된 출처 상자를 그대로 쓰게
        "인용할 때 적을 출처": {
            "이동 건수와 평소 대비 판정": _source_box(SOURCE, False, True),
            "날짜별 외지인 방문자 수": _source_box(DATALAB_SOURCE, False, True),
            "쓰는 법": "보고서·기사 등에 인용하는 방법을 물었을 때 해당하는 상자를 줄을 빼지 말고 그대로 보여 줄 것. "
                    "값을 조회했으면 이 칸이 아니라 그 결과의 '답 끝에 적을 출처'를 쓸 것.",
        },
        # 0.8.x: 결과마다 싣던 Tool 목록은 여기에만(결과 끝 '서비스 도구'는 Tool 정보가 바뀐 뒤 14일만)
        "서비스 도구": {**TOOL_NOTICE, f"도구 목록({len(TOOLS)}개)": TOOLS, "도구가 바뀐 날": TOOLS_CHANGED},
    }


LIST_UNIT_NOTE = ("이 목록의 시군구(구 포함) 단위로 유입 판정·날짜별 방문자·축제를 볼 수 있어요. 읍면동은 없어요. 생활인구는 일부 지역만 공표되고, "
                  "공표되지 않은 지역은 추정 범위를 보여 주되 출퇴근이 많은 곳(대도시 구 등)은 추정하지 않을 수 있어요. 일부 시는 축제가 구별로 나뉘지 않아 시 전체로 찾아요.")


@mcp.tool(annotations=READ_ONLY)
def list_regions(keyword: str = "") -> list:
    """시도·시군구 이름을 찾아 정확한 '시도'·'시군구' 짝을 돌려준다(중구·동구·서구처럼 여러 시도에 같은 이름이 있다).
    지역을 넣는 다른 도구를 부르기 전에 이름이 헷갈리면 먼저 쓴다. keyword를 비우면 시도 목록만 돌려준다."""
    names = analysis._NAMES
    if not keyword:
        if names is not None:
            return [{"시도": s} for s in names["sido"]]
        rows = db.execute("SELECT DISTINCT sido FROM moves WHERE category='시도' ORDER BY sido").fetchall()
        return [{"시도": r[0]} for r in rows]
    # 메모리 목록에서 찾음(2026-11-23, 표 전체를 훑어 3.6초). LIKE와 뜻이 달라질 수 있는 글자(%, _, 영문 대소문자)는 전처럼 DB
    if names is not None and not any(ch in keyword for ch in "%_") and keyword == keyword.lower() == keyword.upper():
        rows = [(a, b) for a, b in names["sgg"]
                if (b is not None and keyword in b) or (a is not None and keyword in a)]
    else:
        rows = db.execute(
            "SELECT DISTINCT sido, sigungu FROM moves WHERE category='시군구' "
            "AND (sigungu LIKE ? OR sido LIKE ?) ORDER BY sido, sigungu",
            (f"%{keyword}%", f"%{keyword}%")).fetchall()
    if not rows:          # 0.8.0: 줄임말·띄어쓰기('전남 함평', '수원 권선구')는 코드층 C2 부르는 이름으로
        import regionname
        key = " ".join(keyword.split())
        hit = regionname.names(db)[0].get(key) or regionname.names(db)[0].get(key + "군") or \
            regionname.names(db)[0].get(key + "시") or regionname.names(db)[0].get(key + "구") or []
        rows = [tuple(h) for h in hit]
        if not rows:                                       # '경기 수원'·'수원시' 같은 시 이름
            parts = key.split(" ")
            for c in regionname._city(db, " ".join(parts[:-1]), parts[-1]):
                rows += [(c[0], g) for g in citywide.get(db, *c)["gus"]]
    # 0.7.0 C7: 시도 이름만 바뀐 같은 곳(전라남도 구례군·전남광주통합특별시 구례군 등)은 지금 이름 하나로(11-28 TEST: 두 곳으로 나와 AI가 되물음).
    # 옛 이름으로 넣어도 계산은 그대로 된다(canon).
    out, seen = [], {}
    for a, b in rows:
        if b is None:
            out.append({"시도": a, "시군구": b})
            continue
        k = analysis.canon(a, b)
        cur = analysis.current_name(db, a, b)
        if k in seen:
            if (a, b) != cur:
                seen[k].setdefault("옛 이름", []).append(f"{a} {b}")
            continue
        row = {"시도": cur[0], "시군구": cur[1]}
        if (a, b) != cur:
            row["옛 이름"] = [f"{a} {b}"]
        seen[k] = row
        out.append(row)
    for row in out:
        if "옛 이름" in row:
            row["옛 이름"] = "·".join(sorted(set(row["옛 이름"]))) + "(옛 이름으로 넣어도 같은 곳으로 계산)"
    # 0.9.0: 결과에 든 구의 시 — '시 전체'로도 물을 수 있음
    by_city = {}
    for row in out:
        if row.get("시군구") and " " in row["시군구"]:
            by_city.setdefault((row["시도"], row["시군구"].split(" ", 1)[0]), []).append(row)
    for (sd, city), gu_rows in sorted(by_city.items(), reverse=True):
        c = citywide.get(db, sd, city)
        if c and len(gu_rows) == len(c["gus"]):            # 시 이름으로 찾은 때만(구 이름으로 찾으면 전과 같음)
            same = [r for r in out if (r.get("시도"), r.get("시군구")) == (sd, city)]
            row = same[0] if same else {"시도": sd, "시군구": city}
            row["시 전체"] = (f"{city}를 물으면 이 이름 하나로 부를 것 — 몇 명 왔는지·평소보다 많은지·작년과 비교·다른 지역과 비교·축제 모두 시 전체로 답한다"
                             "(한 주를 물으면 구마다의 판정도 함께 나옴). 아래 구 이름은 이용자가 구를 말했을 때만.")
            if not same:
                out.insert(0, row)
    if out:   # 0.8.2: 결과에 없는 말('대도시 구는 추정 안 함')을 지어냄(AQ-Test 2차 12번) — 목록 끝에 한 줄
        out.append({"단위 안내": LIST_UNIT_NOTE})
    return out


def _order(week: str) -> int:
    y, m, w = week.replace("주차", "").split(".")
    return int(y) * 1000 + int(m) * 10 + int(w)


def _pop(sido, sigungu, a=None, b=None):
    """주민등록인구 + 등록외국인. a·b(주차 번호)를 주면 그 기간 달별 주민등록인구 평균 + 그 해 등록외국인(그해 값이 아직 없으면
    가장 가까운 앞 해), 기간 중간에 생긴 구는 생긴 뒤 달만(0.7.0 A1④, 2026-11-28 — 그전엔 늘 가장 최근 인구로 나눴음)."""
    try:
        jumin, frn = lifepop._reg(db, sido, sigungu)
        if not jumin:
            return None
        if a and b:
            yms, y, m = [], a // 1000, (a // 10) % 100
            while y * 100 + m <= b // 10:
                yms.append(f"{y}{m:02d}")
                y, m = (y + 1, 1) if m == 12 else (y, m + 1)
            vals = [(ym, jumin[ym]) for ym in yms if ym in jumin]
            if vals:
                def frn_of(year):
                    ks = [k for k in (frn or {}) if int(k) <= year]
                    return frn[max(ks)] if ks else (frn[min(frn)] if frn else 0)
                return sum(v + frn_of(int(ym[:4])) for ym, v in vals) / len(vals)
        return jumin[max(jumin)] + (frn[max(frn)] if frn else 0)
    except Exception:
        return None


def _week_range(start_week, end_week, direction):
    """비운 끝은 자료의 처음·최신 주차로."""
    lo = 2019011 if direction == "유입" else 2023011
    a = _order(start_week) if start_week else lo
    b = _order(end_week) if end_week else analysis.latest_week(db)
    return max(a, lo), b


TOP_MAX = 10   # 0.8.x: 순위는 10개씩 + 이어서(PP 5장). 입력 범위(le)는 옛 연결이 20·30을 보내도 오류가 안 나게 넉넉히 두고 코드에서 자름
RankTop = Annotated[int, Field(description="시군구 순위에서 몇 곳까지(1–10, 기본 10 — 더 보려면 rank_from으로 이어서)", ge=1, le=100)]
RankOrder = Annotated[Literal["하루 평균 유입 건수", "(주민 1명당) 하루 평균 유입 건수"],
                      Field(description="시군구 순위 방식. 기본은 하루 평균 유입 건수 순, 주민 수에 비해 많이 오는 곳을 물으면 "
                                        "'(주민 1명당) 하루 평균 유입 건수'(유출이면 같은 방식으로 유출 건수)")]
RankFrom = Annotated[int, Field(description="시군구 순위를 몇 위부터 보여 줄지(기본 1, 이어서 볼 때 결과의 안내대로)", ge=1)]
Area = Annotated[Literal["전체", "인구감소지역", "인구활력+지역", "인구감소관심지역"],
                 Field(description="시군구 순위의 지역 범위. 기간 끝 주에 효력이 있던 행정안전부 지정 목록(2021-10 첫 지정 89곳, "
                                   "2022-02부터 관심지역 18곳, 2026-10 재지정 92곳·18곳). '인구감소지역'은 관심지역을 포함"
                                   "(결과에서 관심지역은 이름 옆 *), '인구활력+지역'은 2026-10 재지정부터 있는 구분(이름 옆 +). "
                                   "'인구감소관심지역'은 예전 값으로 '인구감소지역'과 같다. 결과의 '표시'·'지역 범위 안내'를 함께 전할 것.")]


def _movement(
    direction: Literal["유입", "유출"],
    category: Literal["전국", "성별", "연령", "입지유형", "시도", "시군구"],
    item: Annotated[str, Field(description="볼 대상. 흐름을 볼 때만 넣음(전국 '계', 성별 '남성', 연령 '30대', 입지유형 '관광지', "
                                           "시도 이름, 시군구 이름). 비우면 나눠 보기(전국)나 시군구 순위")] = "",
    start_week: Annotated[str, Field(description="시작 주 'YYYY.MM.N주차'(예: '2026.01.1주차'). 비우면 자료 처음부터")] = "",
    end_week: Annotated[str, Field(description="끝 주 'YYYY.MM.N주차'. 비우면 가장 최근 주차")] = "",
    sido: Sido = "",
    top: RankTop = 10,
    rank_from: RankFrom = 1,
    area: Area = "전체",
    order: RankOrder = "하루 평균 유입 건수",
) -> dict:
    """한 지역(또는 전국)에 외부에서 들어온 이동이 주별로 어떻게 흘러왔는지와, 외부에서 가장 많이 오는 시군구 순위를 돌려준다(값은 하루 평균 이동 건수).
    (0.7.8까지 Tool 설명) 단위: [여러 주 흐름 · 이동 건수(건)]
    ① 흐름: item에 시군구·시도 이름 또는 전국 '계' — '○○시 올해 외부 유입 흐름 보여 줘'. 석 달 이상이면 달별로 먼저(한 번에 1년), 한 달을 고르면 주별로.
    ② 전국 나눠 보기: item을 비우고 category에 성별·연령·입지유형·시도 — '지난달 전국에서 어느 연령이 많이 이동했어?'(전국 값만, 관내 이동 포함, 한 달씩).
    ③ 많이 오는 곳 순위: category='시군구', item 비움 — '외부에서 가장 많이 오는 시군구는? 인구감소지역 중에서는?'(area, order로 주민 1명당 순). 10곳씩, top으로 100곳까지.
    - item 값: 전국 '계' / 성별 '남성'·'여성' / 연령 '20대 미만'–'70대 이상' / 입지유형 '상업지역'·'관광지'·'대형아울렛'·'사무지역'·'레저스포츠'·'주거지등' / 시도 이름 / 시군구 이름(sido도 함께, list_regions로 확인).
    - 평소보다 '늘어난' 곳은 find_unusual_regions, 한 주가 평소와 다른지는 analyze_region_week, 해마다 비교는 compare_same_week, 날짜별 사람 수는 get_datalab_daily.
    - 결과에 '이어서' 안내가 있으면 답 끝에 이어서 볼지 묻는다. 유출은 2023년부터 있다."""
    try:
        a, b = _week_range(start_week, end_week, direction)
        analysis.week_dates(a)
        analysis.week_dates(b)
    except Exception:
        return {"error": "start_week·end_week 형식은 'YYYY.MM.N주차'(예: '2026.10.5주차')."}
    if a > b:
        if end_week and _order(end_week) < (2019011 if direction == "유입" else 2023011):
            return {"error": "주 단위 이동 자료는 " + ("2019년 1월" if direction == "유입" else "2023년 1월") + "부터 있다. 그 뒤 기간으로 물을 것."}
        return {"error": "시작이 끝보다 늦다(start·end 또는 기간의 앞뒤를 바꿀 것)."}
    if category == "전국" and not item:
        item = "계"
    if area != "전체" and (category != "시군구" or item):
        return {"error": "area(인구감소지역 등)는 시군구 순위(category='시군구', item 비움)에서만 쓴다."}
    asked = f"{analysis.label(a)} – {analysis.label(b)}"
    if not item:
        if category == "시군구":
            if daily.paused("movement_rank"):
                return {"error": "시군구 순위는 잠시 쉬는 중이다. 한 지역의 흐름은 get_trend로 볼 것."}
            r = movement.rank(db, direction, a, b, top, rank_from, area, _pop,
                              order if order in movement.ORDERS else movement.ORDERS[0])
            if not r:
                return {"error": "그 기간 자료가 없다. get_data_status로 기간을 확인할 것."}
            r = {"기간": asked, "단위": "일평균 이동 건수", "세는 사람": WHO_COUNTED, **r, "출처": SOURCE}
            src = SOURCE + (" / 지역 범위: " + designation.source_at(analysis.week_dates(b).split("–")[1])
                            if area != "전체" else "")
            return _answer(r, "nowcast", src)
        r = movement.breakdown(db, direction, category, a, b)
        if not r:
            return {"error": "결과 없음. 주차 형식과 유출은 2023년부터라는 점을 확인할 것."}
        r["물어본 기간"] = asked
        if category in ("성별", "연령", "입지유형"):
            r = {"범위": "전국 합계예요. 시군구·시도마다의 연령·성별·입지유형은 없어요.", **r}
        r["주의"] = "한 번에 한 기준만. 기준끼리 더하면 같은 이동이 두 번 세어진다. 성별 합계는 전국보다 조금 작다(성별 미상)."
        r["출처"] = SOURCE
        return _answer(r, "nowcast", SOURCE)
    q = ("SELECT week, within, outside, total, week_order FROM moves WHERE direction=? AND category=? AND item=? "
         "AND week_order BETWEEN ? AND ?")
    args = [direction, category, item, a, b]
    notes = []
    if category == "시군구":
        if not sido:
            return {"error": "시군구는 이름이 겹치므로 sido를 함께 넣어야 한다. list_regions로 확인할 것."}
        vs = analysis.variants(sido, item)
        q += f" AND sido IN ({','.join('?' * len(vs))})"
        args += [v[0] for v in vs]
        if len(vs) > 1:
            notes.append("시도 이름이 바뀐 지역이라 옛 이름(" + ", ".join(v[0] for v in vs) + ") 자료를 이어 붙였다.")
        rw = analysis.reform_week(sido, item)
        if rw and a < rw <= b:
            notes.append("이 기간에 행정구역 개편이 있어 개편 주차부터 관외 유입이 계단처럼 바뀐다(구 사이 이동이 관내→관외). "
                         "개편 전후는 관내+관외 합계로만 비교할 것.")
    q += " ORDER BY week_order"
    rows = db.execute(q, args).fetchall()
    if not rows:
        succ = analysis.successor(sido, item) if category == "시군구" else None
        if succ:
            return {"error": f"이 이름은 {succ[2]}부터 쓰이지 않는다({', '.join(succ[1])}(으)로 개편). "
                             "새 구 이름으로 조회해 관내+관외 합계를 더할 것."}
        return {"error": "결과 없음. 이름 표기(list_regions), 기간, 유출은 2023년부터라는 점을 확인할 것."}
    out = {"단위": "일평균 이동 건수"}
    if category in ("시군구", "시도"):
        out["세는 사람"] = f"관외 {direction}: " + WHO_COUNTED
    if not start_week or a <= (2019011 if direction == "유입" else 2023011):
        out["자료 시작"] = ("주 단위 이동은 " + ("2019년 1월(유입)" if direction == "유입" else "2023년 1월(유출)") + "부터, "
                        "평소와 다른지 판정은 2023년 5월 말쯤부터, 날짜별 방문자(관광공사)는 그보다 뒤부터 있어요(자료마다 시작이 달라요).")
    shown = rows[-movement.FLOW_WEEKS:]
    if len(shown) >= movement.MONTHLY_MIN_WEEKS:
        # 0.7.0 A5: 석 달 이상이면 달별로 먼저(주별 52줄 대신 12줄). 시군구는 주마다 판정한 개수·가장 튄 주도
        judged = {}
        if category == "시군구":
            tb = safe.call("달별 판정 표", analysis.region_table, db, sido, item, default={}) or {}
            judged = {w["wo"]: w for w in (tb.get(analysis.canon(sido, item)) or {}).get("weeks", [])}
        items = []
        for w, x, y, t, wo in shown:
            j = judged.get(wo)
            items.append({"label": w, "mon": analysis.monday(wo), "val": y,
                          "verdict": j["verdict"] if j else None, "ratio": j["ratio"] if j else None, "dev": j["dev"] if j else None})
        vname = "하루 평균 유입 건수(관외)" if direction == "유입" else "하루 평균 유출 건수(관외)"
        out["달별(주차 이름의 달)"] = movement.month_rows(items, vname)
        out["달별 읽는 법"] = movement.MONTH_NOTE
        out["주마다 자세히"] = movement.MONTH_PROMPT
    else:
        out["data"] = [{"week": w, "dates": analysis.week_dates(wo), "관내 이동": x, "관외 " + direction: y, "합계": t}
                       for w, x, y, t, wo in shown]
    if len(rows) > len(shown):
        first_shown = shown[0][4]
        prev_end = rows[-len(shown) - 1][4]
        prev_start = rows[max(0, len(rows) - 2 * len(shown))][4]
        out["한 번에 보여 주는 길이"] = (f"자료가 많아서 흐름은 한 번에 1년(52주)씩 보여 드려요. {analysis.label(first_shown)}부터 "
                                f"{analysis.label(shown[-1][4])}까지를 먼저 보여 드렸어요. 이어서 {analysis.date_ko(prev_start).split('–')[0]}부터 "
                                f"{analysis.date_ko(prev_end).split('–')[0]}이 든 주까지 보여 드릴까요?(이용자에게 이렇게 물을 것)")
    if category == "시군구" and len(rows) >= 8:
        def _summary():
            table = analysis.region_table(db, sido, item)
            first, last = analysis.judged_span(db)
            lo, hi = max(a, first), min(b, last)
            ws = movement.strong_weeks(table, sido, item, lo, hi)
            hd, hol = _hol_day_set(), analysis.holidays(db)
            rows_ = []
            for w in ws:
                row = {"날짜": analysis.date_ko(w["wo"]), "평소 유입 대비 증감률(%)": analysis._pct(w["dev"]), "판정": w["verdict"],
                       "판정 풀이": analysis.speak_short(w)}
                ev = _same_time(sido, item, w["wo"], hol.get(w["wo"]), hd)
                row["같은 시기에 있었던 일"] = ev or "이 서비스 자료에는 없음"
                rows_.append(row)
            r = table.get(analysis.canon(sido, item))
            strong = analysis._strong([w for w in (r or {}).get("weeks", []) if lo <= w["wo"] <= hi], True)
            rep = analysis.repeats([w["wo"] for w in strong]) if strong else False
            sm = {"판정한 기간": f"{analysis.label(lo)} – {analysis.label(hi)}",
                  "평소보다 특히 많았던 주(상위 5개, 연휴 주 뺌)": rows_ or "없음",
                  "해마다 같은 때 되풀이": "있음(서로 다른 두 해 이상 같은 때 '많음' 이상)" if rep else "없음",
                  "읽는 법": "여러 해의 이동 건수 원값으로 순위를 매기지 않는다(해마다 바탕이 다름). 평소 대비 판정으로만 골랐다. "
                           "이용자가 물을 때만 꺼낼 것."}
            if a // 1000 == b // 1000:     # 한 해 안이면 원값으로 가장 많이 온 주도(여러 해 원값 순위는 만들지 않음)
                raw = sorted(rows, key=lambda r: -(r[2] or 0))[:3]
                sm["이 해 안에서 가장 많이 온 주(관외 이동 원값)"] = [f"{analysis.date_ko(r[4])}: 하루 평균 {round(r[2]):,}건" for r in raw]
            return sm if lo <= hi else None
        with timing.step("긴 기간 요약"):       # 0.7.0: 속도 단계 기록(결과 그대로, B.Box 속도 11-29)
            sm = safe.call("긴 기간 요약", _summary)
        if sm:
            out["기간 요약(판정 기간)"] = sm
    out["주의"] = ("값은 사람 수가 아니라 이동 건수(일평균)다. '명'으로 말하지 말 것. 여러 주를 더해 월 합계를 만들지 말 것. "
                 "평소와 다른지 판정은 analyze_period로 할 것.")
    out["출처"] = SOURCE
    if notes:
        out["연결 주의"] = notes
    if category == "시군구":
        if " " in item:
            out["시 단위 주의"] = (f"{item.split(' ')[0]}는 구 단위 자료만 있다. 구의 관외 유입에는 같은 시 다른 구에서 온 이동이 들어 있어, "
                               "여러 구의 관외를 더하면 '시 밖에서 온 유입'보다 크다. 시 전체는 구별로 따로 보이거나, "
                               "관내+관외 합계를 더해 '구 사이 이동 포함'이라고 밝힐 것.")
        succ = analysis.successor(sido, item)
        if succ and b >= succ[0]:
            out["개편 안내"] = (f"이 지역은 {succ[2]}부터 {', '.join(succ[1])}(으)로 나뉘어 옛 이름 자료가 그 전 주에서 끝난다. "
                             "이어 보려면 새 구들을 같은 기간으로 조회해 관내+관외 합계를 더할 것(관외만은 개편 때문에 계단처럼 뜀).")
        sus = analysis.suspect(sido, item, a, b)
        if sus:
            out["주의"] = sus + [out["주의"]]
        with timing.step("지역 성격"):
            prof = _profile(sido, item)
        if prof:
            out["지역 성격"] = prof
    if direction == "유출":
        out["순유입 주의"] = "유입−유출은 방문·통근 이동의 차이다. 인구가 늘거나 줄었다는 뜻으로 말하지 말 것(이사는 KOSIS 국내인구이동통계)."
    return _answer(out, "nowcast", SOURCE, calc="기간 요약(판정 기간)" in out)


def _arrived():
    """자료 이름 → 새 자료가 들어온 날(0.7.0 A3, pipeline/update.py source_arrived). 표가 아직 없으면 빈 dict."""
    try:
        return {n: a for n, a in live.execute("SELECT name, arrived FROM source_arrived")}
    except sqlite3.OperationalError:
        return {}


def _as_of():
    """결과에 붙일 자료 기준(나우캐스트 최신 주차·새 주차가 들어온 날). 0.7.0 A3: 받기 성공 시각이 아니라 최신 주차가 바뀐 날."""
    try:
        r = live.execute("SELECT name, latest, fetched_ok FROM source_status WHERE name LIKE '나우캐스트%유입%'").fetchone()
        return {"자료 최신 주차": r[1], "새 주차가 들어온 날": _arrived().get(r[0]) or r[2]} if r else None
    except sqlite3.OperationalError:
        return None


def _addons(r, sido, sigungu, wo, mon, hd, light=False):
    """그 주에 있었던 일(곁가지). 하나가 실패해도 그 항목만 빠지고 판정은 그대로 나간다(safe.py).
    light=True(compare_same_week)면 결과에 안 쓰는 '이 지역 지난 기록(벚꽃·단풍)'은 만들지 않는다."""
    end = mon + dt.timedelta(days=6)
    fest = safe.call("축제", festival.in_week, sido, sigungu, mon, hd)
    if fest:
        r["그 주 축제(문체부 계획 일정, 원인 단정 금지)"] = fest
    gn = festival.gu_note(sigungu)
    if gn:
        r["축제 안내"] = gn
    bl, bc = safe.call("프로야구", baseball.week, sido, sigungu, mon, default=([], 0))
    if bl:
        r["그 주 프로야구 홈경기(KBO, 원인 단정 금지)"] = {"경기": bl, "관중 합계(명)": bc}
    if r.get("프로야구 홈경기 몫 추정(%)") is not None:
        r["프로야구 안내"] = ("판정은 야구로 들어온 이동까지 포함한 실제 변화다. '프로야구 홈경기 몫 추정'은 그 주 관중이 "
                          "시즌 평균보다 많거나 적어서 생긴 몫의 추정치(2023–2026 검증)이고, '야구 몫 뺀 판정'은 야구 말고 "
                          "다른 일이 있었는지 볼 때만 참고할 것. '같은 주에 홈경기 N경기가 있었고 그 몫이 약 X%로 추정된다'처럼 "
                          "말하고, 야구 때문이라고 단정하지 말 것.")
    else:
        r.pop("프로야구 홈경기 몫 추정(%)", None)
        r.pop("야구 몫 뺀 판정(참고)", None)
    sw = safe.call("벚꽃·단풍", season.in_week, sido, sigungu, mon)
    if sw:
        r["그 주 벚꽃 만발·단풍 절정(기상청 관측, 원인 단정 금지)"] = sw
    if not light and safe.call("벚꽃·단풍 명소", season.spots, sido, sigungu):
        hist = safe.call("벚꽃·단풍 지난 기록", lambda: season.history(analysis.prepare(db, sido, sigungu), sido, sigungu,
                                                                skip_year=wo // 1000))
        if hist:
            r["이 지역 지난 기록(벚꽃·단풍)"] = hist
            r["벚꽃·단풍 안내"] = ("지난 기록은 이 서비스가 같은 판정 계산으로 낸 과거 평균이다(묻는 해는 빼고 계산). "
                               "'이 지역은 그동안 단풍 절정 주에 평균 +X%였다'처럼 비교 근거로 말하고, "
                               "이번 주 변화를 단풍·벚꽃 때문이라고 확정하지 말 것. 같은 주 축제와 겹치는 경우가 많다.")
    be = safe.call("대형 행사", bigevents.in_range, sido, sigungu, mon, end)
    if be:
        r["그 주 대형 행사(정부·주최 측 발표 일정, 원인 단정 금지)"] = be
    fo = safe.call("대형 시설 개점", facility.after_open, sido, sigungu, mon)
    if fo:
        r["그 주 큰 시설 개점 안내(원인 단정 금지)"] = fo
    pf = safe.call("공연", perf.in_range, db, sido, sigungu, mon, end)
    if pf:
        r["그 주 큰 공연장 공연(KOPIS, 원인 단정 금지)"] = pf
        r["공연 자료 안내"] = perf.NOTE


def analyze_region_week(sido: Sido, sigungu: Sigungu, week: Week) -> dict:
    """한 시군구의 한 주에 외부에서 들어온 이동이 평소보다 많았는지·적었는지, 얼마나 달랐는지 판정한다 — '그 주 사람 많이 왔어?', '지난주 평소보다 붐볐어?'. 그 주 날씨·공휴일·축제·행사와 이 지역의 지난 기록도 함께 준다.
    (0.7.8까지 Tool 설명) 단위: [한 주 · 이동 건수(건) · 평소 대비 판정]
    - 평소 값은 직전 8주(연휴 주 제외) 중앙값이고, 같은 주 비교 지역의 움직임(평일 공휴일이 든 주는 이 지역의 공휴일 반응)을 빼고 판정한다.
    - 전국에서 어디가 튀었는지·한 지역이 언제 튀었는지는 find_unusual_regions, 여러 주 흐름은 get_movement, 지난 해 같은 주와 비교는 compare_same_week, 그 기간 일정 목록은 get_region_calendar, 날짜별 사람 수는 get_datalab_daily.
    - sido·sigungu는 list_regions로 확인한 이름, week는 'YYYY.MM.N주차'."""
    try:
        wo = _order(week)
        analysis.week_dates(wo)
    except Exception:
        return {"error": "week 형식은 'YYYY.MM.N주차'(예: '2026.01.3주차')."}
    return _analyze_week_checked(sido, sigungu, wo)


def _analyze_week_checked(sido, sigungu, wo):
    # 0.7.0 C3: 아직 자료가 없는 주(11-27 TEST '양평 지난주 분석'에서 오류 문구만 나감) — find_unusual_regions(#135)와 같은 안내
    with timing.step("최신 주 확인"):   # 0.8.0: 단계 밖 시간 찾기(결과 그대로)
        latest = analysis.latest_inflow_week(db)
    if latest and wo > latest:
        return {"error": f"아직 자료가 없는 주예요(나우캐스트는 주가 끝나고 약 11일 뒤 나옴). 가장 최근 주는 "
                         f"{analysis.date_ko(latest)}({_label(latest)}). '지난주'를 물으면 이 주로 다시 부를 것."}
    return _analyze_region_week(sido, sigungu, wo)


def _analyze_region_week(sido, sigungu, wo, light=False, P=None):
    """light=True(compare_same_week): 판정·그 주에 있었던 일·날씨·원자료 주의만 만들고, compare가 버리던 칸
    (지역 성격·지난 설·추석·같은 달 총전입·자료 기준·답 꾸미기)은 건너뜀. P는 해마다 같이 쓰는 판정 재료(2026-11-23)."""
    with timing.step("analysis.analyze 전체"):
        r = analysis.analyze(db, sido, sigungu, wo, P=P)
    if "error" not in r:
        mon = dt.date.fromisoformat(analysis.week_dates(wo)[:10])
        with timing.step("그 주 공휴일 읽기"):
            try:
                hd = {d for (d,) in db.execute("SELECT day FROM holidays WHERE day BETWEEN ? AND ?",
                                               (mon.isoformat(), (mon + dt.timedelta(days=6)).isoformat()))}
            except sqlite3.OperationalError:
                hd = set()
        with timing.step("곁가지(축제·야구·벚꽃·행사·시설·공연)"):
            _addons(r, sido, sigungu, wo, mon, hd, light)
        with timing.step("날씨(관측소·그 주·날마다)"):   # 0.8.0: 단계 밖 시간 찾기(결과 그대로)
            st = None if daily.paused("weather_attach") else safe.call("날씨 관측소", daily.station, db, sido, sigungu)
            if st:
                wl = safe.call("그 주 날씨", daily.week_weather, db, st[0], [wo], default={})
                if wl.get(wo):
                    r["그 주 날씨(기상청 관측, 원인 단정 금지)"] = wl[wo]
                    r["날씨 관측소"] = f"{st[1]}({st[0]}), {st[2]}. 관측소 값이라 산간·해안은 실제와 다를 수 있음"
                dl_ = safe.call("날마다 날씨", daily.daily_lines, db, st[0], mon, mon + dt.timedelta(days=6), default=[])
                if dl_:
                    r["날마다 날씨(기상청 관측, 원인 단정 금지)"] = dl_
        r["함께 볼 것"] = ["analyze_period에 그 주 날짜로(날짜별 외지인 방문자(명). 관광공사 값이 아직 없는 최근 날은 이 서비스의 추정 범위)"]
        with timing.step("원자료 의심 구간"):
            sus = safe.call("원자료 의심 구간", analysis.suspect, sido, sigungu, wo)
        if sus:
            r["주의"] = sus + r["주의"]
        if light:
            return r
        with timing.step("지역 성격"):
            prof = safe.call("지역 성격", _profile, sido, sigungu)
        if prof:
            r["지역 성격"] = prof
        def _past_holidays():
            hol = analysis.holidays(db)
            if not analysis.is_long_holiday(hol.get(wo)):
                return None
            P = analysis.prepare(db, sido, sigungu)
            past = [(w, hol[w][2], P["raw"].get(w)) for w in sorted(hol) if w != wo and w >= analysis.START
                    and hol[w][1] > 0 and P["raw"].get(w) is not None][-6:]
            return [{"주차": P["me"][w][0], "공휴일": n, "평소 유입 대비 증감률(%)": analysis._pct(v)} for w, n, v in past] or None
        with timing.step("지난 설·추석"):
            ph = safe.call("지난 설·추석", _past_holidays)
        if ph:
            r["이 지역 지난 설·추석 주 평소 유입 대비 증감률(%)"] = ph
        ym = f"{wo // 1000}{(wo // 10) % 100:02d}"
        try:
            with timing.step("같은 달 총전입"):
                mig = lifepop._by_period(db, "kosis_migration", lifepop._codes(db, sido, sigungu, "reg_pop"), "AND ITM_ID='T10'")
            if mig:
                m = ym if ym in mig else max(mig)
                r["참고: 같은 달 총전입(이사, 명, KOSIS 국내인구이동통계)"] = {
                    "달": m, "총전입": round(mig[m]),
                    "설명": "외부 유입(방문·통근 이동 건수)은 이사가 아니다. 이사가 늘었는지 물으면 이 값을 보여 줄 것."}
        except Exception:
            pass
        with timing.step("자료 기준"):
            r["자료 기준"] = _as_of()
    with timing.step("답 꾸미기(_answer)"):
        return _answer(r, "judge", SOURCE, calc=True)


def _wo_of_monday(mon):
    """월요일 날짜 → 주차 번호(week_dates의 반대). 목요일(2022년은 수요일)이 속한 달로 센다."""
    for k in (3, 2):
        d = mon + dt.timedelta(days=k)
        wo = d.year * 1000 + d.month * 10 + (d.day - 1) // 7 + 1
        if analysis.week_dates(wo)[:10] == mon.isoformat():
            return wo
    return None


def _label(wo):
    return f"{wo // 1000}.{(wo // 10) % 100:02d}.{wo % 10}주차"


def _same_weeks(wo, years_back):
    """해마다 비교할 주: 기본은 52주 전(월–일 같음), 설·추석 주는 그 해 설·추석 주끼리. 0.7.6: 마트(M2) 먼저."""
    m = mart.same_weeks(wo, years_back)
    if m is not mart.MISS:
        return m
    return _same_weeks_calc(wo, years_back)


def _same_weeks_calc(wo, years_back):
    mon = dt.date.fromisoformat(analysis.week_dates(wo)[:10])
    hol = analysis.holidays(db)
    h = hol.get(wo)
    tag = None
    if h and h[1] > 0 and h[2]:
        tag = "추석" if "추석" in h[2] else ("설" if "설" in h[2] else None)
    out = []
    for k in range(1, years_back + 1):
        base = mon - dt.timedelta(days=364 * k)
        w, how = _wo_of_monday(base), "52주 전(월–일 같음)"
        if tag:
            best = None
            for c, (_, lunar, names) in hol.items():
                if lunar > 0 and names and tag in names:
                    cm = dt.date.fromisoformat(analysis.week_dates(c)[:10])
                    gap = abs((cm - base).days)
                    if gap <= 70 and (best is None or (-lunar, gap) < (-best[1], best[2])):
                        best = (c, lunar, gap)
            if best:
                w, how = best[0], f"그 해 {tag} 주"
        out.append((k, w, how))
    return tag, out


Period = Annotated[str, Field(description="기간: 날짜 '2025-10-03', 날짜 범위 '2025-10-03~2025-10-09', 주차 '2025.10.1주차'"
                                             "(월–일, 그 주 목요일이 속한 달로 셈), 달 '2025-10', 명절·공휴일 '2025 추석'·'광복절', "
                                             "계절·철 '2025 단풍철'·'휴가철'")]


def _period(text):
    import period
    import kst
    return period.resolve(text, db, kst.today(), key=_service())


@mcp.tool(annotations=READ_ONLY)
def compare_past_years(sido: Sido, sigungu: Sigungu, period: Period,
                       years_back: Annotated[int, Field(description="몇 해 전까지 비교할지(1–3)", ge=1, le=3)] = 2) -> dict:
    """"작년보다?" — 같은 때를 해마다 비교함("작년보다 많았어?", "해마다 늘었어?", "올해 추석이 작년 추석보다 붐볐어?").
    단위: [그 때를 해마다 · 평소 대비 %끼리 비교]
    - 같은 주는 52주 전(월–일이 같음), 설·추석은 그해 설·추석 주끼리 맞춘다. 명절·공휴일은 그날이 든 주로 비교한다.
    - 아직 자료가 없는 앞날도 넣을 수 있다: 지난 해들 같은 때와 그때 잡힌 일정을 돌려준다(예측값 아님).
    - 한 기간 판정은 analyze_period, 축제 회차끼리는 check_festival_visitors, 여러 주 흐름은 get_trend."""
    import period as PD
    p = _period(period)
    if "error" in p:
        return {"error": p["error"]}
    years_back = max(1, min(3, int(years_back)))
    wo = PD.main_week(p)
    rw = analysis.REFORM_CITY.get(sigungu)                 # 화성시·부천시: 나뉘기 전 때를 물으면 전처럼 이동 판정으로
    if citywide.get(db, sido, sigungu) and not (rw and (wo or p["주차"][0]) < rw):
        return _city_years(sido, sigungu, p, [wo] if wo is not None else p["주차"], years_back)
    if wo is not None:
        return _compare_same_week(sido, sigungu, wo, years_back)
    weeks = p["주차"]
    if len(weeks) > 6:
        return {"error": f"'{p['이름']}': {len(weeks)}주라 해마다 비교하기엔 길다. 한 주·명절·6주 안의 기간으로 묻거나, "
                         "여러 주 흐름은 get_trend로."}
    rows = [_compare_same_week(sido, sigungu, w, years_back) for w in weeks]
    bad = [r for r in rows if "error" in r]
    if len(bad) == len(rows):
        return bad[0]
    # 0.8.x 결과 틀: 주마다 결과를 통째로(머리말·서비스 도구까지) 붙이면 2만 자를 넘었다(12-15 '2025-10' 3년 39,377자).
    # 알맹이 칸은 그대로 두고 주마다의 머리말만 빼고, 바깥에 한 번. 주마다 같은 '주의'·'비교하는 법'도 한 번.
    weekly, notes, how = [], [], None
    for r in rows:
        if "error" in r:
            continue
        r = _strip_head(r)
        how = how or r.pop("비교하는 법", None)
        r.pop("비교하는 법", None)
        for n in r.pop("주의", []) or []:
            if n not in notes:
                notes.append(n)
        weekly.append(r)
    out = {"지역": f"{sido} {sigungu}", "기간": p["이름"], "주별": weekly,
           "읽는 법": "기간이 여러 주라 주마다 해마다 비교했다. 주마다 '요약'을 함께 보고 말할 것."}
    if how:
        out["비교하는 법"] = how
    if notes:
        out["주의"] = notes
    return _answer(_with_week_note(out, p), "judge", SOURCE, calc=True)


def _city_years(sido, sigungu, p, weeks, years_back):
    """0.9.0 시 전체를 해마다: 같은 주끼리 하루 평균 외지인(명)과 평소 같은 요일 대비. 이동 건수 판정은 내지 않음."""
    if len(weeks) > 6:
        return {"error": f"'{p['이름']}': {len(weeks)}주라 해마다 비교하기엔 길다. 한 주·명절·6주 안의 기간으로 물을 것."}
    R = daily.Region(db, sido, sigungu, since=dt.date(2019, 1, 1))

    def one(wo, how):
        mon = dt.date.fromisoformat(analysis.week_dates(wo)[:10])
        ds = [mon + dt.timedelta(days=i) for i in range(7)]
        row = {"날짜": analysis.date_ko(wo), "주차": _label(wo), "비교한 방식": how}
        if not all(d in R.vis for d in ds):
            row["없음"] = "관광공사 값이 아직 없거나 빠진 주(최근 한 달은 analyze_period에 날짜로 물으면 추정 범위)"
            return row
        row["하루 평균 외지인(관광공사, 명)"] = round(sum(R.vis[d] for d in ds) / 7)
        us = [R.usual(d) for d in ds]
        if all(us):
            row["평소 같은 요일보다(%, +는 많음, -는 적음)"] = _signed_pct((sum(R.vis[d] for d in ds) / sum(us) - 1) * 100)
        return row
    rows = []
    for wo in weeks:
        _, past = _same_weeks(wo, years_back)
        rows.append({"비교한 주": [one(wo, "물은 주")] + [one(w, how) if w else {"주차": f"{k}년 전", "없음": "같은 주를 찾지 못함"}
                                                  for k, w, how in past]})
    out = {"지역": f"{sido} {sigungu} 전체", "기간": p["이름"], "시 전체 안내": citywide.note(sigungu),
           **(rows[0] if len(rows) == 1 else {"주별": rows}),
           "비교하는 법": "해마다 '평소 같은 요일보다 몇 %'끼리 비교한다. 하루 평균 외지인 수는 참고로만 말할 것.",
           "주의": ["2025년 5월–2026년 4월은 관광공사 값이 다른 자료보다 8–13%p 높게 나왔다. 이 구간과 다른 해의 사람 수(명)를 바로 빼거나 나눠 비교하지 말 것.",
                  f"{sigungu} 전체는 이동 건수 판정('많음·적음')을 내지 않는다. 판정은 구 이름으로 물을 것."]}
    return _answer(_with_week_note(out, p), "datalab", "한국관광공사 한국관광 데이터랩 지역별 방문자 수(통신자료 기반 추정)", calc=True)


def _compare_same_week(sido, sigungu, wo, years_back):
    try:
        analysis.week_dates(wo)
    except Exception:
        return {"error": "주차를 읽지 못했다."}
    years_back = max(1, min(3, int(years_back)))
    keep = ("기간(월–일)", "판정", "평소 유입 대비 증감률(%)", "(비교 지역 몫 뺀) 보정한 증감률(%)", "이 지역 공휴일 반응(%)", "보정한 증감률(%)",
            MULT, "그 주 하루 평균 유입 건수", "프로야구 홈경기 몫 추정(%)")

    sus_lines = []
    with timing.step("analysis.prepare(시계열·비교군)"):   # 0.7.0: 속도 단계 기록(결과 그대로, B.Box 속도 11-25)
        P = analysis.prepare(db, sido, sigungu)      # 해마다 같은 지역이라 판정 재료는 한 번만(2026-11-23)

    def one(w, how):
        r = _analyze_region_week(sido, sigungu, w, light=True, P=P) if P else _analyze_week_checked(sido, sigungu, w)
        row = {"주차": _label(w), "비교한 방식": how}
        if "error" in r:
            row["없음"] = r["error"]
            return row
        row.update({k: r[k] for k in keep if k in r})
        if analysis.is_suspect(sido, sigungu, w):
            row["원자료 확인 필요 구간"] = analysis.SUSPECT_FLAG
            sus_lines.extend(x for x in r.get("주의", []) if x.startswith("원자료 확인 필요 구간") and x not in sus_lines)
        ev = {k: v for k, v in r.items() if k.startswith("그 주 ") and v and "개점 안내" not in k}
        if ev:
            row["그 주에 있었던 일"] = ev
        ao = safe.call("개점 뒤 안내(해마다)", facility.after_open_short, sido, sigungu,
                       dt.date.fromisoformat(analysis.week_dates(w)[:10]))
        if ao:
            row["개점 뒤 안내"] = ao
        return row

    me = one(wo, "물은 주")
    future = False
    if "없음" in me:
        if wo <= (analysis.latest_inflow_week(db) or 0):
            return {"error": me["없음"]}
        # 아직 자료가 없는 앞으로의 주(2026-11-23): 지난 해들 같은 주와 그 주에 잡힌 일만 보여 줘 앞날 추론의 근거로
        future = True
        me = {"주차": _label(wo), "비교한 방식": "물은 주", "없음": "아직 자료가 없는 주(나우캐스트는 주가 끝나고 약 11일 뒤 나옴)"}
        planned = safe.call("그 주에 잡힌 일", _same_time, sido, sigungu, wo, analysis.holidays(db).get(wo), _hol_day_set(),
                            default=[])
        if planned:
            me["그 주에 잡힌 일"] = planned
    tag, weeks = _same_weeks(wo, years_back)
    rows = [me] + [one(w, how) if w else {"주차": f"{k}년 전", "없음": "같은 주를 찾지 못함"} for k, w, how in weeks]
    def short(x):
        return (f"{x['주차']} {x['보정한 증감률(%)']:+.1f}% {x['판정']}" if "판정" in x and x.get("보정한 증감률(%)") is not None
                else f"{x['주차']} 자료 없음")
    out = {
        "지역": f"{sido} {sigungu}",
        "비교한 주": rows,
        "요약": " / ".join(short(x) for x in rows),
        "비교하는 법": "해마다 그 해의 평소(직전 8주) 대비 변화와 판정끼리 비교한다. '그 주 하루 평균 유입 건수' 원값은 해마다 "
                 "통신사 가입자 등 바탕이 달라 직접 비교하지 말 것.",
        "주의": ["판정은 해마다 그 해 평소 등락으로 따로 낸 것이다. 올해가 작년보다 '몇 % 더 왔다'로 바꿔 말하지 말 것.",
               "'건'은 사람 수가 아니다. '명'으로 바꿔 말하지 말 것."],
        "출처": SOURCE,
    }
    if any("개점 뒤 안내" in x for x in rows):
        out["주의"].insert(0, "'개점 뒤 안내'가 붙은 해는 판정이 부풀려졌을 수 있으니, 그 해와 비교해 '더 왔다·덜 왔다'고 말하지 말 것.")
    if tag:
        out["주의"].insert(0, f"{tag} 주라서 지난 해도 그 해 {tag} 주와 비교했다(날짜가 달라도).")
    if sus_lines:
        out["주의"] = sus_lines + ["원자료 확인 필요 구간인 해와 비교해 '더 왔다·덜 왔다'고 말하지 말 것."] + out["주의"]
    if future:
        out["앞날 참고"] = ["물은 주는 아직 자료가 없다. 지난 해들 같은 주의 평소 대비·판정과 그 주에 잡힌 일을 근거로 "
                         "'~할 가능성이 있다'처럼 말하고, 예측값처럼 단정하지 말 것.",
                         "날씨·사고 같은 돌발상황은 반영하지 못한다. 숫자 범위 예측은 하지 말 것(축제 주는 forecast_period에 축제 이름으로).",
                         "해마다 판정 방식(비교 지역 몫 보정·공휴일 반응 보정)이 다를 수 있으니 '비교한 방식'·'판정'을 함께 볼 것."]
    return _answer(out, "judge", SOURCE, calc=True)


def _hol_day_set():
    try:
        return {d for (d,) in db.execute("SELECT day FROM holidays")}
    except sqlite3.OperationalError:
        return set()


def _same_time(sido, sigungu, wo, h, hd):
    """그 주에 있었던 일을 짧은 줄로(기간 결과의 지역별 주 목록용). 축제(문체부 계획)·대형 행사·프로야구·
    대형 시설 개점·벚꽃/단풍·공휴일. 하나가 실패해도 그 항목만 빠진다. 0.7.6: 마트(M2) 먼저."""
    m = mart.same_time(sido, sigungu, wo)
    if m is not mart.MISS:
        return m
    return _same_time_calc(sido, sigungu, wo, h, hd)


def _same_time_calc(sido, sigungu, wo, h, hd):
    mon = analysis.monday(wo)
    end = mon + dt.timedelta(days=6)
    out = []
    for f in safe.call("축제", festival.in_week, sido, sigungu, mon, hd, default=[]) or []:
        out.append(f"축제: {f['축제']}({f['기간']}{', ' + f['날짜 근거'] if f.get('날짜 근거') else ''})")
    for e in safe.call("대형 행사", bigevents.in_range, sido, sigungu, mon, end, default=[]) or []:
        out.append(f"대형 행사: {e['이름']}({e['시작']}–{e['끝']})")
    games, crowd = safe.call("프로야구", baseball.week, sido, sigungu, mon, default=([], 0))
    if games:
        out.append(f"프로야구 홈경기: {', '.join(games)}(관중 합계 {crowd:,}명)")
    for x in safe.call("벚꽃·단풍", season.in_week, sido, sigungu, mon, default=[]) or []:
        out.append(f"{x['종류']}: {x['명소']} {x['날짜']}({x['기준']})")
    ao = safe.call("개점 뒤 안내(기간)", facility.after_open_short, sido, sigungu, mon)
    if ao:
        out.append("대형 시설 개점: " + ao)
    if h and h[2]:
        out.append(f"공휴일: {h[2]}" + (" (연휴 주)" if analysis.is_long_holiday(h) else ""))
    return out


def _order_line(order):
    """결과 맨 위 '이 순위는 ○○ 순서예요'(0.7.0 A1②). 보정 전 값 순서면 판정과 다를 수 있다는 한 줄(E2)."""
    line = f"이 순위는 '{order}' 순서예요."
    if order != analysis.ORDERS[0]:
        line += (" 이 순서는 보정 전 값(평소 유입 대비)이라, 같은 주 비교 지역도 함께 늘어난 몫을 뺀 판정과는 다를 수 있어요"
                 "(줄마다 '같은 주 비교 지역 증감률'과 '판정 풀이'를 함께 볼 것).")
    else:
        line += " 같은 %라도 평소 등락이 작은 지역이 위로 와요(판정이 센 순서)."
    return line


def _top_rate(order, items):
    """판정이 센 순서(기본)일 때만, 증감률이 가장 큰 세 곳을 결과 앞에 함께. items = [(지역, 로그 증감)] — 실제로 늘어난 곳.
    기본 순서의 1위를 '가장 크게 늘어난 곳'으로 답하는 일을 막음."""
    if order != analysis.ORDERS[0]:
        return {}
    best = sorted((x for x in items if x[1] > 0), key=lambda x: -x[1])[:3]
    return {"증감률이 가장 큰 곳": [f"{k} +{analysis._pct(d)}%{analysis.times(analysis._pct(d))}" for k, d in best]} if best else {}


def _more_line(start, top, n):
    """순위는 10개씩, 끝에 이어 보기(0.7.0 A1①)."""
    nxt = start + top
    if start > n:                                   # rank_from이 끝을 넘으면 빈 목록 대신 몇 위까지 있는지
        return {"이어서": f"{n}위까지라 {start}위부터는 없다(rank_from을 {n}보다 작게)."}
    if n < nxt:
        return {}
    return {"이어서": f"{nxt}–{min(n, nxt + top - 1)}위를 이어서 보여 드릴까요? (rank_from={nxt}로 다시 부를 것. 답 끝에 이용자에게 바로 물을 것)"}


def _week_row(w):
    # 줄 모양(TEST_수정안_20261120.md 3+5번): 판정 바로 아래 '판정 풀이', 배수는 맨 아래 '물을 때만' 칸
    row = {"주차": analysis.label(w["wo"]), "기간(월–일)": analysis.week_dates(w["wo"]),
           "날짜": analysis.date_ko(w["wo"]),
           "평소 유입 대비 증감률(%)": analysis._pct(w["dev"]), "보정한 증감률(%)": analysis._pct(w["final"]),
           "평소 등락(%)": analysis._pct(w["s"]), "판정": w["verdict"],
           "판정 풀이": analysis.speak_short(w), "판정에 쓴 방식": w["method"],
           "평소 하루 평균 유입 건수": round(w["v"] / math.exp(w["dev"])),
           "평소 유입 대비 증감 건수": round(analysis.week_delta(w))}
    if w.get("com") is not None:
        row["같은 주 비교 지역 증감률(%)"] = analysis._pct(w["com"])
    if analysis.is_long_holiday(w["hol"]):
        row["연휴 주"] = w["hol"][2]
    row[MULT] = w["ratio"]
    return row


def _period_answer(a, b, top, sido, sigungu, asked, order=analysis.ORDERS[0], rank_from=1, area="전체"):
    """기간 순위(지역 없음) 또는 한 지역의 기간 내 튄 주 목록(지역 있음). 전국순위_기간확장_작업.md 1·2·9번."""
    table = analysis.region_table(db, sido, sigungu) if sigungu else analysis.period_table(db)
    first, last = analysis.judged_span(db)
    if first is None:
        return feedback.cant({"error": "판정할 수 있는 자료가 없다. get_data_status로 자료 상태를 확인할 것."}, "판정 자료 없음")
    a0, b0 = a or first, b or last
    if a0 > b0:
        return {"error": "시작이 끝보다 늦다(기간의 앞뒤를 바꿀 것)."}
    lo, hi = max(a0, first), min(b0, last)
    if lo > hi:
        return {"error": f"물어본 기간({analysis.label(a0)} – {analysis.label(b0)})에는 판정한 주가 없다. "
                         f"이 서비스는 {analysis.label(first)}부터 {analysis.label(last)}까지 판정한다."}
    y, m = first // 1000, (first // 10) % 100
    head = {
        "판정한 기간": f"{analysis.label(lo)} – {analysis.label(hi)}",
        "물어본 기간": asked,
        "안내": (f"이 서비스는 {y}년 {m + 1 if m < 12 else 1}월쯤부터 판정한다(코로나 시기를 뺀 기준, 지역에 따라 그 앞 달 말부터). "
               "물어본 기간이 그보다 앞서면 앞부분은 빠졌다고 이용자에게 먼저 말할 것."),
    }
    if area != "전체" and not sigungu:     # 0.8.0: 묶음 안에서만(목록은 기간 끝에 효력이 있던 것)
        ainfo = movement.area_info(area, lo, hi)
        if ainfo[0] is None:
            return {"error": ainfo[4][0]}
        table = {k: v for k, v in table.items() if movement.in_area(k, area, ainfo[0])}
        head["지역 범위"] = ainfo[1]
        if ainfo[2]:
            head["표시"] = ainfo[2]
    span = (analysis.monday(hi) - analysis.monday(lo)).days / 365.25
    repeat_word = f"해마다 같은 때 되풀이({int(span)}년 남짓한 자료 기준)" if span >= 1 else None
    rule = ("'해마다 같은 때 되풀이'는 서로 다른 두 해 이상에서 같은 때(앞뒤 2주 안)에 '많음' 이상(줄어든 쪽은 '적음' 이하)이 "
            "나왔다는 뜻이다. 원자료 확인 필요 구간인 주는 횟수에서 뺐다. 설·추석 같은 연휴 주(평일 공휴일이 이틀 이상 든 주 포함)는 "
            "횟수와 되풀이에서 빼고, 한 지역 결과에서는 '(연휴 주, 따로 셈)' 칸에 따로 셌다.")

    if sigungu:
        c = analysis.canon(sido, sigungu)
        r = table.get(c)
        if not r:
            return {"error": "지역을 찾지 못했거나 판정한 주가 없다. list_regions로 시도·시군구 이름을 확인할 것."}
        ws = [w for w in r["weeks"] if lo <= w["wo"] <= hi]
        hd, hol = _hol_day_set(), analysis.holidays(db)
        out = {**head, "지역": f"{r['sido']} {r['sigungu']}", "보여 주는 순서": f"'{order}'(판정이 센 주부터)" if order == analysis.ORDERS[0] else f"'{order}'"}
        if ws and (ws[0]["wo"] > lo or ws[-1]["wo"] < hi):
            out["이 지역 판정한 기간"] = f"{analysis.label(ws[0]['wo'])} – {analysis.label(ws[-1]['wo'])}"
        rw = analysis.new_start(r["sido"], r["sigungu"])
        if rw and r["weeks"]:
            out["판정 시작"] = analysis.start_note(r["weeks"][0]["wo"], rw)
        for up, name, cnt in ((True, "평소보다 많았던 주('많음' 이상)", "'많음' 이상 횟수"),
                              (False, "평소보다 적었던 주('적음' 이하)", "'적음' 이하 횟수")):
            hit = [w for w in ws if analysis.real_dir(w["ratio"], w["dev"])
                   and (w["ratio"] > analysis.STRONG if up else w["ratio"] < -analysis.STRONG)]
            # 0.8.0: find_peak_periods의 order·top·rank_from대로(전에는 기간 안 전부를 날짜순으로)
            okey = {analysis.ORDERS[1]: lambda w: w["dev"], analysis.ORDERS[2]: analysis.week_delta}.get(order, lambda w: w["ratio"])
            hit = sorted(hit, key=okey, reverse=up)
            first = max(1, int(rank_from or 1))
            inc = "(연휴 주 포함)" if any(w.get("hol") for w in hit) else ""
            n_hit, hit = len(hit), hit[first - 1:first - 1 + max(1, min(int(top or 10), TOP_MAX))]
            if first - 1 + len(hit) < n_hit:
                out[f"이어서({'많았던' if up else '적었던'} 주)"] = (f"{n_hit}개{inc} 가운데 {first}–{first - 1 + len(hit)}번째를 보여 드렸어요. "
                                                           f"이어서 보여 드릴까요?(이용자가 원하면 rank_from={first + len(hit)}로 다시 부를 것)")
            elif n_hit and first > n_hit:
                out[f"이어서({'많았던' if up else '적었던'} 주)"] = f"{n_hit}개{inc}뿐이라 {first}번째부터는 없어요."
            rows = []
            for w in hit:
                row = _week_row(w)
                ev = _same_time(r["sido"], r["sigungu"], w["wo"], hol.get(w["wo"]), hd)
                row["같은 시기에 있었던 일"] = ev or "이 서비스 자료에는 없음"
                if w["suspect"]:
                    row["원자료 확인 필요 구간"] = analysis.SUSPECT_FLAG
                rows.append(row)
            strong = analysis._strong(ws, up)
            out[name] = rows or "없음"
            out[cnt] = len(strong)
            hs = analysis._strong(ws, up, holiday=True)   # 연휴 주는 따로 셈(TEST_수정안_20261120.md 1-2번)
            if hs:
                out[cnt + "(연휴 주, 따로 셈)"] = len(hs)
            if repeat_word and analysis.repeats([w["wo"] for w in strong]):
                out["되풀이" + ("('많음' 이상)" if up else "('적음' 이하)")] = repeat_word
        sus = safe.call("원자료 의심 구간", analysis.suspect, r["sido"], r["sigungu"], lo, hi)
        out["판정 기준"] = analysis.JUDGE_RULE
        out["평소 등락 읽는 법"] = analysis.DEUNGRAK_NOTE
        out["AI에게"] = [
            "이용자가 물은 것만 답할 것(날짜를 물으면 날짜만, 그때 일을 물으면 그것만). 목록을 한꺼번에 다 펼치지 말 것.",
            "'같은 시기에 있었던 일'이 곧 원인은 아니다. '같은 시기에 ○○가 있었다'로 말하고, 영향 가능성은 근거와 한계를 밝혀 말해도 된다.",
            "'이 서비스 자료에는 없음'인 주는 이 서비스가 모르는 일이 있었을 수 있다. 이용자가 원하면 웹 검색을 안내할 것.",
            "해마다 되풀이되는 지역에서 '올해가 작년보다 많았나'를 물으면, 이동 건수를 직접 비교하지 말고 compare_past_years로 "
            "그 주를 불러 해마다 평소 대비 판정끼리 비교할 것.",
            rule,
        ]
        out["주의"] = (sus or []) + [
            "'건'은 사람 수가 아니다. '명'으로 바꿔 말하지 말 것.",
            "판정은 주마다 그때까지의 평소 값·평소 등락으로 따로 낸 것이다.",
        ]
        out["자료 기준"] = _as_of()
        return _answer(out, "rank", SOURCE, calc=True)

    up, down = analysis.rank_period(table, lo, hi, order)
    start = max(1, int(rank_from or 1))

    def rows(side):
        out = []
        for i, x in enumerate(side[start - 1:start - 1 + top], start):
            r, w = x["r"], x["best"]
            row = {"순위": i, "지역": f"{r['sido']} {r['sigungu']}", **_week_row(w)}
            row["'많음' 이상 횟수" if side is up else "'적음' 이하 횟수"] = x["n"]
            rw = analysis.new_start(r["sido"], r["sigungu"])
            if rw and r["weeks"]:
                row["판정 시작"] = analysis.start_note(r["weeks"][0]["wo"], rw)
            if x["repeat"] and repeat_word:
                row["되풀이"] = repeat_word
            ao = safe.call("개점 뒤 안내(기간 순위)", facility.after_open_short, r["sido"], r["sigungu"],
                           analysis.monday(w["wo"]))
            if ao:
                row["개점 뒤 안내"] = ao
            out.append(row)
        return out

    return _answer({
        **head,
        "순위 방식": _order_line(order),
        **_top_rate(order, [(f"{x['r']['sido']} {x['r']['sigungu']}", x["best"]["dev"]) for x in analysis.rank_period(table, lo, hi, analysis.ORDERS[1])[0]]),
        "판정한 지역 수": sum(1 for r in table.values() if any(lo <= w["wo"] <= hi for w in r["weeks"])),
        "평소보다 늘어난 곳": rows(up), "평소보다 줄어든 곳": rows(down),
        **_more_line(start, top, max(len(up), len(down))),
        "판정 기준": analysis.JUDGE_RULE,
        "평소 등락 읽는 법": analysis.DEUNGRAK_NOTE,
        "AI에게": [
            "이 결과에는 지역마다 이 기간에 가장 크게 튄 주 하나만 있다('많음' 이상 횟수에는 그 주도 들어 있다).",
            "이용자가 그 지역이 언제 또 튀었는지(날짜)나 그때 있었던 일을 물으면, sido·sigungu를 넣고 같은 기간으로 "
            "이 도구를 다시 부를 것. 순위만 물었으면 순위만 답할 것.",
            rule,
        ],
        "주의": [
            "원자료 확인 필요 구간인 주는 순위에서 뺐다.",
            "설·추석 같은 연휴 주(평일 공휴일이 이틀 이상 든 주 포함)는 이 순위에서 뺐다. 연휴 주에는 비교 지역들이 크고 "
            "제각각 움직여 평소 등락의 배수가 부풀기 때문이다. 연휴 주에 크게 튄 곳은 period에 그 주(날짜 하나나 주차 하나)를 넣어 한 주 순위로 따로 볼 것.",
            "한 지역에서만 크게 튀고 이웃 지역이 반대로 움직였으면 원자료 처리 오류일 수도 있다. 이용자가 원하면 report_issue로 알릴 수 있다.",
        ],
        "자료 기준": _as_of(),
    }, "rank", SOURCE, calc=True)


Top = Annotated[int, Field(description="늘어난 곳·줄어든 곳 각각 몇 곳까지(1–10, 기본 10 — 더 보려면 rank_from으로 이어서)", ge=1, le=30)]
UnusualFrom = Annotated[int, Field(description="몇 위부터 보여 줄지(기본 1, 이어서 볼 때 결과의 '이어서' 안내대로)", ge=1)]
UnusualOrder = Annotated[Literal["평소 등락 대비 (보정) 변화 순", "평소 유입 대비 증감률 순", "평소 유입 대비 증감 건수 순"],
                         Field(description="순위 방식. 기본은 '평소 등락 대비 (보정) 변화 순'(판정이 센 순서, 그냥 '어디가 튀었나'). "
                                           "'몇 % 늘었나'를 물으면 '평소 유입 대비 증감률 순', '몇 건 늘었나'를 물으면 '평소 유입 대비 증감 건수 순'")]
OneWeek = Annotated[str, Field(description="한 주 순위의 주차 'YYYY.MM.N주차'(예: '2026.10.5주차'). 비우면 가장 최근 주차. "
                                           "start_week·end_week·sigungu와 함께 쓰지 않음")]
StartWeek = Annotated[str, Field(description="기간 결과의 시작 주 'YYYY.MM.N주차'(예: '2023.06.1주차'). 비우면 판정할 수 있는 "
                                             "첫 주(2023년 5월 말쯤). 그보다 앞을 넣어도 앞부분은 빠지고 결과 맨 위에 실제 기간이 나옴")]
EndWeek = Annotated[str, Field(description="기간 결과의 끝 주 'YYYY.MM.N주차'(예: '2026.10.5주차'). 비우면 가장 최근 주차")]


def _unusual(week: OneWeek = "", top: Top = 10, start_week: StartWeek = "", end_week: EndWeek = "",
                         sido: Annotated[str, Field(description="기간 결과에서 한 지역만 볼 때 시도 이름(sigungu와 함께)")] = "",
                         sigungu: Annotated[str, Field(description="기간 결과에서 한 지역만 볼 때 시군구 이름. 넣으면 "
                                                                   "그 지역이 이 기간에 튄 주 전부와 같은 시기 일을 돌려줌")] = "",
                         order: UnusualOrder = "평소 등락 대비 (보정) 변화 순", rank_from: UnusualFrom = 1,
                         area: str = "전체") -> dict:
    """전국 시군구 중 외부에서 들어온 이동이 평소와 가장 크게 달랐던 곳의 순위를 돌려준다 — '이번 주 어디가 붐볐어?', '2023년부터 사람이 가장 갑자기 몰린 지역은?', '○○군은 언제 많이 왔어?'.
    (0.7.8까지 Tool 설명) 단위: [한 주 또는 기간 · 이동 건수(건) · 전국 순위]
    - 한 주 순위: week(비우면 가장 최근 주, 'YYYY.MM.N주차'). 기간 순위: start_week·end_week(하나만 넣어도 됨) — 지역마다 가장 크게 튄 주, '많음' 이상 횟수, 해마다 같은 때 되풀이 여부. 판정은 2023년 5월 말쯤부터 되고, 기간 순위는 연휴 주를 빼고 매긴다. 한 지역이 언제 튀었는지는 sido·sigungu를 함께 넣는다.
    - order: 기본은 평소 등락 대비 순(같은 %라도 평소 등락이 작은 곳이 위). '평소 유입 대비 증감률 순'은 몇 %, '평소 유입 대비 증감 건수 순'은 하루 몇 건(큰 도시가 위) — 뒤의 둘은 보정 전 값이라 판정과 다를 수 있다.
    - 늘어난 곳·줄어든 곳 각각 10곳씩(top 최대 30). '이어서' 안내가 있으면 rank_from으로 다음 묶음을 부른다. 직접 여러 지역·여러 주를 불러 순위를 만들지 않는다. 한 지역의 한 주는 analyze_region_week."""
    try:
        a = _order(start_week) if start_week else None
        b = _order(end_week) if end_week else None
        for x in (a, b):
            if x:
                analysis.week_dates(x)
    except Exception:
        return {"error": "start_week·end_week 형식은 'YYYY.MM.N주차'(예: '2023.06.1주차')."}
    top = max(1, min(int(top or 10), TOP_MAX))
    if order not in analysis.ORDERS:
        order = analysis.ORDERS[0]
    start = max(1, int(rank_from or 1))
    if bool(sido) != bool(sigungu):
        return {"error": "한 지역을 볼 때는 sido와 sigungu를 함께 넣을 것."}
    if a or b or sigungu:
        if week:
            return {"error": "week(한 주 순위)와 start_week·end_week·sigungu(기간 결과)는 함께 쓰지 말 것."}
        asked = f"{start_week or '처음'} – {end_week or '최신'}"
        return _period_answer(a, b, top, sido, sigungu, asked, order, start, area)
    try:
        if week:
            wo = _order(week)
        else:
            wo = analysis.latest_inflow_week(db)
    except Exception:
        return {"error": "week 형식은 'YYYY.MM.N주차'(예: '2026.10.5주차')."}
    # 아직 자료가 없는 주는 전국 계산 전에 돌려보냄(2026-11-27: 없는 주에 91.8초 계산 뒤 오류였음)
    latest = analysis.latest_inflow_week(db)
    if latest and wo > latest:
        return {"error": f"아직 자료가 없는 주다(나우캐스트는 주가 끝나고 약 11일 뒤 나옴). 가장 최근 주는 {_label(latest)}. "
                         "'지난주'를 물으면 이 주로 다시 부를 것."}
    rows = analysis.rank_week(db, wo)
    if not rows:
        return {"error": "그 주차 자료가 없거나 판정할 수 없다. get_data_status로 최신 주차를 확인할 것."}
    ainfo = None
    if area != "전체":                     # 0.8.0: 묶음(인구감소지역 등) 안에서만 — 순위 번호는 묶음 안에서 다시 매김
        ainfo = movement.area_info(area, wo, wo)
        if ainfo[0] is None:
            return {"error": ainfo[4][0]}
        rows = [x for x in rows if movement.in_area(analysis.canon(*x["지역"].split(" ", 1)), area, ainfo[0])]
    # 같은 방향 규칙(4번): 실제로 늘어난/줄어든 곳만 순위에. 엇갈린 곳은 원래 순위 안에 들었던 것만 따로 짧은 목록으로
    def clean(x):
        # 줄 모양(TEST_수정안_20261120.md 3+5번): 판정 바로 아래 '판정 풀이', 배수는 맨 아래 '물을 때만' 칸
        head = ("지역", "평소 유입 대비 증감률(%)", "보정한 증감률(%)", "평소 등락(%)", "판정")
        out = {k: x[k] for k in head if k in x}
        out["판정 풀이"] = analysis.speak_short({"verdict": x["판정"], "dev": x["_dev"], "final": x["_final"],
                                              "hol_adj": x["_hol"]})
        out.update({k: v for k, v in x.items() if k not in head and k != "배수" and not k.startswith("_")})
        out[MULT] = x["배수"]
        return out

    mixed = {}
    if order == analysis.ORDERS[0]:
        for sign, name in ((1, "비교하면 많았지만, 실제로 늘지는 않은 곳"), (-1, "비교하면 적었지만, 실제로 줄지는 않은 곳")):
            lines = [analysis.mixed_line(x["지역"], x["배수"], x["_dev"], x["_com"], x["_hol"])
                     for x in [x for x in rows if x["배수"] * sign > 0][start - 1:start - 1 + top]
                     if not analysis.real_dir(x["배수"], x["_dev"])]
            if lines:
                mixed[name] = lines
        up_all = [x for x in rows if x["배수"] > 0 and analysis.real_dir(x["배수"], x["_dev"])]
        down_all = [x for x in rows if x["배수"] < 0 and analysis.real_dir(x["배수"], x["_dev"])]
    else:   # 0.7.0 A1②: 보정 전 값 순서(실제로 늘어난·줄어든 곳)
        key = (lambda x: x["_dev"]) if order == analysis.ORDERS[1] else (lambda x: x["_delta"])
        up_all = sorted([x for x in rows if x["_dev"] > 0], key=key, reverse=True)
        down_all = sorted([x for x in rows if x["_dev"] < 0], key=key)
    up = [{"순위": i, **clean(x)} for i, x in enumerate(up_all[start - 1:start - 1 + top], start)]
    down = [{"순위": i, **clean(x)} for i, x in enumerate(down_all[start - 1:start - 1 + top], start)]
    mon = dt.date.fromisoformat(analysis.week_dates(wo)[:10])
    sus_lines = []
    for x in up + down:
        sd, _, sg = x["지역"].partition(" ")
        ao = safe.call("개점 뒤 안내(순위)", facility.after_open_short, sd, sg, mon)
        if ao:
            x["개점 뒤 안내"] = ao
        if analysis.is_suspect(sd, sg, wo):
            x["원자료 확인 필요 구간"] = analysis.SUSPECT_FLAG
            sus_lines.extend(f"{x['지역']} — {t}" for t in analysis.suspect(sd, sg, wo))
    h = analysis.holidays(db).get(wo)
    notes = []
    n_strong = sum(1 for x in rows if abs(x["배수"]) > 2)
    flow = {}
    if analysis.is_long_holiday(h):
        # 0.8.x(AQ-Test 2차 7번): 명절 주엔 전국 공통 흐름을 결과 맨 앞으로(있던 문장·수를 옮기기만 — 새로 세는 수 없음).
        # 끝에 있으면 AI가 1위 지역부터 말함
        flow = {"명절 주 공통 흐름": f"연휴 주({h[2]})라 지역마다 연휴 반응이 달라 판정이 흔들린다. 순위는 참고만 할 것.",
                "판정한 지역 수": len(rows), "평소 등락 2배 넘게 달라진 지역 수": n_strong}
    return _answer({
        **flow,
        "주차": f"{wo // 1000}.{(wo // 10) % 100:02d}.{wo % 10}주차", "기간(월–일)": analysis.week_dates(wo),
        "날짜": analysis.date_ko(wo),
        "순위 방식": _order_line(order),
        **_top_rate(order, [(x["지역"], x["_dev"]) for x in rows
                            if not analysis.is_suspect(*x["지역"].split(" ", 1), wo)]),
        **({"지역 범위": ainfo[1], "표시": ainfo[2]} if ainfo else {}),
        "판정한 지역 수": len(rows), "평소 등락 2배 넘게 달라진 지역 수": n_strong,
        "평소보다 늘어난 곳": up, "평소보다 줄어든 곳": down,
        **_more_line(start, top, max(len(up_all), len(down_all))),
        "평소 등락 읽는 법": analysis.DEUNGRAK_NOTE,
        **mixed, **({"엇갈린 곳 전하는 법": analysis.MIXED_NOTE} if mixed else {}),
        "판정 기준": analysis.JUDGE_RULE,
        "주의": sus_lines + notes + [
            "평소 등락 2배를 넘는 지역은 평범한 주에도 전국에서 몇 곳씩 나온다(공휴일 없는 주에 위로 약 5%, 아래로 약 3%).",
            "한 지역에서만 크게 튀고 이웃 지역이 반대로 움직였으면 원자료 처리 오류일 수도 있다. 이용자가 원하면 report_issue로 알릴 수 있다.",
        ],
    }, "rank", SOURCE, calc=True)


def _week_bounds(text):
    """기간 글 → (시작 주차 글, 끝 주차 글, 한 주인지). 비우면 ("", "", False). 오류면 {"error"}."""
    if not text:
        return "", "", False
    p = _period(text)
    if "error" in p:
        return p
    ws = p["주차"]
    return _label(ws[0]), _label(ws[-1]), len(ws) == 1


def _city_only(sido, sigungu, what, why=citywide.WHY):
    """0.9.0: 시 이름이고 그 이름의 이동 자료가 없으면(수원시 등) 구로 다시 부르라는 안내, 아니면 None.
    화성시·부천시는 나뉘기 전 이동 자료가 있어 전처럼 답함."""
    if citywide.get(db, sido, sigungu) and not analysis.series(db, sido, sigungu):
        return {"error": citywide.guide(db, sido, sigungu, what, why)}
    return None


def _region_args(sido, sigungu):
    """get_trend 입력 → 옛 흐름 조회의 (category, item, sido)."""
    if sigungu:
        return "시군구", sigungu, sido
    if not sido or sido in ("전국", "계"):
        return "전국", "계", ""
    return "시도", sido, ""


@mcp.tool(annotations=READ_ONLY)
def get_trend(sido: Annotated[str, Field(description="시도 이름(list_regions로 확인한 표기). 전국 흐름은 '전국'")],
              sigungu: Annotated[str, Field(description="시군구 이름. 비우면 시도(또는 전국) 흐름")] = "",
              start: Annotated[str, Field(description="시작(날짜·주차·달·명절·계절 이름). 비우면 자료 처음부터")] = "",
              end: Annotated[str, Field(description="끝(날짜·주차·달·명절·계절 이름). 비우면 가장 최근까지")] = "") -> dict:
    """"흐름 보여 줘" — 여러 주·여러 달의 오르내림(한 때의 판정은 analyze_period). 한 지역의 여러 주·여러 달 흐름(주·달 단위 추이) — '○○시 올해 외부 유입 흐름 보여 줘'.
    단위: [여러 주 흐름 · 하루 평균 이동 건수(건)]
    - 시군구·시도·전국. 석 달 이상이면 달별로 먼저(한 번에 1년), 한 달을 고르면 주별로. 시군구는 기간 안에 평소보다 특히 많았던 주도 요약.
    - 한 기간이 평소보다 많았는지는 analyze_period, 해마다 같은 때는 compare_past_years, 많이 오는 곳 순위는 rank_regions.
    - 결과에 '이어서' 안내가 있으면 답 끝에 이어서 볼지 묻는다."""
    a = _week_bounds(start)
    if isinstance(a, dict):
        return a
    b = _week_bounds(end)
    if isinstance(b, dict):
        return b
    g = _city_only(sido, sigungu, "여러 주 흐름 보기는")
    if g:
        return g
    category, item, sd = _region_args(sido, sigungu)
    return _movement("유입", category, item, a[0], b[1], sd)


Breakdown = Literal["성별", "연령", "입지유형", "시도"]


@mcp.tool(annotations=READ_ONLY)
def get_national_breakdown(period: Annotated[str, Field(description="기간(날짜·주차·달·명절·계절 이름). 비우면 가장 최근 주")] = "",
                           by: Annotated[Breakdown, Field(description="나눌 기준: 성별·연령·입지유형(관광지·상업지역 등)·시도")] = "연령"
                           ) -> dict:
    """전국 유입 이동을 성별·연령·지역 유형(관광지형 등)·시도로 나눠 봄 — 외지에서 온 관외 유입과 같은 시군구 안 관내 이동을 함께 세고, 비중은 둘을 더한 합계 기준. 지역별(시군구·시도 안의 연령·성별)은 없음.
    단위: [기간 · 전국 하루 평균 이동 건수(건)]
    - 한 번에 한 기준만(기준끼리 더하지 않음). 한 지역의 흐름은 get_trend."""
    if period:
        a = _week_bounds(period)
        if isinstance(a, dict):
            return a
        sw, ew = a[0], a[1]
        if _order(sw) > (analysis.latest_inflow_week(db) or 0):
            return {"error": f"아직 자료가 없는 기간이다(이동 자료는 {_label(analysis.latest_inflow_week(db))}까지)."}
    else:
        w = _label(analysis.latest_inflow_week(db))
        sw = ew = w
    return _movement("유입", by, "", sw, ew)


RankBasis = Literal["평소 대비", "규모"]


@mcp.tool(annotations=READ_ONLY)
def rank_regions(period: Annotated[str, Field(description="지난 기간(날짜·주차·달·명절·계절 이름, 여러 해도 됨 — "
                                                          "'2025.01.1주차~2025.12.4주차'). 하루는 그 날이 든 주로. 비우면 가장 최근 주")] = "",
                 basis: Annotated[RankBasis, Field(description="'평소 대비'(평소보다 크게 늘어난·줄어든 곳) 또는 "
                                                               "'규모'(외부에서 들어온 이동이 많은 곳, 출퇴근도 든 건수)")] = "평소 대비",
                 area: Area = "전체",
                 top: Annotated[int, Field(description="몇 곳까지(1–10, 기본 10 — 평소 대비는 늘어난 곳·줄어든 곳 각각. 더 보려면 rank_from으로 이어서)",
                                           ge=1, le=100)] = 10,
                 rank_from: Annotated[int, Field(description="몇 위부터(기본 1, 이어서 볼 때 결과의 안내대로)", ge=1)] = 1,
                 order: Annotated[str, Field(description="순서(비우면 기본). 평소 대비: '평소 등락 대비 (보정) 변화 순'(기본)·"
                                                         "'평소 유입 대비 증감률 순'·'평소 유입 대비 증감 건수 순'. 규모: "
                                                         "'하루 평균 유입 건수'(기본)·'(주민 1명당) 하루 평균 유입 건수', 적게 오는 곳은 "
                                                         "'하루 평균 유입 건수 적은 순'·'(주민 1명당) 하루 평균 유입 건수 적은 순'")] = "") -> dict:
    """지난 기간에 전국·묶음 전체에서 고르는 순위(앞날 순위 없음, 정해진 지역 몇 곳 비교는 compare_regions): 평소보다 크게 늘어난 곳, 또는 외지인이 많이 오는 곳·적게 오는 곳의 순위.
    '어느 축제가 가장 많이 몰려?'처럼 축제끼리 비교하는 질문도 축제 때 크게 늘어난 지역·기간 순위로 답함.
    단위: [한 주 또는 기간 · 이동 건수(건) · 전국 순위]
    - 평소 대비: 한 주면 그 주 순위, 여러 주면 지역마다 가장 크게 튄 주·'많음' 이상 횟수·해마다 되풀이(연휴 주 뺌, 판정은 2023년 5월 말쯤부터).
    - 규모: 하루 평균 유입 건수 순(출퇴근도 든 이동 건수, 주민 1명당 순도). area로 인구감소지역 등 묶음 안에서.
    - '이어서' 안내가 있으면 rank_from으로 다음 묶음. 직접 여러 지역·여러 주를 불러 순위를 만들지 않는다."""
    wb = _week_bounds(period)
    if isinstance(wb, dict):
        return wb
    sw, ew, one = wb
    if sw and analysis.latest_inflow_week(db) and _order(sw) > analysis.latest_inflow_week(db):
        return {"error": "앞날 순위는 없다(지난 기간만). 다가올 때는 forecast_period로 지역마다."}
    if not sw and basis == "규모":            # 설명대로 '비우면 가장 최근 주'(평소 대비와 같음)
        sw = ew = _label(analysis.latest_inflow_week(db))
        one = True
    holiday_note = None
    if period and not one and basis == "평소 대비":     # 설·추석 연휴처럼 여러 주인 명절·공휴일은 그날이 든 주 하나로(여러 주 순위는 연휴 주를 빼서 비어 버림)
        import period as PD
        p0 = _period(period)
        if "error" not in p0 and p0.get("기준일"):
            sw = ew = _label(PD.main_week(p0))
            one = True
            holiday_note = f"'{p0['이름']}' 기간이 여러 주라 {analysis.date_ko(PD.main_week(p0))}(그날이 든 주) 한 주 순위로 냈다."
    if basis == "규모":
        o = order or "하루 평균 유입 건수"
        if o not in movement.ORDERS:
            return {"error": "규모 순위의 order는 '" + "'·'".join(movement.ORDERS) + "'."}
        return _movement("유입", "시군구", "", sw, ew, "", max(1, min(int(top or 10), TOP_MAX)), rank_from, area, o)
    o = order or analysis.ORDERS[0]
    if o not in analysis.ORDERS:
        return {"error": "평소 대비 순위의 order는 '" + "'·'".join(analysis.ORDERS) + "'."}
    top = max(1, min(int(top or 10), TOP_MAX))
    if one or not sw:
        r = _unusual(week=sw, top=top, order=o, rank_from=rank_from, area=area)
        if holiday_note and isinstance(r, dict) and "error" not in r:
            r = {"기간 안내": holiday_note, **r}
        return r
    return _unusual(top=top, start_week=sw, end_week=ew, order=o, rank_from=rank_from, area=area)


@mcp.tool(annotations=READ_ONLY)
def find_peak_periods(sido: Sido, sigungu: Sigungu,
                      period: Annotated[str, Field(description="찾을 범위(날짜·주차·달·명절·계절 이름, 여러 해도 됨). "
                                                               "비우면 판정할 수 있는 전체")] = "",
                      basis: Annotated[RankBasis, Field(description="'평소 대비'(평소보다 크게 늘어난·줄어든 주) 또는 "
                                                                    "'규모'(그해 안에서 이동 건수가 가장 많았던 주)")] = "평소 대비",
                      top: Annotated[int, Field(description="몇 개까지(1–10, 기본 10 — 평소 대비는 늘어난 주·줄어든 주 각각, 규모는 해마다. 더 보려면 rank_from으로 이어서)",
                                                ge=1, le=30)] = 10,
                      rank_from: UnusualFrom = 1,
                      order: UnusualOrder = "평소 등락 대비 (보정) 변화 순") -> dict:
    """"언제 몰렸어?" — 기간 안에서 몰린 주를 골라 줌(어느 때가 어땠는지는 analyze_period). 한 지역에서 정한 기간 안에 사람이 몰렸던 때 고르기 — '○○군은 언제 많이 왔어?', '올해 ○○에 사람 몰린 주는?' ('보통·원래 언제'는 describe_region).
    단위: [기간 안의 주 · 평소 대비 판정]
    - 그 지역이 평소보다 크게 늘어난·줄어든 주와 같은 시기에 있었던 일을 돌려준다(연휴 주도 목록에 넣고 횟수만 따로 셈, 판정은 2023년 5월 말쯤부터)."""
    g = _city_only(sido, sigungu, "몰린 주 고르기는")
    if g:
        return g
    wb = _week_bounds(period)
    if isinstance(wb, dict):
        return wb
    sw, ew, _ = wb
    if period and basis == "평소 대비":
        p0 = _period(period)
        if "error" not in p0 and p0.get("종류") == "명절":
            return {"error": f"'{p0['이름']}'처럼 이미 정한 명절 하나에서는 몰린 때를 고를 것이 없다. "
                             "그때가 평소보다 많았는지는 analyze_period, 해마다 비교는 compare_past_years로."}
    if basis == "규모":
        return _peak_by_size(sido, sigungu, sw, ew, top, rank_from)
    return _unusual(top=top, start_week=sw, end_week=ew, sido=sido, sigungu=sigungu, order=order, rank_from=rank_from)


def _peak_by_size(sido, sigungu, sw, ew, top, rank_from=1):
    """한 지역에서 그해 안에서 관외 유입 원값이 가장 많았던 주(해마다 따로 — 해마다 바탕이 달라 해를 넘겨 원값을 비교하지 않음). 0.8.0."""
    rows = analysis.series(db, sido, sigungu)
    if not rows:
        return {"error": "지역을 찾지 못함. list_regions로 시도·시군구 이름을 확인할 것."}
    a = _order(sw) if sw else rows[0][0]
    b = _order(ew) if ew else rows[-1][0]
    hol = analysis.holidays(db)
    by_y = {}
    for wo, wk, v in rows:
        if a <= wo <= b and v:
            by_y.setdefault(wo // 1000, []).append((v, wo, wk))
    if not by_y:
        return {"error": "그 기간 자료가 없다. get_data_status로 기간을 확인할 것."}
    top = max(1, min(int(top or 10), TOP_MAX))
    first = max(1, int(rank_from or 1))   # 0.8.x: 해마다 11번째부터 이어서
    out = {"지역": " ".join(analysis.current_name(db, sido, sigungu)), "기간": f"{analysis.label(a)} – {analysis.label(b)}",
           "해마다 가장 많이 온 주(관외 이동 원값)": {
               f"{y}년": [{"날짜": analysis.date_ko(wo), "하루 평균 유입 건수": round(v),
                          **({"그 주 공휴일": hol[wo][2]} if hol.get(wo) and hol[wo][2] else {})}
                         for v, wo, wk in sorted(xs, reverse=True)[first - 1:first - 1 + top]]
               for y, xs in sorted(by_y.items(), reverse=True)},
           "읽는 법": "해마다 그해 안에서 원값이 큰 주를 골랐다. 해마다 통신사 가입자 등 바탕이 달라 다른 해끼리 원값을 비교하지 말 것. "
                   "평소보다 얼마나 많았는지는 basis '평소 대비'로.",
           **({"이어서": f"해마다 {first}–{first + top - 1}번째를 보여 드렸어요. 이어서 보여 드릴까요?(이용자가 원하면 rank_from={first + top}로 다시 부를 것)"}
              if any(len(xs) >= first + top for xs in by_y.values()) else {}),
           "주의": ["값은 사람 수가 아니라 이동 건수(일평균)다. '명'으로 말하지 말 것."]}
    return _answer(out, "nowcast", SOURCE)


@mcp.tool(annotations=READ_ONLY)
def get_population(sido: Sido, sigungu: Sigungu, year_month: YearMonth,
                      end_month: Annotated[str, Field(description="끝 달 'YYYY-MM'. 비우면 year_month 한 달만. "
                                                      "여러 달·'전체 기간'은 한 번에 넣을 것(최대 36개월)")] = "",
                      with_estimate: Annotated[bool, Field(description="공표된 달에도 추정값과 공표와의 차이(%)를 함께 "
                                                           "보여 줄지. 이용자가 원할 때만 켬")] = False) -> dict:
    """생활인구(추정·공표)와 주민등록인구·등록외국인 — '○○군 지난달 생활인구는?', '○○구 주민등록인구 몇 명이야?'. 생활인구(그 지역에 살거나 머문 사람 수, 명)가 아직 공표되지 않은 달은 이동 자료로 가늠한 비공식 참고 추정 범위를 준다. 달을 말하지 않으면 되묻지 말고 최근 6개월(year_month=6달 전, end_month=지난달)로 한 번에 부를 것 — 공표된 달은 공표 값, 그 뒤 달은 추정 범위가 함께 나온다.
    단위: [달 · 생활인구 참고 추정(명) · 주민등록인구·등록외국인 공표 값]
    - 이미 공표된 달은 공표 값을 준다(추정하지 않음). 여러 달은 year_month(시작)·end_month(끝)로 한 번에 부른다(최대 36개월, 'YYYY-MM').
    - with_estimate=True면 공표된 달에도 '그 전 달까지만 알았다면' 낸 추정과 공표 값의 차이를 붙인다(이용자가 원할 때만).
    - 공표되지 않은 지역은 타지역 통근 비율 30% 미만이면 공표 지역에서 배운 공식으로 범위를 주고(확인 불가능한 추정), 30% 이상(대도시 구 등)은 추정하지 않는다.
    - 생활인구는 KOSIS 표 등을 조합해 직접 계산하지 말고 이 도구를 쓴다."""
    fmt = lambda v: v.replace("-", "").replace(".", "")[:6]
    ym, ye = fmt(year_month), fmt(end_month or "")
    if not (len(ym) == 6 and ym.isdigit() and 1 <= int(ym[4:]) <= 12) or (
            ye and not (len(ye) == 6 and ye.isdigit() and 1 <= int(ye[4:]) <= 12)):
        return {"error": "year_month·end_month 형식은 'YYYY-MM'(예: '2026-09')."}
    city = citywide.get(db, sido, sigungu)
    if city and not analysis.series(db, sido, sigungu):
        return {"error": f"{sigungu}는 생활인구·주민등록인구를 구마다 볼 수 있어요. 구 이름으로 다시 부를 것: {', '.join(city['gus'])}."}
    # 0.6.4: 목록에 없는 이름이면 다른 Tool처럼 먼저 알려 줌(11-22: '세종특별자치시/세종시'에 '통근 비율 자료 없음'이라는 엉뚱한 이유)
    if not analysis.series(db, sido, sigungu):
        return {"error": "지역을 찾지 못함. list_regions로 시도·시군구 이름을 확인할 것."}
    src = "생활인구·주민등록인구·등록외국인: 국가데이터처·행정안전부·법무부(KOSIS) / " + SOURCE.removeprefix("출처: ")
    if (ye and ye != ym) or with_estimate:
        ye = ye or ym
        if ye < ym:
            return {"error": "end_month가 year_month보다 앞선다. 시작 달을 year_month에, 끝 달을 end_month에 넣을 것."}
        n = len(lifepop.months_between(ym, ye))
        if n > lifepop.MAX_MONTHS:
            return {"error": f"한 번에 {lifepop.MAX_MONTHS}개월까지 볼 수 있다({n}개월을 넣음). 기간을 나눠 다시 부를 것."}
        r = lifepop.estimate_range(db, sido, sigungu, ym, ye, with_estimate)
    else:
        r = lifepop.estimate(db, sido, sigungu, ym)
    # 0.6.7: 공식 인구는 늘 붙임. 추정을 못 한 경우도 오류로 끝내지 않고 공식 인구와 못 한 이유를 함께
    pop = safe.call("공식 인구", _official_pop, sido, sigungu, ye or ym)
    if pop:
        if "error" in r:
            r = {"지역": f"{sido} {sigungu}", "생활인구 추정": "못 함 — " + str(r["error"]),
                 **{k: v for k, v in r.items() if k != "error"}}
        r = {"공식 인구(공표 값, 추정 아님)": pop, **r}
    hist = designation.history(sido, sigungu, safe.call("첫 공표 달", lifepop.first_month, db, sido, sigungu, default=""))          # 0.7.3: 지정 이력(공표가 없는 까닭까지 말하게)
    r["인구감소지역 지정"] = hist or ["인구감소지역·인구감소관심지역으로 지정된 적이 없어 생활인구가 공표되지 않아요."]
    if ym < designation.LIFEPOP_START:
        r["공표 시작"] = "생활인구 공표는 2024년 1월분부터라 그 전 달의 공표 값은 없어요."
    if "error" not in r:
        r["자료 기준"] = _as_of()
        return _answer(r, "lifepop", src, calc=True)
    return r


def _festival_place(sido, sigungu, name, p=None, past=False):
    """축제가 열린 지역을 고름. 그 지역에 있으면 그대로, 없으면 같은 시의 다른 구·시 전체 목록에서(0.8.0·0.9.0),
    시군구가 비었으면(시도만) 그 시도 안에서. 한 곳으로 정해지면 (시도, 시군구, 안내), 아니면 (그대로, 그대로, None).
    past=True면 이미 시작한 회차 가운데 p에 걸친 것(없으면 가장 최근)의 지역으로."""
    import kst
    if not name:
        return sido, sigungu, None
    if not sigungu or sigungu in (sido, "전체"):
        where = {}
        for r in festival.FEST:
            if analysis.canon(r["sido"], r["sido"]) == analysis.canon(sido, sido):
                where.setdefault(analysis.canon(r["sido"], r["sigungu"]), (r["sido"], r["sigungu"]))
        hits = [x for x in where.values() if festival.find(*x, name)]
        if len({h[1].split(" ", 1)[0] for h in hits}) != 1:
            return sido, sigungu, None
        a, b = hits[0] if len(hits) == 1 else (hits[0][0], hits[0][1].split(" ", 1)[0])
        a, b, _ = _festival_place(a, b, name, p, past)
        a, b = safe.call("지금 이름(축제 지역)", analysis.current_name, db, a, b, default=(a, b)) or (a, b)
        return a, b, f"'{name}': {sido} 안에서 {a} {b}에 올라 있어 그 지역으로 보았다."
    if " " in sigungu and festival.find(sido, sigungu, name):
        return sido, sigungu, None
    if not citywide.get(db, sido, sigungu) and festival.find(sido, sigungu, name):
        return sido, sigungu, None
    groups = festival.find_city(sido, sigungu, name)
    if len(groups) != 1:
        return sido, sigungu, None
    rs = sorted(next(iter(groups.values())), key=lambda r: r["s"])
    if past:
        rs = [r for r in rs if r["s"] <= kst.today().isoformat()] or rs
    if p:
        rs = [r for r in rs if r["s"] <= p["끝"].isoformat() and r["e"] >= p["시작"].isoformat()] or rs
    r = rs[-1]
    if r["sigungu"] == sigungu:
        return sido, sigungu, None
    a, b = safe.call("지금 이름(축제 지역)", analysis.current_name, db, r["sido"], r["sigungu"],
                     default=(r["sido"], r["sigungu"])) or (r["sido"], r["sigungu"])
    return a, b, f"'{name}' {r['y']}년 회차는 {a} {b}에 올라 있어 그 지역으로 보았다."


def _city_festivals(sido, sigungu):
    """시 이름으로 축제 목록: 이름과 열린 구."""
    out = []
    for rs in festival.find_city(sido, sigungu).values():
        gus = sorted({r["sigungu"].split(" ", 1)[1] if " " in r["sigungu"] else "구 모름" for r in rs})
        out.append(f"{rs[-1]['name']}({'·'.join(gus)})")
    return sorted(out)


def _is_city_round(sido, sigungu, name="", p=None, past=False):
    """시 전체로만 답할 수 있는 축제인지: 그 이름의 이동 자료가 없거나, 화성시·부천시면 고른 회차가 나뉜 뒤인지."""
    import kst
    if not citywide.get(db, sido, sigungu):
        return False
    rw = analysis.REFORM_CITY.get(sigungu)
    if not rw or not name or not analysis.series(db, sido, sigungu):
        return True
    rs = [r for v in festival.find_city(sido, sigungu, name).values() for r in v if r["sigungu"] == sigungu]
    if past:
        rs = [r for r in rs if r["s"] <= kst.today().isoformat()]
    if p:
        rs = [r for r in rs if r["s"] <= p["끝"].isoformat() and r["e"] >= p["시작"].isoformat()] or rs
    return bool(rs) and max(r["s"] for r in rs) >= analysis.week_dates(rw)[:10]


def _city_days_line(sido, sigungu, s0, e0):
    """축제 날들의 시 전체 사람 수 한 줄(하루 평균·평소 같은 요일 대비). 관광공사 값이 모두 있을 때만."""
    city = sigungu.split(" ", 1)[0]
    if not citywide.get(db, sido, city):
        return None
    a, b = dt.date.fromisoformat(s0), dt.date.fromisoformat(e0)
    R = daily.Region(db, sido, city, since=a - dt.timedelta(days=120))
    ds = [a + dt.timedelta(days=i) for i in range((b - a).days + 1)]
    if not all(d in R.vis for d in ds):
        return None
    us = [R.usual(d) for d in ds]
    tot = sum(R.vis[d] for d in ds)
    t = f"{city} 전체 하루 평균 {round(tot / len(ds)):,}명(관광공사 외지인)"
    if all(us):
        t += f", 평소 같은 요일보다 {_signed_pct((tot / sum(us) - 1) * 100)}"
    return t + ". 시 전체는 커서 축제 하나의 영향이 작게 보일 수 있다."


def _city_festival_check(sido, sigungu, name, p):
    """0.9.0: 열린 구를 모르는 축제 회차 — 시 전체 사람 수로만. 이동 건수 회차 비교는 내지 않음."""
    import kst
    groups = festival.find_city(sido, sigungu, name)
    if len(groups) > 1:
        return {"error": "같은 이름에 걸리는 축제가 여럿이다. 이름을 더 정확히 줄 것.",
                "후보": sorted(rs[-1]["name"] for rs in groups.values())[:20]}
    if not groups:
        return feedback.cant({"error": f"{sigungu}에서 '{name}'의 지난 회차를 찾지 못했다(문체부 개최 계획 2023–2026 기준). "
                                       "이름이 다르게 올랐을 수 있으니 아래 목록에서 골라 다시 부를 것.",
                              "이 지역 축제": _city_festivals(sido, sigungu)[:60]}, "축제 지난 회차 없음")
    rs = sorted(next(iter(groups.values())), key=lambda r: r["s"])
    done = [r for r in rs if r["s"] <= kst.today().isoformat()]
    if p:
        done = [r for r in done if r["s"] <= p["끝"].isoformat() and r["e"] >= p["시작"].isoformat()]
    if not done:
        return {"error": "그 기간에 열린 회차가 없다(앞날 회차는 forecast_period로)." if p else
                         "아직 열린 회차가 없다. 다가올 회차는 forecast_period로."}
    r = done[-1]
    out = {"축제": r["name"], "지역": f"{sido} {sigungu} 전체", "본 회차": f"{r['s']}–{r['e']}",
           "시 전체 안내": f"이 축제가 어느 구에서 열렸는지는 이 서비스에 없어 {sigungu} 전체 사람 수로 보여 준다. "
                       "시 전체는 커서 축제 하나의 영향이 작게 보일 수 있다 — '축제 효과가 없었다'고 말하지 말 것. " + citywide.note(sigungu)}
    D = get_datalab_daily(sido, sigungu, r["s"], r["e"], "외지인")
    if "error" in D:
        out["날짜별 외지인"] = "없음 — " + D["error"]
    else:
        for k in ("외지인이란", "data", "기간 하루 평균과 연인원(관광공사 값)", "날짜별로 나누지 않은 주", "읽는 법", "날씨 관측소"):
            if k in D:
                out["날짜별 외지인" if k == "data" else k] = D[k]
        top = _top_day(D.get("data"))
        if top:
            out["가장 많이 온 날(관광공사 값)"] = top
        out["주의"] = D.get("주의", [])
    if not r.get("src"):
        out.setdefault("주의", []).append("축제 날짜는 문체부 연초 개최 계획이라 실제와 다를 수 있다.")
    others = [f"{x['s']}–{x['e']}" for x in rs if x is not r and x["s"] <= kst.today().isoformat()]
    if others:
        out["다른 회차(날짜별 외지인은 period로 그 회차를 골라 다시)"] = others[-5:]
    out["자료 기준"] = _as_of()
    return _answer(out, "festival_check", "축제 일정: 문화체육관광부 지역축제 개최 계획, 지자체·주최 측 발표 / 날짜별 방문자: 한국관광공사 한국관광 데이터랩 "
                   "지역별 방문자 수(통신자료 기반 추정) / " + SOURCE.removeprefix("출처: "), calc=True)


def _city_festival_forecast(sido, sigungu, name):
    """0.9.0: 열린 구를 모르는 축제의 앞날 — 날짜만 알려 주고 숫자는 내지 않음."""
    import kst
    if not name:
        return {"안내": "축제 이름을 함께 넣을 것.", "이 지역 축제": _city_festivals(sido, sigungu)[:60]}
    groups = festival.find_city(sido, sigungu, name)
    if len(groups) != 1:
        return _city_festival_check(sido, sigungu, name, None)
    rs = sorted(next(iter(groups.values())), key=lambda r: r["s"])
    today = kst.today().isoformat()
    nxt = [r for r in rs if r["s"] >= today]
    out = {"축제": rs[-1]["name"], "지역": f"{sido} {sigungu} 전체",
           "다음 회차": f"{nxt[0]['s']}–{nxt[0]['e']}" if nxt else "다음 회차 일정은 아직 이 서비스에 없어요.",
           "지난 회차": [f"{r['s']}–{r['e']}" for r in rs if r["s"] < today] or "없음", "예측": "하지 않음",
           "이유": f"이 축제가 어느 구에서 열리는지 이 서비스에 없고, {sigungu} 전체로는 이동 건수 예측을 하지 않는다. "
                 "지난 회차에 몇 명 왔는지는 check_festival_visitors로 볼 수 있다.",
           "주의": ["숫자를 지어내지 말 것."]}
    out["자료 기준"] = _as_of()
    return _answer(out, "festival", "축제 일정: 문화체육관광부 지역축제 개최 계획, 지자체·주최 측 발표 / " + SOURCE.removeprefix("출처: "), calc=True)


@mcp.tool(annotations=READ_ONLY)
def forecast_period(sido: Sido, sigungu: Sigungu,
             festival_name: Annotated[str, Field(description="축제 이름(일부만 써도 됨). 비우고 period도 비우면 그 지역 축제 목록")] = "",
             period: Annotated[str, Field(description="앞날 기간(날짜·주차·달·명절·계절 이름, 예: '2027 설', '2026-12-24~2026-12-27'). "
                                                      "축제면 올해 일정을 넣어 연휴·공휴일 겹침을 봄")] = "") -> dict:
    """앞으로: 다가올 축제는 참고 범위, 그 밖의 앞날은 지난해 같은 때와 그 주 일정까지 — '○○축제 때 외부 유입 얼마나 늘까?', '이번 설에 ○○ 붐빌까?'.
    단위: [축제 주 · 이동 건수(건) 상승률(%) 참고 범위 · 방문자 수 예측 아님]
    - 축제 예측은 이동 건수의 상승률(100km 밖 비교 지역 몫을 뺀 값)이다. 처음 여는 축제는 비교 지역 축제들의 낮은 신뢰도 참고 범위.
    - 축제가 아닌 앞날은 숫자 예측 없이 지난 해들 같은 때의 판정과 그때 잡힌 일정을 준다.
    - 지난 일(작년 축제 때 몇 명 왔나·붐볐나)은 check_festival_visitors, 지난 기간 판정은 analyze_period."""
    p = None
    if period:
        p = _period(period)
        if "error" in p:
            return {"error": p["error"]}
    if festival_name or not p:
        if sunrise.asked(sido, sigungu, festival_name):
            return _sunrise_next(sido, sigungu, festival_name)
        st, en = (p["시작"].isoformat(), p["끝"].isoformat()) if p else ("", "")
        sido, sigungu, moved = _festival_place(sido, sigungu, festival_name)
        if _is_city_round(sido, sigungu, festival_name):
            return _city_festival_forecast(sido, sigungu, festival_name)
        r = festival.forecast(db, sido, sigungu, festival_name, st, en)
        if "error" not in r:
            if moved:
                r = {"지역 안내": moved, **r}
            r["자료 기준"] = _as_of()
            return _answer(r, "festival", "축제 일정: 문화체육관광부 지역축제 개최 계획, 언론 보도 / "
                           + SOURCE.removeprefix("출처: "), calc=True)
        return r
    import period as PD
    latest = analysis.latest_inflow_week(db) or 0
    left = [w for w in p["주차"] if w > latest]          # 아직 자료가 없는 주
    if not left:                                          # 0.8.6: 마지막 주까지 다 지났을 때만 막음(이번 달처럼 걸친 기간은 남은 주로 답함)
        return {"error": f"'{p['이름']}': 이미 지난 때다(자료는 {_label(latest)}까지). 지난 기간은 analyze_period, "
                         "해마다 비교는 compare_past_years로."}
    g = _city_only(sido, sigungu, "앞날 비교는")
    if g:
        return g
    wo = PD.main_week(p)
    if not wo or wo <= latest:
        wo = left[0]                                      # 대표 주가 이미 지났으면 남은 첫 주로
    r = _compare_same_week(sido, sigungu, wo, 2)
    if "error" in r:
        return r
    notes = []
    if len(left) < len(p["주차"]):
        notes.append(f"'{p['이름']}' 가운데 {_label(latest)}까지는 이미 자료가 있다. 남은 주만 지난해 같은 때와 비교했다 — 지난 주는 analyze_period로.")
    if len(left) > 1:
        notes.append(f"'{p['이름']}' 기간이 여러 주라 {analysis.date_ko(wo)}(그날이 든 주)로 대표해 비교했다.")
    if notes:
        r = {**r, "주의": notes + r.get("주의", [])}
    return safe.call("지난 해 그날", _with_holiday, r, sido, sigungu, p, left, default=r) or r


def _with_holiday(r, sido, sigungu, p, left):
    """앞날 답에 지난 해들 명절·공휴일 그날의 하루 값을 붙인다(0.9.3, holiday_next.py). 해당 없으면 그대로."""
    import period as PD
    cal = PD.calendar(db, _service())
    hits = holiday_next.asked(p, left, cal)
    rows = holiday_next.rows(db, sido, sigungu, hits, cal, kst.today()) if hits else []
    if not rows:
        return r
    tips = [x.replace("(축제 주는 forecast_period에 축제 이름으로)", "") for x in r.get("앞날 참고", [])]
    body = {holiday_next.WHEN_KEY: holiday_next.when(hits, cal, kst.today()), "외지인이란": OUTSIDER_MEANING, holiday_next.KEY: rows, holiday_next.HOW_KEY: holiday_next.HOW, **_strip_head(r),
            "앞날 참고": [holiday_next.TIP] + tips}
    out = _answer(body, "judge", "한국관광공사 한국관광 데이터랩 지역별 방문자 수(통신자료 기반 추정) / " + SOURCE.removeprefix("출처: "), calc=True)
    # 하루 값부터 말해야 하므로 '판정 말로 시작' 규칙은 뺀다(둘이 어긋남)
    out["답할 때 지킬 것"] = [x for x in out["답할 때 지킬 것"] if x != VERDICT_FIRST_RULE]
    out["값의 성격"] += " '지난 해 그날'의 방문자 수는 한국관광공사 값이고, '평소 같은 요일보다'는 이 서비스의 비공식 계산이다."
    return out


def _sunrise_past(sido, sigungu, name, period):
    """지난 해돋이: 새해 첫날 앞뒤 이틀의 날짜별 외지인 + 지난 새해 첫날들(0.8.4)."""
    p = None
    if period:
        p = _period(period if not period.strip().isdigit() else f"{period.strip()}-01-01~{period.strip()}-12-31")
        if "error" in p:
            return {"error": p["error"]}
    sido, sigungu, moved = sunrise.place(sido, sigungu, name)
    day = sunrise.past_day(p, kst.today())
    if day is None:
        return {"error": "해돋이는 12월 31일–1월 1일로 본다. 물은 기간에 그 날이 없으니 period를 비우거나 연도로 다시 부를 것."}
    if day > kst.today():
        return {"error": "아직 오지 않은 새해 첫날이다. 앞날은 forecast_period에 같은 이름으로."}
    a, when = sunrise.span(day)
    D = get_datalab_daily(sido, sigungu, a.isoformat(), day.isoformat(), "외지인")
    rows = safe.call("지난 새해 첫날", sunrise.days, db, sido, sigungu, day, default=[]) or []
    if "error" in D and not rows:
        return D
    if "error" in D:                     # 새해 첫날은 지났는데 자료가 아직 없을 때: 자료가 있는 마지막 새해 첫날로
        day = dt.date.fromisoformat(rows[0]["날짜"][:10])
        a, when2 = sunrise.span(day)
        D = get_datalab_daily(sido, sigungu, a.isoformat(), day.isoformat(), "외지인")
        if "error" in D:
            return D
        when = f"{when}은 아직 자료가 없어, 자료가 있는 가장 최근 새해 첫날 {when2}"
    return {"물음을 본 방식": f"해돋이는 축제 회차가 아니라 새해 첫날로 보았다: {when}. 이 날짜로 봤다고 첫 문장에 밝힐 것.",
            **({"지역 안내": moved} if moved else {}), **D,
            **({sunrise.ROWS_KEY: rows, "해마다 읽는 법": sunrise.ROWS_HOW} if len(rows) > 1 else {}),
            "행사 안내": sunrise.events(sido, sigungu, day), "주의": [sunrise.WHOLE] + D.get("주의", [])}


def _sunrise_next(sido, sigungu, name):
    """다가올 해돋이: 숫자 예측 없이 지난 새해 첫날들과 지난 해들 같은 주(0.8.4)."""
    import codes
    sido, sigungu, moved = sunrise.place(sido, sigungu, name)
    day = sunrise.next_day(kst.today())
    _, when = sunrise.span(day)
    r = _compare_same_week(sido, sigungu, codes.week_order(day), 2)
    if "error" in r:
        return r
    rows = safe.call("지난 새해 첫날", sunrise.days, db, sido, sigungu, dt.date(day.year - 1, 1, 1), default=[]) or []
    tips = [x.replace("(축제 주는 forecast_period에 축제 이름으로)", "") for x in r.get("앞날 참고", [])]
    out = {"물음을 본 방식": f"해돋이는 축제 회차가 아니라 새해 첫날로 보았다: {when}. 이 날짜로 봤다고 첫 문장에 밝힐 것.",
           **({"지역 안내": moved} if moved else {}), **({"외지인이란": OUTSIDER_MEANING, sunrise.ROWS_KEY: rows, "해마다 읽는 법": sunrise.ROWS_HOW} if rows else {}),
           **r, "주의": [sunrise.WHOLE] + r.get("주의", [])}
    if tips:
        out["앞날 참고"] = ["'붐빌까?'에는 '지난 새해 첫날'의 날짜별 값부터 말하고, 그다음 같은 주 판정을 말할 것."] * bool(rows) + tips
    if rows:
        out["답 끝에 적을 출처"] = _source_box("한국관광공사 한국관광 데이터랩 지역별 방문자 수(통신자료 기반 추정) / " + SOURCE.removeprefix("출처: "), True, True)
    return out


def _market_rows():
    """장날 자료: 서버 DB의 markets 표(pipeline/load_markets.py, 27일마다 API로 받음)를 먼저, 없으면 손으로 받은 markets.csv."""
    import csv
    try:
        cur = db.execute("SELECT sido, sigungu, name, cycle, stores FROM markets")
        rows = [dict(zip(("sido", "sigungu", "name", "cycle", "stores"), r)) for r in cur.fetchall()]
        if rows:
            return rows
    except sqlite3.OperationalError:
        pass
    with open(Path(__file__).with_name("markets.csv"), encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _load_markets():
    out = {}
    for r in _market_rows():
        if r["cycle"] != "매일" and r["sido"] and r["sigungu"]:
            out.setdefault(analysis.canon(r["sido"], r["sigungu"]), []).append(
                f"{r['name']}({r['cycle'].replace('+', '·')}, 점포 {int(float(r['stores'] or 0))}개)")
    return out


MARKETS = _load_markets()


def reload_markets():
    """자동 갱신 뒤 새 장날 자료로 바꿔 끼움(server_http._after_update)."""
    global MARKETS
    MARKETS = _load_markets()


def _visit_look(sido, sigungu, R=None):
    """'이 지역 평소 방문 모습'(0.6.0에서 '이 지역 리듬'을 바꿈): 주말·평일, 요일별 수준, 장날, 들쭉날쭉한 정도.
    지역에 '주말형·평일형' 같은 이름은 붙이지 않고 숫자 문장으로만(이름표 원칙, Tool_0.6.0_설계 대조표 3)."""
    try:
        r = None
        for sd, sg in analysis.variants(sido, sigungu):
            r = db.execute("SELECT weekend_ratio, dow_profile, market_amp, market_days, period FROM region_rhythm "
                           "WHERE sido=? AND sigungu=?", (sd, sg)).fetchone() or r
    except sqlite3.OperationalError:
        r = None
    mk = MARKETS.get(analysis.canon(sido, sigungu))
    city = citywide.get(db, sido, sigungu)
    if city and not mk:
        mk = [x for g in city["gus"] for x in MARKETS.get(analysis.canon(sido, g), [])]
    out = {}
    if r:
        ratio, prof, amp, mdays, period = r
        out = {"주말과 평일": daily.weekend_text(ratio), "요일별 상대 수준(1=평균)": json.loads(prof), "계산 기간": period}
        if mdays:
            out["장날에 외지인이 더 오는지"] = f"평일 중 날짜 끝자리 {mdays}에 외지인이 많아요(평소보다 약 {round((amp - 1) * 100)}% 많음)."
        elif mk:
            out["장날에 외지인이 더 오는지"] = "정기장은 있지만 이 지역 규모에서는 장날에 외지인이 더 오는 모습이 드러나지 않아요."
    if mk:
        out["공식 정기장(전국전통시장표준데이터)"] = mk[:10]
    if R is not None:
        wt = safe.call("들쭉날쭉한 정도", daily.wobble_text, db, R)
        if wt:
            out["날마다 들쭉날쭉한 정도"] = wt
    return out or None


def _signed_pct(x):
    """0.8.2: '평소 같은 요일보다'를 부호 붙인 글로 — 107을 '100 기준'으로 읽어 +7%로 바꾼 일(AQ-Test 2차 5번 화천).
    숫자는 그대로(round). 107 → '+107%', -12 → '-12%', 0 → '0%'."""
    n = round(x)
    return f"+{n}%" if n > 0 else f"{n}%"


def _daily_summary(R, a, b):
    """날짜별 기간이 한 달보다 길 때: 그 기간(데이터랩 실제 값) 안에서 가장 많이 온 날과 평소보다 가장 많이 늘어난 날."""
    days = [d for d in sorted(R.vis) if a <= d <= b]
    if not days:
        return None
    top = sorted(days, key=lambda d: -R.vis[d])[:5]
    ups = []
    for d in days:
        u = R.usual(d)
        if u:
            ups.append((R.vis[d] / u - 1, d))
    ups = sorted(ups, reverse=True)[:5]
    hol = R.hol

    def tag(d):
        t = daily.date_ko(d)
        if d in hol:
            t += f" {hol[d]}"
        return t
    out = {"평소보다 가장 많이 늘어난 날(평소 같은 요일 대비)": [f"{d.year}년 {tag(d)}: 약 {round(v)}% 많음({daily.ko_num(R.vis[d])} 명)"
                                                  for v, d in [(x * 100, y) for x, y in ups]],
           "가장 많이 온 날(방문자 수)": [f"{d.year}년 {tag(d)}: {daily.ko_num(R.vis[d])} 명" for d in top]}
    if a <= dt.date(2026, 4, 30) and b >= dt.date(2025, 5, 1):
        out["읽을 때"] = ("2025년 5월–2026년 4월은 관광공사 값이 다른 자료보다 높게 나온 구간이라, 가장 많이 온 날 순위는 그 구간에 몰릴 수 "
                       "있어요. '평소보다 늘어난 날'을 먼저 보여 줄 것.")
    return out


def get_datalab_daily(sido: Sido, sigungu: Sigungu, start_date: str, end_date: str,
                      kind: Literal["외지인", "현지인", "외국인"] = "외지인") -> dict:
    """한 시군구에 날마다 외지인이 몇 명 왔는지(사람 수, 명)를 돌려준다 — '○○축제 때 사람 몇 명 왔어?', '방문객 많았어?', '지난 토요일 몇 명쯤 왔어?'.
    (0.7.8까지 Tool 설명) 단위: [하루 · 방문자(명)]
    한국관광공사 데이터랩 일별 방문자 수(통신자료)를 날마다 평소 같은 요일과 비교하고, 관광공사 값이 아직 없는 최근 약 한 달은 이 서비스가 이동 자료로 추정한 범위를 이어 붙인다. 그날 날씨와 이 지역의 평소 방문 모습(주말·평일, 장날 등)도 함께 준다.
    - kind: 기본 '외지인'(그 지역에 살지 않고 출퇴근·통학도 하지 않는 방문자). '외국인'은 외국인 방문자. '현지인'은 그 지역 상주자라 방문 지표가 아니다.
    - start_date·end_date: YYYY-MM-DD. 날짜별 값은 한 번에 한 달(31일)씩, 더 긴 기간은 최근 한 달과 기간 요약을 준다.
    - 주 단위 흐름은 get_movement, 한 주가 평소와 다른지는 analyze_region_week."""
    try:
        a, b = dt.date.fromisoformat(start_date), dt.date.fromisoformat(end_date)
    except Exception:
        return {"error": "날짜 형식은 YYYY-MM-DD."}
    if b < a:
        return {"error": "end_date가 start_date보다 앞이다."}
    cs = daily.codes(db, sido, sigungu)
    if not cs:
        return {"error": "데이터랩과 이어지지 않은 지역. list_regions로 이름을 확인할 것."}
    div = {"현지인": 1, "외지인": 2, "외국인": 3}[kind]
    notes = ["관광공사 방문자 수는 KT·SKT 통신자료로 추정한 사람 수(그날 다녀간 사람, 2박3일이면 날마다 한 명씩)다. 나우캐스트 '건'과 다르다."]
    if kind == "외국인":
        notes.append("외국인은 SKT 로밍 단기 방문자만이다(한국 유심·장기 체류 외국인 제외).")
    out = {"지역": f"{sido} {sigungu}", "구분": kind, "단위": "명(하루 단위)"}
    city = citywide.get(db, sido, sigungu)
    if city:
        out["지역"] += " 전체"
        out["시 전체 안내"] = citywide.note(sigungu)
    if kind == "외지인":
        out["외지인이란"] = OUTSIDER_MEANING
    first, dl = daily.bounds(db, cs, div)
    if first and a < first:
        out["자료 시작"] = f"날짜별 방문자는 {first.year}년 {first.month}월 {first.day}일부터 있어요."
    R = None
    if kind == "외지인":
        R = daily.Region(db, sido, sigungu, since=min(a, dl - dt.timedelta(days=800)) if dl else None)
    vis = R.vis if R else daily.visitors(db, cs, div)
    last = max(vis) if vis else None
    # 추정할 수 있는 끝 날(나우캐스트 최신 주의 일요일)
    est_on = bool(R) and not daily.paused("daily_estimate") and last is not None
    nc_end = None
    if est_on and R.nc:
        nc_end = max(R.nc) + dt.timedelta(days=6)
    end_avail = max(x for x in (last, nc_end) if x) if last else None
    if end_avail is None or a > end_avail:
        # 0.6.4: 볼 수 있는 날짜를 함께 알려 줌(11-22 TEST: '지난주'를 물으면 AI가 추정이 있는 날 대신 관광공사 값 끝 주를 권했음)
        if end_avail is None:
            return {"error": "그 기간 자료가 없음(관광공사 값은 약 한 달 늦게 나옴). get_data_status로 최신 날짜를 확인할 것."}
        msg = f"그 기간은 아직 자료가 없음. 관광공사 값은 {daily.date_ko(last)}까지"
        if nc_end and nc_end > last:
            msg += f", 그 뒤 {daily.date_ko(nc_end)}까지는 이 서비스의 추정 범위로 볼 수 있음"
        msg += (f". {daily.date_ko(end_avail)} 이전 날짜로 다시 물을 수 있다고 안내할 것"
                "(관광공사 값은 약 한 달, 이동 자료는 주가 끝나고 약 열흘 늦게 나옴).")
        # 0.7.0 C3②: '지난주'를 물으면 가장 최근 일주일로 다시 부르게(analyze_region_week·find_unusual_regions와 같은 방식)
        wk_a = end_avail - dt.timedelta(days=6)
        msg += (f" 이용자가 '지난주'·'최근'·'지난 주말'처럼 물었으면 가장 최근 일주일({daily.date_ko(wk_a)}–{daily.date_ko(end_avail)})로 "
                "다시 불러 답하고, 그 날짜라는 것을 먼저 밝힐 것.")
        return {"error": msg}
    full_a, full_b = a, min(b, end_avail)
    if b > end_avail:
        notes.append(f"{daily.date_ko(end_avail)}까지만 있어요(그 뒤는 아직 자료가 없음).")
    # 한 번에 한 달
    show_a = max(full_a, full_b - dt.timedelta(days=daily.MAX_DAYS - 1))
    if (full_b + dt.timedelta(days=1)).day == 1:      # 0.8.0: 달 끝까지면 달력의 달로 나눔(31일씩이면 '8월 31일–9월 30일'처럼 어긋남)
        show_a = max(full_a, full_b.replace(day=1))
    if show_a > full_a:
        prev_b = show_a - dt.timedelta(days=1)
        prev_a = max(full_a, prev_b - dt.timedelta(days=daily.MAX_DAYS - 1))
        if show_a.day == 1:
            prev_a = max(full_a, prev_b.replace(day=1))
        out["한 번에 보여 주는 길이"] = (f"자료가 많아서 날짜별 값은 한 번에 한 달(31일)씩만 보여 드려요. {show_a.year}년 {daily.date_ko(show_a)}–"
                                f"{daily.date_ko(full_b)}을 먼저 보여 드렸어요. 이어서 {prev_a.year}년 {daily.date_ko(prev_a)}–{daily.date_ko(prev_b)}을 "
                                f"보여 드릴까요?(이용자에게 이렇게 물을 것)")
        if R:
            sm = safe.call("기간 요약", _daily_summary, R, full_a, min(full_b, last))
            if sm:
                out["기간 요약(관광공사 값)"] = sm
    st = daily.station(db, sido, sigungu)
    wx = daily.weather_days(db, st[0], show_a, full_b) if (st and not daily.paused("weather_attach")) else {}
    rows, weeks_unsplit, est_used, no_est = [], [], False, False
    d = show_a
    est_cache = {}
    while d <= full_b:
        row = {"날짜": f"{d.isoformat()}({daily.WD[d.weekday()]})"}
        hol = R.hol if R else {}
        if d in vis:
            row["방문자(관광공사, 명)"] = round(vis[d])
            if R:
                u = R.usual(d)
                if u:
                    row["평소 같은 요일보다(%, +는 많음, -는 적음)"] = _signed_pct((vis[d] / u - 1) * 100)
        elif est_on and last and d > last:
            mon = d - dt.timedelta(days=d.weekday())
            if mon not in est_cache:
                est_cache[mon] = (R.week_estimate(mon), R.day_estimates(mon))
            W, D = est_cache[mon]
            if W is None:
                no_est = True
                d += dt.timedelta(days=1)
                continue
            est_used = True
            if D:
                x, v, k = [t for t in D if t[0] == d][0]
                lo, hi, txt = daily.rng(v, daily.W_DAY[k])
                row["추정 범위(이 서비스, 명)"] = txt
                row["추정 아래·위(명)"] = [round(lo, -1), round(hi, -1)]
                u = R.usual(d)
                if u:
                    row["평소 같은 요일보다(%, +는 많음, -는 적음, 추정 가운데)"] = _signed_pct((v / u - 1) * 100)
            else:
                if not any(w["주"] == mon for w in weeks_unsplit):
                    lo, hi, txt = daily.rng(W["est"], daily.W_WEEK[W["kind"]])
                    sun = mon + dt.timedelta(days=6)
                    weeks_unsplit.append({"주": mon, "기간": f"{daily.date_ko(mon)}–{daily.date_ko(sun)}", "종류": W["kind"],
                                          "하루 평균 추정 범위(이 서비스, 명)": txt,
                                          "결과 문장": f"{daily.week_name(W, R.hol)} 하루 평균 {txt}으로 추정. 추정 범위가 넓어 날짜별로 나누지 않음",
                                          "이용자가 날짜별 값을 찾을 때 알려 줄 이유": daily.REASON[W["kind"]]})
                d += dt.timedelta(days=1)
                continue
        else:
            d += dt.timedelta(days=1)
            continue
        if d in hol:
            row["공휴일"] = hol[d]
        if d in wx:
            row["날씨"] = wx[d]
        rows.append(row)
        d += dt.timedelta(days=1)
    # 0.7.0 A2③·E3: 기간 하루 평균과 연인원은 관광공사 값이 있는 날만(추정 범위와 한 숫자에 섞지 않음)
    n_days = (full_b - full_a).days + 1
    have = [d for d in vis if full_a <= d <= full_b]
    if n_days >= 2 and have:
        tot = sum(vis[d] for d in have)
        sm = {"관광공사 값이 있는 날": f"{len(have)}일({daily.date_ko(min(have))}–{daily.date_ko(max(have))})",
              "하루 평균(명)": round(tot / len(have)),
              "연인원(같은 사람이 날마다 다시 세어짐, 명)": round(tot),
              "읽는 법": "하루 평균을 먼저 말할 것. 연인원은 날마다 센 사람 수를 더한 것이라 여러 날 머문 사람은 그 날수만큼 세어져요. "
                       "'방문객 ○명'이 아니라 '연인원 ○명'으로 말하고, 모두 몇 명(서로 다른 사람 수)은 아니라고 함께 말할 것."}
        miss = n_days - len(have)
        if miss > 0 and last and full_b > last:
            back = full_b + dt.timedelta(days=35)
            sm["빠진 날"] = (f"나머지 {miss}일은 관광공사 값이 아직 안 나와(보통 한 달쯤 뒤) 뺐어요. "
                          f"{back.month}월 {back.day}일쯤 다시 물어보시면 전체 연인원을 볼 수 있어요.")
        elif miss > 0:
            sm["빠진 날"] = f"나머지 {miss}일은 관광공사 값이 없어 뺐어요."
        out["기간 하루 평균과 연인원(관광공사 값)"] = sm
    if no_est:
        notes.append(f"{daily.date_ko(last)} 뒤 날짜는 이 지역의 추정을 내지 않았어요(새로 생긴 지역이거나 비교할 평범한 주가 모자람). "
                     "관광공사 값이 나오면 채워져요.")
    if est_used:
        out["읽는 법"] = (f"한국관광공사 방문자 수는 한 달쯤 늦게 나와요. 그래서 {daily.date_ko(last)}까지는 관광공사 값을, 그 뒤 날짜는 이동 자료로 "
                       "이 서비스가 미리 추정한 범위를 보여 드려요. 관광공사 값이 나오면 그 값으로 바뀌어요.")
        if R.new_gu:
            notes.append(daily.NEW_GU_NOTE)
    out["data"] = rows
    if weeks_unsplit:
        for w in weeks_unsplit:
            w.pop("주")
        out["날짜별로 나누지 않은 주"] = weeks_unsplit
    if R:
        look = _visit_look(sido, sigungu, R)
        if look:
            out["이 지역 평소 방문 모습"] = look
    if wx:
        out["날씨 관측소"] = f"{st[1]}({st[0]}), {st[2]}. 관측소 값이라 산간·해안은 실제와 다를 수 있음"
    if a <= dt.date(2026, 4, 30) and b >= dt.date(2025, 5, 1):
        notes.append("2025년 5월–2026년 4월은 관광공사 값이 다른 자료보다 8–13%p 높게 나왔다. 이 기간을 걸친 전년 대비 비교는 하지 말 것.")
    if kind == "외국인":          # 0.8.3: 집계가 바뀐 날을 넘어 비교하지 않게
        crossed = [d.isoformat() for d in FOREIGN_BREAKS if full_a < d <= full_b]
        if crossed:
            out["집계 방식이 바뀐 날"] = crossed
        out["다른 시기와 비교할 때 적을 상자"] = _foreign_boxes(full_a, full_b)
    out["주의"] = notes
    out["출처"] = ("한국관광공사 한국관광 데이터랩 지역별 방문자 수(KT·SKT 통신자료 기반 추정)"
                 "; 정기장 목록: 소상공인시장진흥공단 전국전통시장표준데이터(공공데이터포털)"
                 + ("; 날씨: 기상청 종관기상관측(ASOS) 일자료" if wx else ""))
    src = "한국관광공사 한국관광 데이터랩 지역별 방문자 수(통신자료 기반 추정)"
    if wx:
        src += " / 기상청 종관기상관측(ASOS) 일자료"
    if est_used:
        src += " / 추정 범위: " + SOURCE.removeprefix("출처: ")
    return _answer(out, "datalab", src, calc=est_used or R is not None)


def _city_week(sido, sigungu, city, wo):
    """0.9.0 시 전체의 한 주: 사람 수(시 값, 날짜별 포함) + 구마다 이동 건수 판정. 시 합계 건수·시 판정은 내지 않음."""
    latest = analysis.latest_inflow_week(db)
    if latest and wo > latest:
        return _analyze_week_checked(sido, city["gus"][0], wo)        # 아직 자료가 없는 주 안내(지역과 상관없는 글)
    mon = dt.date.fromisoformat(analysis.week_dates(wo)[:10])
    D = get_datalab_daily(sido, sigungu, mon.isoformat(), (mon + dt.timedelta(days=6)).isoformat(), "외지인")
    if "error" in D:
        return D
    D = _strip_head(D)
    tb = safe.call("판정 표(시 전체)", analysis.region_table, db, sido, *city["gus"], default={}) or {}
    gu = []
    for g in city["gus"]:
        w = next((w for w in (tb.get(analysis.canon(sido, g)) or {}).get("weeks", []) if w["wo"] == wo), None)
        gu.append({"구": g.split(" ", 1)[1], "평소 유입 대비 증감률(%)": analysis._pct(w["dev"]),
                   "보정한 증감률(%)": analysis._pct(w["final"]), "판정": w["verdict"],
                   **({"판정 풀이": t} if (t := analysis.speak_short(w)) else {})} if w else
                  {"구": g.split(" ", 1)[1], "판정": "판정 없음(자료가 없거나 판정할 수 없는 주)"})
    out = {}
    for k, v in D.items():
        if k == "주의":
            out["구마다 이동 건수 판정(평소 대비)"] = gu
            v = [f"'구마다 이동 건수 판정'은 이동 건수(건) 기준이라 {sigungu} 전체 사람 수(명)와 섞지 말 것. "
                 f"{sigungu} 전체가 '많음·적음'이라고 판정하지 말 것(시 전체는 '평소 같은 요일보다 몇 %'로만 말함)."] + list(v)
        out[k] = v
        if k == "지역":
            out["주"] = f"{analysis.date_ko(wo)}({_label(wo)})"
    return _answer(out, "datalab", "한국관광공사 한국관광 데이터랩 지역별 방문자 수(통신자료 기반 추정) / " + SOURCE.removeprefix("출처: "), calc=True)


def _with_week_note(out, p):
    """0.8.2: 달('2025-01')로 물은 주 단위 결과 — '기간' 바로 옆에 주 단위로 셌다는 한 줄(실제 앞뒤 날짜).
    AI 평가 PlayMCP: '2025년 1월'이 12월 30일부터라 헷갈림."""
    if p.get("종류") != "달" or not p.get("주차") or "기간" not in out:
        return out
    a = dt.date.fromisoformat(analysis.week_dates(p["주차"][0])[:10])
    b = dt.date.fromisoformat(analysis.week_dates(p["주차"][-1])[-10:])
    line = (f"주 단위로 셈 — 그 달에 목요일이 든 주들이라 앞뒤 며칠이 들어가요"
            f"({a.year}년 {a.month}월 {a.day}일–{b.year}년 {b.month}월 {b.day}일).")
    res = {}
    for k, v in out.items():
        res[k] = v
        if k == "기간":
            res["기간 안내(주 단위)"] = line
    return res


RAW_K, COMP_K = "평소 유입 대비 증감률(%)", "(100km 밖 비교 지역 몫 뺀) 보정한 증감률(%)"


def _with_round_line(x):
    """0.8.2: 회차마다 '풀이' 한 줄 — 있는 두 숫자(평소 대비·100km 밖 몫 뺀 값)만, 판정·단계 말은 안 붙임(새 숫자 없음).
    모의 시험 3번 영덕 대게: 날짜별 방문자(명)와 회차별 이동(건) 결론이 갈릴 때 세 판 모두 첫 문장이 섞임."""
    if not isinstance(x, dict) or x.get(RAW_K) is None or x.get(COMP_K) is None:
        return x
    p, f = x[RAW_K], x[COMP_K]
    if abs(p) < 0.5:
        head = "평소와 거의 같았"
    else:
        head = f"평소보다 {abs(round(p))}%{analysis.times(p)} {'늘었' if p > 0 else '줄었'}"
    if abs(f - p) < analysis.SAME_PCT:
        line = f"{head}고, 100km 밖 비교 지역 몫을 빼도 거의 같아요."
    else:
        c = p - f
        tail = "평소와 거의 같은 셈이에요." if abs(f) < 0.5 else f"{abs(round(f))}% {'많은' if f > 0 else '적은'} 셈이에요."
        line = (f"{head}지만, 100km 밖 비교 지역{'도' if c * p > 0 else '이'} 함께 {'늘어난' if c > 0 else '줄어든'} 몫을 빼면 " + tail)
    return {**x, "풀이": line}


def _top_day(rows):
    """0.8.2: 보이는 날짜별 줄(같은 31일 창·같은 반올림 값) 가운데 관광공사 값이 가장 큰 날 — 같으면 앞 날짜.
    12-12 PlayMCP가 진해 군항제에서 바로 아래 더 큰 날을 두고 다른 날을 '가장 많은 날'이라 함. 관광공사 값이 있는 날이 없으면 None."""
    best = None
    for row in rows or []:
        v = row.get("방문자(관광공사, 명)") if isinstance(row, dict) else None
        if v is None:
            continue
        if best is None or v > best[1]:
            best = (row["날짜"], v)
    if not best:
        return None
    d = dt.date.fromisoformat(best[0][:10])
    return f"{daily.date_ko(d)} {best[1]:,}명"


def _area_period(sido, p):
    """시도·전국의 한 기간: 주마다 평소(직전 8주, 연휴 주 뺌) 대비와 평소 등락으로 판정(비교 지역 없음 — 시도끼리 같은 주에
    함께 움직이는 몫을 뺄 짝이 없어서). 0.8.0."""
    cat, item = ("전국", "계") if (not sido or sido in ("전국", "계")) else ("시도", sido)
    rows = [(wo, wk, v) for wk, v, wo in db.execute(
        "SELECT week, outside, week_order FROM moves WHERE direction='유입' AND category=? AND item=? ORDER BY week_order",
        (cat, item))]
    if not rows:
        return {"error": f"'{sido}' — 찾지 못함. 시도 이름은 list_regions로 확인할 것(전국은 '전국')."}
    hol = analysis.holidays(db)
    me = analysis.deviations(rows, hol)
    raw = {wo: x[3] for wo, x in me.items()}
    latest = rows[-1][0]
    weeks = [w for w in p["주차"] if w <= latest]
    if not weeks:
        return {"error": f"아직 자료가 없는 기간이다(나우캐스트는 주가 끝나고 약 11일 뒤 나옴). 가장 최근 주는 {analysis.date_ko(latest)}."}
    if len(weeks) > 13:
        return {"error": f"'{p['이름']}': {len(weeks)}주라 길다. 석 달(13주) 안으로 나눠 물을 것(긴 흐름은 get_trend)."}
    out_rows = []
    for wo in weeks:
        if wo not in me or me[wo][3] is None:
            continue
        wk, v, base, dev = me[wo]
        sgm = analysis._mad([raw[w] for w in raw if analysis.START <= w < wo and raw[w] is not None and not hol.get(w)])
        ratio = round(dev / sgm, 1) if sgm else None
        h = hol.get(wo)
        row = {"날짜": analysis.date_ko(wo), "주차": wk, "그 주 하루 평균 유입 건수": round(v),
               "평소 하루 평균 유입 건수": round(base), "평소 유입 대비 증감률(%)": analysis._pct(dev),
               "평소 등락(%)": analysis._pct(sgm), "판정": analysis.judge(ratio), MULT: ratio}
        if h and h[2]:
            row["그 주 공휴일"] = h[2] + (" (연휴 주 — 판정이 흔들림)" if analysis.is_long_holiday(h) else "")
        out_rows.append(row)
    if not out_rows:
        return {"error": "그 기간은 판정할 자료가 모자란다(자료 처음 몇 주는 평소 값이 없음)."}
    out = {"지역": "전국" if cat == "전국" else sido, "기간": f"{p['이름']}({p['시작']}–{p['끝']})", "주마다": out_rows,
           "판정 방식": "평소(직전 8주, 연휴 주 뺌) 대비 변화를 이 지역 평소 등락과 비교함. 시도·전국은 비교 지역 몫을 빼지 않아, "
                    "전국이 함께 늘어나는 연휴·휴가철에는 '많음'이 쉽게 나온다.",
           "평소 등락 읽는 법": analysis.DEUNGRAK_NOTE, "판정 기준": analysis.JUDGE_RULE,
           "주의": ["값은 사람 수가 아니라 이동 건수(일평균)다. '명'으로 말하지 말 것.",
                  "시도·전국은 날짜별 방문자(명)가 없다. 사람 수가 궁금하면 시군구로 물을 것."]}
    if cat == "전국":
        out["주의"].append("전국 유입은 시군구 경계를 넘은 이동 전체다(전국에서는 유입과 유출이 같다).")
    return _answer(_with_week_note(out, p), "judge", SOURCE, calc=True)


@mcp.tool(annotations=READ_ONLY)
def analyze_period(sido: Annotated[str, Field(description="시도 이름(list_regions로 확인한 표기). 전국은 '전국'")],
                   period: Period,
                   sigungu: Annotated[str, Field(description="시군구 이름. 비우면 시도(또는 전국) 한 기간")] = "",
                   kind: Annotated[Literal["외지인", "외국인", "현지인"],
                                   Field(description="사람 수의 구분. 기본 '외지인'. '외국인'은 로밍 단기 방문자, '현지인'은 상주자라 방문 지표가 아님")]
                   = "외지인") -> dict:
    """한 지역의 지난 한 기간(하루·한 주·한 달·명절·연휴·계절·경기·공연 날)이 어땠는지: 외지인·외국인 수(명, 날짜별 하루하루 포함)와 평소보다 많았는지, 그 변화가 큰 건지 판정 — '지난주 어땠어?', '지난 주말 몇 명 왔어?', '+4%면 큰 거야?'. 연도가 없으면 되묻지 말고 가장 최근 그 때로 부르고 밝힘.
    단위: [한 주는 이동 건수(건)·평소 대비 판정 / 날짜는 방문자(명)·평소 같은 요일 대비]
    '몇 명'을 물으면 한 주라도 period를 날짜 범위('YYYY-MM-DD~YYYY-MM-DD')로 부를 것 — 주차로 부르면 사람 수 없이 이동 건수만 나온다.
    - 한 주(주차)면 그 주 판정: 평소(직전 8주, 연휴 주 뺌) 대비, 비교 지역 몫·공휴일 반응을 빼고 판정하고 그 주 날씨·일정·지난 기록도 준다.
    - 날짜·날짜 범위·달·명절·계절이면 날마다 방문자 수(관광공사 데이터랩, 최근 약 한 달은 이 서비스 추정 범위)와 평소 같은 요일 대비. 한 번에 한 달씩.
    - 시도·전국은 주마다 평소(직전 8주) 대비와 판정만(비교 지역 몫 보정 없음, 날짜별 사람 수 없음).
    - 축제 때('○○축제 때 몇 명')는 check_festival_visitors, 여러 주 흐름은 get_trend, 해마다 비교는 compare_past_years."""
    p = _period(period)
    if "error" in p:
        return {"error": p["error"]}
    if not sigungu or sido in ("전국", "계"):
        return _area_period(sido, p)
    if p["종류"] == "주" and kind == "외지인":
        city = citywide.get(db, sido, sigungu)
        if city and not (analysis.REFORM_CITY.get(sigungu) and p["주차"][0] < analysis.REFORM_CITY[sigungu]):
            return _city_week(sido, sigungu, city, p["주차"][0])
        return _analyze_week_checked(sido, sigungu, p["주차"][0])
    return get_datalab_daily(sido, sigungu, p["시작"].isoformat(), p["끝"].isoformat(), kind)


@mcp.tool(annotations=READ_ONLY)
def check_festival_visitors(sido: Sido, sigungu: Sigungu,
                            festival_name: Annotated[str, Field(description="축제 이름(일부만 써도 됨). 비우면 period에 든 축제, period도 비우면 그 지역 축제 목록")] = "",
                            period: Annotated[str, Field(description="회차를 고를 때(날짜·달·연도, 예: '2025-10', '2025'). "
                                                                     "축제 이름이 있을 때 비우면 가장 최근에 열린 회차")] = "") -> dict:
    """축제(이름 또는 축제 날짜로, 지난·진행 중 회차) 때 사람이 많이 왔는지, 몇 명 왔는지 — "○○축제 때 사람 많았어?", "○○축제 때 하루 몇 명 왔어?", "축제 효과 있었어?". 웹 검색 전에 먼저 부를 것. 연도를 말하지 않으면 되묻지 말고 period를 비워 부름(가장 최근 회차) — 답에서 몇 년 회차인지 밝힘.
    평소·작년 회차와 비교하고 날짜별 외지인 수까지.
    단위: [축제 날마다 방문자(명) + 회차마다 주된 주 이동 건수(건) 평소 대비]
    - 날짜별 외지인은 한국관광공사 데이터랩(최근 약 한 달은 이 서비스 추정 범위), 회차별은 축제 주된 주의 평소 대비 증감률과 100km 밖 비교 지역 몫 뺀 값.
    - 명절·경기·공연 날은 analyze_period, 다가올 회차는 forecast_period."""
    import kst
    today = kst.today()
    if sunrise.asked(sido, sigungu, festival_name):
        return _sunrise_past(sido, sigungu, festival_name, period)
    p = None
    if period:
        p = _period(period if not period.strip().isdigit() else f"{period.strip()}-01-01~{period.strip()}-12-31")
        if "error" in p:
            return {"error": p["error"]}
    if not festival_name and p and _is_city_round(sido, sigungu):       # 시 이름 + 기간만: 그때 열린 축제가 하나면 그것으로
        names = sorted({r["name"] for rs in festival.find_city(sido, sigungu).values() for r in rs
                        if r["s"] <= min(p["끝"], today).isoformat() and r["e"] >= p["시작"].isoformat()})
        if len(names) > 1:
            return {"안내": "그 기간에 열린 축제가 여럿이다. 이름을 골라 다시 부를 것.", "그 기간 축제": names[:20]}
        festival_name = names[0] if names else ""
    sido, sigungu, moved = _festival_place(sido, sigungu, festival_name, p, past=True)
    if _is_city_round(sido, sigungu, festival_name, p, past=True):
        return _city_festival_check(sido, sigungu, festival_name, p) if festival_name else \
            _city_festival_forecast(sido, sigungu, "")
    found = festival.find(sido, sigungu, festival_name)
    rounds = sorted({(r["s"], r["e"], r["name"]) for r in found if r["s"] <= today.isoformat()})
    if p:
        rounds = [x for x in rounds if x[0] <= p["끝"].isoformat() and x[1] >= p["시작"].isoformat()]
    if not festival_name:
        names = sorted({x[2] for x in rounds})
        if not p or not names:
            return forecast_period(sido, sigungu, "", "")             # 이름이 없으면 그 지역 축제 목록
        if len(names) > 1:
            return {"안내": "그 기간에 열린 축제가 여럿이다. 이름을 골라 다시 부를 것.", "그 기간 축제": names[:20]}
        festival_name = names[0]
    F = festival.forecast(db, sido, sigungu, festival_name)
    if "error" in F:
        return F
    if "지난 회차" not in F:              # 지난 일을 묻는 Tool이라 '처음 여는 축제' 예측 분포를 돌려주지 않음
        listed = F.get("이 지역 축제(문체부 계획)") or []
        return feedback.cant({"error": f"이 지역에서 '{festival_name}'의 지난 회차를 찾지 못했다(문체부 개최 계획 2023–2026 기준). "
                                       "이름이 다르게 올랐을 수 있으니 아래 목록에서 골라 다시 부를 것. 아직 열린 적 없는 축제의 앞날은 forecast_period.",
                              **({"이 지역 축제": listed} if listed else {})}, "축제 지난 회차 없음")
    if not rounds:
        return {"error": "그 기간에 열린 회차가 없다(앞날 회차는 forecast_period로)." if p else
                         "아직 열린 회차가 없다. 다가올 회차는 forecast_period로."}
    s0, e0, nm = rounds[-1]
    out = {"축제": F.get("축제", nm), "지역": f"{sido} {sigungu}", **({"지역 안내": moved} if moved else {}), "본 회차": f"{s0}–{e0}",
           "회차별 이동(주된 주, 평소 대비)": [_with_round_line(x) for x in F["지난 회차"]],
           "회차별 읽는 법": "회차마다 축제 주된 주의 하루 평균 이동 건수(건)가 평소보다 몇 % 달랐는지다. '명'이 아니다. "
                        "해마다 평소 대비끼리 비교할 것."}
    for k in ("평소 등락(%)", "평소 등락 읽는 법"):
        if k in F:
            out[k] = F[k]
    D = get_datalab_daily(sido, sigungu, s0, e0, "외지인")
    if "error" in D:
        out["날짜별 외지인"] = "없음 — " + D["error"]
    else:
        for k in ("외지인이란", "data", "기간 하루 평균과 연인원(관광공사 값)", "날짜별로 나누지 않은 주", "읽는 법",
                  "이 지역 평소 방문 모습", "날씨 관측소"):
            if k in D:
                out["날짜별 외지인" if k == "data" else k] = D[k]
        top = _top_day(D.get("data"))
        if top:
            out["가장 많이 온 날(관광공사 값)"] = top
        out["주의"] = D.get("주의", [])
    cl = safe.call("시 전체 한 줄(축제)", _city_days_line, sido, sigungu, s0, e0) if " " in sigungu else None
    if cl:
        out["시 전체로 보면"] = cl
    if " " in sigungu and not any(r.get("src") for r in found if (r["s"], r["e"]) == (s0, e0)) and \
            any(r.get("city") for r in found if (r["s"], r["e"]) == (s0, e0)):
        out.setdefault("주의", []).append("축제 날짜는 문체부 연초 개최 계획이라 실제와 다를 수 있다.")
    away = [f"{r['s']}–{r['e']}({r['sigungu']})" for rs in festival.find_city(sido, sigungu, festival_name).values() for r in rs
            if r["sigungu"] != sigungu and r["s"] <= today.isoformat() and (r["s"], r["e"]) not in {x[:2] for x in rounds} | {(s0, e0)}] \
        if " " in sigungu and any(r.get("city") for r in found) else []
    if away:
        out["같은 시의 다른 곳에서 열린 회차(period로 골라 시 이름으로 다시)"] = away[-5:]
    if len(rounds) > 1:
        out["다른 회차(날짜별 외지인은 period로 그 회차를 골라 다시)"] = [f"{a}–{b}" for a, b, _ in rounds[:-1]][-5:]
    out["자료 기준"] = _as_of()
    return _answer(out, "festival_check", "축제 일정: 문화체육관광부 지역축제 개최 계획, 언론 보도 / 날짜별 방문자: 한국관광공사 한국관광 데이터랩 "
                   "지역별 방문자 수(통신자료 기반 추정) / " + SOURCE.removeprefix("출처: "), calc=True)


_ADJ = {"key": None, "map": {}}


def _adjacent(sido, sigungu):
    """땅으로 맞닿은 시군구(region_adjacent.csv, 시군구법정경계 — 맞닿은 길이 긴 순). 코드는 region_map 주민등록 코드로 이름을 찾음."""
    key = analysis.latest_week(db)
    if _ADJ["key"] != key:
        import csv
        by_code = {}
        for sd, sg, codes_ in db.execute("SELECT sido, sigungu, reg_pop FROM region_map"):
            for c in (codes_ or "").split(","):
                if c:
                    by_code[c.strip()] = analysis.current_name(db, sd, sg)
        m = {}
        with open(Path(__file__).with_name("region_adjacent.csv"), encoding="utf-8") as f:
            for r in csv.DictReader(f):
                a = next((by_code[c] for c in r["code1"].split("/") if c in by_code), None)
                b = next((by_code[c] for c in r["code2"].split("/") if c in by_code), None)
                if a and b:
                    n = float(r["shared_len"] or 0)
                    m.setdefault(analysis.canon(*a), []).append((n, b))
                    m.setdefault(analysis.canon(*b), []).append((n, a))
        _ADJ.update(key=key, map={k: [x for _, x in sorted(v, key=lambda t: -t[0])] for k, v in m.items()})
    return _ADJ["map"].get(analysis.canon(sido, sigungu), [])


def _region_row(sido, sigungu, weeks, a, b):
    """compare_regions 한 줄: 기간 주마다 평소 대비 판정(판정 표) + 관광공사 하루 평균 외지인."""
    sd, sg = analysis.current_name(db, sido, sigungu)
    city = citywide.get(db, sido, sigungu)
    row = {"지역": f"{sd} {sg}" + (" 전체" if city else "")}
    tb = safe.call("판정 표(비교)", analysis.region_table, db, sido, sigungu, default={}) or {}
    ws = [w for w in (tb.get(analysis.canon(sido, sigungu)) or {}).get("weeks", []) if w["wo"] in weeks]
    if ws:
        # 0.8.2: 판정 아래 rank_regions와 같은 '판정 풀이'(새 숫자 없음) — 속초 −2.4% '아주 적음'·강릉 +36.2% '평소 수준'이 거꾸로 보임
        row["주마다 평소 대비"] = [{"날짜": analysis.date_ko(w["wo"]), "평소 유입 대비 증감률(%)": analysis._pct(w["dev"]),
                                "보정한 증감률(%)": analysis._pct(w["final"]), "판정": w["verdict"],
                                **({"판정 풀이": t} if (t := analysis.speak_short(w)) else {})} for w in ws]
        if len(ws) > 1:
            row["기간 평균 평소 대비(%)"] = analysis._pct(sum(w["dev"] for w in ws) / len(ws))
    elif city:
        row["주마다 평소 대비"] = f"시 전체는 이동 건수 판정을 내지 않음 — 구마다 볼 것({citywide.short(city['gus'])})"
    else:
        row["주마다 평소 대비"] = "판정 없음(자료가 없거나 판정할 수 없는 주)"
    cs = safe.call("데이터랩 코드(비교)", daily.codes, db, sido, sigungu, default=[])
    vis = safe.call("방문자(비교)", daily.visitors, db, cs, 2, a, b, default={}) if cs else {}
    if vis:
        row["하루 평균 외지인(관광공사, 명)"] = round(sum(vis.values()) / len(vis))
        row["외지인 값이 있는 날"] = f"{len(vis)}일"
    pop = _pop(sido, sigungu)
    if pop:
        row["주민등록인구+등록외국인(명)"] = round(pop)
    return row


@mcp.tool(annotations=READ_ONLY)
def compare_regions(period: Period,
                    regions: Annotated[list[str], Field(description="비교할 지역들 '시도 시군구'(예: ['강원특별자치도 강릉시', "
                                                                    "'강원특별자치도 속초시']). 지역 하나에 group을 줘도 됨")] = [],
                    group: Annotated[Literal["", "인근", "비슷한"], Field(description="지역 하나를 넣고 묶음으로 비교할 때: '인근'(땅으로 "
                                                                                  "맞닿은 시군구) 또는 '비슷한'(인구 규모가 비슷한 지역)")] = "") -> dict:
    """두 지역 이상을 같은 기간에 나란히 비교함: 각자 평소보다 얼마나 많았는지와 외지인 수 — "강릉이랑 속초 어디가 더 붐볐어?", "옆 군이랑 비교하면?", "비슷한 지역들보다 많이 와?", "○○ 주변 군들이랑 비교하면?".
    단위: [기간 · 주마다 평소 대비 판정(이동 건수 기준) + 하루 평균 외지인(관광공사, 명)]
    - 지역마다 '평소 대비'는 그 지역 자신의 평소와 비교한 것이다. 지역끼리 크기는 외지인 수로, 변화는 평소 대비로 비교한다.
    - 한 번에 8주·10곳까지. 전국에서 고르는 순위는 rank_regions."""
    p = _period(period)
    if "error" in p:
        return {"error": p["error"]}
    import kst
    if p["시작"] > kst.today():
        return {"error": f"'{p['이름']}': 아직 오지 않은 때다(지난 기간만). 앞날은 forecast_period로 지역마다."}
    weeks = p["주차"]
    if len(weeks) > 8:
        return {"error": f"'{p['이름']}': {len(weeks)}주라 길다. 8주 안으로 나눠 물을 것(긴 흐름은 get_trend로 지역마다)."}
    names = []
    for x in regions or []:
        sd, _, sg = str(x).strip().partition(" ")
        if not sg:
            return {"error": f"'{x}'는 '시도 시군구'로 넣을 것(list_regions로 확인한 이름)."}
        names.append((sd, sg))
    if not names:
        return {"error": "regions에 지역을 넣을 것(지역 하나면 group도)."}
    names = list(dict.fromkeys(names))          # 같은 지역을 두 번 넣으면 한 번만
    if group:
        if len(names) != 1:
            return {"error": "group은 지역 하나와 함께 쓴다."}
        me = names[0]
        g = _city_only(*me, f"'{group}' 묶음 비교는")
        if g:
            return g
        others = _adjacent(*me) if group == "인근" else [analysis.current_name(db, a, b)
                                                         for a, b in analysis.PEERS.get(analysis.canon(*me), [])]
        if not others:
            return {"error": "이 지역은 땅으로 맞닿은 시군구가 자료에 없다(섬·바다로 갈린 곳)." if group == "인근" else
                             "이 지역의 비슷한 지역 목록이 없다."}
        names = [me] + others[:9]
    if len(names) < 2:
        return {"error": "비교할 지역이 둘 이상이어야 한다."}
    names = names[:10]
    for sd, sg in names:
        if not analysis.series(db, sd, sg) and not citywide.get(db, sd, sg):
            return {"error": f"'{sd} {sg}' — 찾지 못함. list_regions로 이름을 확인할 것."}
    rows = [_region_row(sd, sg, set(weeks), p["시작"], p["끝"]) for sd, sg in names]
    out = {"기간": f"{p['이름']}({p['시작']}–{p['끝']})", "묶음": {"인근": "땅으로 맞닿은 시군구(맞닿은 길이 긴 순)",
                                                                "비슷한": analysis.PEER_BASIS}.get(group, "물은 지역들"),
           "지역별": rows,
           "읽는 법": "'평소 대비'는 지역마다 그 지역 평소(직전 8주)와 비교한 변화라, 큰 지역과 작은 지역도 같은 잣대로 비교할 수 있다. "
                   "'하루 평균 외지인'은 관광공사 사람 수(명)라 규모를 비교할 때 쓴다. 이동 건수(건)와 사람 수(명)를 섞지 말 것.",
           "주의": ["외지인 수는 관광공사 값이 있는 날만의 평균이다(약 한 달 늦게 나옴).",
                  "원인은 이 결과로 단정하지 말 것. 그때 있었던 일은 get_events로 지역마다."]}
    hol = analysis.holidays(db)
    if any((hol.get(w) or (0, 0, ""))[1] > 0 for w in weeks):   # 0.8.2: 설·추석 연휴 주 — 숫자는 그대로(연휴 주를 빼지 않음)
        out["주의"].insert(0, "이 기간에 설·추석 연휴 주가 들어 있어 전국이 함께 움직였을 수 있어요. 판정은 평소 주보다 흔들립니다.")
    out = _with_week_note(out, p)
    return _answer(out, "rank", SOURCE + " / 날짜별 방문자: 한국관광공사 한국관광 데이터랩 지역별 방문자 수(통신자료 기반 추정)", calc=True)


@mcp.tool(annotations=READ_ONLY)
def describe_region(sido: Sido, sigungu: Sigungu) -> dict:
    """한 지역의 평소 모습: 인구에 비해 외지인이 얼마나 오는 곳인지, 계절·명절에 어떻게 달라지는지, 출퇴근 비중, 평소 하루 외지인 수 — "○○은 어떤 곳이야?", "하루에 보통 외지인 얼마나 와?", "평소에 외지인 많이 와?", "보통 언제 붐벼?".
    단위: [최근 자료 · 외부 유입 강도(배) · 하루 외지인(관광공사, 명) · 달마다 평소 대비(%)]
    - 정해진 기간이 어땠는지는 analyze_period, 지역끼리 비교는 compare_regions."""
    city = citywide.get(db, sido, sigungu)
    if not analysis.series(db, sido, sigungu) and not city:
        return {"error": "지역을 찾지 못함. list_regions로 시도·시군구 이름을 확인할 것."}
    sd, sg = analysis.current_name(db, sido, sigungu)
    out = {"지역": f"{sd} {sg}"}
    if city:                                               # 0.9.0 시 전체: 사람 수만(건수로 만든 칸은 구마다)
        out["지역"] += " 전체"
        out["시 전체 안내"] = citywide.note(sigungu) + f" 외부 유입 강도·달마다 평소 대비는 구마다 볼 것({citywide.short(city['gus'])})."
    with timing.step("지역 성격"):
        prof = None if city and not analysis.series(db, sido, sigungu) else _profile(sido, sigungu)
    if prof and city:                                      # 화성시·부천시: 이동 자료가 구로 나뉘기 전에서 끊겨 '최근 8주'가 옛 값이라 뺌
        prof = {k: v for k, v in prof.items() if k != INTENSITY}
    if prof:
        out["지역 성격"] = prof
    cs = safe.call("데이터랩 코드(지역 모습)", daily.codes, db, sido, sigungu, default=[])
    vis = safe.call("방문자(지역 모습)", daily.visitors, db, cs, 2, default={}) if cs else {}
    if vis:
        last = max(vis)
        yr = {d: v for d, v in vis.items() if d > last - dt.timedelta(days=365)}
        wk = [v for d, v in yr.items() if d.weekday() < 5]
        we = [v for d, v in yr.items() if d.weekday() >= 5]
        out["평소 하루 외지인(관광공사, 최근 1년)"] = {
            "기간": f"{min(yr)}–{last}", "하루 평균(명)": round(sum(yr.values()) / len(yr)),
            **({"평일 하루 평균(명)": round(sum(wk) / len(wk))} if wk else {}),
            **({"주말 하루 평균(명)": round(sum(we) / len(we))} if we else {})}
    look = _visit_look(sido, sigungu)
    if look:
        out["이 지역 평소 방문 모습"] = look
    tb = {} if city else safe.call("판정 표(지역 모습)", analysis.region_table, db, sido, sigungu, default={}) or {}
    ws = (tb.get(analysis.canon(sido, sigungu)) or {}).get("weeks", [])
    if ws:
        from statistics import median as _med
        by_m = {}
        for w in ws:
            if w.get("dev") is not None and not w.get("hol"):
                by_m.setdefault((w["wo"] // 10) % 100, []).append(w["dev"])
        if by_m:
            out["달마다 평소 대비(%, 주차 이름의 달, 연휴 주 뺌)"] = {f"{m}월": analysis._pct(_med(v)) for m, v in sorted(by_m.items())}
        hol = analysis.holidays(db)
        lunar = [w for w in ws if (hol.get(w["wo"]) or (0, 0, ""))[1] > 0 and w.get("dev") is not None]
        if lunar:
            out["설·추석 주 평소 대비(%)"] = [f"{analysis.date_ko(w['wo'])} {(hol[w['wo']][2] or '')}: "
                                         f"평소 대비 {analysis._pct(w['dev']):+.1f}%"
                                         + (f"(비교 지역 몫 뺀 보정 {analysis._pct(w['final']):+.1f}%)" if w.get("final") is not None else "")
                                         + f" {w['verdict']}" for w in lunar[-6:]]
        strong = analysis._strong(ws, True)
        if strong:
            out["평소보다 많았던 때가 되풀이되는지"] = ("있음(서로 다른 두 해 이상 같은 때 '많음' 이상)"
                                       if analysis.repeats([w["wo"] for w in strong]) else "없음")
    if not city:                                           # 시 전체에는 아래 칸들이 없음
        out["읽는 법"] = ("'달마다 평소 대비'는 그 달 주들이 직전 8주 평소보다 보통 몇 % 달랐는지의 가운데값이다(여러 해). "
                       "'외부 유입 강도'는 이동 건수, '하루 외지인'은 관광공사 사람 수라 섞지 말 것.")
    return _answer(out, "judge", SOURCE + " / 날짜별 방문자: 한국관광공사 한국관광 데이터랩 지역별 방문자 수(통신자료 기반 추정)", calc=True)


@mcp.tool(annotations=SENDS)
def report_issue(message: str,
                 kind: Literal["값이 이상함", "설명이 틀림", "작동 오류", "자료 추가 요청", "제안", "기타"] = "기타",
                 region: str = "", period: str = "", tool: str = "", link: str = "") -> dict:
    """이용자가 이 서비스의 잘못된 값·설명·오류를 운영자에게 알리거나, 넣었으면 하는 자료·기능을 요청할 때 보낸다.
    - 이용자가 '알려 달라·전해 달라'고 하거나, 개발자 전달을 물어 그러겠다고 했을 때만 보낸다. 스스로 판단해 보내지 않는다. 이용자가 값이 이상하다고 하면 알릴 수 있다는 사실은 먼저 안내한다.
    - message는 이용자 말 그대로(1,000자 이하). 이름·연락처 같은 개인정보는 넣지 않는다. region·period·tool을 적으면 확인이 빨라진다.
    - 자료 요청은 kind='자료 추가 요청'(message에 어떤 자료가 왜 필요한지, link에 그 자료가 있는 공개 페이지 주소 하나), 기능·지역·기간은 kind='제안'.
    - 보낸 뒤에는 '개발자에게 전달했어요. 따로 답장은 없고, 보내 주신 의견은 서비스를 개선하는 데 참고할게요.'라고만 전한다."""
    return feedback.submit(message, kind, region, period, tool, link)


@mcp.tool(annotations=READ_ONLY)
def get_events(sido: Sido, sigungu: Sigungu, period: Period) -> dict:
    """지난 기간에 있었던 일: 공연·축제·행사 일정, 공휴일, 그때 날씨(예보 없음). 원인을 단정하지 않고 '같은 시기에 있었던 일'로 — "그때 무슨 일 있었어?", "왜 늘었어?".
    단위: [주별 · 일정 목록 + 그 주 이동 건수(건)]
    - 주마다 외부에서 들어온 이동이 평소보다 많았는지와 날씨, 달마다 그 지역 주요 유료관광지 방문객(명, 약 5개월 늦게 나옴)도 준다.
    - 한 번에 1년까지, 석 달 이상이면 달별로 먼저. '자료 기준' 뒤의 일은 없다. 빠진 일정은 웹 검색으로 보태도 된다(출처는 나눔).
    - 한 기간 판정은 analyze_period, 축제 때 몇 명 왔나는 check_festival_visitors, 벚꽃·단풍 날짜만은 get_bloom_foliage."""
    p = _period(period)
    if "error" in p:
        return {"error": p["error"]}
    import kst
    if p["시작"] > kst.today():
        return {"error": f"'{p['이름']}': 아직 오지 않은 때다(지난 기간만). 다가올 때 잡힌 일정과 지난해 같은 때는 forecast_period로."}
    if p["종류"] == "달":
        start, end = p["이름"], ""
    elif p["종류"] in ("날", "주", "공휴일"):
        start, end = p["시작"].isoformat(), ""
    else:
        start, end = p["시작"].isoformat(), p["끝"].isoformat()
    g = _city_only(sido, sigungu, "일정 모아 보기는", "일정과 그 주 이동 건수를 구마다 이어 놓았어요")
    if g:
        return g
    r = regioncal.region_calendar(db, sido, sigungu, start, end)
    return _answer(r, "calendar", "일정: 한국천문연구원 특일 정보, 문화체육관광부 지역축제 개최 계획, 언론 보도, 한국야구위원회(KBO) 경기 기록, 한국문화관광연구원 관광자원통계, "
                   "기상청 계절관측·종관기상관측, (재)예술경영지원센터 공연예술통합전산망(www.kopis.or.kr), 정부·주최 측 발표 / " + SOURCE.removeprefix("출처: "),
                   calc=True)


@mcp.tool(annotations=READ_ONLY)
def get_bloom_foliage(year: int, kind: str) -> dict:
    """그해 전국 벚꽃(개화·만발)이나 단풍(첫 단풍·절정) 관측일(기상청 계절관측)을 돌려주고, 유입 효과가 확인된 명소는 그 주 외부 유입 판정과 지난 기록도 함께 준다 — '올해 진해 벚꽃 만발 언제였어? 그때 사람 많았어?', '내장산 단풍 절정 때 붐볐어?'. 연도가 없으면 올해(관측이 끝났으면)·아니면 가장 최근 해로 부르고 밝힘.
    단위: [그해 · 벚꽃·단풍 관측일(날짜)]
    - kind는 '벚꽃' 또는 '단풍'. 관측이 끝난 날짜만 있다(예보 없음). 없는 해는 기상청 날씨누리 '봄꽃·단풍'을 안내한다.
    - 그때 날짜별로 몇 명 왔는지(만발 며칠 사이 외지인)는 analyze_period에 그 날짜 범위로. 그 달 그 지역 일정 전체는 get_events."""
    r = regioncal.bloom_foliage(db, year, kind)
    return _answer(r, "calendar", "기상청 기상자료개방포털 계절관측 / " + SOURCE.removeprefix("출처: "), calc=True)


@mcp.tool(annotations=READ_ONLY)
def get_data_status() -> dict:
    """이 서비스가 가진 자료별 최신 시점과 새 자료가 들어온 날을 돌려준다 — '언제 자료까지 있어?', '최신 주차가 뭐야?', 다른 도구 결과가 비었을 때 기간 확인.
    - 최신 시점: 자료가 담고 있는 가장 최근 시점(주차·날짜·월·반기·연). 새 자료가 들어온 날: 최신 시점이 실제로 바뀐 시각(한국 시간). 마지막으로 확인한 시각: 원천을 마지막으로 확인한 시각(새 자료가 없어도 바뀜).
    - 최근 받기 실패가 참이면 '최신이 아닐 수 있음'을 밝힌다. 인용할 때는 자료 시점과 새 자료가 들어온 날을 함께 밝힌다."""
    try:
        rows = live.execute("SELECT name, unit, latest, fetched_ok, last_failed FROM source_status").fetchall()
    except sqlite3.OperationalError:
        rows = []
    arr = _arrived()
    import manual
    return {
        "안내": NOTICE,
        "data": [{"자료": n, "단위": u, "최신 시점": l, "새 자료가 들어온 날": arr.get(n) or f, "마지막으로 확인한 시각": f,
                  "최근 받기 실패": bool(x),
                  # 0.8.2: 최신일만 보여 '그 뒤는 없다'로 읽힘(AQ-Test 2차 1번)
                  **({"그 뒤": "최신 날 뒤 약 한 달은 analyze_period(날짜로)에서 이 서비스의 추정 범위로 볼 수 있음"}
                     if n.startswith("한국관광 데이터랩") else {})} for n, u, l, f, x in rows],
        "손으로 넣는 자료": safe.call("손 자료 상태", manual.status, default=[]),
        "손으로 넣는 자료 안내": "자동으로 받지 않고 시즌·관측이 끝난 뒤 운영자가 넣는 자료다. '자료 기준' 뒤의 일은 아직 없다. "
                         "그 뒤 일을 물으면 '이 서비스에는 ○○까지 있다'고 말하고 원출처(KBO·기상청 날씨누리 등)를 안내할 것.",
    }


SERVICE_NAME = SERVICE   # 12-01: PlayMCP 반려(서비스명 전체를 description에) — 꼬리표를 전체 이름으로


# ---------- 업데이트 확인(2026-11-17) ----------
# 이용자의 커넥터는 연결(업데이트 반영) 때 받은 도구 설명을 그대로 쓰고, 결과는 늘 최신 서버에서 온다.
# 도구 설명·입력값으로 만든 짧은 코드를 설명 끝과 결과의 '서비스 도구'에 함께 넣어,
# 둘이 다르면(또는 설명에 줄이 없으면) AI가 이용자에게 업데이트 반영을 한 번 알리게 한다.
# 비교는 AI만 하고 이용자에게는 알림 문장만 간다. 설명이 바뀌면 코드도 저절로 바뀐다.
def _stamp_update_code():
    import hashlib
    tools = mcp._tool_manager._tools
    # 입력값은 이름·종류·설명·고를 수 있는 값만 쓴다(pydantic 버전에 따라 바뀌는 모양은 빼서, 코드를 안 고쳤는데 알림이 가지 않게)
    def _params(schema):
        props = (schema or {}).get("properties", {})
        keep = ("type", "description", "enum", "const", "default")
        req = sorted((schema or {}).get("required", []))
        return [req, {k: {kk: v.get(kk) for kk in keep if kk in v} for k, v in sorted(props.items())}]
    src = json.dumps([[n, t.description, _params(t.parameters)] for n, t in sorted(tools.items())],
                     ensure_ascii=False, sort_keys=True, default=str)
    code = hashlib.sha1(src.encode()).hexdigest()[:6]
    # 도구마다 서비스 이름을 붙임(카카오 PlayMCP 심사: description에 서비스명 포함, 2026-11-20)
    for t in tools.values():
        t.description = (t.description or "") + f"\n[{SERVICE_NAME}] [업데이트 확인 {code}]"   # 11-30 밤: 하는 일이 먼저 보이게 끝으로
    return code


try:
    UPDATE_CODE = _stamp_update_code()
except Exception:
    UPDATE_CODE = None   # 실패하면 옛 안내 그대로(코드 없이 비교하라고 하면 늘 '업데이트 필요'가 나감)
if UPDATE_CODE:
    _old = dict(TOOL_NOTICE)
    TOOL_NOTICE.clear()
    TOOL_NOTICE.update({
        # 0.8.x: Tool 목록은 get_metadata로만(결과마다 17개를 싣지 않음). 이 칸은 Tool 정보가 바뀐 뒤 14일만 붙음(_tool_notice)
        "버전": _old["버전"],
        "업데이트 확인": UPDATE_CODE,
        "안내": ("지금 쓰는 도구 설명 끝의 [업데이트 확인] 값이 위 값과 다르거나 그 줄이 없으면, 대화에서 한 번만 아래 문장 중 "
               "쓰고 있는 AI에 맞는 것을 이용자에게 전할 것. 같으면 아무 말도 하지 말 것. 값이나 비교 과정은 말하지 말 것."),
        "이용자에게 전할 문장": {
            "Claude": "빅데이터 Insight에 업데이트가 있습니다. 설정의 커넥터(또는 플러그인) 화면에서 빅데이터 Insight의 '…' → '도구 목록 새로 고침'을 눌러 주세요. 메뉴가 없으면 연결 해제 → 다시 연결해 주세요.",
            "ChatGPT": "빅데이터 Insight에 업데이트가 있습니다. 설정 → 플러그인 → 빅데이터 Insight → 도구 새로고침을 해 주세요.",
            "그 밖의 AI": "빅데이터 Insight에 업데이트가 있습니다. 설정 메뉴에 들어가셔서 다시 연결해 주세요.",
        },
    })


# 0.8.x: 옛 Tool 이름(0.8.0에서 바뀐 여덟)으로 부르면 MCP 기본 오류('Unknown tool') 대신 안내를 돌려줌 —
# 도구 목록을 새로 받지 않은 연결이 실제로 부딪히는 자리(12-12 이용 기록). 이용 기록은 guard가 그대로 '이용자 실패'로 셈.
OLD_TOOL_NEW = {
    "get_datalab_daily": "analyze_period(날짜로)", "get_region_calendar": "get_events",
    "get_movement": "get_trend·rank_regions·get_national_breakdown", "find_unusual_regions": "rank_regions·find_peak_periods",
    "forecast_festival": "forecast_period·check_festival_visitors", "compare_same_week": "compare_past_years",
    "analyze_region_week": "analyze_period", "estimate_life_pop": "get_population",
}


def _install_tool_hooks(tool_manager):
    """Tool을 부를 때: 지금 Tool 이름을 CURRENT_TOOL에(규칙 붙음 조건), 옛 이름이면 안내."""
    import functools
    orig = tool_manager.call_tool

    @functools.wraps(orig)
    async def call_tool(name, arguments, *args, convert_result=False, **kwargs):
        if name not in tool_manager._tools:
            base = name.split("__")[-1]
            if base in OLD_TOOL_NEW:
                out = {"error": f"'{base}'는 이 서비스 0.8.0에서 이름이 바뀐 옛 Tool이다(지금은 {OLD_TOOL_NEW[base]}). "
                                "이용자에게 '빅데이터 Insight 커넥터에서 도구 목록 새로 고침(또는 다시 연결)을 하면 쓸 수 있다'고 알리고, "
                                "지금 쓸 수 있는 Tool로 다시 부를 것."}
                out = json.dumps(out, ensure_ascii=False, separators=(",", ":"))   # 다른 결과처럼 들여쓰기 없이(size_guard.to_text와 같은 모양)
                meta = next(iter(tool_manager._tools.values())).fn_metadata
                return meta.convert_result(out) if convert_result else out
        token = CURRENT_TOOL.set(name)
        try:
            return await orig(name, arguments, *args, convert_result=convert_result, **kwargs)
        finally:
            CURRENT_TOOL.reset(token)

    tool_manager.call_tool = call_tool


try:
    _install_tool_hooks(mcp._tool_manager)
except Exception as _e:  # noqa: BLE001 — 실패해도 서비스는 그대로 돎(규칙 'tools' 조건만 안 걸림)
    print("[tool_hooks] 설치 실패", repr(_e), flush=True)


# 응답 길이 제한(0.5.2): 전송 길이가 size_guard.LIMIT을 넘으면 '무엇을 얼마로 줄여 다시 물을지' 안내로 바꿈.
# 결과 칸은 바꾸지 않는다.
try:
    import size_guard
    size_guard.install(mcp._tool_manager, on_over=lambda: timing.mark("cant", "결과가 너무 김"))
except Exception as _e:  # noqa: BLE001 — 실패해도 서비스는 그대로 돎
    print("[size_guard] 설치 실패", repr(_e), flush=True)

# 범위 밖 입력 안내(0.5.2): 입력값이 범위·형식을 벗어나면 영어 검사 오류 대신 {"error": 한국어 안내}.
try:
    import input_guard
    import regionname

    def _fix_region(name, arguments):
        new, notes = regionname.fix_args(db, name, arguments)
        if notes:
            print(f"[region_name] {name} " + ", ".join(notes), flush=True)
        return new
    input_guard.install(mcp._tool_manager, pre=_fix_region)
except Exception as _e:  # noqa: BLE001 — 실패해도 서비스는 그대로 돎
    print("[input_guard] 설치 실패", repr(_e), flush=True)


if __name__ == "__main__":
    mcp.run()  # 로컬 시험은 stdio. 인터넷 주소로 띄울 때는 server_http.py
