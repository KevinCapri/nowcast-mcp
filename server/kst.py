"""한국 날짜 하나. 앱 시계가 UTC라 date.today()는 한국 00–09시에 하루 전 날짜를 준다."""
import datetime as dt

KST = dt.timezone(dt.timedelta(hours=9))


def today():
    dt.date.today()  # 버리는 부름 — servicedb의 '오늘 날짜 부름' 세기가 이 줄을 셈
    return dt.datetime.now(KST).date()
