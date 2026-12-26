"""거래 한 건의 생애(최초 결정 → 정정 → 가격 조정 → 납입 → 권리행사)를 만드는 순수 함수들.

거래 1건 = deals.json 한 행, 공시 이력 = deal["filings"], 일정 = deal["schedule"].
같은 CB에 최초 결정과 납입 연기 정정이 두 번 있으면 거래 1건, 공시 3건, 납입일은 최신값 하나다.
"""
import re
from institutions import label

LABEL = {"amount": "금액", "conv_price": "전환·행사가", "pay_date": "납입일", "maturity": "만기",
         "refix_floor": "리픽싱 하한", "new_shares": "신주 수", "issue_price": "발행가", "sub_date": "청약일"}


def filing_type(report_nm, first):
    n = report_nm.replace(" ", "")
    if first:
        return "최초 결정"
    if "발행조건확정" in n:
        return "발행조건 확정"
    return "기재정정" if "기재정정" in n else "정정"


def diff(prev, cur, fields):
    out = []
    for f in fields:
        a, b = (prev or {}).get(f), cur.get(f)
        if a is not None and b is not None and a != b:
            out.append(dict(field=LABEL.get(f, f), key=f, before=a, after=b))
    return out


def investor_diff(old, new):
    """정정 전후 인수자 비교: 빠진 곳·새로 들어온 곳·금액이 바뀐 곳."""
    o = {v["name"]: v.get("amount") for v in old or []}
    n = {v["name"]: v.get("amount") for v in new or []}
    out = [dict(name=k, kind="빠짐", before=o[k], after=None) for k in o if k not in n]
    out += [dict(name=k, kind="추가", before=None, after=n[k]) for k in n if k not in o]
    out += [dict(name=k, kind="금액 변경", before=o[k], after=n[k]) for k in n if k in o and o[k] != n[k]]
    names = {v["name"]: label(v) for v in (old or []) + (new or [])}
    for change in out:
        change["institution"] = names[change["name"]]
    return out


def postpone_count(deal):
    return sum(1 for f in deal.get("filings", []) for c in f.get("changes", [])
               if c.get("key") == "pay_date" and str(c["after"]) > str(c["before"]))


def series_no(s):
    m = re.search(r"\d+", str(s or ""))
    return m[0] if m else None


def apply_refixes(deals, items):
    """전환·행사가 조정 공시를 회차가 맞는 거래에 붙인다.
    items: [{corp_code, kind, rcept_no, rcept_dt, report_nm, rows:[{series, before, after, outstanding, shares_before, shares_after, apply_date, reason}]}]"""
    for it in sorted(items, key=lambda x: x["rcept_no"]):
        cands = [d for d in deals.values() if d.get("corp_code") == it["corp_code"]
                 and (d.get("kind") == it["kind"] or it["kind"] == "CB" and d.get("product") in ("RCPS", "CPS"))
                 and d.get("first_rcept_dt", "") <= it["rcept_dt"] and d.get("status") != "철회"]
        for r in it["rows"]:
            match = [d for d in cands if r.get("series") and series_no(d.get("series")) == r["series"]]
            if not match and not r.get("series") and len(cands) == 1:
                match = cands
            if len(match) != 1:
                continue
            d = match[0]
            refs = d.setdefault("refixes", [])
            if any(x["rcept_no"] == it["rcept_no"] for x in refs):
                continue
            d.setdefault("conv_price_issue", d.get("conv_price"))
            refs.append(dict(rcept_no=it["rcept_no"], date=it["rcept_dt"], **{k: r.get(k) for k in
                             ("before", "after", "outstanding", "shares_before", "shares_after", "apply_date", "reason")}))
            refs.sort(key=lambda ref: (ref["date"], ref["rcept_no"]))
            d["conv_price"] = refs[-1]["after"]
            ch = [dict(field="전환·행사가", key="conv_price", before=r["before"], after=r["after"])]
            if r.get("shares_before") and r.get("shares_after"):
                ch.append(dict(field="전환 가능 주식 수", key="shares", before=r["shares_before"], after=r["shares_after"]))
            d.setdefault("filings", []).append(dict(rcept_no=it["rcept_no"], rcept_dt=it["rcept_dt"], report_nm=it.get("report_nm", "전환가액의조정"),
                                                    type="가격 조정", changes=ch, apply_date=r.get("apply_date")))


def apply_rights_terms(deals, terms):
    """증권신고서(지분증권) 요약에서 발행가·모집금액·청약일을 유상증자 거래에 붙인다.
    terms: [{corp_code, rcept_no, rcept_dt, report_nm, price, amount, sub_date, pay_date}] (정정 포함, 시간순)"""
    for t in sorted(terms, key=lambda x: x["rcept_no"]):
        cands = [d for d in deals.values() if d.get("corp_code") == t["corp_code"] and d.get("group") == "유상증자"
                 and d.get("first_rcept_dt", "") <= t["rcept_dt"]]
        if not cands:
            continue
        same_pay = [d for d in cands if t.get("pay_date") and d.get("pay_date") == t["pay_date"]]
        if same_pay:
            cands = same_pay
        latest = max(d["first_rcept_dt"] for d in cands)
        matches = [d for d in cands if d["first_rcept_dt"] == latest]
        if len(matches) != 1:
            continue
        d = matches[0]
        hist = d.setdefault("price_history", [])
        if any(h["rcept_no"] == t["rcept_no"] for h in hist):
            continue
        prev = hist[-1] if hist else None
        cur = dict(rcept_no=t["rcept_no"], date=t["rcept_dt"], report_nm=t.get("report_nm", ""), issue_price=t.get("price"),
                   amount=t.get("amount"), sub_date=t.get("sub_date"), confirmed="발행조건확정" in (t.get("report_nm") or "").replace(" ", ""))
        hist.append(cur)
        hist.sort(key=lambda item: (item["date"], item["rcept_no"]))
        d["issue_price_first"] = hist[0]["issue_price"]
        if hist[-1] is not cur:
            continue
        for k in ("issue_price", "sub_date"):
            if cur.get(k) is not None:
                d[k] = cur[k]
        if cur.get("amount"):
            d["offer_amount"] = cur["amount"]
        if prev:
            ch = diff(prev, cur, ["issue_price", "amount", "sub_date"])
            for c in ch:
                if c["key"] == "amount":
                    c["field"] = "모집금액"
            if ch:
                d.setdefault("filings", []).append(dict(rcept_no=t["rcept_no"], rcept_dt=t["rcept_dt"], report_nm=t.get("report_nm", ""),
                                                        type="발행가 확정" if cur["confirmed"] else "신고서 정정", changes=ch))


def schedule(d):
    """이 거래에서 앞으로 확인할 날짜들 (화면은 오늘 이후 첫 날짜를 '다음 확인일'로 쓴다)."""
    s = []
    add = lambda date, label: date and s.append(dict(date=date, label=label))
    if d.get("group") == "유상증자":
        add(d.get("sub_date"), "구주주 청약" if "주주배정" in (d.get("product") or "") else "청약")
    add(d.get("pay_date"), "납입" + (f" (연기 {d['postpone_count']}회)" if d.get("postpone_count") else ""))
    for r in d.get("refixes", []):
        add(r.get("apply_date"), f"조정 전환가 {int(r['after']):,}원 적용")
    add(d.get("conv_start"), "전환·행사 청구 시작")
    for p in d.get("puts") or []:
        add(p.get("start"), "풋 청구 시작"); add(p.get("pay"), "풋 상환일")
    add(d.get("conv_end"), "전환·행사 청구 종료")
    add(d.get("maturity"), "만기")
    return sorted(s, key=lambda x: x["date"])


# ---------------------------------------------------------------- 납입 확인
EXERCISE = {"전환": ("CB", "RCPS", "CPS"), "신주인수": ("BW",), "교환": ("EB",)}


def exercise_candidates(deals, e):
    word = next((k for k in EXERCISE if k in e["report_nm"].replace(" ", "")), None)
    return [d for d in deals.values() if d.get("corp_code") == e["corp_code"]
            and d.get("product") in EXERCISE.get(word, ()) and d.get("status") != "철회"
            and d.get("pay_date") and d["pay_date"] <= e["rcept_dt"]]


def resolve_exercises(deals, evidence, fetch_doc):
    """여러 회차가 있으면 행사 내역 표의 회차 열에서만 근거를 찾는다."""
    from dart_document import rows_of, find_col
    used = {(d.get("paid_confirmed") or {}).get("rcept_no") for d in deals.values()}
    for e in evidence:
        if e["kind"] != "exercise" or e["rcept_no"] in used:
            continue
        candidates = exercise_candidates(deals, e)
        if len(candidates) < 2 or all(d.get("paid_confirmed") for d in candidates):
            continue
        soup = fetch_doc(e["rcept_no"])
        if soup is None:
            continue
        series = set()
        for table in soup.find_all("table"):
            rows = rows_of(table)
            for index, header in enumerate(rows):
                col = find_col(header, "회차")
                if col is None or find_col(header, "행사일", "청구일", "행사금액", "청구금액") is None:
                    continue
                for row in rows[index + 1:]:
                    if col < len(row) and re.fullmatch(r"제?\s*\d+\s*회?", row[col]):
                        series.add(series_no(row[col]))
                break
        if series:
            e["series"] = sorted(series)


def apply_payments(deals, evidence, manual=()):
    """납입 '확인' 근거를 붙인다. 근거가 없으면 납입예정일이 지나도 실적이 아니다(납입 미확인).
    evidence: [{kind: report|exercise, corp_code, rcept_no, rcept_dt, report_nm}]
      - report  : 증권발행실적보고서 (공모 유상증자·공모 사채) → 그 회사의 납입일이 보고서 이전인 가장 최근 거래
      - exercise: 전환·신주인수·교환청구권 행사 공시 → 같은 회사·같은 종류에서 납입일이 지난 미확인 거래가 '하나'일 때만
    manual: [{deal_id, date, amount, note}] (state/paid_confirm.json, 사람이 원문·정기보고서로 확인한 것)"""
    for m in manual:
        d = deals.get(m["deal_id"])
        if d:
            d["paid_confirmed"] = dict(source="수동 확인", date=m.get("date"), amount=m.get("amount"), note=m.get("note"), rcept_no=m.get("rcept_no"))
    used = {(d.get("paid_confirmed") or {}).get("rcept_no") for d in deals.values()}
    for e in sorted(evidence, key=lambda x: x["rcept_no"]):
        if e["rcept_no"] in used:
            continue
        if e["kind"] == "report":
            candidates = [d for d in deals.values() if d.get("corp_code") == e["corp_code"]
                          and d.get("status") != "철회" and d.get("pay_date")
                          and d["pay_date"] <= e["rcept_dt"]
                          and (d.get("group") == "유상증자" or "공모" in (d.get("method") or ""))]
            if candidates:
                latest = max(d["pay_date"] for d in candidates)
                candidates = [d for d in candidates if d["pay_date"] == latest]
            groups = [candidates]
            source = "증권발행실적보고서"
        else:
            candidates = exercise_candidates(deals, e)
            groups = [[d for d in candidates if series_no(d.get("series")) == number]
                      for number in e.get("series", [])] or [candidates]
            source = "권리행사 공시로 발행 사실 확인"
        for group in groups:
            if len(group) == 1 and not group[0].get("paid_confirmed"):
                group[0]["paid_confirmed"] = dict(source=source, date=e["rcept_dt"],
                                                  rcept_no=e["rcept_no"], amount=None)
                used.add(e["rcept_no"])


def price_code(d, by_name=None):
    """패리티 계산에 쓸 종목코드. 타사주 EB는 교환대상 종목, 확인 못 하면 None(패리티 공란)."""
    if d.get("product") != "EB":
        return d.get("stock_code")
    t = d.get("exchange_target") or {}
    if t.get("self"):
        return d.get("stock_code")
    if t.get("name") and by_name:
        return by_name.get(t["name"])
    return None
