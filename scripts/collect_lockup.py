"""IPO 의무보유확약 '확인된' 해제 일정: 증권발행실적보고서의 기간별 배정 주식 수 → site/data/lockups.json

- 기관 배정분의 확약만 담긴다(최대주주 등 보호예수는 별도). 기간별 배정 수량이 확인된 종목만 캘린더 기본 화면에 나온다.
- 해제일 = 상장일 + 확약 기간. 상장주식수 대비 비율은 화면에서 KRX 상장주식수(prices.json)로 계산한다.
- 공시를 못 찾은 종목은 비워 두고, 캘린더에서 '추정' 필터를 켰을 때만 상장일+기간으로 추정 일정을 보여 준다.
"""
import json, os, sys, time, datetime as dt
sys.path.insert(0, os.path.dirname(__file__))
import collect_dart as c
import dart_document as doc
from status import mark

DATA = c.DATA


def add_period(date, period):
    y, m, d = map(int, date.split("-"))
    if period.endswith("일"):
        return (dt.date(y, m, d) + dt.timedelta(days=int(period[:-1]))).isoformat()
    m += int(period[:-2])
    while m > 12: y, m = y + 1, m - 12
    for day in (d, 30, 29, 28):
        try:
            return dt.date(y, m, day).isoformat()
        except ValueError:
            continue


def run():
    today = dt.date.today()
    hist = c.load("ipo_history.json", {}).get("listings", {})
    listed = {n: x for n, x in hist.items() if x.get("date") and x["date"] >= (today - dt.timedelta(days=200)).isoformat() and not x.get("spac")}
    out = c.load("lockups.json", {})
    todo = [n for n in listed if n not in out]
    if not todo:
        return 0
    reports = c.listing(today - dt.timedelta(days=230), today, "C", lambda r: "증권발행실적보고서" in r["report_nm"] and c.doc.strip_corp(r["corp_name"]) in todo)
    for r in sorted(reports, key=lambda x: x["rcept_no"]):
        name = doc.strip_corp(r["corp_name"])
        try:
            soup = doc.fetch_text(c.KEY, r["rcept_no"]); time.sleep(0.3)
        except Exception as e:
            print("원문 실패", r["rcept_no"], type(e).__name__); continue
        rows = doc.lockup_allocation(soup) if soup is not None else []
        if rows:
            ld = listed[name]["date"]
            out[name] = dict(rcept_no=r["rcept_no"], listing_date=ld, source="증권발행실적보고서 기간별 배정",
                             rows=[dict(x, release_date=add_period(ld, x["period"])) for x in rows])
    c.save("lockups.json", out)
    return len(out)


if __name__ == "__main__":
    if not c.KEY:
        mark("lockup", False, "DART_API_KEY 없음"); sys.exit(0)
    try:
        n = run(); mark("lockup", True, f"확인된 종목 {n}")
    except Exception as e:
        mark("lockup", False)
        raise SystemExit(f"lockup 수집 실패 ({type(e).__name__})") from None
