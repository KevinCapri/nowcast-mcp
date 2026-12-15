"""결과 틀 규칙 붙음 검사(0.8.x ② — 자료 DB 없이, PR마다 기본 검사에서 돎).

새 결과 틀은 규칙마다 '붙음 조건'(칸 이름 keys·표지 marks·Tool 이름 tools)을 적고, 결과에 그 칸이 있으면 규칙이 붙는다.
칸 이름을 바꾸면 규칙이 소리 없이 안 붙게 되므로, 규칙마다 걸어 둔 칸 이름·표지가 대표 결과 어딘가에서 한 번은 나오는지 본다.
대표 결과: tests/rule_fixture.json — 실제 자료로 뽑은 결과의 칸 이름·표지를 Tool마다 모은 것(결과 숫자는 없음,
  'YYYY년'·'N월'처럼 값이 칸 이름이 된 것과 get_events의 관광지 이름 칸은 뺌).
  다시 뽑기: 실제 자료가 있는 곳에서 대표 입력으로 Tool을 불러 결과의 칸 이름·표지(server._keys·_marks)를 Tool마다 모음. 칸 이름을 바꾸거나 새 칸을 만들면 다시 뽑아 커밋.
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("NOWCAST_DB", "/tmp/rule_keys_none.db")
os.chdir(ROOT / "server")
import server as S  # noqa: E402

FIX = json.loads((ROOT / "tests" / "rule_fixture.json").read_text(encoding="utf-8"))
NO_RULES = {"get_metadata", "get_data_status", "list_regions", "report_issue"}   # 결과 틀(_answer)을 안 거쳐 규칙이 안 붙는 Tool
keys = set().union(*(set(c["keys"]) for c in FIX if c["tool"] not in NO_RULES))
marks = set().union(*(set(c["marks"]) for c in FIX if c["tool"] not in NO_RULES))
# 코드엔 칸이 있지만 대표 결과로는 안 나오는 것(이유를 적음 — 이유가 사라지면 지울 것)
EXEMPT = {
    "순유입": "유출 조회가 0.8.0에서 잠시 빠져 지금 Tool로는 안 나옴('순유입 주의' — server.py _movement)",
    "유출": "같은 이유",
}
fails = []

for i, rule in enumerate(S.RULE_TABLE):
    name = f"규칙 {i}({rule['text'][:30]}…)"
    if not (rule.get("keys") or rule.get("marks") or rule.get("tools")):
        fails.append(f"{name}: 붙음 조건이 없음")
    for t in rule.get("tools", ()):
        if t not in S.TOOLS:
            fails.append(f"{name}: tools의 '{t}'가 지금 Tool 목록에 없음")
    # 칸 이름은 '규칙 말이 칸 이름 안에 들어 있으면' 붙음(_rules_for와 같은 맞춤) — 규칙마다 걸어 둔 말 하나하나가 한 번은 나와야 함
    for t in rule.get("keys", ()):
        if t not in EXEMPT and not any(t in k for k in keys):
            fails.append(f"{name}: 칸 이름 '{t}'가 대표 결과 어디에도 없음")
    for m in rule.get("marks", ()):
        if m not in marks:
            fails.append(f"{name}: 표지 '{m}'가 대표 결과 어디에도 없음")
for t, w, _, *where in S.GLOSSARY:
    if where != ["글"] and not any(t in k for k in keys):   # '글'은 값 글에서 찾는 말 — 칸 이름 대표 결과로는 못 봄
        fails.append(f"말 풀이 {w}: '{t}'가 든 칸 이름이 대표 결과 어디에도 없음")
tools_seen = {c["tool"] for c in FIX}
for t in S.TOOLS:
    if t not in tools_seen and t not in ("report_issue",):
        fails.append(f"대표 결과에 '{t}' 사례가 없음")

if fails:
    print("실패", len(fails))
    for f in fails:
        print(" -", f)
    sys.exit(1)
print(f"결과 틀 규칙 붙음 검사 통과: 규칙 {len(S.RULE_TABLE)}개·말 풀이 {len(S.GLOSSARY)}개, 대표 결과 Tool {len(FIX)}개·{sum(c.get('cases', 1) for c in FIX)}경우(칸 이름 {len(keys)}개)")
