"""첫 수집 점검용 진단 (키 값은 출력하지 않음). DART 상세 API 누락, 38 파싱 실패, KRX 401 원인 확인."""
import json, os, sys, datetime as dt, requests
sys.path.insert(0, os.path.dirname(__file__))
KEY = os.environ.get("DART_API_KEY", "")
DATA = os.path.join(os.path.dirname(__file__), "..", "site", "data")
APIS = {"CB": "cvbdIsDecsn", "BW": "bdwtIsDecsn", "EB": "exbdIsDecsn", "유상증자": "piicDecsn"}

def request(url, **kwargs):
    try:
        return requests.get(url, **kwargs)
    except requests.RequestException:
        raise SystemExit("진단 요청 실패") from None


def dart(api, **p):
    p["crtfc_key"] = KEY
    r = request(f"https://opendart.fss.or.kr/api/{api}.json", params=p, timeout=30)
    try:
        j = r.json()
    except Exception:
        return {"http": r.status_code}
    return j

print("== DART 상세 API 누락 점검 ==")
deals = json.load(open(os.path.join(DATA, "deals.json"), encoding="utf-8"))["deals"]
nd = [d for d in deals if not d.get("has_detail")]
seen = set()
for d in nd:
    if d["corp_code"] in seen or len(seen) >= 8:
        continue
    seen.add(d["corp_code"])
    api = APIS[d["kind"]] if d["kind"] in APIS else APIS["CB"]
    rno, day = d["first_rcept_no"], d["first_rcept_dt"].replace("-", "")
    print(f"\n{d['corp_name']} {d['product']} {d['report_nm']} 접수 {rno}")
    for label, a, b in [("접수일 하루", day, day),
                        ("최근 1년", (dt.date.today() - dt.timedelta(days=365)).strftime("%Y%m%d"), dt.date.today().strftime("%Y%m%d"))]:
        j = dart(api, corp_code=d["corp_code"], bgn_de=a, end_de=b)
        rows = j.get("list", []) if isinstance(j, dict) else []
        print(f"  [{label}] status={j.get('status')} 건수={len(rows)} 대상포함={any(x.get('rcept_no')==rno for x in rows)}")
        for x in rows[:6]:
            print(f"     rcept_no={x.get('rcept_no')} bd_tm={x.get('bd_tm')} bd_fta={x.get('bd_fta')} pymd={x.get('pymd')}")
    lst = dart("list", corp_code=d["corp_code"], bgn_de=(dt.date.today() - dt.timedelta(days=365)).strftime("%Y%m%d"),
               end_de=dt.date.today().strftime("%Y%m%d"), pblntf_ty="B", page_count=100)
    for x in (lst.get("list") or [])[:10]:
        print(f"     공시목록 {x.get('rcept_dt')} {x.get('rcept_no')} {x.get('report_nm').strip()}")

print("\n== 38커뮤니케이션 (수정한 접속 방식) ==")
import collect_ipo as ci
for code in ("k", "r1", "nw"):
    try:
        r = ci.get_page(code)
        print(f"o={code} http={r.status_code} 길이={len(r.content)} URL={r.url.split('?')[0]}")
    except Exception as e:
        print(f"o={code} 오류 {type(e).__name__}")
for name, fn in ci.LISTS:
    try:
        items = fn()
        print(f"{name}: {len(items)}건", [x.get("name") for x in items[:5]])
    except Exception as e:
        print(f"{name}: 오류 {type(e).__name__}")

print("\n== KRX Open API 응답 점검 ==")
k = os.environ.get("KRX_API_KEY", "")

for path in ("stk_bydd_trd", "ksq_bydd_trd"):
    for day in ((dt.date.today() - dt.timedelta(days=i)).strftime("%Y%m%d") for i in (1, 2, 3)):
        r = request("https://data-dbg.krx.co.kr/svc/apis/sto/" + path, params={"basDd": day}, headers={"AUTH_KEY": k}, timeout=30)
        print(f"{path} {day} http={r.status_code}")
        break
