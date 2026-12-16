"""운영 12-15: 이용 기록의 성공·실패 판정 시험(자료 DB 없이 — PR마다 기본 검사에서 돎).

도구 결과는 JSON-RPC 안의 문자열이라 따옴표가 \\"로 바뀐다. 예전 판정은 그래서 {"error": …} 결과를
성공으로 셌다. server_http.error_reason이 결과 첫 칸이 error인 것만 실패로 알아보는지 본다.
"""
import json
import re
import sys
from pathlib import Path

src = (Path(__file__).resolve().parent.parent / "server" / "server_http.py").read_text(encoding="utf-8")
ns = {"re": re, "json": json}
exec(src[src.index("_ESC = "):src.index("PORT = int")], ns)  # server_http 전체는 서버 의존이 많아 판정 부분만
E = ns["error_reason"]

fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def body(obj, rpc_ascii=False, sse=False, cut=None):
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    rpc = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": text}], "isError": False}}
    b = json.dumps(rpc, ensure_ascii=rpc_ascii).encode()
    if sse:
        b = b"event: message\r\ndata: " + b
    return b[:cut] if cut else b


r = E(body({"error": "결과가 너무 길다(39,377자)", "결과 길이(자)": 39377}))
check(r.startswith("오류 결과: 결과가 너무 길다"), f"길이 초과를 못 알아봄: {r!r}")
check(E(body({"error": "결과가 너무 길다"}, rpc_ascii=True)).startswith("오류 결과: 결과가"), "\\u 이스케이프 응답을 못 알아봄")
check('"경주"' in E(body({"error": '지역 "경주"를 못 찾음\n다시'}, sse=True)), "SSE·따옴표·줄바꿈 결과를 못 알아봄")
check(len(E(body({"error": "가" * 300}, cut=200))) <= 40, "잘린 응답에서 이유가 너무 김")
check(E(body({"값의 성격": "x", "주별": [{"error": "y"}]})) == "", "안쪽 error를 실패로 셈")
check(E(body({"요약": "error"})) == "", "값 'error'를 실패로 셈")
check(E(b"") == "" and E(b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}') == "", "결과 없는 응답을 실패로 셈")

if fails:
    print("실패:")
    for m in fails:
        print(" -", m)
    sys.exit(1)
print("오류 결과 판정 시험 통과")
