"""'받는 중' 표시 파일 시험: 둘째 실행은 건너뛰고(코드 5), 끝나면 지우고, 오래된 표시는 치운다.
박동 표지(hb)가 있는 표시는 30분, 없는 옛 모양은 3시간 기준. 남의 표시는 지우지 않는다."""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["NOWCAST_DB"] = str(Path(tempfile.mkdtemp()) / "t.db")
sys.path.insert(0, str(ROOT / "pipeline"))
import update as U  # noqa: E402

U.DATA.mkdir(parents=True, exist_ok=True)
fails = []
assert U.acquire() is True
if U.acquire() is not False:
    fails.append("이미 받는 중인데 또 잡힘")
ran = []
U._main = lambda: ran.append(1) or 0
if U.main() != U.SKIPPED or ran:
    fails.append("다른 받기가 도는 중인데 건너뛰지 않음")
U.RUNNING.unlink()
U.main()
if ran != [1] or U.RUNNING.exists():
    fails.append("끝난 뒤 표시가 안 지워짐")
U.RUNNING.write_text("other 1 x hb\n")                  # 박동 표지 있는 표시: 30분 넘으면 치움
old = time.time() - U.STALE - 60
os.utime(U.RUNNING, (old, old))
if U.acquire() is not True:
    fails.append("오래된 표시를 안 치움")
U.RUNNING.unlink()
U.RUNNING.write_text("other 1 x\n")                     # 옛 모양(박동 없음): 30분 넘어도 3시간 전엔 안 치움
os.utime(U.RUNNING, (old, old))
if U.acquire() is not False:
    fails.append("박동 없는 옛 표시를 3시간 전에 치움")
old2 = time.time() - U.STALE_OLD - 60
os.utime(U.RUNNING, (old2, old2))
if U.acquire() is not True:
    fails.append("3시간 넘은 옛 표시를 안 치움")
U.RUNNING.write_text("other 2 y hb\n")                  # 남의 표시는 release가 지우지 않음
U.release()
if not U.RUNNING.exists():
    fails.append("남의 표시를 지움")
if fails:
    print("실패:", *fails, sep="\n- ")
    sys.exit(1)
print("받는 중 표시 시험 통과")
