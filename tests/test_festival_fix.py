"""축제 실제 일정 고침(festival_fix.csv) — 고침·취소·새 회차와 막는 규칙."""
import csv
import datetime as dt
import sys
from pathlib import Path

S = Path(__file__).resolve().parent.parent / "server"
sys.path.insert(0, str(S))
import festival_data as FD  # noqa: E402

PLAN = [
    {"sido": "가도", "sigungu": "나군", "fid": "가도 나군|봄축제", "y": "2025", "name": "2025 봄축제",
     "s": "2025-04-05", "e": "2025-04-06", "main_mon": "2025-03-31"},
    {"sido": "가도", "sigungu": "나군", "fid": "가도 나군|봄축제", "y": "2026", "name": "2026 봄축제",
     "s": "2026-04-04", "e": "2026-04-05", "main_mon": "2026-03-30"},
]
OTHER = {"sido": "가도", "sigungu": "다시", "fid": "가도 다시|가을축제", "y": "2026", "name": "2026 가을축제",
         "s": "2026-10-03", "e": "2026-10-04", "main_mon": "2026-09-28"}


def fix(**k):
    return {"fid": "가도 나군|봄축제", "y": "2026", "plan_s": "", "s": "", "e": "", "cancel": "0", "src": "x", "name": "", **k}


def test_change_dates_and_main_week():
    rows, bad = FD.build(PLAN, [fix(plan_s="2026-04-04", s="2026-04-11", e="2026-04-12")])
    assert not bad
    r = [r for r in rows if r["y"] == "2026"][0]
    assert (r["s"], r["e"], r["main_mon"]) == ("2026-04-11", "2026-04-12", "2026-04-06")
    assert PLAN[1]["s"] == "2026-04-04"          # 원래 표는 그대로


def test_cancel_drops_round():
    rows, bad = FD.build(PLAN, [fix(plan_s="2026-04-04", cancel="1")])
    assert not bad and [r["y"] for r in rows] == ["2025"]


def test_new_round_after_cancel():
    rows, bad = FD.build(PLAN, [fix(plan_s="2026-04-04", cancel="1"), fix(s="2026-12-23", e="2027-01-30")])
    assert not bad
    new = [r for r in rows if r["y"] == "2026"]
    assert len(new) == 1 and new[0]["s"] == "2026-12-23" and new[0]["sigungu"] == "나군"
    assert new[0]["main_mon"] == FD.table_main_week(dt.date(2026, 12, 23), dt.date(2027, 1, 30)).isoformat()


def test_guards():
    _, bad = FD.build(PLAN, [fix(plan_s="2026-04-05", s="2026-04-11", e="2026-04-12")])   # 계획 시작일이 다름
    assert len(bad) == 1
    _, bad = FD.build(PLAN, [fix(s="2026-05-01", e="2026-05-02")])                       # 있는 회차에 새 회차
    assert len(bad) == 1
    _, bad = FD.build(PLAN, [fix(fid="다도 라군|없는축제", s="2026-05-01", e="2026-05-02")])  # 모르는 축제
    assert len(bad) == 1
    _, bad = FD.build(PLAN, [fix(plan_s="2026-04-04", s="2026-04-12", e="2026-04-11")])   # 앞뒤 바뀜
    assert len(bad) == 1


def test_place_fix():
    plan = PLAN + [OTHER]                                                              # '가도 다시'가 계획표에 있음
    rows, bad = FD.build(plan, [fix(plan_s="2026-04-04", s="2026-04-11", e="2026-04-12", sido="가도", sigungu="다시")])
    assert not bad
    r = [r for r in rows if r["fid"] == "가도 나군|봄축제" and r["y"] == "2026"][0]
    assert (r["sido"], r["sigungu"], r["fid"]) == ("가도", "다시", "가도 나군|봄축제")   # fid(이름표)는 그대로
    assert [r for r in rows if r["y"] == "2025"][0]["sigungu"] == "나군"               # 다른 회차는 그대로
    _, bad = FD.build(plan, [fix(plan_s="2026-04-04", s="2026-04-11", e="2026-04-12", sido="가도", sigungu="없는군")])
    assert len(bad) == 1                                                               # 계획표에 없는 지역
    _, bad = FD.build(plan, [fix(plan_s="2026-04-04", s="2026-04-11", e="2026-04-12", sigungu="다시")])
    assert len(bad) == 1                                                               # 시도 없이


def test_table_rule_matches_csv():
    plan = list(csv.DictReader(open(S / "festivals.csv", encoding="utf-8")))
    same = sum(FD.table_main_week(dt.date.fromisoformat(r["s"]), dt.date.fromisoformat(r["e"])).isoformat() == r["main_mon"]
               for r in plan)
    assert same == len(plan), (same, len(plan))


def test_real_files_all_apply():
    plan = list(csv.DictReader(open(S / "festivals.csv", encoding="utf-8")))
    fx = list(csv.DictReader(open(S / "festival_fix.csv", encoding="utf-8")))
    rows, bad = FD.build(plan, fx)
    assert not bad, bad[:3]
    keys = [(r["fid"], r["y"]) for r in rows]
    assert len(keys) == len(set(keys))
    n_cancel = sum(1 for x in fx if x["cancel"] == "1")
    n_new = sum(1 for x in fx if not x["plan_s"])
    assert len(rows) == len(plan) - n_cancel + n_new


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("통과", k)
