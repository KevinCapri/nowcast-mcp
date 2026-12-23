"""옛 코드와 새 코드에 같은 물음을 보내 결과를 비교한다 — 작은 시험 DB(tests/small_db.py, 지어낸 값)로, PR 검사에서.

  python tests/compare_small.py 옛코드폴더 새코드폴더        # 예: main을 풀어 둔 폴더와 지금 폴더
- 새 코드에서 예외가 나거나, 옛 코드에선 답하던 물음이 오류로 바뀌면 실패로 끝난다.
- 결과가 달라진 것만으로는 실패가 아니다(일부러 바꾸는 PR도 있음). 달라진 칸을 모두 적으니 뜻한 것뿐인지 볼 것.
- 숫자나 판정이 달라진 칸을 맨 앞에 따로 적고, 글만 달라진 칸은 같은 것끼리 묶어 한 번만 적는다.
- 값이 지어낸 것이라 '맞는 답인지'는 못 본다. 실제 자료로 하는 전후 비교를 대신하지 않는다.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
GONE, NUM = "(없음)", re.compile(r"\d[\d,.]*")
G, GG, JB = "강원특별자치도", "경기도", "전북특별자치도"


def r(sd, sg, **k):
    return {"sido": sd, "sigungu": sg, **k}


CASES = [
    ("analyze_period", r(G, "화천군", period="2026.01.2주차")), ("analyze_period", r(G, "화천군", period="2025.10.1주차")),
    ("analyze_period", r(JB, "정읍시", period="2025.11.2주차")), ("analyze_period", r("경상남도", "창원시 진해구", period="2025.04.1주차")),
    ("analyze_period", r("서울특별시", "송파구", period="2025.04.1주차")), ("analyze_period", r("경상북도", "경주시", period="2025년 추석")),
    ("analyze_period", r(G, "강릉시", period="2026-08-01~2026-08-07")), ("analyze_period", r("부산광역시", "해운대구", period="2026-11-20")),
    ("analyze_period", r(GG, "수원시 팔달구", period="2026.10.3주차")), ("analyze_period", r("전라남도", "구례군", period="2025.04.1주차")),
    ("analyze_period", r("서울특별시", "강남구", period="2019.01.1주차")), ("analyze_period", r("없는도", "없는군", period="2025.01.1주차")),
    ("compare_past_years", r(G, "화천군", period="2026.01.2주차")), ("compare_past_years", r("경상북도", "경주시", period="2025.10.1주차")),
    ("get_trend", r(G, "춘천시", start="2025-01", end="2025-12")), ("get_trend", r("전라남도", "함평군", start="2026-03", end="2026-05")),
    ("find_peak_periods", r(G, "화천군", period="2025")), ("find_peak_periods", r("경상북도", "경주시", period="2026")),
    ("rank_regions", {"period": "2025.10.1주차"}), ("rank_regions", {"period": "2026.11.2주차", "top": 5}),
    ("compare_regions", {"regions": ["강원특별자치도 화천군", "강원특별자치도 춘천시"], "period": "2026.01.2주차"}),
    ("describe_region", r(G, "화천군")), ("describe_region", r("서울특별시", "중구")),
    ("check_festival_visitors", r(G, "화천군", festival_name="산천어")), ("check_festival_visitors", r("전라남도", "함평군", festival_name="함평나비축제")),
    ("check_festival_visitors", r(G, "강릉시", festival_name="해돋이")), ("forecast_period", r(G, "강릉시", festival_name="해돋이")),
    ("forecast_period", r(G, "화천군", festival_name="산천어")), ("forecast_period", r("경상북도", "경주시", period="2027 설")),
    ("get_events", r("경상북도", "경주시", period="2025-10")), ("get_events", r("서울특별시", "송파구", period="2025-04")),
    ("get_population", r(G, "화천군", year_month="2026-05")), ("get_population", r(GG, "가평군", year_month="2026-09")),
    ("get_population", r(G, "춘천시", year_month="2026-09")), ("get_population", r("서울특별시", "중구", year_month="2026-09")),
    ("get_national_breakdown", {"period": "2026.10.1주차", "by": "연령"}), ("get_bloom_foliage", {"year": 2025, "kind": "단풍"}),
    ("get_bloom_foliage", {"year": 2026, "kind": "벚꽃"}), ("list_regions", {"keyword": "화천"}), ("list_regions", {"keyword": "중구"}),
    ("get_data_status", {}), ("get_metadata", {}),
]
SKIP = {"report_issue"}       # 의견을 실제로 저장하는 Tool


def run_one(root, out):
    """한 쪽 코드로 모든 물음을 돌려 결과를 파일에 적는다(따로 된 프로세스에서)."""
    root = Path(root).resolve()
    sys.path.insert(0, str(root / "server"))
    os.chdir(root / "server")
    import server as S
    res = {"VERSION": S.VERSION, "TOOLS": sorted(S.TOOLS)}
    for tool, args in CASES:
        k = f"{tool} {json.dumps(args, ensure_ascii=False)}"
        f = getattr(S, tool, None)
        try:
            v = f(**args) if f else {"error": "이 Tool이 없음"}
            res[k] = json.loads(json.dumps(v, ensure_ascii=False, default=str))
        except Exception as e:
            res[k] = {"예외": f"{type(e).__name__}: {e}"}
    Path(out).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")


def flat(v, at=""):
    if isinstance(v, dict):
        return {p: x for k, w in v.items() for p, x in flat(w, f"{at} > {k}" if at else str(k)).items()} or {at: "{}"}
    if isinstance(v, list) and v and all(isinstance(w, str) for w in v):     # 글 목록(규칙 문장 등)은 순서가 밀린 것을 바뀐 것으로 세지 않음
        return {f"{at} = {w}": w for w in v}
    if isinstance(v, list):
        return {p: x for i, w in enumerate(v) for p, x in flat(w, f"{at}[{i}]").items()} or {at: "[]"}
    return {at: v}


def weighty(p, x, y):
    """숫자·판정이 달라졌나. 글이면 새 칸·없어진 칸은 빼고, 양쪽에 다 있는 글 속 숫자만 비교한다."""
    if p.endswith("업데이트 확인"):      # Tool 목록·설명이 바뀌면 함께 바뀌는 표시
        return False
    if any(isinstance(v, (int, float)) for v in (x, y)) or (x != GONE and y != GONE and p.split(" > ")[-1] == "판정"):
        return True
    return GONE not in (x, y) and NUM.findall(str(x)) != NUM.findall(str(y))


def bad(v):
    t = json.dumps(v, ensure_ascii=False)
    return "예외" if '"예외"' in t else "오류" if '"error"' in t else None


def main(old, new):
    with tempfile.TemporaryDirectory() as d:
        sys.path.insert(0, str(HERE))
        import small_db
        db = Path(d) / "small.db"
        small_db.build(db)
        got = []
        for i, root in enumerate((old, new)):
            out = Path(d) / f"{i}.json"
            env = {**os.environ, "NOWCAST_DB": str(db), "SERVICE_READ": "0", "SERVICE_LOCAL_DIR": f"{d}/none{i}", "PYTHONPATH": ""}
            p = subprocess.run([sys.executable, __file__, "--one", str(Path(root).resolve()), str(out)], env=env, capture_output=True, text=True)
            if p.returncode:
                print(("옛" if i == 0 else "새") + " 코드가 안 돎:\n" + p.stderr[-3000:])
                return 1 if i else 0
            got.append(json.loads(out.read_text(encoding="utf-8")))
    a, b = got
    missing = set(b["TOOLS"]) - {t for t, _ in CASES} - SKIP
    fails = [f"물음이 하나도 없는 Tool: {', '.join(sorted(missing))} — CASES에 더할 것"] if missing else []
    nums, texts, changed = [], {}, 0
    for k in b:
        if k in ("VERSION", "TOOLS"):
            continue
        if bad(b[k]) == "예외" or (bad(b[k]) and not bad(a.get(k))):
            fails.append(f"{k}: {bad(b[k])} — {json.dumps(b[k], ensure_ascii=False)[:300]}")
        x, y = flat(a.get(k)), flat(b[k])
        diff = [p for p in {**x, **y} if x.get(p, GONE) != y.get(p, GONE)]
        changed += bool(diff)
        for p in diff:
            u, v = x.get(p, GONE), y.get(p, GONE)
            if weighty(p, u, v):
                nums.append(f"- {k} `{p}`: {str(u)[:200]} → {str(v)[:200]}")
            else:
                texts.setdefault((str(u), str(v)), []).append((k, p))
    head = (f"작은 시험 DB 비교({a['VERSION']} → {b['VERSION']}): 물음 {len(CASES)}개 가운데 달라진 것 {changed}개 "
            f"— 숫자·판정 {len(nums)}칸, 글만 {len(texts)}가지, 실패 {len(fails)}개")
    lines = ["- 실패: " + f for f in fails]
    if nums:
        lines += ["\n### 숫자·판정이 달라진 칸", *nums[:200]] + ([f"- … 그 밖 {len(nums) - 200}칸"] if len(nums) > 200 else [])
    if texts:
        lines.append("\n### 글만 달라진 칸(같은 것은 한 번만)")
        for (u, v), at in sorted(texts.items(), key=lambda t: -len(t[1])):
            lines.append(f"- {len(at)}곳, 예: {at[0][0].split(' ')[0]} `{at[0][1]}`: {u[:200]} → {v[:200]}")
    text = "\n".join([head, *lines])
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("## " + text[:900_000] + "\n")
    return 1 if fails else 0


if __name__ == "__main__":
    if sys.argv[1] == "--one":
        run_one(*sys.argv[2:4])
    else:
        sys.exit(main(*sys.argv[1:3]))
