"""0.8.0 지역 이름 풀기 — 코드층 C2(부르는 이름)로 줄임말·옛 이름·띄어쓰기가 다른 이름을 지금 쓰는 (시도, 시군구)로.

service.db에 c1_region·c2_region_name이 있으면 그것을, 없으면 region_map으로 같은 규칙(codes.build_rows)을 만들어 쓴다.
이미 맞는 이름은 건드리지 않는다(결과 그대로). 여러 곳을 가리키는 이름(중구·고성군 등)은 풀지 않고 후보만 준다.
"""
import threading

import analysis
import codes

_cache = {"key": None, "names": None, "known": None}
_lock = threading.Lock()


def _build(db):
    region = None
    try:
        region = db.execute("SELECT region_id, level, sido, sigungu, end_week FROM c1_region").fetchall()
        names = db.execute("SELECT name, region_id FROM c2_region_name").fetchall()
    except Exception:
        region = None
    if not region:
        rows = db.execute("SELECT sido, sigungu, a, b, reg_pop, datalab, life_pop, commute, foreigners, commute_city "
                          "FROM region_map").fetchall()
        reg, nm = codes.build_rows(rows)
        region = [(r[0], r[1], r[3], r[4], r[8]) for r in reg]
        names = [(n, rid) for n, rid, _amb in nm]
    now = {}
    for rid, level, sd, sg, b in region:
        if level != "시군구":
            continue
        if rid not in now or (b or 0) > now[rid][2]:
            now[rid] = (sd, sg, b or 0)
    by_name = {}
    for n, rid in names:
        if rid in now:
            by_name.setdefault(n, set()).add(now[rid][:2])
    return {n: sorted(v) for n, v in by_name.items()}


def names(db):
    key = analysis.latest_week(db)
    if _cache["key"] != key:
        with _lock:
            if _cache["key"] != key:
                _cache.update(names=_build(db), known={analysis.canon(a, b) for a, b in analysis.all_regions(db)},
                              key=key)
    return _cache["names"], _cache["known"]


def cities(db):
    """0.9.0: 일반구가 있는 시의 (시도, 시) 목록."""
    import citywide
    return sorted(citywide.cities(db))


def _city(db, sd, sg):
    """'수원시'·'수원'(시도는 줄임말도 됨) → [(시도, 시)]. 시군구 이름으로 못 풀 때만 부름."""
    if not sg or " " in sg:
        return []
    want = {sg, sg + "시"}
    hit = [c for c in cities(db) if c[1] in want]
    if sd:
        hit = [c for c in hit if c[0] == sd or codes.SIDO_SHORT.get(c[0], "") == sd or codes.SIDO_SHORT.get(c[0], "-") in sd]
    return hit


def _norm(s):
    return " ".join(str(s or "").split())


def resolve(db, sido, sigungu):
    """(시도, 시군구) → ('ok', 시도, 시군구) 그대로 / ('fixed', 시도, 시군구) 풀었음 / ('many', 후보들) / None(못 찾음)."""
    by_name, known = names(db)
    sd, sg = _norm(sido), _norm(sigungu)
    if analysis.canon(sd, sg) in known:
        return ("ok", sido, sigungu)
    cands = [f"{sd} {sg}".strip(), sg, f"{sd}{sg}"]
    if sg and sg[-1] not in "시군구":                 # '화천' → '화천군'·'화천시'·'화천구'
        cands += [f"{sd} {sg}{x}".strip() for x in "군시구"] + [sg + x for x in "군시구"]
    for cand in cands:
        hit = by_name.get(cand)
        if not hit:
            continue
        if len(hit) == 1:
            return ("fixed", *hit[0])
        same_sido = [h for h in hit if sd and (h[0] == sd or sd in codes.SIDO_SHORT.get(h[0], "") or
                                              codes.SIDO_SHORT.get(h[0], "") in sd)]
        if len(same_sido) == 1:
            return ("fixed", *same_sido[0])
        return ("many", hit)
    city = _city(db, sd, sg)
    if len(city) == 1:
        return ("ok", sido, sigungu) if city[0] == (sido, sigungu) else ("fixed", *city[0])
    return None


def fix_args(db, name, args):
    """Tool 입력의 sido·sigungu(compare_regions는 regions)를 풀어 고친 입력과 안내를 돌려준다. 고칠 것이 없으면 (args, None)."""
    notes = []
    out = dict(args)
    if out.get("sigungu") and out.get("sido") not in (None, "", "전국"):
        r = resolve(db, out["sido"], out["sigungu"])
        if r and r[0] == "fixed":
            notes.append(f"'{out['sido']} {out['sigungu']}' → '{r[1]} {r[2]}'")
            out["sido"], out["sigungu"] = r[1], r[2]
    if name == "compare_regions" and isinstance(out.get("regions"), list):
        new = []
        for x in out["regions"]:
            sd, _, sg = _norm(x).partition(" ")
            r = resolve(db, sd, sg) if sg else None
            if not sg:                                      # '강릉시'처럼 시군구만
                bn = names(db)[0]
                hit = bn.get(sd) or (bn.get(sd + "군") or bn.get(sd + "시") or bn.get(sd + "구") or []
                                     if sd[-1:] not in "시군구" else [])
                hit = hit or _city(db, "", sd)
                r = ("fixed", *hit[0]) if len(hit) == 1 else None
            if r and r[0] == "fixed":
                notes.append(f"'{x}' → '{r[1]} {r[2]}'")
                new.append(f"{r[1]} {r[2]}")
            else:
                new.append(x)
        out["regions"] = new
    return (out, notes) if notes else (args, None)
