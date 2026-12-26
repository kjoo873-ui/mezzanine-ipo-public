"""메자닌·유상증자·공모주 관련 뉴스 제목을 모아 site/data/news.json에 저장 (구글 뉴스 RSS 검색).

기사 본문은 가져오지 않고 제목·언론사·날짜·링크만 저장합니다.
"""
import json, os, re, datetime as dt
from email.utils import parsedate_to_datetime
from urllib.parse import quote
import xml.etree.ElementTree as ET
import requests
from status import mark

OUT = os.path.join(os.path.dirname(__file__), "..", "site", "data", "news.json")
QUERIES = {
    "메자닌": ["전환사채 발행", "교환사채", "신주인수권부사채", "메자닌 펀드", "상환전환우선주"],
    "유상증자": ["유상증자 결정", "유상증자 금감원 정정", "주주배정 유상증자"],
    "공모주": ["공모주 수요예측", "IPO 상장 공모가", "공모주 청약"],
    "제도": ["상법 개정 자사주", "증권신고서 심사", "코벤펀드"],
}
KEEP_DAYS = 30


def fetch(q):
    url = f"https://news.google.com/rss/search?q={quote(q + ' when:7d')}&hl=ko&gl=KR&ceid=KR:ko"
    r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (dashboard news)"})
    r.raise_for_status()
    for item in ET.fromstring(r.content).iter("item"):
        title = item.findtext("title") or ""
        src = item.findtext("source") or ""
        title = re.sub(rf"\s*-\s*{re.escape(src)}$", "", title) if src else title
        try:
            when = parsedate_to_datetime(item.findtext("pubDate")).astimezone(dt.timezone(dt.timedelta(hours=9)))
        except Exception:
            continue
        yield dict(title=title.strip(), source=src, date=when.strftime("%Y-%m-%d"), link=item.findtext("link"))


def main():
    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f).get("items", [])
    except (OSError, ValueError):
        old = []
    seen, items = set(), []
    for cat, qs in QUERIES.items():
        for q in qs:
            try:
                for n in fetch(q):
                    key = re.sub(r"\W", "", n["title"])[:40]
                    if key not in seen:
                        seen.add(key); items.append(dict(n, category=cat))
            except Exception as e:
                print("뉴스 실패", q, type(e).__name__)
    for n in old:  # 이전에 모은 것 중 기간 안의 것은 유지
        key = re.sub(r"\W", "", n["title"])[:40]
        if key not in seen:
            seen.add(key); items.append(n)
    cutoff = (dt.date.today() - dt.timedelta(days=KEEP_DAYS)).isoformat()
    items = sorted([n for n in items if n["date"] >= cutoff], key=lambda n: n["date"], reverse=True)[:120]
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(dict(updated=dt.datetime.now().isoformat(timespec="seconds"), items=items), f, ensure_ascii=False, indent=1)
    print(f"뉴스 {len(items)}건 저장")


if __name__ == "__main__":
    try:
        main(); mark("news", True)
    except Exception as e:
        mark("news", False)
        raise SystemExit(f"news 수집 실패 ({type(e).__name__})") from None
