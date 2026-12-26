"""KRX Open API(일별매매정보)로 사이트에 나오는 종목의 최근 종가를 site/data/prices.json 에 저장한다.

- 유가증권: /sto/stk_bydd_trd, 코스닥: /sto/ksq_bydd_trd (basDd=YYYYMMDD, 헤더 AUTH_KEY)
- 장중 실시간이 아니라 '일별' 자료라서, 오늘부터 거꾸로 가며 자료가 있는 가장 최근 거래일을 쓴다.
  화면 툴팁에는 그 기준일을 같이 보여 준다.
- 필드명(ISU_CD, ISU_NM, TDD_CLSPRC, CMPPREVDD_PRC, FLUC_RT, ACC_TRDVOL, ACC_TRDVAL, MKTCAP)은
  실제 응답으로 아직 확인 전이다. 첫 실행 뒤 prices.json 이 비어 있으면 여기부터 본다.
- deals.json 에 전환·행사가가 있으면 같은 종가로 패리티도 다시 계산한다.
"""
import json, os, sys, datetime as dt
import requests

sys.path.insert(0, os.path.dirname(__file__))
from status import mark
import pit
import lifecycle as lc

BASE = "https://data-dbg.krx.co.kr/svc/apis/sto/"
MARKETS = {"stk_bydd_trd": "코스피", "ksq_bydd_trd": "코스닥"}
DATA = os.path.join(os.path.dirname(__file__), "..", "site", "data")
KST = dt.timezone(dt.timedelta(hours=9))


def num(v):
    """'12,345' · '-1.23' · '-' · '' 를 숫자로. 못 읽으면 None."""
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "-"):
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return int(f) if f.is_integer() else f


def short_code(c):
    """KR7005930003 같은 표준코드면 6자리 단축코드로, 이미 6자리면 그대로."""
    c = (c or "").strip()
    if len(c) == 12 and c.startswith("KR"):
        return c[3:9]
    return c[-6:] if len(c) >= 6 else c


def row_item(r, market):
    return dict(name=(r.get("ISU_NM") or "").strip(), market=r.get("MKT_NM") or market,
                close=num(r.get("TDD_CLSPRC")), open=num(r.get("TDD_OPNPRC")), listed_shares=num(r.get("LIST_SHRS")), chg=num(r.get("CMPPREVDD_PRC")), rate=num(r.get("FLUC_RT")),
                vol=num(r.get("ACC_TRDVOL")), val=num(r.get("ACC_TRDVAL")), cap=num(r.get("MKTCAP")))


def pick(rows_by_market, codes, names):
    """필요한 종목만 남긴다. 코드가 있으면 코드로, 없으면(공모주 등) 종목명으로 찾는다."""
    items, by_name = {}, {}
    for market, rows in rows_by_market.items():
        for r in rows:
            code = short_code(r.get("ISU_CD") or r.get("ISU_SRT_CD"))
            it = row_item(r, market)
            if not code or it["close"] is None:
                continue
            if code in codes or it["name"] in names:
                items[code] = it
                by_name[it["name"]] = code
    return items, by_name


def fetch_day(key, day):
    out = {}
    for path, market in MARKETS.items():
        r = requests.get(BASE + path, params={"basDd": day.strftime("%Y%m%d")},
                         headers={"AUTH_KEY": key}, timeout=30)
        r.raise_for_status()
        out[market] = r.json().get("OutBlock_1") or []
    return out


def latest(key, today, back=10):
    for i in range(back):
        day = today - dt.timedelta(days=i)
        if day.weekday() >= 5:
            continue
        rows = fetch_day(key, day)
        if any(rows.values()):
            return day, rows
    return None, {}


def load(name, default):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def targets(deals, ipo):
    codes = {d["stock_code"] for d in deals if d.get("stock_code")}
    names = {d["corp_name"] for d in deals if d.get("corp_name")}
    names |= {(d.get("exchange_target") or {}).get("name") for d in deals if (d.get("exchange_target") or {}).get("name")}  # 타사주 EB 교환대상
    for k in ("subscriptions", "forecasts", "listings"):
        names |= {x["name"] for x in ipo.get(k, []) if x.get("name")}
        codes |= {x["stock_code"] for x in ipo.get(k, []) if x.get("stock_code")}
    return codes, names


def reparity(deals, items, bas_dd=None, by_name=None):
    """패리티 재계산 + 유상증자 '청약 직전 종가 대비 할인율'(공시상 할인율과 별개).
    타사주 EB는 교환대상 종목 종가로 계산하고, 대상 종목을 모르면 패리티를 비운다."""
    for d in deals:
        if d.get("conv_price"):
            code = lc.price_code(d, by_name) if d.get("product") == "EB" else d.get("stock_code")
            it = items.get(code or "")
            ODD = "전환·행사가 이상값: 종가의 20배 초과 (원문 확인)"
            d["flags"] = [f for f in d.get("flags") or [] if f != ODD]
            if it and it.get("close"):
                d["price"] = it["close"]
                d["parity_ref"] = it.get("name") or code
                if d["conv_price"] > it["close"] * 20:   # API 입력 오류(주식 수가 들어간 경우 등) → 패리티를 비우고 표시
                    d["parity"] = None
                    d["flags"].append(ODD)
                else:
                    d["parity"] = round(it["close"] / d["conv_price"] * 100, 1)
            elif d.get("product") == "EB":
                for k in ("price", "parity", "parity_ref"):
                    d.pop(k, None)
        it = items.get(d.get("stock_code") or "")
        if it and it.get("close") and bas_dd and d.get("group") == "유상증자" and d.get("sub_date") and bas_dd < d["sub_date"]:
            d["pre_sub_close"], d["pre_sub_close_date"] = it["close"], bas_dd
            if d.get("issue_price"):
                d["discount_market_pct"] = round((1 - d["issue_price"] / it["close"]) * 100, 1)


def near_event_codes(deals, ipo, items, by_name, day, span=7):
    """이벤트(청약·납입·상장) 앞뒤 span일 안의 종목만 가격 이력을 남긴다 (저장소가 불어나지 않게)."""
    near = lambda s: s and abs((dt.date.fromisoformat(s) - day).days) <= span
    codes = {d["stock_code"] for d in deals if d.get("stock_code") and any(near(d.get(k)) for k in ("sub_date", "pay_date"))}
    codes |= {x.get("stock_code") or by_name.get(x["name"]) for x in ipo.get("listings", []) if near(x.get("date"))}
    return {c for c in codes if c in items}


def first_days(key, ipo, day, store, fetch=None):
    """신규상장 종목의 상장일 시가·종가(공모가 대비). 상장일 하루치 자료를 한 번만 받아 ipo_firstday.json에 쌓는다.
    지난 60일 안에 상장했는데 아직 기록이 없으면 그 날짜를 따로 조회한다(수집이 쉬었던 기간도 채운다).
    종목코드가 있으면 코드로, 없으면 띄어쓰기·괄호·'주식회사'를 뺀 종목명으로 찾는다."""
    import re
    fetch = fetch or (lambda d: fetch_day(key, d))
    norm = lambda x: re.sub(r"\s|\(.*?\)|주식회사|㈜", "", x or "")
    lo = (day - dt.timedelta(days=60)).isoformat()
    cache = {}
    for l in ipo.get("listings", []):
        dd, name = l.get("date"), l.get("name")
        if not dd or not name or name in store or not (lo <= dd <= day.isoformat()):
            continue
        rows = cache.get(dd) or cache.setdefault(dd, fetch(dt.date.fromisoformat(dd)))
        hit = next((row_item(r, m) for m, rs in rows.items() for r in rs
                    if (l.get("stock_code") and short_code(r.get("ISU_CD") or r.get("ISU_SRT_CD")) == l["stock_code"]) or norm(r.get("ISU_NM")) == norm(name)), None)
        if not hit or not hit.get("close"):
            continue
        offer = l.get("offer")
        pct = lambda v: round((v / offer - 1) * 100, 1) if v and offer else None
        store[name] = dict(date=dd, offer=offer, open=hit.get("open"), close=hit["close"],
                           open_vs_offer_pct=pct(hit.get("open")), close_vs_offer_pct=pct(hit["close"]))
    return store


def run():
    key = os.environ.get("KRX_API_KEY")
    if not key:
        mark("krx", False, "KRX_API_KEY 없음 (Secrets에 등록 필요)")
        print("KRX_API_KEY 가 없어 건너뜀")
        return
    dealsF = load("deals.json", {"deals": []})
    ipo = load("ipo.json", {})
    codes, names = targets(dealsF.get("deals", []), ipo)
    day, rows = latest(key, dt.datetime.now(KST).date())
    if not day:
        mark("krx", False, "최근 10일 안에 일별 자료가 없음 (서비스 이용신청·키 확인)")
        return
    items, by_name = pick(rows, codes, names)
    with open(os.path.join(DATA, "prices.json"), "w", encoding="utf-8") as f:
        json.dump(dict(bas_dd=day.isoformat(), source="KRX Open API 일별매매정보 (종가 기준)",
                       updated=dt.datetime.now(KST).isoformat(timespec="seconds"),
                       items=items, by_name=by_name), f, ensure_ascii=False, indent=1)
    for code in near_event_codes(dealsF.get("deals", []), ipo, items, by_name, day):
        pit.record("price", f"{code}@{day.isoformat()}", items[code])
    fd = first_days(key, ipo, day, load("ipo_firstday.json", {}))
    with open(os.path.join(DATA, "ipo_firstday.json"), "w", encoding="utf-8") as f:
        json.dump(fd, f, ensure_ascii=False, indent=1)
    if dealsF.get("deals"):
        reparity(dealsF["deals"], items, day.isoformat(), by_name)
        with open(os.path.join(DATA, "deals.json"), "w", encoding="utf-8") as f:
            json.dump(dealsF, f, ensure_ascii=False, indent=1)
    mark("krx", True, f"{day.isoformat()} 종가 {len(items)}종목")
    print(f"KRX {day} {len(items)}종목")


if __name__ == "__main__":
    try:
        run()
    except Exception as e:
        mark("krx", False)
        raise SystemExit(f"krx 수집 실패 ({type(e).__name__})") from None
