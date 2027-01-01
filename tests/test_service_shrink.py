"""service.db 끼우기 전 줄 수 견주기: 자료 표가 5% 넘게 줄면 막고, 계산 방법 수만큼 줄이 있는 m11_fit은 견주지 않는다."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import servicedb as D  # noqa: E402

prev = {"m1_week": 1000, "m5_festival": 1833, "m11_fit": 3}
assert D.shrunk(prev, {"m1_week": 1010, "m5_festival": 1833, "m11_fit": 1}) == []           # 0.9.0에서 0.9.1로 넘어갈 때
assert D.shrunk(prev, {"m1_week": 950, "m5_festival": 1833, "m11_fit": 1}) == []            # 딱 5%는 괜찮음
got = D.shrunk(prev, {"m1_week": 949, "m5_festival": 100, "m11_fit": 1})
assert len(got) == 2 and got[0].startswith("m1_week") and got[1].startswith("m5_festival"), got
assert D.shrunk({}, {"m1_week": 1}) == []                                                    # 처음 만들 때
print("통과")
