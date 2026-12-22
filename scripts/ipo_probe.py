"""임시: 공모주 출처 교체를 설계하려고 공시 목록·요약·원문을 모아 본다. 키 값은 출력하지 않는다."""
import datetime as dt, io, json, os, re, sys, time, zipfile
import requests
sys.path.insert(0, os.path.dirname(__file__))
import collect_dart as c
import collect_krx as k

os.makedirs("probe/docs", exist_ok=True)
def dump(name, obj):
    with open("probe/" + name, "w", encoding="utf-8") as f: json.dump(obj, f, ensure_ascii=False, indent=1)

today = dt.date.today(); start = today - dt.timedelta(days=150)
rows = c.listing(start, today, "C", lambda r: "지분증권" in r["report_nm"] or "증권발행실적" in r["report_nm"] or "철회" in r["report_nm"])
for r in rows: r.pop("_win", None)
dump("list.json", rows)
ipo = c.load("ipo.json", {})
names = {re.sub(r"\s", "", x["name"]) for key in ("subscriptions", "forecasts", "listings") for x in ipo.get(key, [])}
norm = lambda s: re.sub(r"\s|\(.*?\)|주식회사|㈜", "", s)
by = {}
for r in rows:
    if norm(r["corp_name"]) in names or "스팩" in r["corp_name"] or "기업인수목적" in r["corp_name"]:
        by.setdefault(r["corp_code"], []).append(r)
print("이름 맞음", len(by), "/", len(names), "못 찾음", sorted(names - {norm(v[0]["corp_name"]) for v in by.values()}))
est, info = {}, {}
for corp, fs in by.items():
    fs.sort(key=lambda r: r["rcept_no"])
    try:
        est[corp] = [c.get("estkRs", corp_code=corp, bgn_de=a.strftime("%Y%m%d"), end_de=b.strftime("%Y%m%d")) for a, b in c.windows(start, today)]
        info[corp] = c.get("company", corp_code=corp)
    except Exception as e: print(corp, type(e).__name__)
    reg = [r for r in fs if "지분증권" in r["report_nm"]]
    pick = {r["rcept_no"] for r in reg[:1] + reg[-1:] + [r for r in fs if "조건확정" in r["report_nm"] or "실적" in r["report_nm"]]}
    for no in sorted(pick):
        try:
            res = requests.get(c.doc.URL, params={"crtfc_key": c.KEY, "rcept_no": no}, timeout=60)
            open(f"probe/docs/{no}.zip", "wb").write(res.content)
        except requests.RequestException as e: print("원문", no, type(e).__name__)
        time.sleep(0.3)
dump("estk.json", est); dump("company.json", info)
kr = {}
for path in ("stk_isu_base_info", "ksq_isu_base_info"):
    try:
        res = requests.get(k.BASE + path, params={"basDd": "20261221"}, headers={"AUTH_KEY": os.environ.get("KRX_API_KEY", "")}, timeout=30)
        print(path, res.status_code)
        kr[path] = res.json() if res.ok else res.status_code
    except Exception as e: print(path, type(e).__name__)
dump("krx.json", kr)
