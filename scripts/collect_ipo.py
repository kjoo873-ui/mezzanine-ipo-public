"""38커뮤니케이션 공모주 페이지(청약일정·수요예측결과·신규상장)를 읽어 site/data/ipo.json에 저장.

주의: 38커뮤니케이션은 민간 사이트입니다. 이용약관을 확인하고, 하루 1~2회 정도로만 호출하세요.
장기적으로는 DART 증권신고서(지분증권)·KRX KIND 데이터로 대체하는 것을 권장합니다.
"""
import json, os, re, datetime as dt
import ssl
import time
import tempfile
import requests
from requests.adapters import HTTPAdapter
from status import mark
import pit
from bs4 import BeautifulSoup

BASE = "https://www.38.co.kr/html/fund/index.htm?o="
OUT = os.path.join(os.path.dirname(__file__), "..", "site", "data", "ipo.json")
UA = {"User-Agent": "Mozilla/5.0 (ipo-dashboard; daily)"}


class LegacyTLS(HTTPAdapter):
    """38커뮤니케이션 서버는 오래된 TLS 설정이라 기본 보안수준(OpenSSL 3)에서는 접속 단계에서 끊긴다.
    인증서 검증은 그대로 두고, 이 사이트에 한해 옛 암호 방식만 허용한다."""
    def init_poolmanager(self, *a, **k):
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        ctx.minimum_version = ssl.TLSVersion.TLSv1
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        k["ssl_context"] = ctx
        return super().init_poolmanager(*a, **k)


SESSION = requests.Session()
SESSION.mount("https://www.38.co.kr", LegacyTLS())


def get_page(code):
    try:
        return SESSION.get(BASE + code, headers=UA, timeout=30)
    except requests.exceptions.SSLError as e:
        print("38 보안연결 실패, http로 재시도:", type(e).__name__)
        return requests.get(BASE.replace("https://", "http://") + code, headers=UA, timeout=30)


def rows(code, header_word):
    r = get_page(code)
    r.raise_for_status()
    r.encoding = "euc-kr"
    soup = BeautifulSoup(r.text, "html.parser")
    out, on = [], False
    for tr in soup.select("table tr"):
        cells = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)) for td in tr.find_all(["td", "th"])]
        if cells and cells[0] in ("종목명", "기업명") and header_word in " ".join(cells):
            on = True; continue
        if on:
            if sum(1 for c in cells if c) < 4 or len(cells) > 12:
                if out: break
                continue
            out.append(cells)
    return out


def n(v):
    v = (v or "").replace(",", "").replace(":1", "").replace("%", "").strip()
    try: return float(v)
    except ValueError: return None


def d(v):
    return v.replace(".", "-").replace("/", "-")


def band(v):
    a, _, b = (v or "").partition("~")
    return n(a), n(b)


def parse_subs():
    subs = []
    for c in rows("k", "공모주일정"):
        name, sched = c[0], c[1]
        s_, _, e = sched.partition("~")
        e = s_[:5] + e if len(e) <= 5 else e
        lo, hi = band(c[3])
        subs.append(dict(name=re.sub(r"\(구\..*?\)", "", name).strip(), start=d(s_), end=d(e),
                         final_price=n(c[2]), band_low=lo, band_high=hi, retail_ratio=n(c[4]), underwriters=c[5]))
    return subs


def parse_forecasts(page=1):
    fcs = []
    for c in rows("r1" + (f"&page={page}" if page > 1 else ""), "예측일"):
        lo, hi = band(c[2])
        fcs.append(dict(name=re.sub(r"\(구\..*?\)", "", c[0]).strip(), date=d(c[1]), band_low=lo, band_high=hi,
                        final_price=n(c[3]), amount_mil=n(c[4]), inst_ratio=n(c[5]), lockup_pct=n(c[6]), underwriters=c[7] if len(c) > 7 else ""))
    return fcs


def parse_listings(page=1):
    lst = []
    for c in rows("nw" + (f"&page={page}" if page > 1 else ""), "신규상장일"):
        lst.append(dict(name=re.sub(r"\(구\..*?\)", "", c[0]).strip(), date=d(c[1]), price=n(c[2]), vs_offer_pct=n(c[5]) if len(c) > 5 else None,
                        offer=n(c[4]) if len(c) > 4 else None, open=n(c[6]) if len(c) > 6 else None,
                        open_vs_offer_pct=n(c[7]) if len(c) > 7 else None, first_close=n(c[8]) if len(c) > 8 else None))
    return lst


LISTS = (("subscriptions", parse_subs), ("forecasts", parse_forecasts), ("listings", parse_listings))
HIST = os.path.join(os.path.dirname(__file__), "..", "site", "data", "ipo_history.json")


def merge_lists(prev, fresh, now):
    """목록별로 따로 판단한다. 읽기에 실패한(None) 목록은 직전 정상본을 그대로 두고 실패로 표시한다."""
    out = {k: v for k, v in (prev or {}).items()}
    lists = dict((prev or {}).get("lists") or {})
    ok_all = True
    for k, _ in LISTS:
        before = lists.get(k, {})
        if fresh.get(k) is not None:
            out[k] = fresh[k]
            lists[k] = dict(ok=True, last_success=now, count=len(fresh[k]))
        else:
            ok_all = False
            out[k] = (prev or {}).get(k, [])
            lists[k] = dict(ok=False, last_success=before.get("last_success"), count=len(out[k]), message="이번 수집 실패, 직전 정상본 유지")
    out["lists"] = lists
    return out, ok_all


def accumulate(hist, out):
    """첫 페이지에서 사라진 과거 종목도 월간 통계에 쓰도록 종목명 기준으로 누적한다 (최신 값으로 덮어씀)."""
    hist = {k: dict(v) for k, v in (hist or {}).items()}
    for k in ("forecasts", "listings"):
        h = hist.setdefault(k, {})
        for x in out.get(k) or []:
            before = h.get(x["name"], {})
            h[x["name"]] = {**before, **{k: v for k, v in x.items() if v is not None or k not in before}}
    return hist


def backfill_history(start, max_pages=60):
    """과거 페이지가 반복되거나 도중에 끊기면 기존 파일을 유지한다."""
    with open(HIST, encoding="utf-8") as stream:
        history = json.load(stream)
    for key, parse in (("forecasts", parse_forecasts), ("listings", parse_listings)):
        oldest = None
        archive = {}
        for page in range(1, max_pages + 1):
            items = parse(page)
            if not items:
                raise ValueError(f"{key} {page}페이지가 비었습니다")
            day = min(dt.date.fromisoformat(x["date"][:10]) for x in items)
            if oldest is not None and day >= oldest:
                raise ValueError(f"{key} {page}페이지 날짜가 이전 페이지와 겹치거나 반복됩니다")
            oldest = day
            for x in items:
                if x["name"] and "리츠" not in x["name"] and "REIT" not in x["name"].upper():
                    x["spac"] = "스팩" in x["name"]
                    archive.setdefault(x["name"], x)
            if day <= start:
                break
            time.sleep(1)
        else:
            raise ValueError(f"{key} {max_pages}페이지 내에 {start}까지 도달하지 못했습니다")
        history = accumulate(history, {key: list(archive.values())})
        print(key, len(archive), oldest)
    with tempfile.NamedTemporaryFile("w", dir=os.path.dirname(HIST), encoding="utf-8", delete=False) as stream:
        json.dump(history, stream, ensure_ascii=False, indent=1)
    os.replace(stream.name, HIST)


def main():
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec="seconds")
    reit = lambda x: "리츠" in x["name"] or "REIT" in x["name"].upper()
    fresh, errors = {}, []
    for key, fn in LISTS:
        try:
            items = [x for x in fn() if not reit(x)]     # 범위: 리츠 제외, 스팩 포함(표시)
            for x in items:
                x["spac"] = "스팩" in x["name"]
            fresh[key] = items or None
            if not items: errors.append(f"{key} 비어 있음")
        except Exception as e:
            fresh[key] = None; errors.append(f"{key} {type(e).__name__}")
    if all(v is None for v in fresh.values()):
        raise SystemExit("세 목록 모두 읽지 못했습니다. 페이지 구조가 바뀌었는지 확인하세요 (기존 파일 유지).")
    try:
        with open(OUT, encoding="utf-8") as f:
            prev = json.load(f)
    except (OSError, ValueError):
        prev = {}
    out, ok = merge_lists(prev, fresh, now)
    # point-in-time: 값이 처음 확인된 시각을 남겨, 나중에 '청약 전에 알 수 있었던 값'만으로 검증할 수 있게 한다
    for src, key, keys in (("ipo_forecast", "forecasts", ("date", "band_low", "band_high", "final_price", "amount_mil", "inst_ratio", "lockup_pct")),
                           ("ipo_sub", "subscriptions", ("start", "end", "final_price", "band_low", "band_high", "retail_ratio")),
                           ("ipo_listing", "listings", ("date", "offer", "open", "first_close", "price"))):
        if fresh.get(key) is None:
            continue
        for x in out[key]:
            pit.record(src, x["name"], {k: x.get(k) for k in keys})
            x["seen_at"] = pit.first_seen(src, x["name"])
    out.update(updated=now, source="38커뮤니케이션 (www.38.co.kr) 공모청약일정·수요예측결과·신규상장", scope="리츠 제외, 스팩 포함")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    try:
        with open(HIST, encoding="utf-8") as f:
            hist = json.load(f)
    except (OSError, ValueError):
        hist = {}
    with open(HIST, "w", encoding="utf-8") as f:
        json.dump(accumulate(hist, out), f, ensure_ascii=False, indent=1)
    print(f"청약 {len(out['subscriptions'])} · 수요예측 {len(out['forecasts'])} · 신규상장 {len(out['listings'])}건 저장", errors)
    return ok, "; ".join(errors)


if __name__ == "__main__":
    if os.environ.get("IPO_HISTORY_FROM"):
        backfill_history(dt.date.fromisoformat(os.environ["IPO_HISTORY_FROM"] + "-01"))
        raise SystemExit(0)
    try:
        ok, msg = main()
        mark("ipo", ok, msg or "")
    except BaseException as e:
        mark("ipo", False)
        raise SystemExit(f"ipo 수집 실패 ({type(e).__name__})") from None
