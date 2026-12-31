"""배포 뒤 확인의 비교 규칙 시험 — 추정하던 달이 공표된 것은 알리기만, 항목이 정말 사라진 것은 문제로."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_check import PUBLISHED, compare  # noqa: E402

K = "get_population{'sido': '경기도', 'sigungu': '가평군', 'year_month': '2026-09'}"
<<<<<<< Updated upstream
EST = {"keys": ["달", "등급", "추정에 쓴 비율", "지역"]}

bad, info = compare({K: EST}, {K: {"keys": ["달", "공표", PUBLISHED, "지역"]}})
assert not bad and any("공표됨" in x for x in info), (bad, info)
=======
EST = {"keys": ["달", "등급", "추정에 쓴 배율", "지역"]}
OLD = {"keys": ["달", "등급", "추정에 쓴 비율", "지역"]}      # 0.9.0까지의 칸 이름

bad, info = compare({K: EST}, {K: {"keys": ["달", "공표", PUBLISHED, "지역"]}})
assert not bad and any("공표됨" in x for x in info), (bad, info)
bad, info = compare({K: OLD}, {K: {"keys": ["달", "공표", PUBLISHED, "지역"]}})
assert not bad and any("공표됨" in x for x in info), (bad, info)
>>>>>>> Stashed changes
bad, _ = compare({K: EST}, {K: {"keys": ["달", "지역"]}})                    # 공표 값도 없이 추정만 사라짐
assert bad, "추정 칸이 사라진 것을 놓침"
bad, _ = compare({K: EST}, {K: {"keys": ["error"], "error": "오류"}})          # 오류로 바뀜
assert bad, "오류로 바뀐 것을 놓침"
pub = {"keys": ["달", "공표", PUBLISHED, "지역"]}
bad, _ = compare({K: pub}, {K: EST})                                          # 공표된 달이 추정으로 되돌아감
assert bad, "공표 값이 사라진 것을 놓침"
print("통과: 배포 뒤 확인의 비교 규칙")
