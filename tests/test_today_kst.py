"""kst.today(): 앱 시계가 UTC여도 한국 날짜(00–09시 경계)."""
import datetime as dt
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import kst  # noqa: E402


def _at(utc):
    class FakeDT(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return utc.astimezone(tz) if tz else utc.replace(tzinfo=None)
    return FakeDT


def test_kst_before_9():
    utc = dt.datetime(2026, 12, 28, 16, 30, tzinfo=dt.timezone.utc)  # 한국 12-29 01:30
    with mock.patch.object(kst.dt, "datetime", _at(utc)):
        assert kst.today() == dt.date(2026, 12, 29)


def test_kst_after_9():
    utc = dt.datetime(2026, 12, 29, 3, 0, tzinfo=dt.timezone.utc)  # 한국 12:00
    with mock.patch.object(kst.dt, "datetime", _at(utc)):
        assert kst.today() == dt.date(2026, 12, 29)


if __name__ == "__main__":
    test_kst_before_9()
    test_kst_after_9()
    print("kst.today 두 경우 통과")
