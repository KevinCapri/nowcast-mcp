"""KOSIS 공유서비스 OpenAPI로 지역 기초 자료를 받아 DB에 넣는다(환경변수 KOSIS_KEY).

받는 표:
- life_pop     생활인구           orgId 101, DT_1YL12001E (월, 107개 감소·관심지역, T001 계)
- reg_pop      주민등록인구       orgId 101, DT_1B040A3   (월, T20 총인구수)
- foreigners   등록외국인         orgId 111, DT_1B040A11  (연, 성별 '계'·체류자격 '총계')
- commute      타지역 통근        orgId 101, DT_1ES3A11S  (반기, T10 취업자·T30 거주지외 통근)
- migration    전입·전출          orgId 101, DT_1B26001_A01 (월, T10 총전입·T20 총전출)

KOSIS는 한 번에 4만 셀까지라 기간을 1년씩 나눠 부름.
지역 코드·이름은 표마다 다름(2026-11-14 시험): 생활인구·주민등록·전입전출 5자리, 통근 4자리,
등록외국인은 KOSIS 자체 코드(AC149), 생활인구는 개편 전 이름 →
지역 연결표는 이름이 아니라 코드와 개편 이력으로 따로 만든다.

생활인구는 KOSIS 표에 비어 있는 지역·달만 행정안전부 공표 엑셀 값(server/lifepop_fill.csv)으로 채운다. 2026년 7–9월은
행정구역 개편으로 이름이 바뀐 18곳(전남광주통합특별시 17곳·인천 제물포구)이 KOSIS 표에 없었다(2026-12-30 확인).
KOSIS에 들어온 값이 있으면 언제나 그 값을 쓴다.

쓰는 법: KOSIS_KEY=... python pipeline/load_kosis.py [표 이름 ...]
"""
import datetime as dt
import sys
import time
from pathlib import Path

import pandas as pd
import requests

from build_region_map import from_old
from common import connect, get, key

FILL = Path(__file__).resolve().parent.parent / "server" / "lifepop_fill.csv"
FILLED = "계(행정안전부 엑셀)"        # 채운 줄의 ITM_NM. update.lifepop_waiting과 server/lifepop.py가 이 이름으로 알아봄

URL = "https://kosis.kr/openapi/Param/statisticsParameterData.do"

TABLES = {
    "life_pop":   dict(orgId="101", tblId="DT_1YL12001E", itmId="T001", objL1="ALL", objL2="ALL", prdSe="M", start=2024),
    "reg_pop":    dict(orgId="101", tblId="DT_1B040A3", itmId="T20", objL1="ALL", prdSe="M", start=2019),
    # 등록외국인: objL2 성별 '계'(13102870964B.0), objL3 체류자격 '총계'(AAA0000) — 2026-11-14 표 정보로 확인
    "foreigners": dict(orgId="111", tblId="DT_1B040A11", itmId="13103870964T1", objL1="ALL",
                       objL2="13102870964B.0", objL3="AAA0000", prdSe="Y", start=2019),
    # 타지역 통근: 반기 주기 코드는 S, 시점은 YYYY01(상반기)·YYYY02(하반기) — 2026-11-14 확인
    # 분류는 objL1(지역) 하나뿐이라 objL2를 넣으면 오류 21. 지역 코드는 4자리(1101 서울 종로구)라 5자리 체계와 다름
    "commute":    dict(orgId="101", tblId="DT_1ES3A11S", itmId="T10+T30", objL1="ALL", prdSe="S", start=2019),
    "migration":  dict(orgId="101", tblId="DT_1B26001_A01", itmId="T10+T20", objL1="ALL", prdSe="M", start=2019),
}
KEEP = ["PRD_DE", "C1", "C1_NM", "C2", "C2_NM", "C3", "C3_NM", "ITM_ID", "ITM_NM", "UNIT_NM", "DT", "LST_CHN_DE"]


def period(prd, y):
    return {"M": (f"{y}01", f"{y}12"), "Y": (f"{y}", f"{y}"), "S": (f"{y}01", f"{y}02")}[prd]


def fetch(k, spec):
    out = []
    for y in range(spec["start"], dt.date.today().year + 1):
        a, b = period(spec["prdSe"], y)
        p = {k_: v for k_, v in spec.items() if k_ != "start"}
        p.update(method="getList", apiKey=k, format="json", jsonVD="Y", startPrdDe=a, endPrdDe=b)
        r = get(URL, p)
        j = r.json()
        if isinstance(j, dict):     # 오류나 자료 없음은 dict로 옴
            msg = str(j.get("errMsg", j))
            print(spec["tblId"], y, msg)
            if str(j.get("err")) == "30" or "존재하지 않" in msg:   # 아직 공표 전인 해 등 '자료 없음'은 넘어감
                continue
            # 그 밖의 오류(점검·장애·한도)면 멈춤 → 표를 바꿔 쓰지 않아 받아 둔 자료가 남고, 실패 메일이 감(2026-11-27)
            raise SystemExit(f"KOSIS 오류로 멈춤({spec['tblId']} {y}년): {msg}")
        out += j
        time.sleep(1)
    df = pd.DataFrame(out)
    df = df[[c for c in KEEP if c in df]]
    df["DT"] = pd.to_numeric(df["DT"], errors="coerce")
    return df


def places(df):
    """생활인구 표의 코드 → (짧은 시도, 시군구). 옛 이름·새 이름이 섞여도 같은 곳이면 같은 값."""
    return {c: k for k, cs in from_old(df, True).items() for c in cs}


def fill_life_pop(df):
    """KOSIS에 없는 지역·달만 행정안전부 값으로 채운다. 같은 곳이 다른 코드로 들어와 있어도 겹쳐 넣지 않는다."""
    f = pd.read_csv(FILL, dtype={"PRD_DE": str, "C1": str})
    where, mine = places(df), places(f)
    have = {(str(p), where.get(str(c))) for p, c in df.loc[df["DT"].notna(), ["PRD_DE", "C1"]].drop_duplicates().itertuples(index=False)}
    f = f[[(p, mine[c]) not in have for p, c in zip(f["PRD_DE"], f["C1"])]].assign(ITM_ID="T001", ITM_NM=FILLED)
    if len(f):
        print("life_pop: KOSIS에 없어 행정안전부 값으로 채움", len(f), "줄,", f["C1"].nunique(), "곳")
        df = pd.concat([df, f], ignore_index=True)
    return df


def main():
    k = key("KOSIS_KEY")
    names = sys.argv[1:] or list(TABLES)
    con = connect()
    for n in names:
        df = fetch(k, TABLES[n])
        if n == "life_pop" and len(df):
            df = fill_life_pop(df)
        df.to_sql(f"kosis_{n}", con, if_exists="replace", index=False)
        con.commit()
        print(n, len(df), "행", df["PRD_DE"].min() if len(df) else "", "~", df["PRD_DE"].max() if len(df) else "")


if __name__ == "__main__":
    main()
