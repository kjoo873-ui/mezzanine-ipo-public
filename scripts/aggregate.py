"""월간 발행동향 집계 (화면·텔레그램이 같은 숫자를 쓰도록 한 곳에서 계산).

세 가지 기준을 따로 센다.
- decided : 발행 결정. 최초 결정일 기준(최초 공시일, 기존 회차 정정만 있으면 이사회결의일·원문 최초제출일), 최초 결정 금액.
            (나중에 철회돼도 그 달에 결정된 사실은 남음. 결정일을 모르거나 데이터 시작 전이면 넣지 않음. 금액 미확인은 unk로 셈)
- paid    : 발행 실적. '납입 확인' 거래만(증권발행실적보고서·전환청구 공시·수동 확인), 확인 금액(없으면 최종 공시 금액), 납입일 기준.
            납입예정일이 지났지만 확인이 안 된 거래는 실적에 넣지 않고 pending(미확인)으로 따로 센다. 철회 제외.
- ipo     : 공모주 상장 실적. 상장일 기준, 총공모액(신주모집+구주매출). 리츠 제외, 스팩 포함.
공통: 대형 딜도 제외하지 않고 전체 금액으로 센다(사용자 결정 2026-12-10). 금액 단위 억원.
"""
import datetime as dt
from collections import defaultdict
from institutions import label

KST = dt.timezone(dt.timedelta(hours=9))
MEZZ = ["CB", "BW", "EB", "RCPS", "CPS"]
RIGHTS = ["주주배정", "주주배정후 실권주 일반공모", "일반공모"]


def is_reit(name):
    return "리츠" in name or "REIT" in name.upper()


def ipo_all(ipo, hist):
    """월간 통계용 IPO: 현재 목록 + 누적 기록(ipo_history.json). 첫 페이지에서 사라진 과거 종목도 포함."""
    out = {}
    for k in ("listings", "forecasts"):
        m = dict((hist or {}).get(k, {}))
        for x in (ipo or {}).get(k, []):
            previous = m.get(x["name"], {})
            m[x["name"]] = {**previous, **{field: value for field, value in x.items() if value is not None}}
        out[k] = list(m.values())
    return out


def ipo_deals(ipo):
    amt = {f["name"]: f.get("amount_mil") for f in ipo.get("forecasts", [])}
    out = []
    for l in ipo.get("listings", []):
        if is_reit(l["name"]):
            continue
        a = amt.get(l["name"])
        out.append(dict(name=l["name"], date=l["date"], amount=(a or 0) * 1e6, spac="스팩" in l["name"], amount_known=a is not None))
    return out


def _add(cell, key, amount):
    c = cell.setdefault(key, {"amt": 0.0, "cnt": 0, "unk": 0})
    c["amt"] += (amount or 0) / 1e8
    c["cnt"] += 1
    if not amount:
        c["unk"] += 1   # 금액 미확인: 건수에는 넣고 금액은 0으로 더해진 건 (합계가 실제보다 작을 수 있음)


def _out(v):
    o = {"amt": round(v["amt"]), "cnt": v["cnt"]}
    if v.get("unk"):
        o["unk"] = v["unk"]   # 금액 미확인 건수 (있을 때만)
    return o


def decided_date(d):
    """발행 결정일. 최초 공시가 수집된 거래는 그 공시일, 기존 회차의 정정공시만 수집된 거래는 이사회결의일·원문의 최초제출일.
    모르면 None (월간 결정 집계에서 빠짐)."""
    if "decided_dt" in d:
        return d["decided_dt"]
    first = (d.get("filings") or [{}])[0].get("report_nm", "")
    return None if "정정" in first else d.get("first_rcept_dt")


def bucket(deal, basis):
    """거래가 어느 달·어느 금액으로 들어가는지. 들어가지 않으면 None."""
    if basis == "decided":
        dd = decided_date(deal)
        if not dd:
            return None
        return dd[:7], deal.get("amount_first") or deal.get("amount") or 0, dd
    if basis == "paid":
        if deal.get("status") != "납입 확인" or not deal.get("pay_date"):
            return None
        c = deal.get("paid_confirmed") or {}
        return deal["pay_date"][:7], c.get("amount") or deal.get("amount") or 0, deal["pay_date"]
    if basis == "pending":   # 납입예정일 경과·미확인
        if deal.get("status") != "납입 미확인" or not deal.get("pay_date"):
            return None
        return deal["pay_date"][:7], deal.get("amount") or 0, deal["pay_date"]
    return None


def monthly(deals, ipo, today):
    rows = defaultdict(lambda: {"decided": {}, "paid": {}, "pending": {}, "ipo": {}})
    mtd_day = today.day
    cur = today.strftime("%Y-%m")
    pm = (today.replace(day=1) - dt.timedelta(days=1))
    prev = pm.strftime("%Y-%m")
    mtd = {b: {"current": {}, "previous": {}} for b in ("decided", "paid", "pending", "ipo")}

    def put(basis, month, day, group, product, amount, small=False, label=""):
        cell = rows[month][basis]
        _add(cell, group, amount); _add(cell, product, amount)
        if small: _add(cell, "소액공모", amount)
        if int(day[8:10]) <= mtd_day and month in (cur, prev):
            m = mtd[basis]["current" if month == cur else "previous"]
            _add(m, group, amount); _add(m, product, amount)

    for d in deals:
        for basis in ("decided", "paid", "pending"):
            b = bucket(d, basis)
            if b:
                put(basis, b[0], b[2], d["group"], d["product"], b[1], d.get("small_offering"), d["corp_name"])
    for x in ipo_deals(ipo):
        if x["date"] <= today.isoformat():
            put("ipo", x["date"][:7], x["date"], "IPO", "스팩" if x["spac"] else "일반", x["amount"], label=x["name"])

    # 데이터 시작 달: 최초 결정 공시가 실제로 수집된 가장 이른 달 (그 전 달은 기존 회차 정정만 있어 불완전)
    firsts = [d["first_rcept_dt"][:7] for d in deals if not d.get("first_is_correction") and "정정" not in ((d.get("filings") or [{}])[0].get("report_nm", ""))]
    firsts += [x["date"][:7] for x in ipo_deals(ipo)]
    coverage = min(firsts) if firsts else cur
    old_fix = [d for d in deals if (decided_date(d) or "")[:7] < coverage]
    months, (y, m) = [], map(int, coverage.split("-"))
    while f"{y}-{m:02d}" <= cur:
        months.append(f"{y}-{m:02d}"); m += 1
        if m > 12: y, m = y + 1, 1
    out = []
    for k in months:
        r = rows.get(k, {"decided": {}, "paid": {}, "pending": {}, "ipo": {}})
        out.append(dict(month=k, **{b: {p: _out(v) for p, v in r[b].items()} for b in r}))
    rnd = lambda m: {p: _out(v) for p, v in m.items()}
    return dict(official=dict(
        basis_note="결정=최초 공시일·최초 결정액, 실적=납입 확인 거래의 납입일·확인 금액(예정일 경과·미확인은 pending으로 따로), IPO=상장일·총공모액(리츠 제외, 스팩 포함). 대형 딜 포함 전체 금액. 단위 억원.",
        coverage_from=coverage, rows=out, excluded=[],
        outside=dict(cnt=len(old_fix), note="데이터 시작 전에 결정된 기존 회차의 정정공시만 수집된 거래(결정일 미확인 포함)는 발행 결정 집계에서 뺌"),
        mtd=dict(day=mtd_day, current_month=cur, previous_month=prev,
                 **{b: {"current": rnd(v["current"]), "previous": rnd(v["previous"])} for b, v in mtd.items()})))


# ---------------------------------------------------------------- 월간 브리프 (숫자는 코드가, 해석은 사람이)
SERIES = {"메자닌": lambda d: d["group"] == "메자닌", "유상증자": lambda d: d["group"] == "유상증자",
          "CB": lambda d: d["product"] == "CB", "BW": lambda d: d["product"] == "BW", "EB": lambda d: d["product"] == "EB",
          "RCPS·CPS": lambda d: d["product"] in ("RCPS", "CPS")}
WORD = {"paid": "납입액", "decided": "결정액"}


def fmt_eok(a):
    return f"{a / 10000:.2f}조원" if a >= 10000 else f"{round(a):,}억원"


def _shift(month, n):
    y, m = map(int, month.split("-")); m += n
    while m < 1: y, m = y - 1, m + 12
    while m > 12: y, m = y + 1, m - 12
    return f"{y}-{m:02d}"


def _items(deals, month, basis, pred):
    out = []
    for d in deals:
        b = bucket(d, basis)
        if b and b[0] == month and pred(d):
            out.append((d, b[1] / 1e8 if b[1] else None))
    return out


def _stats(deals, month, basis, pred):
    every = _items(deals, month, basis, pred)
    it = [x for x in every if x[1]]            # 금액 미확인 건은 집중도·중앙값에서 빼고 따로 센다
    amts = sorted((a for _, a in it), reverse=True)
    tot = sum(amts)
    s = dict(amt=round(tot), cnt=len(amts), unknown_cnt=len(every) - len(it))
    if amts:
        mid = len(amts) // 2
        s["median"] = round(amts[mid] if len(amts) % 2 else (amts[mid - 1] + amts[mid]) / 2, 1)
        s["top3_share"] = round(sum(amts[:3]) / tot * 100, 1) if tot else None
        d, a = max(it, key=lambda x: x[1])
        s["largest"] = dict(id=d["id"], corp=d["corp_name"], product=d["product"], amt=round(a), share=round(a / tot * 100, 1) if tot else None)
        s["ex_largest"] = round(tot - a)
    return s


def _pct(a, b):
    return round((a - b) / b * 100, 1) if b else None


def brief(deals, investors, month, basis):
    """한 달치 브리프 재료: 시장 규모 / 거래 집중도 / 참여자 동향 / 월중 이슈 + 문장 초안."""
    series = {}
    for name, pred in SERIES.items():
        s = _stats(deals, month, basis, pred)
        p, y = _stats(deals, _shift(month, -1), basis, pred), _stats(deals, _shift(month, -12), basis, pred)
        if basis == "paid":
            q = _stats(deals, month, "pending", pred)
            s.update(pending_amt=q["amt"], pending_cnt=q["cnt"] + q["unknown_cnt"])
        s.update(prev_amt=p["amt"], prev_cnt=p["cnt"], yoy_amt=y["amt"], yoy_cnt=y["cnt"], mom_pct=_pct(s["amt"], p["amt"]), yoy_pct=_pct(s["amt"], y["amt"]))
        series[name] = s
    ids = {d["id"] for d, _ in _items(deals, month, basis, SERIES["메자닌"])}
    by_mgr, unknown, total = {}, 0.0, 0.0
    for v in investors:
        if v.get("deal_id") not in ids or not v.get("amount"):
            continue
        if "institution" in v and not v["institution"]:
            continue
        a = v["amount"] / 1e8; total += a
        institution = v.get("institution", v.get("manager"))
        if institution in (None, "", "미확인", "운용사 미확인"):
            unknown += a; continue
        m = by_mgr.setdefault(institution, dict(manager=institution, amt=0.0, deals=set()))
        m["amt"] += a; m["deals"].add(v["deal_id"])
    top = sorted(by_mgr.values(), key=lambda m: -m["amt"])[:5]
    participants = dict(top=[dict(manager=m["manager"], amt=round(m["amt"], 1), deals=len(m["deals"])) for m in top],
                        unknown_amt=round(unknown, 1), unknown_share=round(unknown / total * 100, 1) if total else None, confirmed_total=round(total, 1))
    lo = _shift(month, -11)
    cnt = {}
    for d in deals:
        if d["group"] == "메자닌" and lo <= (decided_date(d) or "")[:7] <= month:
            cnt.setdefault(d["corp_name"], []).append(d["id"])
    repeat = sorted(([k, len(v)] for k, v in cnt.items() if len(v) >= 2), key=lambda x: -x[1])[:10]
    events = []
    for d in deals:
        if d.get("postpone_count", 0) >= 2 and any(f["rcept_dt"][:7] == month for f in d.get("filings", [])):
            events.append(dict(kind="반복 납입 연기", id=d["id"], corp=d["corp_name"], product=d["product"], text=f"납입 연기 {d['postpone_count']}회, 현재 납입일 {d.get('pay_date') or '-'}"))
        if d.get("status") == "철회" and (d.get("withdrawn_dt") or "")[:7] == month:
            events.append(dict(kind="철회", id=d["id"], corp=d["corp_name"], product=d["product"], text=f"{fmt_eok((d.get('amount') or 0) / 1e8)} 철회", rcept_no=d.get("withdrawn_rcept_no")))
        for f in d.get("filings", []):
            if f["rcept_dt"][:7] == month and f.get("investor_changes"):
                ch = f["investor_changes"]
                out_, in_ = [label(x) for x in ch if x["kind"] == "빠짐" and label(x)], [label(x) for x in ch if x["kind"] == "추가" and label(x)]
                if out_ or in_:
                    events.append(dict(kind="인수자 교체", id=d["id"], corp=d["corp_name"], product=d["product"], rcept_no=f["rcept_no"],
                                       text=f"빠짐 {', '.join(out_) or '-'} / 추가 {', '.join(in_) or '-'}"))
    return dict(series=series, participants=participants, repeat_issuers=repeat, events=events,
                sentences=sentences(series, participants, basis))


def sentences(series, participants, basis):
    """확인된 숫자로만 쓴 문장 초안. 원인 해석('투자심리 회복' 등)은 넣지 않는다."""
    w, out = WORD[basis], []
    for name in ("메자닌", "유상증자", "CB"):
        s = series[name]
        if not s["cnt"]:
            continue
        extra = f", 금액 미확인 {s['unknown_cnt']}건 별도" if s["unknown_cnt"] else ""
        t = f"당월 {name} {w}은 {fmt_eok(s['amt'])}({s['cnt']}건{extra})"
        if s["mom_pct"] is not None:
            t += f"으로 전월 대비 {abs(s['mom_pct']):.1f}% {'증가' if s['mom_pct'] >= 0 else '감소'}함."
        else:
            t += "임 (전월 비교 데이터 없음)."
        if s["cnt"] >= 2 and s.get("largest"):
            L = s["largest"]
            t += f" 최대 딜 1건({L['corp']} {L['product']})이 전체의 {L['share']:.0f}%를 차지하며, 이를 제외한 당월 {w}은 {fmt_eok(s['ex_largest'])}임."
        t += f" 건당 중앙값은 {s['median']:,.0f}억원"
        t += f", 상위 3건 비중은 {s['top3_share']:.0f}%임." if s["cnt"] > 3 else "임."
        out.append(t)
    for name in ("메자닌", "유상증자"):
        s = series[name]
        if s.get("pending_cnt"):
            out.append(f"납입예정일이 지났으나 납입이 확인되지 않은 {name} {s['pending_cnt']}건({fmt_eok(s['pending_amt'])})은 실적에서 제외함.")
    P = participants
    if P["top"]:
        names = ", ".join(f"{m['manager']}({m['amt']:,.0f}억원)" for m in P["top"][:3])
        t = f"확인된 인수액 기준 상위 인수 기관은 {names}임."
        if P["unknown_share"]:
            t += f" 운용사 미확인 금액 비중은 {P['unknown_share']:.0f}%임."
        out.append(t)
    return out


def briefs(deals, investors, months):
    return {b: {m: brief(deals, investors, m, b) for m in months} for b in ("paid", "decided")}
