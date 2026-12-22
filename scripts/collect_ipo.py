"""공모주(IPO) 수집: DART 공시 원문 → site/data/ipo.json, ipo_history.json

- 청약 일정·희망밴드·주관사: 증권신고서(지분증권)와 정정신고서
- 확정공모가·공모금액·기관경쟁률·확약 신청 비율: [발행조건확정] 증권신고서
- 일반청약 경쟁률·상장 예정일: 증권발행실적보고서 (청약 마감 뒤 2~4영업일에 제출)
- 상장 후 시초가·종가·현재가는 여기서 받지 않고 KRX 자료(collect_krx.py)를 화면에서 합친다.
원문은 한 번만 읽는다. 읽은 값은 state/ipo_filings.json에 공시 한 건당 한 줄로 쌓고, 목록은 매번 그 기록에서 다시 만든다.
"""
import datetime as dt
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(__file__))
import collect_dart as c
import dart_document as doc
import ipo_document as parse
from status import mark

OUT = os.path.join(c.DATA, "ipo.json")
HIST = os.path.join(c.DATA, "ipo_history.json")
STATE = os.path.join(os.path.dirname(__file__), "..", "state", "ipo_filings.json")
SOURCE = "DART 증권신고서(지분증권)·증권발행실적보고서"
KST = dt.timezone(dt.timedelta(hours=9))
FIRST_WINDOW = 150      # 기록이 없을 때 처음 읽는 기간(일)
WORKERS = 4             # 동시에 읽는 회사 수
OVERLAP = 7             # 매번 겹쳐 읽는 기간(일). 실패한 원문을 다시 시도하는 기간이기도 하다
LIMITS = dict(subscriptions=30, forecasts=20, listings=20)


def kind_of(report_nm):
    name = re.sub(r"\s", "", report_nm or "")
    if "철회신고서" in name:
        return "withdraw"
    if "증권발행실적보고서" in name and "합병" not in name:
        return "report"
    if "증권신고서(지분증권)" in name:
        return "final" if "발행조건확정" in name else "amend" if "정정" in name else "new"
    return None


def tidy_name(corp_name):
    """화면 이름. 스팩은 상장 전 '○○기업인수목적'으로 나오므로 '○○스팩'으로 맞춘다."""
    return re.sub(r"기업인수목적", "스팩", doc.strip_corp(corp_name)).strip()


def is_reit(name):
    return "리츠" in name or "REIT" in name.upper() or "부동산투자회사" in name


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(temp, path)


def known_ipo(filings, corp_code, before):
    """같은 회사의 앞선 신고서에서 IPO인지 이미 판정했으면 그 값, 처음 보는 회사면 None."""
    judged = [f for no, f in sorted(filings.items()) if f["corp_code"] == corp_code and no < before and f["kind"] in ("new", "amend", "final")]
    return judged[-1]["ipo"] if judged else None


def read_filing(row, kind, filings, now, fetch):
    """공시 한 건을 기록 한 줄로. 원문을 받지 못하면 예외를 내서 다음 수집 때 다시 읽게 한다."""
    no = row["rcept_no"]
    out = dict(corp_code=row["corp_code"], corp_name=row["corp_name"], kind=kind, report_nm=row["report_nm"].strip(),
               rcept_dt=c.ymd(row["rcept_dt"]), ipo=False)
    before = known_ipo(filings, row["corp_code"], no)
    if kind == "withdraw":
        return dict(out, ipo=bool(before))
    if "첨부정정" in row["report_nm"]:      # 첨부 서류만 바꾼 공시. DART가 본문 원문을 주지 않는다
        return dict(out, ipo=bool(before), seen_at=out["rcept_dt"], values={})
    if before is not True and (kind != "new" or is_reit(row["corp_name"])):
        # IPO가 아닌 회사의 정정·실적보고서는 읽지 않는다. 앞선 신고서가 수집 기간 밖이면 정정·확정본은 직접 판정한다.
        if kind == "report" or before is False or is_reit(row["corp_name"]):
            return out
    soup = fetch(no)
    if soup is None:
        raise RuntimeError("원문 없음")
    tables, text = parse.tables_of(soup), doc.clean(soup.get_text(" "))
    ipo = parse.is_ipo(text) or (before is True and kind != "new")
    if not ipo:
        return out
    values = (parse.result if kind == "report" else parse.confirmation if kind == "final" else parse.registration)(tables, text)
    # 막 나온 공시는 읽은 시각, 지난 공시를 나중에 채운 경우는 접수일을 '처음 확인된 날'로 둔다
    fresh = (now.date() - dt.date.fromisoformat(out["rcept_dt"])).days <= 3
    seen = now.isoformat(timespec="seconds") if fresh else out["rcept_dt"]
    return dict(out, ipo=True, seen_at=seen, values={k: v for k, v in values.items() if v is not None})


def issues(filings, latest=None):
    """기록을 공모 건별로 묶는다. 철회하거나 상장까지 끝난 뒤 새 신고서를 내면 다른 건으로 본다."""
    latest = latest or {}
    out, open_ = [], {}
    for no, f in sorted(filings.items()):
        if not f["ipo"]:
            continue
        corp = f["corp_code"]
        cur = open_.get(corp)
        if f["kind"] == "withdraw":
            if cur:
                cur["withdrawn"] = f["rcept_dt"]
            continue
        if cur is None or (f["kind"] == "new" and (cur.get("withdrawn") or cur.get("reported"))):
            cur = open_[corp] = dict(corp_code=corp)
            out.append(cur)
        cur.update(f.get("values") or {})
        cur.update(rcept_no=no, corp_name=latest.get(corp, {}).get("corp_name") or f["corp_name"])
        stock = latest.get(corp, {}).get("stock_code") or f.get("stock_code")
        if stock:
            cur["stock_code"] = stock
        if f["kind"] == "final":
            cur.update(final_seen=f["seen_at"], final_no=no)
        if f["kind"] == "report":
            cur["reported"] = f["rcept_dt"]
    for x in out:
        x["name"] = tidy_name(x["corp_name"])
        x["spac"] = "스팩" in x["name"]
    return [x for x in out if not x.get("withdrawn") and not is_reit(x["name"])]


def build(rows):
    """공모 건 목록 → 화면이 쓰는 청약 일정·수요예측 결과·신규상장 목록(최신순)."""
    base = lambda x: dict(name=x["name"], spac=x["spac"], corp_code=x["corp_code"], stock_code=x.get("stock_code"))
    get = lambda x, *keys: {k: x.get(k) for k in keys}
    subs = [dict(base(x), **get(x, "start", "end", "final_price", "band_low", "band_high", "retail_ratio"),
                 underwriters=x.get("underwriters") or "", rcept_no=x["rcept_no"]) for x in rows if x.get("start") and x.get("end")]
    fcs = [dict(base(x), date=x.get("forecast_start") or x["final_seen"][:10],
                **get(x, "band_low", "band_high", "final_price", "inst_ratio", "lockup_pct"),
                amount_mil=x["amount"] / 1e6 if x.get("amount") else None, underwriters=x.get("underwriters") or "",
                rcept_no=x["final_no"], seen_at=x["final_seen"]) for x in rows if x.get("final_seen") and x.get("final_price")]
    lst = [dict(base(x), date=x["list_date"], offer=x.get("final_price")) for x in rows if x.get("list_date")]
    subs.sort(key=lambda x: x["start"], reverse=True)
    fcs.sort(key=lambda x: x["date"], reverse=True)
    lst.sort(key=lambda x: x["date"], reverse=True)
    return dict(subscriptions=subs, forecasts=fcs, listings=lst)


def recent(lists):
    """화면에 보일 최근 목록. 신규상장 표에 나오는 종목의 수요예측 결과는 오래됐어도 함께 남긴다."""
    out = {k: v[:LIMITS[k]] for k, v in lists.items()}
    listed = {x["corp_code"] for x in out["listings"]}
    out["forecasts"] += [x for x in lists["forecasts"][LIMITS["forecasts"]:] if x["corp_code"] in listed]
    return out


def read_company(rows, known, now, fetch):
    """한 회사의 새 공시를 접수 순서대로 읽는다. (새 기록, 읽지 못한 건수)"""
    known, added, failed = dict(known), {}, 0
    for r in rows:
        no = r["rcept_no"]
        try:
            row = read_filing(r, kind_of(r["report_nm"]), known, now, fetch)
        except Exception as e:
            failed += 1
            print("원문 읽기 실패", no, type(e).__name__, flush=True)
            continue
        if row["ipo"] or row["kind"] in ("new", "amend", "final"):   # 다른 회사의 실적보고서까지 쌓지 않는다
            known[no] = added[no] = row
    return added, failed


def collect(filings, start, end, now, fetch=None):
    """새 공시를 읽어 filings에 더하고 읽지 못한 건수를 돌려준다. DART 응답이 느려 회사별로 나눠 동시에 읽는다."""
    fetch = fetch or (lambda no: doc.fetch_text(c.KEY, no))
    found = c.listing(start, end, "C", lambda r: kind_of(r["report_nm"]) is not None)
    latest, todo, failed = {}, {}, 0
    for r in sorted(found, key=lambda r: r["rcept_no"]):
        latest[r["corp_code"]] = dict(corp_name=r["corp_name"], stock_code=(r.get("stock_code") or "").strip() or None)
        if r["rcept_no"] not in filings:
            todo.setdefault(r["corp_code"], []).append(r)
    own = {}
    for no, f in filings.items():
        own.setdefault(f["corp_code"], {})[no] = f
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        jobs = [pool.submit(read_company, rows, own.get(corp, {}), now, fetch) for corp, rows in todo.items()]
        for job in as_completed(jobs):
            added, bad = job.result()
            failed += bad
            filings.update(added)
            if added:
                save_json(STATE, dict(filings=filings))     # 중간에 끊겨도 읽은 만큼은 남긴다
    # 상장하면 이름과 종목코드가 바뀌므로 기록에도 최신 값을 남긴다
    for f in filings.values():
        new = latest.get(f["corp_code"])
        if new:
            f["corp_name"] = new["corp_name"]
            if new["stock_code"]:
                f["stock_code"] = new["stock_code"]
    return failed


def main(start=None):
    if not c.KEY:
        raise RuntimeError("DART_API_KEY 없음")
    now = dt.datetime.now(KST)
    filings = load_json(STATE, {}).get("filings", {})
    if start is None:
        last = max((f["rcept_dt"] for f in filings.values()), default=None)
        start = dt.date.fromisoformat(last) - dt.timedelta(days=OVERLAP) if last else now.date() - dt.timedelta(days=FIRST_WINDOW)
    failed = collect(filings, start, now.date(), now)
    lists = build(issues(filings))
    if not all(lists.values()):
        raise RuntimeError("비어 있는 목록이 있어 기존 파일을 유지합니다")
    save_json(STATE, dict(filings=filings))
    stamp = now.isoformat(timespec="seconds")
    out = recent(lists)
    out.update(updated=stamp, source=SOURCE, scope="리츠 제외, 스팩 포함",
               lists={k: dict(ok=not failed, last_success=stamp, count=len(out[k])) for k in lists})
    save_json(OUT, out)
    save_json(HIST, {k: {x["name"]: x for x in reversed(lists[k])} for k in ("forecasts", "listings")})
    print(" · ".join(f"{k} {len(v)}" for k, v in lists.items()), f"읽지 못한 원문 {failed}")
    return not failed


if __name__ == "__main__":
    since = os.environ.get("IPO_HISTORY_FROM")
    try:
        ok = main(dt.date.fromisoformat(since + "-01") if since else None)
        mark("ipo", ok)
    except BaseException as e:
        mark("ipo", False)
        raise SystemExit(f"ipo 수집 실패 ({type(e).__name__})") from None
