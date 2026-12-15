"""배포 뒤 큰 입력 길이 재기(운영 12-15, 알림만 — 실패로 막지 않음).

Tool마다 큰 입력으로 실제 서버를 불러 결과 전송 길이를 재고, 한도(size_guard.LIMIT)에 막힌 것과
한도의 90%를 넘는 것을 표로 보인다. 결과 내용은 남기지 않는다. User-Agent에 insight-monitor가 있어
이용 집계에서 빠진다. GitHub Actions에서는 표를 작업 요약(GITHUB_STEP_SUMMARY)에도 쓴다.
"""
import json
import os
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
LIMIT = 20000
try:
    import size_guard  # noqa: E402
    LIMIT = size_guard.LIMIT
except Exception:  # noqa: BLE001 — 서버 의존이 없어도 돎
    pass

URL = os.environ.get("NOWCAST_URL", "https://nowcast-mcp.azurewebsites.net").rstrip("/") + "/mcp"
H = {"Accept": "application/json, text/event-stream", "User-Agent": "insight-monitor length_check"}
C = [
 ("analyze_period", {"sido": "경상북도", "sigungu": "경주시", "period": "2025-10"}),
 ("analyze_period", {"sido": "경상북도", "sigungu": "경주시", "period": "2025 추석"}),
 ("analyze_period", {"sido": "경상북도", "sigungu": "경주시", "period": "2025 단풍철"}),
 ("analyze_period", {"sido": "경상북도", "sigungu": "경주시", "period": "2025.10.1주차"}),
 ("analyze_period", {"sido": "전국", "period": "2025-10"}),
 ("analyze_period", {"sido": "경상북도", "period": "2025-10"}),
 ("get_trend", {"sido": "서울특별시", "sigungu": "종로구", "start": "2023-01", "end": "2025-12"}),
 ("get_trend", {"sido": "서울특별시", "sigungu": "종로구", "start": "2025.01.1주차", "end": "2025.12.4주차"}),
 ("get_trend", {"sido": "전국", "start": "2023-01", "end": "2025-12"}),
 ("compare_past_years", {"sido": "경상북도", "sigungu": "경주시", "period": "2025-10", "years_back": 3}),
 ("compare_past_years", {"sido": "경상북도", "sigungu": "경주시", "period": "2025-10", "years_back": 1}),
 ("compare_past_years", {"sido": "경상북도", "sigungu": "경주시", "period": "2025 단풍철", "years_back": 3}),
 ("compare_past_years", {"sido": "경상북도", "sigungu": "경주시", "period": "2025 추석", "years_back": 3}),
 ("compare_past_years", {"sido": "경상북도", "sigungu": "경주시", "period": "2025-10-03~2025-10-12", "years_back": 3}),
 # 0.8.x 결과 틀: 순위는 10개씩 + 이어서(rank_from) — 큰 입력은 top 10과 이어 부르기로 잼(top 30은 코드가 10으로 잘라 짧게 끝나 거짓 통과)
 ("rank_regions", {"period": "2025-10", "top": 10}),
 ("rank_regions", {"period": "2025-10", "top": 10, "rank_from": 11}),
 ("rank_regions", {"period": "2025.01.1주차~2025.12.4주차", "top": 10}),
 ("rank_regions", {"period": "2025.01.1주차~2025.12.4주차", "top": 10, "rank_from": 21}),
 ("rank_regions", {"period": "2025 추석", "basis": "규모", "top": 10, "rank_from": 11}),
 ("rank_regions", {"period": "2025 추석"}),
 ("find_peak_periods", {"sido": "경상북도", "sigungu": "경주시", "period": "2023-01~2025-12", "top": 10}),
 ("find_peak_periods", {"sido": "경상북도", "sigungu": "경주시", "period": "2023-01~2025-12", "basis": "규모", "top": 10, "rank_from": 11}),
 ("compare_past_years", {"sido": "경상북도", "sigungu": "경주시", "period": "2025-10-06~2025-11-16", "years_back": 3}),
 ("get_events", {"sido": "서울특별시", "sigungu": "강남구", "period": "2025-10"}),
 ("get_events", {"sido": "부산광역시", "sigungu": "해운대구", "period": "2025-07-01~2025-08-31"}),
 ("forecast_period", {"sido": "경상남도", "sigungu": "진주시", "festival_name": "진주남강유등축제"}),
 ("forecast_period", {"sido": "강원특별자치도", "sigungu": "강릉시", "period": "2027 설"}),
 ("get_national_breakdown", {"period": "2025-10", "by": "연령"}),
 ("get_population", {"sido": "강원특별자치도", "sigungu": "강릉시", "year_month": "2023-12", "end_month": "2026-11", "with_estimate": True}),
 ("get_metadata", {}),
 ("get_data_status", {}),
 ("list_regions", {}),
 ("list_regions", {"keyword": "구"}),
 ("compare_regions", {"period": "2025-10", "regions": ["강원특별자치도 강릉시", "강원특별자치도 속초시", "강원특별자치도 양양군", "강원특별자치도 동해시", "강원특별자치도 삼척시", "경상북도 경주시", "부산광역시 해운대구", "전라남도 여수시"]}),
 ("compare_regions", {"period": "2025 추석", "regions": ["경상북도 경주시"], "group": "인근"}),
 ("compare_regions", {"period": "2025.01.1주차~2025.12.4주차", "regions": ["경상북도 경주시"], "group": "비슷한"}),
 ("describe_region", {"sido": "경기도", "sigungu": "수원시 팔달구"}),
 ("describe_region", {"sido": "경상북도", "sigungu": "경주시"}),
 ("check_festival_visitors", {"sido": "강원특별자치도", "sigungu": "화천군", "festival_name": "화천산천어축제"}),
 ("check_festival_visitors", {"sido": "서울특별시", "sigungu": "영등포구"}),
 ("get_bloom_foliage", {"year": 2025, "kind": "단풍"}),
 ("get_bloom_foliage", {"year": 2025, "kind": "벚꽃"}),
]


def main():
    rows = []
    for name, args in C:
        try:
            r = requests.post(URL, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": name, "arguments": args}}, headers=H, timeout=180)
            res = r.json().get("result") or {}
            text = (res.get("content") or [{}])[0].get("text", "")
            n = len(json.dumps(text, ensure_ascii=False))
            try:
                j = json.loads(text)
            except Exception:  # noqa: BLE001
                j = {}
            full = j.get("결과 길이(자)", "") if isinstance(j, dict) else ""
            err = (j.get("error") or "") if isinstance(j, dict) else ""
        except Exception as e:  # noqa: BLE001
            n, full, err = 0, "", f"예외 {type(e).__name__}"
        if full:
            mark = "막힘"
        elif err:
            mark = "오류"
        elif n > LIMIT * 0.9:
            mark = "90% 넘음"
        else:
            mark = ""
        rows.append((name, json.dumps(args, ensure_ascii=False), n, full, mark, err[:60]))
        print(f"{name:24} {n:>7,} {full!s:>7} {mark} {err[:40]}", flush=True)
        time.sleep(1)
    bad = [r for r in rows if r[4]]
    lines = [f"### 큰 입력 길이 재기 — {len(rows)}건 중 알릴 것 {len(bad)}건 (한도 {LIMIT:,}자)", "",
             "| Tool | 입력 | 전송 길이 | 원래 길이 | 표시 | 안내 앞부분 |", "|---|---|---:|---:|---|---|"]
    lines += [f"| {a} | `{b}` | {c:,} | {d} | {e} | {f} |" for a, b, c, d, e, f in (bad or rows)]
    out = os.environ.get("GITHUB_STEP_SUMMARY")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    print("\n".join(lines[:1]))


if __name__ == "__main__":
    main()
