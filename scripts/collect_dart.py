"""DART에서 메자닌·유상증자 거래를 '거래 단위'로 모아 site/data/deals.json, investors.json, monthly.json을 만든다.

거래 단위 기록 원칙
- 공시 원문 제목(report_nm)과 사이트 상품 분류(group/product)를 따로 저장한다.
  예: '주요사항보고서(유상증자결정)'으로 나온 제3자배정 RCPS → group=메자닌, product=RCPS. 유상증자 합계에는 들어가지 않는다.
- 같은 회사·종류·회차의 정정공시는 한 거래로 묶고, 바뀐 값(금액·전환가·납입일·만기)을 changes에 남긴다.
- 상태: 결정 → 납입 예정 → 납입 미확인(예정일 경과) → 납입 확인(실적) / 철회.
  사모 메자닌은 납입 완료 공시가 따로 없어, 증권발행실적보고서·권리행사 공시·수동 확인(state/paid_confirm.json)이 있어야 '확인'으로 본다.
- 매 수집마다 기존 원장(deals.json 전체)을 먼저 합친 뒤 철회·가격 조정·납입 확인을 연결한다 (오래된 회차의 리픽싱도 붙도록).
- 범위: 상장사만(유가·코스닥·코넥스). 제3자배정 보통주 유상증자는 제외. 소액공모는 표시만 하고 포함.

사용
  python scripts/collect_dart.py                      # 최근 60일 갱신 (기존 deals.json과 합침)
  BACKFILL_MONTHS=36 python scripts/collect_dart.py   # 과거 백필
환경변수 DART_API_KEY 필요.
"""
import datetime as dt, json, os, re, sys, time, traceback
from functools import lru_cache
import requests
import dart_document as doc
import lifecycle as lc
import institutions
import pit
from aggregate import monthly, briefs, ipo_all, KST
from status import mark

KEY = os.environ.get("DART_API_KEY")
BASE = "https://opendart.fss.or.kr/api"
DATA = os.path.join(os.path.dirname(__file__), "..", "site", "data")
MONTHS = int(os.environ.get("BACKFILL_MONTHS", "0"))
DAYS = int(os.environ.get("MEZZ_DAYS", "60"))
DOCS = os.environ.get("FETCH_DOCS", "1") == "1"
CALL_V = 2
REFIX_V = 3   # 가격 조정 공시 파서 버전: 1은 '전환가능주식수' 칸을, 2는 '적용일' 날짜를 전환가로 읽은 오류가 있어 다시 붙인다
LOOKBACK = int(os.environ.get("DETAIL_LOOKBACK_DAYS", "1095"))

# 보고서명 키워드 -> (원래 종류, 상세 API, 가격 필드 후보). 필드 이름은 DART 개발가이드 기준(실응답 재확인 필요)
KINDS = {
    "전환사채권발행결정": ("CB", "cvbdIsDecsn", ["cv_prc"]),
    "신주인수권부사채권발행결정": ("BW", "bdwtIsDecsn", ["ex_prc", "ex_prc_dmth"]),
    "교환사채권발행결정": ("EB", "exbdIsDecsn", ["ex_prc", "exprc"]),
    "유상증자결정": ("유상증자", "piicDecsn", []),
}
REFIX_KEYS = ["act_mktprc_cvprc_lwtrsprc", "act_mktprc_exprc_lwtrsprc"]
CONV_START_KEYS = ["cvrqpd_bgd", "expd_bgd", "exrqpd_bgd"]
CONV_END_KEYS = ["cvrqpd_edd", "expd_edd", "exrqpd_edd"]
FUND_FIELDS = ["fdpp_fclt", "fdpp_bsninh", "fdpp_op", "fdpp_dtrp", "fdpp_ocsa", "fdpp_etc"]
LISTED = {"Y": "유가", "K": "코스닥", "N": "코넥스"}  # E(기타법인, 비상장)는 제외
TRACK = ["amount", "conv_price", "pay_date", "maturity", "refix_floor", "new_shares"]
LABEL = {"amount": "금액", "conv_price": "전환·행사가", "pay_date": "납입일", "maturity": "만기",
         "refix_floor": "리픽싱 하한", "new_shares": "신주 수"}


def get(path, **params):
    """DART 호출. 응답 지연·연결 끊김은 잠깐 쉬었다가 다시 시도한다(긴 백필이 한 번의 지연으로 통째로 실패하지 않게)."""
    params["crtfc_key"] = KEY
    r = None
    for i in range(6):
        try:
            r = requests.get(f"{BASE}/{path}.json", params=params, timeout=60)
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            wait = min(10 * 2 ** i, 120)
            print(f"DART {path} 응답 없음({type(e).__name__}), {wait}초 후 재시도 {i + 1}/6", flush=True)
            time.sleep(wait); continue
        except requests.RequestException:
            raise RuntimeError("DART 요청 실패") from None
        if r.ok:
            j = r.json()
            if j.get("status") in ("000", "013"):
                return j
            if j.get("status") == "020":
                time.sleep(5); continue
            raise RuntimeError("DART API 응답 오류")
        time.sleep(5)
    if r is not None and r.ok:
        raise RuntimeError(f"{path}: DART 요청 한도 초과")
    if r is None:
        raise RuntimeError(f"{path}: DART가 6번 연속 응답하지 않음")
    raise RuntimeError(f"DART HTTP {r.status_code}")


def num(v):
    try:
        return float(str(v).replace(",", "")) if v not in (None, "", "-") else None
    except ValueError:
        return None


def first_val(d, keys):
    return next((d[k] for k in keys if d.get(k) not in (None, "", "-")), None)


def first_num(d, keys):
    return next((num(d.get(k)) for k in keys if num(d.get(k))), None)


def iso_date(v):
    m = re.search(r"(\d{4})\D{0,3}(\d{1,2})\D{0,3}(\d{1,2})", str(v or ""))
    return f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}" if m else None


def ymd(s):
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def windows(start, end, size=89):
    cur = start
    while cur <= end:
        nxt = min(cur + dt.timedelta(days=size), end)
        yield cur, nxt
        cur = nxt + dt.timedelta(days=1)


def listing(start, end, ty, match):
    out = []
    for a, b in windows(start, end):
        page = 1
        while True:
            j = get("list", bgn_de=a.strftime("%Y%m%d"), end_de=b.strftime("%Y%m%d"), pblntf_ty=ty, page_no=page, page_count=100)
            out += [dict(r, _win=(a, b)) for r in j.get("list", []) if match(r)]
            if page >= int(j.get("total_page", 1)):
                break
            page += 1
            time.sleep(0.15)
    return out


def listing_corp(corp, start, end, ty, match):
    """회사 하나의 공시 목록. corp_code를 주면 기간 제한(3개월)이 없어 오래된 구간도 몇 쪽이면 된다."""
    out, page = [], 1
    while True:
        j = get("list", corp_code=corp, bgn_de=start.strftime("%Y%m%d"), end_de=end.strftime("%Y%m%d"),
                pblntf_ty=ty, page_no=page, page_count=100)
        out += [r for r in j.get("list", []) if match(r)]
        if page >= int(j.get("total_page", 1)):
            return out
        page += 1
        time.sleep(0.15)


def is_target(r):
    """상장사의 메자닌·유상증자 결정 공시인지 (비상장 E, 자회사 공시, 철회 공시는 제외)."""
    return bool(kind_of(r["report_nm"])) and r.get("corp_cls") in LISTED


def kind_of(report_nm):
    name = report_nm.replace(" ", "")
    if "종속회사" in name or "철회" in name:
        return None
    return next((k for k in KINDS if k in name), None)


def rights_product(method, pref):
    m = (method or "").replace(" ", "")
    if "제3자" in m:
        return "제3자-우선주" if pref else None  # 보통주 제3자배정은 제외
    if "주주배정후" in m or "실권주" in m:
        return "주주배정후 실권주 일반공모"
    if "주주배정" in m:
        return "주주배정"
    if "일반공모" in m:
        return "일반공모"
    return None


def version_record(r, d, kind, price_keys):
    rights = kind == "유상증자"
    return dict(
        rcept_no=r["rcept_no"], rcept_dt=ymd(r["rcept_dt"]), report_nm=r["report_nm"].strip(),
        amount=(sum(num(d.get(k)) or 0 for k in FUND_FIELDS) or None) if rights else num(d.get("bd_fta")),
        conv_price=None if rights else first_num(d, price_keys),
        coupon=num(d.get("bd_intr_ex")), ytm=num(d.get("bd_intr_sf")),
        maturity=None if rights else iso_date(d.get("bd_mtd")),
        refix_floor=None if rights else first_num(d, REFIX_KEYS),
        conv_start=None if rights else iso_date(first_val(d, CONV_START_KEYS)),
        conv_end=None if rights else iso_date(first_val(d, CONV_END_KEYS)),
        pay_date=iso_date(d.get("pymd")),
        decided=iso_date(d.get("bddd")),   # 이사회결의일(결정일). 정정본에도 최초 결정일이 남는다
        method=(d.get("ic_mthn") if rights else d.get("bdis_mthn")) or None,
        series=(d.get("ic_mthn") if rights else d.get("bd_tm")) or None,
        new_shares=(((num(d.get("nstk_ostk_cnt")) or 0) + (num(d.get("nstk_estk_cnt")) or 0)) or None) if rights else None,
        pref_shares=num(d.get("nstk_estk_cnt")) if rights else None,
    )


def assign_versions(filings, detail, series_of=None):
    """각 공시를 상세 API 행에 연결한다.

    DART 상세 API(cvbdIsDecsn 등)는 회차마다 '최신 정정본' 한 행만 돌려주고(접수번호도 최신본 것),
    날짜 검색은 최초 공시일 기준이다. 그래서 최초 공시와 중간 정정공시는 접수번호로 바로 짝이 안 맞는다.
    규칙: ① 접수번호가 같으면 그 행 ② 같은 회사·종류에서 접수번호가 이 공시 이후인 행(=그 뒤의 최신본)만 후보
    ③ 후보가 하나면 그 행 ④ 여럿이면 원문의 회차로 고른다 ⑤ 그래도 모르면 가장 가까운 행에 붙이고 '추정' 표시.
    반환: 접수번호 -> (상세 행 접수번호 또는 None, 추정 여부)"""
    rows, own = {}, {r["rcept_no"]: r for r in filings}
    for rno, d in detail.items():
        f = own.get(rno, {})
        kind = d.get("_kind") or (KINDS[kind_of(f["report_nm"])][0] if f else None)
        rows.setdefault((d.get("corp_code") or f.get("corp_code"), kind), []).append(dict(d, rcept_no=rno))
    for v in rows.values():
        v.sort(key=lambda d: d["rcept_no"])
    out = {}
    for r in filings:
        kind = KINDS[kind_of(r["report_nm"])][0]
        if r["rcept_no"] in detail:
            out[r["rcept_no"]] = (r["rcept_no"], False); continue
        cands = [d for d in rows.get((r["corp_code"], kind), []) if d["rcept_no"] > r["rcept_no"]]
        cands = [v for v in cands if v["rcept_no"] not in own or "정정" in own[v["rcept_no"]]["report_nm"]]
        if "정정" not in r["report_nm"]:
            same_day = [v for v in cands if iso_date(v.get("bddd")) == ymd(r["rcept_dt"])]
            if same_day:
                cands = same_day
        if len(cands) > 1 and series_of and kind != "유상증자":
            s = series_of(r["rcept_no"])
            hit = [d for d in cands if s and lc.series_no(d.get("bd_tm")) == s]
            if len(hit) == 1:
                cands = hit
        if not cands:
            out[r["rcept_no"]] = (None, False)
        else:
            out[r["rcept_no"]] = (cands[0]["rcept_no"], len(cands) > 1)
    return out


def build_deals(filings, detail, series_of=None, old=None):
    """공시(정정 포함)를 거래 단위로 묶는다. filings: list.json 행, detail: 접수번호 → 상세 API 행(회차별 최신본)."""
    deals = {}
    # 기존 링크를 보존하되 같은 회사·방식의 별도 최초 공시는 분리한다.
    receipts, groups = {}, {}
    for key, prev in (old or {}).items():
        base = prev.get("identity_base", key)
        originals = [f for f in prev["filings"] if f["type"] == "최초 결정"]
        anchor = originals[-1] if originals else None
        groups.setdefault(base, {})[key] = (anchor["rcept_no"] if anchor else None,
                                              anchor["rcept_dt"] if anchor else prev.get("decided_dt"))
        for f in prev["filings"]:
            if f["type"] not in EXTRA_FILINGS and (not anchor or f["rcept_no"] >= anchor["rcept_no"]):
                receipts[f["rcept_no"]] = key
    link = assign_versions(filings, detail, series_of)
    for r in sorted(filings, key=lambda x: x["rcept_no"]):
        kind, api, price_keys = KINDS[kind_of(r["report_nm"])]
        target, guess = link.get(r["rcept_no"], (None, False))
        if not target and "첨부" in r["report_nm"]:
            continue   # 첨부서류만 고친 정정인데 연결할 회차가 없으면 거래로 만들지 않는다
        drow = detail.get(target, {}) if target else {}
        own = detail.get(r["rcept_no"], {})          # 이 공시 자체의 값(최신본일 때만 있음)
        v = version_record(r, own, kind, price_keys)
        series = drow.get("ic_mthn") if kind == "유상증자" else drow.get("bd_tm")
        if series == "-":
            series = None
        base = f'{r["corp_code"]}-{kind}-{series or target or r["rcept_no"]}'
        group = groups.setdefault(base, {})
        original = "정정" not in r["report_nm"]
        date = v["rcept_dt"] if original else iso_date(drow.get("bddd"))
        did = receipts.get(r["rcept_no"]) or receipts.get(target)
        if original and did and group.get(did, (None,))[0] not in (None, r["rcept_no"]):
            did = None
        if not did and date:
            matches = [k for k, (no, day) in group.items() if day == date and (not original or not no)]
            if len(matches) == 1:
                did = matches[0]
        if not did and not original and group and (not date or (len(group) == 1 and kind != "유상증자")):
            did = max(group, key=lambda key: group[key][1] or "")
            guess = guess or len(group) > 1
        if not did:
            did = base if not group else f'{base}-{r["rcept_no"]}'
        if original or did not in group:
            group[did] = (r["rcept_no"] if original else None, date)
        if did in (old or {}):
            base = old[did].get("identity_base", did)
        if target and receipts.get(target, did) != did:
            # 별도 최초 결정을 같은 최신 상세 행으로 채우면 발행액이 두 번 잡힌다.
            target = None
            guess = True
        if target:
            receipts.setdefault(target, did)
        deal = deals.get(did)
        if not deal:
            deal = deals[did] = dict(id=did, identity_base=base, kind=kind, corp_name=r["corp_name"], corp_code=r["corp_code"],
                                     stock_code=r.get("stock_code") or None, market=LISTED.get(r.get("corp_cls"), ""),
                                     first_rcept_no=r["rcept_no"], first_rcept_dt=v["rcept_dt"],
                                     pay_date_first=v["pay_date"], amount_first=v["amount"], revisions=0, changes=[], versions=[],
                                     filings=[dict(rcept_no=v["rcept_no"], rcept_dt=v["rcept_dt"], report_nm=v["report_nm"],
                                                   type=lc.filing_type(v["report_nm"], "정정" not in v["report_nm"]), changes=[])])
        else:
            deal["revisions"] += 1
            ch = lc.diff(deal["versions"][-1] if deal["versions"] else {}, v, TRACK)
            deal["changes"] += [dict(date=v["rcept_dt"], **c) for c in ch]
            deal["filings"].append(dict(rcept_no=v["rcept_no"], rcept_dt=v["rcept_dt"], report_nm=v["report_nm"],
                                        type=lc.filing_type(v["report_nm"], False), changes=ch))
        if kind != "유상증자" and lc.series_no(series):
            deal["series"] = lc.series_no(series)   # 회차
        if guess:
            deal["link_guess"] = True
        if target:
            deal["_target"] = target
        if any(val is not None for k, val in v.items() if k in TRACK):
            deal["versions"].append(v)
        for k, val in v.items():
            if k in ("rcept_no", "rcept_dt", "series"):
                continue
            if val is not None or k not in deal:
                deal[k] = val
        deal.update(last_rcept_no=v["rcept_no"], last_rcept_dt=v["rcept_dt"])
    for deal in deals.values():
        t = deal.pop("_target", None)
        if t and t in detail and not any(f["rcept_no"] == t for f in deal["filings"]):
            # 최신본이 이번 목록에 없을 때(목록 조회 범위 밖 등)는 그 최신본 값을 쓴다
            kind, _, keys = next(v for v in KINDS.values() if v[0] == deal["kind"])
            tv = version_record(dict(rcept_no=t, rcept_dt=t[:8], report_nm=deal["report_nm"]), detail[t], kind, keys)
            for k, val in tv.items():
                if k not in ("rcept_no", "rcept_dt", "series", "report_nm") and val is not None and deal.get(k) is None:
                    deal[k] = val
            deal["detail_from"] = t
        deal["has_detail"] = any(f["rcept_no"] in detail for f in deal["filings"]) or bool(deal.get("detail_from"))
        # 결정일: 최초 공시가 수집 창 안에 있으면 그 날, 정정공시만 있으면 상세 API의 이사회결의일(없으면 원문에서 finalize가 채움)
        first_is_orig = "정정" not in deal["filings"][0]["report_nm"]
        deal["first_is_correction"] = not first_is_orig
        deal["decided_dt"] = deal["first_rcept_dt"] if first_is_orig else deal.pop("decided", None)
        deal.pop("decided", None)
        # 최초 공시 값이 API에 없으면(최신본만 제공) 알 수 있는 가장 이른 값으로 둔다. 이전 수집분이 있으면 carry_over가 덮어쓴다.
        if deal.get("amount_first") is None: deal["amount_first"] = deal.get("amount")
        if deal.get("pay_date_first") is None: deal["pay_date_first"] = deal.get("pay_date")
    return deals


def fetch(start, end):
    """공시 목록과 회사별 상세 API 행을 가져온다. 상세 API는 최초 공시일 기준으로 검색되므로
    정정공시의 원 공시가 수집 창보다 앞설 수 있어(만기 전 조건 정정 등) 3년 앞까지 넓혀 조회한다."""
    filings = listing(start, end, "B", is_target)
    detail = {}
    for corp, api, kind in sorted({(r["corp_code"],) + KINDS[kind_of(r["report_nm"])][1::-1] for r in filings}):
        for a, b in windows(start - dt.timedelta(days=LOOKBACK), end, 364):
            for d in get(api, corp_code=corp, bgn_de=a.strftime("%Y%m%d"), end_de=b.strftime("%Y%m%d")).get("list", []):
                if kind == "유상증자" or d.get("rcept_no") not in detail:
                    detail[d["rcept_no"]] = dict(d, _kind=kind, corp_code=d.get("corp_code") or corp)
            time.sleep(0.15)
    return filings, detail


def classify(deals):
    """원래 종류(kind)와 별개로 사이트 상품 분류(group/product)를 정한다."""
    keep = {}
    for did, d in deals.items():
        if d["kind"] != "유상증자":
            d["group"], d["product"] = "메자닌", d["kind"]
        else:
            p = rights_product(d.get("method"), d.get("pref_shares"))
            if p is None:
                continue
            d["group"], d["product"] = ("메자닌", "우선주(확인 전)") if p == "제3자-우선주" else ("유상증자", p)
        keep[did] = d
    return keep


def apply_withdrawals(deals, wd):
    """'…결정 철회'(거래소 공시)·'철회신고서'(증권신고서)를 해당 거래에 붙인다."""
    for w in wd:
        name = w["report_nm"]
        kind = "CB" if "전환사채" in name else "BW" if "신주인수권" in name else "EB" if "교환사채" in name else "유상증자"
        cands = [d for d in deals.values() if d["corp_code"] == w["corp_code"]
                 and (d["kind"] == kind or "철회신고서" in name and d["kind"] == "유상증자")
                 and d["first_rcept_dt"] <= ymd(w["rcept_dt"]) and d.get("status") != "철회"]
        if any(d.get("withdrawn_rcept_no") == w["rcept_no"] for d in deals.values()):
            continue
        if cands:
            d = max(cands, key=lambda x: x["first_rcept_dt"])
            d["status"], d["withdrawn_dt"], d["withdrawn_rcept_no"] = "철회", ymd(w["rcept_dt"]), w["rcept_no"]


def apply_small(deals, small):
    for s in small:
        for d in deals.values():
            if d["corp_code"] == s["corp_code"] and d.get("group") == "유상증자" and abs(
                    (dt.date.fromisoformat(ymd(s["rcept_dt"])) - dt.date.fromisoformat(d["first_rcept_dt"])).days) <= 45:
                d["small_offering"] = True


def set_status(d, today):
    pf, pl = d.get("pay_date_first"), d.get("pay_date")
    if pf and pl and pl > pf:
        d["postponed"] = True
    if d.get("status") == "철회":
        return
    if d.get("paid_confirmed"):
        d["status"] = "납입 확인"
    elif not pl:
        d["status"] = "결정"
    elif pl > today:
        d["status"] = "납입 예정"
    else:
        d["status"] = "납입 미확인"  # 예정일은 지났지만 납입 근거가 없음 → 실적에 넣지 않음


def enrich(d, soup):
    """원문에서 인수자·풋옵션·우선주 조건을 붙인다."""
    terms = doc.issue_terms(soup)
    if not d.get("pay_date") and terms.get("pay_date"):
        d["pay_date"] = terms["pay_date"]
    if not d.get("amount") and d["kind"] in ("CB", "BW", "EB") and terms.get("amount"):
        d["amount"] = terms["amount"]
        d["amount_source"] = "원문 권면총액"
    if d["product"] == "우선주(확인 전)":
        t = doc.preferred_terms(soup)
        if not t.get("kind"):
            d["exclude"] = True; return  # 전환 조건 없는 일반 우선주는 제외
        d["product"] = t["kind"]
        d["conv_price"] = d.get("conv_price") or t.get("conv_price")
        d["refix_floor"] = t.get("refix_floor") or (round(d["conv_price"] * t["refix_floor_pct"] / 100)
                                                    if t.get("refix_floor_pct") and d.get("conv_price") else None)
    if d["group"] == "유상증자":
        d["discount_disclosed"] = doc.disclosed_discount(soup)
    if d["group"] == "메자닌":
        holders = doc.major_holders(soup)
        invs = []
        index = institutions.manager_index(soup)
        for v in doc.investors(soup):
            mgr, fund = doc.split_fund(v)
            amt = v.get("amount")
            if amt is None and v.get("shares") and d.get("conv_price"):
                amt = v["shares"] * d["conv_price"]
            mh = holders.get(v["name"]) or (None, None)
            invs.append(dict(deal_id=d["id"], name=v["name"], fund=fund, manager=mgr,
                             type=doc.classify(v["name"], v.get("gp")), relation=v["relation"], amount=amt,
                             major_holder=mh[0], major_holder_pct=mh[1], rcept_no=d["last_rcept_no"]))
            institutions.identify(invs[-1], index, v.get("note"), v.get("gp"))
        d["investors"] = invs
        if d["product"] in ("CB", "BW", "EB"):
            d["puts"] = doc.puts(soup)
            d["call_pct"] = doc.call_ratio(soup)   # 매도청구권 한도(권면 대비 %), 조항 없으면 None
            d["call_v"] = CALL_V                   # 파서 버전: 규칙을 고치면 올려서 최근 회차를 한 번 다시 읽게 한다
        if d["product"] == "EB":
            d["exchange_target"] = doc.exchange_target(soup, d["corp_name"])


def prices(deals):
    try:
        from pykrx import stock
    except ImportError:
        return
    day = dt.date.today()
    snapshot = load("prices.json", {})
    by_name = {} if snapshot.get("sample") else snapshot.get("by_name", {})
    for d in deals:
        code = lc.price_code(d, by_name)     # 타사주 EB는 교환대상 종목. 모르면 패리티를 비운다
        if not code:
            d.pop("price", None); d.pop("parity", None)
            continue
        try:
            df = stock.get_market_ohlcv((day - dt.timedelta(days=10)).strftime("%Y%m%d"), day.strftime("%Y%m%d"), code)
            d["price"] = float(df["종가"].iloc[-1]) if len(df) else None
        except Exception:
            d["price"] = None
        d.pop("parity", None)
        if d.get("price") and d.get("conv_price"):
            d["parity"] = round(d["price"] / d["conv_price"] * 100, 1)
        time.sleep(0.3)


def flags(d):
    f = []
    if not d.get("amount"): f.append("발행액 없음")
    if d["group"] == "메자닌":
        if d.get("conv_price") is None: f.append("전환·행사가 없음")
        if d.get("investors") == []: f.append("인수자 표 파싱 실패")
        if d["product"] == "EB" and not (d.get("exchange_target") or {}).get("self") and not (d.get("exchange_target") or {}).get("name"):
            f.append("교환대상 종목 확인 필요(패리티 공란)")
        if d.get("investors"):
            tot = sum(v["amount"] or 0 for v in d["investors"])
            if d.get("amount") and tot and abs(tot - d["amount"]) / d["amount"] > 0.01:
                f.append("인수자 합계와 발행액 불일치")
    if d["group"] == "유상증자" and not d.get("new_shares"):
        f.append("신주 수 없음")
    if d.get("pay_date") is None and d.get("status") != "철회":
        f.append("납입일 없음")
    if d.get("status") == "납입 미확인":
        f.append("납입예정일 경과·납입 미확인 (실적 제외)")
    if d.get("document_failed"):
        f.append("원문 조회 실패 (재수집 필요)")
    if d.get("investor_table_note"):
        f.append(d["investor_table_note"])
    if d.get("first_is_correction") and not d.get("decided_dt"):
        f.append("최초 결정일 미확인 (기존 회차 정정공시만 수집됨)")
    if sum(f.get("type") == "최초 결정" for f in d.get("filings", [])) > 1:
        f.append("최초 결정 복수 연결 (구간 재수집 필요)")
    if d.get("link_guess"):
        f.append("정정공시 회차 연결 추정 (원문 확인)")
    for k, lab in (("coupon", "표면이율"), ("ytm", "만기이율")):
        if d.get(k) is not None and not (0 <= d[k] <= 20): f.append(f"{lab} 범위 이상")
    return f


def load(name, default):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save(name, obj):
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)


REFIX = re.compile(r"(전환|행사|교환)가액의?조정")


def refix_items(start, end, fetch_doc, corps=None):
    """전환·행사·교환가액 조정 공시(거래소 공시 I)를 읽어 회차별 조정 전후 값을 돌려준다.
    corps: 주면 그 회사들만 회사별 목록으로 찾는다(오래된 조정 내역을 다시 읽을 때)."""
    out = []
    match = lambda r: bool(REFIX.search(r["report_nm"].replace(" ", ""))) and r.get("corp_cls") in LISTED
    found = listing(start, end, "I", match) if corps is None else [r for c in sorted(corps) for r in listing_corp(c, start, end, "I", match)]
    for r in found:
        w = REFIX.search(r["report_nm"].replace(" ", ""))[1]
        soup = fetch_doc(r["rcept_no"])
        try:
            rows = doc.refix(soup) if soup is not None else []
        except (ValueError, ArithmeticError) as e:   # 공시 하나 때문에 전체 수집이 멈추지 않게
            print("가격 조정 읽기 실패", r["rcept_no"], type(e).__name__, flush=True)
            rows = []
        if rows:
            out.append(dict(corp_code=r["corp_code"], kind={"전환": "CB", "행사": "BW", "교환": "EB"}[w], rcept_no=r["rcept_no"],
                            rcept_dt=ymd(r["rcept_dt"]), report_nm=r["report_nm"].strip(), rows=rows))
    return out


def rights_terms(deals, start, end):
    """증권신고서(지분증권) 요약 API(estkRs)에서 발행가·모집총액·청약일. 필드명(slprc, slta, sbd)은 실응답 확인 전."""
    out = []
    recent = (start - dt.timedelta(days=120)).isoformat()   # 오래된 원장 전체를 매번 조회하지 않게
    for corp in {d["corp_code"] for d in deals.values() if d.get("group") == "유상증자" and d.get("first_rcept_dt", "") >= recent}:
        for a, b in windows(start, end):
            try:
                j = get("estkRs", corp_code=corp, bgn_de=a.strftime("%Y%m%d"), end_de=b.strftime("%Y%m%d"))
            except Exception as e:
                print("estkRs 실패", corp, type(e).__name__); continue
            for g in j.get("group", []):
                if "일반사항" not in (g.get("title") or ""):
                    continue
                for x in g.get("list", []):
                    out.append(dict(corp_code=corp, rcept_no=x.get("rcept_no"), rcept_dt=ymd(x["rcept_no"][:8]),
                                    report_nm=x.get("report_nm") or "", price=num(x.get("slprc")), amount=num(x.get("slta")),
                                    sub_date=iso_date(x.get("sbd")), pay_date=iso_date(x.get("pymd"))))
            time.sleep(0.15)
    return [t for t in out if t["rcept_no"]]


STATE = os.path.join(os.path.dirname(__file__), "..", "state")


def load_state(name, default):
    try:
        with open(os.path.join(STATE, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def payment_evidence(start, end):
    """납입 확인 근거가 되는 공시: 증권발행실적보고서(C), 전환·신주인수·교환청구권 행사(I)."""
    ex = re.compile(r"(전환청구권|신주인수권|신주인수청구권|교환청구권)행사")
    out = [dict(kind="report", corp_code=r["corp_code"], rcept_no=r["rcept_no"], rcept_dt=ymd(r["rcept_dt"]), report_nm=r["report_nm"])
           for r in listing(start, end, "C", lambda r: "증권발행실적보고서" in r["report_nm"] and r.get("corp_cls") in LISTED)]
    out += [dict(kind="exercise", corp_code=r["corp_code"], rcept_no=r["rcept_no"], rcept_dt=ymd(r["rcept_dt"]), report_nm=r["report_nm"])
            for r in listing(start, end, "I", lambda r: bool(ex.search(r["report_nm"].replace(" ", ""))) and r.get("corp_cls") in LISTED)]
    return out


def save_evidence(rcept_no, ev):
    if not ev and not os.path.exists(os.path.join(DATA, "evidence", f"{rcept_no}.json")):
        return
    os.makedirs(os.path.join(DATA, "evidence"), exist_ok=True)
    save(os.path.join("evidence", f"{rcept_no}.json"), dict(rcept_no=rcept_no, tables=ev))


CARRY = ("decided_dt", "paid_confirmed", "exchange_target", "refixes", "price_history", "investors_first", "issue_price_first", "issue_price", "sub_date", "offer_amount",
         "conv_price_issue", "discount_disclosed", "pre_sub_close", "discount_market_pct")
EXTRA_FILINGS = ("가격 조정", "발행가 확정", "신고서 정정")


def carry_over(deals, old):
    """이번 수집 창에 다시 안 잡히는 이력(가격 조정·신고서 정정·최초 인수자)을 이전 파일에서 이어 붙인다."""
    for d in deals.values():
        p = old.get(d["id"])
        if not p:
            continue
        earlier = p["first_rcept_no"] <= d["first_rcept_no"]
        if p["first_rcept_no"] < d["first_rcept_no"]:
            for key in ("first_rcept_no", "first_rcept_dt", "first_is_correction", "decided_dt"):
                d[key] = p.get(key)
        if p.get("status") == "철회":
            for key in ("status", "withdrawn_dt", "withdrawn_rcept_no"):
                d[key] = p.get(key)
        if p.get("last_rcept_no") == d["last_rcept_no"]:
            for key in ("amount", "amount_source", "pay_date"):
                if not d.get(key) and p.get(key):
                    d[key] = p[key]
        if earlier and p.get("first_amount_verified"):
            d["first_amount_verified"] = True
        for k in CARRY:
            if k in p and (k not in d or (k == "decided_dt" and not d.get(k))):
                d[k] = p[k]
        for k in ("amount_first", "pay_date_first"):   # 이전 수집 때 본 값이 더 이른 시점의 값
            if earlier and p.get(k) is not None:
                d[k] = p[k]
        # 상세 API는 최신본만 주므로, 이전 수집분과 비교해 새 정정공시에서 바뀐 값을 기록한다
        old_f = {f["rcept_no"] for f in p.get("filings", [])}
        new_f = [f for f in d.get("filings", []) if f["rcept_no"] not in old_f]
        if new_f and not new_f[-1].get("changes"):
            ch = lc.diff(p, d, TRACK)
            if ch:
                new_f[-1]["changes"] = ch
                d["changes"] = d.get("changes", []) + [dict(date=new_f[-1]["rcept_dt"], **c) for c in ch]
        seen = {f["rcept_no"] for f in d.get("filings", [])}
        d["filings"] = d.get("filings", []) + [f for f in p.get("filings", []) if f["rcept_no"] not in seen]
        d["revisions"] = sum(f["type"] not in EXTRA_FILINGS for f in d["filings"]) - 1
        if d.get("refixes"):
            d["conv_price_issue"] = d.get("conv_price_issue") or d.get("conv_price")
            d["conv_price"] = d["refixes"][-1]["after"]


def check_investor_total(d):
    """인수자 표 합계가 발행액보다 크면 다른 회차가 합산된 표다(예: '기발행 104회 3,000억 + 금번 105회 1,750억' 주석).
    인수자가 한 곳이면 그 회차 몫은 곧 발행액이므로 발행액으로 맞추고, 여럿이면 누구 몫인지 알 수 없어 인수액을 비운다.
    원래 표 값은 amount_table에 남긴다."""
    inv, amt = d.get("investors") or [], d.get("amount")
    tot = sum(v.get("amount") or 0 for v in inv)
    d.pop("investor_table_note", None)
    if not inv or not amt or tot <= amt * 1.01:
        return
    for v in inv:
        v.setdefault("amount_table", v.get("amount"))
    if len(inv) == 1:
        inv[0]["amount"] = amt
        d["investor_table_note"] = "인수자 표 금액이 발행액보다 커서(다른 회차 합산 표) 이 회차 발행액으로 맞춤"
    else:
        for v in inv:
            v["amount"] = None
        d["investor_table_note"] = "인수자 표 합계가 발행액보다 커서 인수자별 금액을 비움(원문 확인)"


def finalize(deals, old, today, start, fetch_doc, save_evidence=None, ledger=None, payment_events=None):
    """분류·상태·원문 보강·검증 표시까지 마친 전체 거래 목록을 돌려준다 (테스트에서도 사용).
    deals: 이번 수집 창에서 새로 만든 거래, ledger: 그 밖의 기존 원장 거래(원문은 다시 읽지 않고 상태·일정만 다시 계산)."""
    ledger = {k: v for k, v in old.items() if k not in deals} if ledger is None else ledger
    for d in deals.values():
        set_status(d, today.isoformat())
        prev = old.get(d["id"])
        need_date = d.get("first_is_correction") and not d.get("decided_dt") and not (prev or {}).get("decided_dt")
        recent = (d.get("decided_dt") or d["first_rcept_dt"]) >= (today - dt.timedelta(days=120)).isoformat()
        need_call = d.get("kind") in ("CB", "BW", "EB") and recent and prev is not None and prev.get("call_v") != CALL_V
        refresh = os.environ.get("REFRESH_DOCS") == "1" or (prev and prev.get("parser_version") != 2)
        new_document = not prev or prev.get("last_rcept_no") != d["last_rcept_no"]
        need_investors = d["group"] == "메자닌" and "investors" not in (prev or {})
        if fetch_doc and (refresh or new_document or need_investors or need_date or need_call):
            soup = fetch_doc(d["last_rcept_no"])
            if soup is not None:
                keep_cp = d.get("conv_price") if d.get("refixes") else None
                enrich(d, soup)
                d["parser_version"] = 2
                if keep_cp: d["conv_price"] = keep_cp
                if not d.get("decided_dt"):
                    d["decided_dt"] = doc.original_filing_date(soup)
                if save_evidence: save_evidence(d["last_rcept_no"], doc.evidence(soup))
            else:
                d["document_failed"] = True
            if soup is None and prev and prev.get("last_rcept_no") == d["last_rcept_no"]:
                for key in ("investors", "puts", "call_pct", "product", "investors_first"):
                    if key in prev:
                        d[key] = prev[key]
            if (d["kind"] in ("CB", "BW", "EB") and d.get("revisions")
                    and not d.get("first_is_correction") and d["first_rcept_no"] != d["last_rcept_no"]
                    and not d.get("first_amount_verified")):
                original_doc = fetch_doc(d["first_rcept_no"])
                if original_doc is not None:
                    original_terms = doc.issue_terms(original_doc)
                    if original_terms.get("amount"):
                        d["amount_first"] = original_terms["amount"]
                        d["first_amount_verified"] = True
                    if original_terms.get("pay_date"):
                        d["pay_date_first"] = original_terms["pay_date"]
                    d["investors_first"] = doc.investors(original_doc)
            if d["group"] == "메자닌" and "investors_first" not in d:
                if prev and prev.get("investors") is not None:   # 이전 수집분이 곧 '정정 전' 배정
                    d["investors_first"] = prev.get("investors_first", prev["investors"])
                elif d.get("revisions") and d["first_rcept_no"] != d["last_rcept_no"]:
                    s0 = fetch_doc(d["first_rcept_no"])
                    d["investors_first"] = doc.investors(s0) if s0 is not None else d.get("investors")
                else:
                    d["investors_first"] = d.get("investors")
            base = prev.get("investors") if prev and prev.get("investors") is not None else d.get("investors_first")
            if base is not None and d.get("investors") is not None and d.get("revisions"):
                ic = lc.investor_diff(base, d["investors"])
                if ic:
                    for f in d.get("filings", []):
                        if f["rcept_no"] == d["last_rcept_no"]:
                            f["investor_changes"] = ic
        elif prev:  # 바뀐 게 없으면 이전에 읽은 원문 결과를 그대로 쓴다
            if not d.get("decided_dt") and prev.get("decided_dt"):
                d["decided_dt"] = prev["decided_dt"]
            for k in ("investors", "puts", "call_pct", "parser_version", "call_v", "product", "refix_floor", "exclude", "investors_first"):
                if k in prev: d[k] = prev[k]
            if "conv_price" in prev and not d.get("refixes"): d["conv_price"] = prev["conv_price"]
    deals = {k: v for k, v in deals.items() if not v.get("exclude")}
    for d in deals.values():
        if not d.get("amount") and d.get("group") == "유상증자" and d.get("offer_amount"):
            d["amount"] = d["offer_amount"]
            d["amount_source"] = "증권신고서 모집금액"
        check_investor_total(d)
    if payment_events is not None:
        book = {**ledger, **deals}
        if fetch_doc:
            lc.resolve_exercises(book, payment_events, fetch_doc)
        lc.apply_payments(book, payment_events, load_state("paid_confirm.json", []))
    for d in list(deals.values()) + list(ledger.values()):
        set_status(d, today.isoformat())
        for key in ("investors", "investors_first"):
            if d.get(key):
                d[key] = [v for v in d[key] if not doc.payment_sentence(v["name"])]
        first = {v["name"]: v.get("amount") for v in d.get("investors_first") or []}
        for v in d.get("investors") or []:
            if "institution" not in v:
                institutions.identify(v)
            if d.get("investors_first") is not None or "amount_first" not in v:
                v["amount_first"] = first.get(v["name"])
            v["share_pct"] = round(v["amount"] / d["amount"] * 100, 1) if v.get("amount") and d.get("amount") else None
            v["amount_paid"] = v.get("amount") if d.get("status") == "납입 확인" else None   # 납입 확인 전에는 '공시 기준'일 뿐
        d["postpone_count"] = lc.postpone_count(d)
        d["schedule"] = lc.schedule(d)
        d["filings"] = sorted(d.get("filings", []), key=lambda f: (f["rcept_dt"], f["rcept_no"]))
        if d.get("conv_price") and d.get("refix_floor"):
            d["refix_room_pct"] = round((1 - d["refix_floor"] / d["conv_price"]) * 100, 1)
        d["flags"] = flags(d)
        d["investor_count"] = len(d.get("investors") or [])
        d.pop("versions", None)
    merged = {**ledger, **deals}
    return sorted(merged.values(), key=lambda d: d["first_rcept_dt"], reverse=True)


def detach_recollected(old, deals):
    """과거에 합쳐진 최초 결정은 새 거래가 실제로 복원된 경우에만 분리한다."""
    owners = {f["rcept_no"]: k for k, d in deals.items() for f in d["filings"]}
    for key, prev in old.items():
        originals = [f for f in prev["filings"] if f["type"] == "최초 결정"]
        if len(originals) < 2:
            continue
        moved = {f["rcept_no"] for f in originals[:-1] if owners.get(f["rcept_no"], key) != key}
        if not moved:
            continue
        retained = []
        destination = None
        for f in prev["filings"]:
            if f["type"] == "최초 결정":
                destination = deals[owners[f["rcept_no"]]] if f["rcept_no"] in moved else None
            if destination is None:
                retained.append(f)
            elif f["rcept_no"] not in owners:
                destination["filings"].append(f)
                destination["link_guess"] = True
        prev["filings"] = retained
        first = next(f for f in retained if f["type"] == "최초 결정")
        prev["changes"] = [dict(date=f["rcept_dt"], **change) for f in retained for change in f.get("changes", [])]
        prev.update(first_rcept_no=first["rcept_no"], first_rcept_dt=first["rcept_dt"],
                    decided_dt=first["rcept_dt"], amount_first=None, pay_date_first=None,
                    first_is_correction=False, link_guess=True)
        prev.pop("investors_first", None)
        prev["revisions"] = sum(f["type"] not in EXTRA_FILINGS for f in retained) - 1


def merge_older(deals, old):
    """과거 구간만 다시 모을 때: 같은 회차가 원장에 더 최근 공시까지 있으면 원장 쪽을 살리고,
    이번 구간에서 찾은 더 이른 공시(최초 결정 등)만 보탠다. 반환: 이번에 새로 계산할 거래들."""
    out = {}
    for k, d in deals.items():
        p = old.get(k)
        if not p or (p.get("last_rcept_no") or "") <= (d.get("last_rcept_no") or ""):
            out[k] = d; continue
        seen = {f["rcept_no"] for f in p.get("filings", [])}
        p["filings"] = sorted(p.get("filings", []) + [f for f in d["filings"] if f["rcept_no"] not in seen],
                              key=lambda f: (f["rcept_dt"], f["rcept_no"]))
        if d["first_rcept_no"] < p.get("first_rcept_no", "99"):
            for f in ("first_rcept_no", "first_rcept_dt", "first_is_correction", "amount_first", "pay_date_first"):
                p[f] = d.get(f)
            if d.get("decided_dt"): p["decided_dt"] = d["decided_dt"]
            p["revisions"] = len([f for f in p["filings"] if f.get("type") not in EXTRA_FILINGS]) - 1
    return out


def window():
    """수집 구간. BACKFILL_FROM/TO(YYYY-MM)가 있으면 그 달들만(과거 구간 나눠 받기), 아니면 최근 N개월 또는 60일."""
    today = dt.datetime.now(KST).date()
    f, t = os.environ.get("BACKFILL_FROM"), os.environ.get("BACKFILL_TO")
    if f:
        start = dt.date(int(f[:4]), int(f[5:7]), 1)
        if t:
            y, m = int(t[:4]), int(t[5:7]) + 1
            end = min(dt.date(y + (m > 12), (m - 1) % 12 + 1, 1) - dt.timedelta(days=1), today)
        else:
            end = today
        return start, end
    if MONTHS:
        y, m = today.year, today.month - (MONTHS - 1)
        while m <= 0: y, m = y - 1, m + 12
        return dt.date(y, m, 1), today
    return today - dt.timedelta(days=DAYS), today


def validate_book(rows):
    ids = set()
    owners = {}
    for deal in rows:
        key = deal["id"]
        if key in ids:
            raise ValueError(f"거래 ID 중복: {key}")
        ids.add(key)
        for filing in deal.get("filings", []):
            if filing["type"] == "최초 결정":
                receipt = filing["rcept_no"]
                if owners.setdefault(receipt, key) != key:
                    raise ValueError(f"최초 결정 공시 중복: {receipt}")
        for investor in deal.get("investors") or []:
            if investor.get("deal_id") != key or doc.payment_sentence(investor["name"]):
                raise ValueError(f"인수자 연결 오류: {key}")
    print(f"검수 {len(rows)}건, 금액 미확인 {sum(not (d.get('amount_first') or d.get('amount')) for d in rows)}건, "
          f"원문 조회 실패 {sum(bool(d.get('document_failed')) for d in rows)}건")


def run():
    today = dt.datetime.now(KST).date()
    start, end = window()
    print(f"수집 구간 {start} ~ {end}", flush=True)
    prev_file = load("deals.json", {})
    # 미리보기용 샘플·예시 데이터는 원장으로 이어받지 않는다 (첫 실수집 때 깨끗하게 시작)
    old = {} if prev_file.get("sample") else {d["id"]: d for d in prev_file.get("deals", []) if not d.get("example")}
    for d in ([] if prev_file.get("sample") else load("investors.json", {}).get("rows", [])):
        if d["deal_id"] in old:
            old[d["deal_id"]].setdefault("investors", []).append(d)
    for deal in old.values():
        if "인수자 표 파싱 실패" in deal.get("flags", []):
            deal.setdefault("investors", [])

    @lru_cache(maxsize=4)
    def fetch_doc(rno):
        try:
            s = doc.fetch_text(KEY, rno); time.sleep(0.3); return s
        except Exception as e:
            print("원문 실패", rno, type(e).__name__); return None

    def series_of(rno):   # 회차가 여럿이라 공시를 어느 회차에 붙일지 모를 때만 원문을 읽는다
        soup = fetch_doc(rno) if DOCS else None
        return doc.series(soup) if soup is not None else None

    filings, detail = fetch(start, end)
    deals = classify(build_deals(filings, detail, series_of, old))
    detach_recollected(old, deals)
    # 이번에 다시 묶인 공시만으로 이루어진 이전 행은 버린다 (회차 연결 규칙이 바뀌어 id가 달라진 경우)
    covered = {f["rcept_no"] for d in deals.values() for f in d["filings"]}
    old = {k: v for k, v in old.items() if k in deals or not v.get("filings")
           or not all(f["rcept_no"] in covered for f in v["filings"] if f.get("type") not in EXTRA_FILINGS)}
    words = ("전환사채", "신주인수권부사채", "교환사채", "유상증자")
    wd = (listing(start, end, "I", lambda r: "철회" in r["report_nm"] and any(w in r["report_nm"] for w in words))
          + listing(start, end, "C", lambda r: "철회신고서" in r["report_nm"]))
    apply_small(deals, listing(start, end, "C", lambda r: "소액공모" in r["report_nm"]))

    # 수집 구간이 겹쳐도 더 최근 공시를 유지한다.
    deals = merge_older(deals, old)
    carry_over(deals, old)
    ledger = {k: v for k, v in old.items() if k not in deals}
    book = {**ledger, **deals}            # 기존 원장 먼저 합치고 후속 공시를 연결한다
    apply_withdrawals(book, wd)
    lc.apply_rights_terms(book, rights_terms(book, start, end))
    if DOCS:
        stale = [d for d in book.values() if d.get("refixes") and d.get("refix_v") != REFIX_V]
        for d in stale:   # 잘못 읽은 조정 내역을 지우고 발행 시 전환가로 되돌린 뒤 원문에서 다시 붙인다
            d.pop("refixes", None)
            d["filings"] = [f for f in d.get("filings", []) if f.get("type") != "가격 조정"]
            d["conv_price"] = d.pop("conv_price_issue", None)   # 발행 시 가격을 모르면 틀린 값 대신 빈칸
            if d["id"] in old:   # finalize가 이전 파일의 틀린 전환가를 되살리지 않게
                old[d["id"]]["conv_price"] = d["conv_price"]
        refix_start = min(start, today - dt.timedelta(days=LOOKBACK)) if stale else start
        if stale:
            print(f"가격 조정 다시 읽기: {len(stale)}건, {refix_start}부터", flush=True)
        items = refix_items(start, end, fetch_doc)
        if stale:
            seen = {it["rcept_no"] for it in items}
            items += [it for it in refix_items(refix_start, start - dt.timedelta(days=1), fetch_doc,
                                               corps={d["corp_code"] for d in stale if d.get("corp_code")}) if it["rcept_no"] not in seen]
        lc.apply_refixes(book, items)
        for d in book.values():
            d["refix_v"] = REFIX_V
    evidence = payment_evidence(start, end)
    rows = finalize(deals, old, today, start, fetch_doc if DOCS else None, save_evidence, ledger=ledger, payment_events=evidence)
    validate_book(rows)
    for d in rows:   # point-in-time: 그때 알 수 있었던 조건과 배정
        pit.record("deal", d["id"], {k: d.get(k) for k in TRACK + ["status", "last_rcept_no", "issue_price", "sub_date"]})
        if d.get("investors") is not None:
            pit.record("investors", d["id"], [[v["name"], v.get("amount")] for v in d["investors"]])
    prices([d for d in rows if d["group"] == "메자닌" and d.get("status") != "철회" and (d.get("maturity") or "9999") >= today.isoformat()])
    invs = [dict(v, corp_name=d["corp_name"], product=d["product"], first_rcept_dt=d["first_rcept_dt"], status=d["status"])
            for d in rows for v in (d.get("investors") or [])]
    institutions.reconcile_funds(invs)
    stamp = dt.datetime.now(KST).isoformat(timespec="seconds")
    save("deals.json", dict(updated=stamp, scope="상장사(유가·코스닥·코넥스), 제3자배정 보통주 유상증자 제외, 소액공모 표시",
                            deals=[{k: v for k, v in d.items() if k != "investors"} for d in rows]))
    save("investors.json", dict(updated=stamp, rows=invs))
    m = load("monthly.json", {})
    m.pop("sample", None)   # 미리보기 샘플 표시는 실수집 후 지운다
    m.update(monthly(rows, ipo_all(load("ipo.json", {}), load("ipo_history.json", {})), today), updated=stamp)
    m["official"]["briefs"] = briefs(rows, invs, [r["month"] for r in m["official"]["rows"]][-25:])
    save("monthly.json", m)
    print(f"거래 {len(deals)}건 갱신 (전체 {len(rows)}건), 인수자 {len(invs)}행")


if __name__ == "__main__":
    if not KEY:
        mark("dart", False, "DART_API_KEY 없음"); sys.exit("DART_API_KEY 환경변수가 없습니다.")
    try:
        run()
        mark("dart", True)
    except Exception as e:
        mark("dart", False)
        # 오류 문구에는 키가 든 주소가 섞일 수 있어 위치만 남긴다
        at = " < ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(traceback.extract_tb(e.__traceback__)[-4:]))
        raise SystemExit(f"dart 수집 실패 ({type(e).__name__}) {at}") from None
