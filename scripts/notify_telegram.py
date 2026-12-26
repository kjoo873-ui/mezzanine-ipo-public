"""매일 텔레그램 브리핑: 오늘 신규 발행 / 주요 조건 변경·철회 / 다음 영업일 일정.

같은 공시를 다시 수집해도 두 번 보내지 않도록 state/telegram_sent.json 에 보낸 항목 키를 남긴다.
  - 신규: 거래 id + 최초 접수번호
  - 변경·철회: 거래 id + 최근 접수번호 (+ 철회 접수번호)
  - 일정: 날짜 + 종류 + 회사
환경변수 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID 가 없으면 아무것도 보내지 않는다(DRY_RUN=1 이면 내용만 출력).
"""
import json, os, datetime as dt
import requests
from institutions import label

ROOT = os.path.join(os.path.dirname(__file__), "..")
DATA = os.path.join(ROOT, "site", "data")
LEDGER = os.path.join(ROOT, "state", "telegram_sent.json")
TOKEN, CHAT = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
SITE = os.environ.get("SITE_URL", "")
KST = dt.timezone(dt.timedelta(hours=9))


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def eok(v):
    return "-" if not v else f"{v / 1e8:,.0f}억"


def won(v):
    return "-" if v is None else f"{int(v):,}원"


def next_business_day(d):
    d += dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def fv(key, v):
    if v is None:
        return "-"
    if isinstance(v, (int, float)):
        return eok(v) if v >= 1e7 else f"{int(v):,}" + ("주" if key == "shares" else "원" if key in ("conv_price", "issue_price") else "")
    return v[5:].replace("-", "/") if len(str(v)) == 10 and str(v)[4] == "-" else str(v)


def kind_label(d, f):
    if f["type"] == "가격 조정": return "전환가 조정"
    if f["type"] in ("발행가 확정", "신고서 정정"): return "유증 " + f["type"]
    if f.get("investor_changes") or any(c.get("key") == "pay_date" for c in f.get("changes", [])): return "인수자·납입일 변경"
    return "조건 정정"


def nm(d):
    """회사 상품 회차: 같은 회사의 여러 회차를 구분한다."""
    return f'{d["corp_name"]} {d["product"]}' + (f' {d["series"]}회' if d.get("series") else "")


def names(xs, n=3):
    xs = list(xs)
    return ", ".join(xs[:n]) + (f" 외 {len(xs) - n}곳" if len(xs) > n else "")


def group_sched(rows):
    """같은 일정끼리 묶어 한 줄로: '풋 청구 시작 (3) A CB 2회, B CB, C EB'"""
    by = {}
    for label, who in rows:
        by.setdefault(label, []).append(who)
    return [f'· {label} ({len(w)}): {names(w, 8)}' if len(w) > 1 else f'· {w[0]} {label}' for label, w in by.items()]


def next_check(d, today):
    return next((s for s in d.get("schedule", []) if s["date"] >= today), None)


def build(today, deals, invs, ipo, sent):
    """'오늘 달라진 딜'과 같은 기준: 오늘 접수된 공시(신규·정정·가격 조정·발행가 확정)와 수요예측 결과, 다음 영업일 일정."""
    t, nb = today.isoformat(), next_business_day(today).isoformat()
    by_deal = {}
    for v in invs:
        by_deal.setdefault(v["deal_id"], []).append(v)
    new, chg, sched, keys = [], [], [], []
    for d in deals:
        k = f'new:{d["id"]}:{d["first_rcept_no"]}'
        if d["first_rcept_dt"] == t and not d.get("first_is_correction") and k not in sent:   # 기존 회차 정정은 신규가 아님
            who = names(sorted({label(v) for v in by_deal.get(d["id"], []) if label(v)})) or "인수자 확인 전"
            tail = f'전환가 {won(d.get("conv_price"))} · 인수 {who}' if d["group"] == "메자닌" else f'{d["product"]}{" · 소액공모" if d.get("small_offering") else ""}'
            new.append(f'· {nm(d)} {eok(d.get("amount"))} · {tail}'); keys.append(k)
        if d.get("status") == "철회" and d.get("withdrawn_dt") == t:
            k = f'wd:{d["id"]}:{d.get("withdrawn_rcept_no")}'
            if k not in sent:
                chg.append(f'· [철회] {nm(d)} {eok(d.get("amount"))}'); keys.append(k)
        today_f = [f for f in d.get("filings", []) if f["rcept_dt"] == t and f["type"] != "최초 결정"]
        has_detail = any(f.get("changes") or f.get("investor_changes") for f in today_f)
        for f in today_f:
            if has_detail and not (f.get("changes") or f.get("investor_changes")):
                keys.append(f'chg:{d["id"]}:{f["rcept_no"]}'); continue   # 같은 날 내용 있는 정정이 따로 있으면 빈 줄은 생략
            k = f'chg:{d["id"]}:{f["rcept_no"]}'
            if k in sent:
                continue
            parts = [f'{c["field"]} {fv(c.get("key"), c["before"])}→{fv(c.get("key"), c["after"])}' for c in f.get("changes", [])]
            parts += [f'인수자 {x["kind"]} {label(x)}' for x in f.get("investor_changes", []) if label(x)]
            if any(c.get("key") == "pay_date" for c in f.get("changes", [])) and d.get("postpone_count"):
                parts.append(f'연기 {d["postpone_count"]}회째')
            nc = next_check(d, t)
            chg.append(f'· [{kind_label(d, f)}] {nm(d)}: {"; ".join(parts) or "정정 공시(원문 확인)"}'
                       + (f' · 다음 확인 {fv("d", nc["date"])} {nc["label"]}' if nc else "")); keys.append(k)
        if d.get("status") != "철회":
            for s_ in d.get("schedule", []):
                if s_["date"] == nb:
                    k = f'ev:{nb}:{s_["label"]}:{d["id"]}'
                    if k not in sent:
                        sched.append((s_["label"], nm(d))); keys.append(k)
            if not d.get("schedule"):
                for date, what in ((d.get("pay_date"), "납입"), (d.get("conv_start"), "전환청구 시작")):
                    k = f'ev:{nb}:{what}:{d["id"]}'
                    if date == nb and k not in sent:
                        sched.append((what, nm(d))); keys.append(k)
    subs = {s["name"]: s for s in ipo.get("subscriptions", [])}
    for f in ipo.get("forecasts", []):
        k = f'fc:{f["name"]}'
        if (f.get("seen_at") or "")[:10] == t and k not in sent:
            s = subs.get(f["name"])
            chg.append(f'· [수요예측] {f["name"]} 확정가 {won(f.get("final_price"))} (밴드 {won(f.get("band_low"))}~{won(f.get("band_high"))}) · 기관 {f.get("inst_ratio") or "-"}:1 · 확약 {f.get("lockup_pct") if f.get("lockup_pct") is not None else "-"}%'
                       + (f' · 청약 {fv("d", s["start"])}' if s else "")); keys.append(k)
    for s in ipo.get("subscriptions", []):
        if s["start"] == nb:
            k = f'ev:{nb}:청약:{s["name"]}'
            if k not in sent:
                sched.append((f'공모 청약 시작', f'{s["name"]}(~{s["end"][5:]})')); keys.append(k)
    for l in ipo.get("listings", []):
        if l["date"] == nb:
            k = f'ev:{nb}:상장:{l["name"]}'
            if k not in sent:
                sched.append(("상장", f'{l["name"]}(공모가 {won(l.get("offer"))})')); keys.append(k)
    parts = []
    if chg: parts += ["✏️ 오늘 달라진 딜"] + chg
    if new: parts += ["", "🆕 오늘 신규 발행"] + new
    if sched: parts += ["", f"📅 다음 영업일({nb[5:]}) 일정"] + group_sched(sched)
    return "\n".join(parts).strip(), keys


def main():
    today = dt.datetime.now(KST).date()
    deals = load(os.path.join(DATA, "deals.json"), {}).get("deals", [])
    invs = load(os.path.join(DATA, "investors.json"), {}).get("rows", [])
    ipo = load(os.path.join(DATA, "ipo.json"), {})
    sent = set(load(LEDGER, []))
    text, keys = build(today, deals, invs, ipo, sent)
    if not text:
        print("보낼 새 항목 없음"); return
    text = f"[메자닌·공모주 {today:%m/%d}]\n" + text + (f"\n\n{SITE}" if SITE else "")
    if os.environ.get("DRY_RUN") == "1":
        print(text); return
    if not (TOKEN and CHAT):
        print("텔레그램 미설정"); return
    for i in range(0, len(text), 3900):
        requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                      json={"chat_id": CHAT, "text": text[i:i + 3900], "disable_web_page_preview": True}, timeout=30).raise_for_status()
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    with open(LEDGER, "w", encoding="utf-8") as f:
        json.dump(sorted(sent | set(keys))[-5000:], f, ensure_ascii=False)
    print(f"텔레그램 전송 {len(keys)}건")


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException:
        raise SystemExit("텔레그램 전송 실패") from None
