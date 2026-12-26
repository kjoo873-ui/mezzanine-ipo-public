"""공시 접수번호 기준으로 인수 기관만 갱신한다. 금액·발행 조건·원본 명의는 유지."""
import argparse
import json
import datetime as dt
import os
import re
import time
from collections import defaultdict
from pathlib import Path

import dart_document as doc
import institutions as inst
from aggregate import briefs

DATA = Path(__file__).resolve().parents[1] / "site" / "data"


def update(rows, fetch=None, start="", end="", named_only=False):
    groups = defaultdict(list)
    for row in rows:
        receipt = row["rcept_no"]
        month = receipt[:4] + "-" + receipt[4:6]
        name = inst.compact(row["name"])
        is_fund = inst.TRUST.search(name) or inst.FUND.search(name)
        selected = start <= month and (not end or month <= end)
        if "institution" not in row or (selected and not is_fund):
            inst.identify(row)
        if fetch and selected and is_fund:
            if not named_only or inst.inline_title(name) or re.search("Fund", name, re.I):
                groups[receipt].append(row)
    for receipt, group in groups.items():
        soup = fetch(receipt)
        if soup is None:
            raise RuntimeError(f"{receipt} 원문 조회 실패")
        index = inst.manager_index(soup)
        by_name = defaultdict(list)
        for candidate in doc.investors(soup):
            by_name[inst.compact(candidate["name"])].append(candidate)
        for row in group:
            matches = by_name[inst.compact(row["name"])]
            clue = matches[0] if len(matches) == 1 else {}
            inst.identify(row, index, clue.get("note"), clue.get("gp"))
    inst.reconcile_funds(rows)


def fetch_doc(receipt):
    time.sleep(0.35)
    return doc.fetch_text(os.environ["DART_API_KEY"], receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--named-only", action="store_true", default=os.getenv("NAMED_ONLY") == "true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--start", default=os.getenv("BACKFILL_FROM", ""))
    parser.add_argument("--end", default=os.getenv("BACKFILL_TO", ""))
    args = parser.parse_args()
    for month in (args.start, args.end):
        if month:
            dt.date.fromisoformat(month + "-01")
    if args.end and args.start > args.end:
        parser.error("시작월이 종료월보다 늦습니다")
    if not args.offline and not os.getenv("DART_API_KEY"):
        parser.error("DART_API_KEY가 필요합니다")
    investors = json.loads((DATA / "investors.json").read_text(encoding="utf-8"))
    if (DATA / "deals.json").is_file() and json.loads((DATA / "deals.json").read_text(encoding="utf-8")).get("public_view"):
        parser.error("기관 표시명만 저장된 공개본입니다. DART 원문 백필(refresh=true)을 사용하세요.")
    rows = investors["rows"]
    original = [(v["deal_id"], v["rcept_no"], v["name"], v["amount"]) for v in rows]
    update(rows, None if args.offline else fetch_doc, args.start, args.end, args.named_only)
    if original != [(v["deal_id"], v["rcept_no"], v["name"], v["amount"]) for v in rows]:
        raise ValueError("원문 명의 또는 배정 정보 변경")
    for v in rows:
        if inst.TRUST.search(inst.compact(v["name"])) and re.search("증권|은행|신탁|수탁", v["institution"] or ""):
            raise ValueError(f"{v['rcept_no']} 신탁 명의 표시 오류")
    monthly = json.loads((DATA / "monthly.json").read_text(encoding="utf-8"))
    deals = json.loads((DATA / "deals.json").read_text(encoding="utf-8"))["deals"]
    official = monthly["official"]
    official["briefs"] = briefs(deals, rows, [m["month"] for m in official["rows"]][-25:])
    for filename, obj in (("investors.json", investors), ("monthly.json", monthly)):
        path = DATA / filename
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    print("배정", len(rows), "운용사 미확인", sum(v["institution"] == "운용사 미확인" for v in rows))


if __name__ == "__main__":
    main()
