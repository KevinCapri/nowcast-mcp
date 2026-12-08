"""0.7.6 마트 읽기 창구 시험(자료 DB 없이 임시 파일로).

① service.db가 없으면 MISS(부른 쪽이 지금처럼 계산) ② 지문이 지금 코드와 다르면 안 씀 ③ 같으면 씀
④ 이름 글자가 저장된 줄과 다르면 MISS ⑤ 파일을 바꿔 끼우면 새 파일을 읽음 ⑥ SERVICE_READ=0이면 안 씀"""
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

d = Path(tempfile.mkdtemp())
os.environ["SERVICE_LOCAL_DIR"] = str(d)
os.environ.pop("SERVICE_READ", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import mart  # noqa: E402
import servicedb  # noqa: E402

fails = []


def check(c, m):
    if not c:
        fails.append(m)


def make(path, fp, prof):
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE build_info(k, v)")
    c.execute("INSERT INTO build_info VALUES('지문', ?)", (json.dumps(fp),))
    c.execute("CREATE TABLE region_code(sido, sigungu, a, b, code)")
    c.execute("INSERT INTO region_code VALUES('강원특별자치도', '화천군', NULL, NULL, '51790')")
    c.execute("CREATE TABLE m9_profile(code, sido, sigungu, v)")
    c.execute("INSERT INTO m9_profile VALUES('51790', '강원특별자치도', '화천군', ?)", (json.dumps(prof, ensure_ascii=False),))
    c.commit()
    c.close()


check(mart.profile("강원특별자치도", "화천군") is mart.MISS, "① 파일 없을 때 MISS")
make(mart.LOCAL, "다른지문", {"a": 1})
check(mart.ident() is None and mart.profile("강원특별자치도", "화천군") is mart.MISS, "② 지문 다르면 안 씀")
tmp = d / "new.db"
make(tmp, servicedb.fingerprint(), {"a": 2})
os.replace(tmp, mart.LOCAL)
check(mart.profile("강원특별자치도", "화천군") == {"a": 2}, "③·⑤ 지문 같으면 새 파일을 씀")
check(mart.profile("강원도", "화천군") is mart.MISS, "④ 이름 글자 다르면 MISS")
tmp = d / "new2.db"
make(tmp, servicedb.fingerprint(), {"a": 3})
os.replace(tmp, mart.LOCAL)
check(mart.profile("강원특별자치도", "화천군") == {"a": 3}, "⑤ 바꿔 끼운 새 파일")
os.environ["SERVICE_READ"] = "0"
check(mart.ident() is None and mart.profile("강원특별자치도", "화천군") is mart.MISS, "⑥ SERVICE_READ=0")
check(mart.live_for("x") == "x", "live_for는 서버 DB가 아니면 그대로")

if fails:
    print("실패:", fails)
    sys.exit(1)
print("마트 읽기 창구 시험 통과")
