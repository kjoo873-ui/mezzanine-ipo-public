"""공모주 공시 원문 읽기: 증권신고서(지분증권)·[발행조건확정] 신고서·증권발행실적보고서.

표를 [[칸, ...], ...] 행 목록으로 바꿔 두고 낱말로 찾는다. 정정신고서는 앞쪽에 '정정 전' 표, 그다음 '정정 후' 표,
마지막에 본문이 오므로 같은 표가 여러 번 나오면 항상 맨 뒤의 것을 쓴다. 못 찾은 값은 None으로 둔다.
"""
import datetime as dt
import re
import dart_document as doc

DATE = re.compile(r"(\d{4})\s*[년./-]\s*(\d{1,2})\s*[월./-]\s*(\d{1,2})")
WON = re.compile(r"(\d{1,3}(?:,\d{3})+|\d+)\s*원")
BAND = re.compile(r"(\d{1,3}(?:,\d{3})+|\d+)\s*원?\s*[~∼～\-]\s*(\d{1,3}(?:,\d{3})+|\d+)\s*원")


def squeeze(value):
    return re.sub(r"\s", "", value or "")


def dates(text):
    out = []
    for m in DATE.finditer(text or ""):
        try:
            out.append(dt.date(*map(int, m.groups())).isoformat())
        except ValueError:
            continue
    return out


def won(text):
    m = WON.search(text or "")
    return float(m[1].replace(",", "")) if m else None


def tables_of(soup):
    return [rows for rows in (doc.rows_of(t) for t in soup.find_all("table")) if rows]


def is_ipo(text):
    """상장사의 일반공모 증자와 구분한다: 희망공모가를 제시하고 상장예비심사를 거친 공모만 IPO로 본다."""
    t = squeeze(text)
    return bool(re.search(r"희망공모가|공모희망가", t)) and "상장예비심사" in t and "수요예측" in t


def subscription(tables):
    """일반청약자의 청약 시작·종료일. 일반 행이 없으면 요약 표의 청약기일."""
    fallback = None
    for rows in reversed(tables):
        for i, row in enumerate(rows):
            head = squeeze(row[0])
            if head.startswith("청약기일") and len(row) > 1 and squeeze(row[1]).startswith("납입기일") and i + 1 < len(rows):
                got = dates(rows[i + 1][0])
                if got and not fallback:
                    fallback = got[0], got[-1]
            if not head.startswith("청약기일"):
                continue
            block = [row] + rows[i + 1:i + 9]
            for j, r in enumerate(block):
                if any(re.match(r"일반(청약자|투자자|공모)", squeeze(c)) for c in r[:2]):
                    got = dates(" ".join(" ".join(x) for x in block[j:j + 2]))
                    if len(got) >= 2:
                        return got[0], got[1]
                    break
    return fallback or (None, None)


def band(tables):
    for rows in reversed(tables):
        for row in rows:
            if len(row) < 2 or not re.search(r"(희망공모가|공모희망가)", squeeze(row[0])) or len(squeeze(row[0])) > 20:
                continue
            m = BAND.search(row[1])
            if m:
                return float(m[1].replace(",", "")), float(m[2].replace(",", ""))
            one = won(row[1])      # 스팩은 2,000원처럼 한 값
            if one:
                return one, one
    return None, None


def confirmed(tables):
    """청약 조건 표의 확정가액·확정총액."""
    for rows in reversed(tables):
        price = total = None
        section = ""
        for row in rows:
            line = squeeze(" ".join(row[:-1]))
            if re.search(r"주당모집", line):
                section = "price"
            elif re.search(r"(모집|매출)총액", line):
                section = "total"
            elif re.search(r"청약", line):
                section = ""
            if "확정" in line and section:
                value = won(" ".join(row[1:]))
                if section == "price":
                    price = value
                else:
                    total = value
        if price and total:
            return price, total
    for rows in reversed(tables):      # 조건 표에 확정가액 칸이 없는 신고서(스팩 등)는 공모대상별 배정 표에서 읽는다
        head = [squeeze(c) for c in rows[0]]
        if head[0] != "공모대상" or not any("총액" in c for c in head):
            continue
        price = next((won(c) for r in rows[1:] for c in r if re.match(r"\d[\d,]*\s*원", c)), None)
        last = rows[-1]
        amounts = [doc.num(c) for c in last[1:] if re.fullmatch(r"\d{1,3}(,\d{3})+\s*원?", c)]
        if price and squeeze(last[0]) in ("합계", "계") and amounts:
            return price, amounts[-1]
    return None, None


def forecast_period(tables):
    for rows in reversed(tables):
        for row in rows:
            if len(row) > 1 and re.fullmatch(r"(기관투자자)?수요예측(일시|기간|일자|일|접수일시|접수기간|참여기간|실시)?(\(?주?\d*\)?)?", squeeze(row[0])):
                got = dates(" ".join(row[1:]))
                if got:
                    first, last = got[0], got[1] if len(got) > 1 else got[0]
                    # 원문 날짜 오타(기간이 2주를 넘거나 거꾸로)는 마감일만 믿는다
                    days = (dt.date.fromisoformat(last) - dt.date.fromisoformat(first)).days
                    return (first, last) if 0 <= days <= 14 else (last, last)
    return None, None


def demand_ratio(tables):
    """수요예측 참여 내역 표의 합계 경쟁률."""
    for rows in reversed(tables):
        text = squeeze(" ".join(rows[0]))
        if "합계" not in text or not any(squeeze(r[0]).startswith("건수") for r in rows):
            continue
        for row in rows:
            if squeeze(row[0]).startswith("경쟁률"):
                value = doc.num(row[-1])
                if value is not None:
                    return value
    return None


LOCK = re.compile(r"\d+(일|개월)")


def _lock_rows(rows):
    """[(이름, 신청 수량)] — 줄 이름이 있는 표에서 확약 기간별 행과 합계 행만."""
    out = []
    for row in rows:
        head = squeeze(row[0])
        if len(row) >= 4 and (head.endswith("확약") or head in ("합계", "계", "총계") or (LOCK.search(head) and len(head) < 12)):
            out.append((head, row))
    return out


def _unlabelled(rows):
    return [r for r in rows if len(r) >= 6 and all(re.fullmatch(r"-|[\d,.]+", squeeze(c)) for c in r)]


def demand_lockup(tables):
    """의무보유확약 신청 비율(%) = 확약을 건 신청 수량 / 전체 신청 수량. 합계 열은 맨 오른쪽 (건수, 수량, 가격)이다.
    합계 열이 별도 표로 떨어져 줄 이름이 없으면, 바로 앞 표의 줄 이름을 같은 순서로 붙인다."""
    for i in range(len(tables) - 1, -1, -1):
        rows = tables[i]
        labelled = _lock_rows(rows)
        if not any(h.endswith("미확약") for h, _ in labelled) or not any("신청가격" in squeeze(" ".join(r)) for r in rows):
            continue
        first = rows.index(labelled[0][1])
        head = squeeze(" ".join(" ".join(r) for r in rows[:first]))
        pairs = labelled
        if "합계" not in head:
            after = tables[i + 1] if i + 1 < len(tables) else []
            values = _unlabelled(after)
            if "합계" not in squeeze(" ".join(" ".join(r) for r in after[:2])) or len(values) != len(labelled):
                continue
            pairs = [(h, v) for (h, _), v in zip(labelled, values)]
        total = next((doc.num(r[-2]) for h, r in pairs if h in ("합계", "계", "총계")), None)
        locked = sum(doc.num(r[-2]) or 0 for h, r in pairs if LOCK.search(h) and not h.endswith("미확약"))
        if total:
            return round(locked / total * 100, 2)
    return None


def underwriters(tables):
    for rows in reversed(tables):
        head = squeeze(" ".join(rows[0]))
        if not head.startswith("인수") or "인수수량" not in head or "인수대가" not in head:
            continue
        names = []
        for row in rows[1:]:
            role = squeeze(row[0])
            if len(row) < 4 or not re.search(r"대표|인수|주선|공동|주관", role):
                continue
            name = re.sub(r"㈜|\(주\)|주식회사", "", row[1]).strip()
            name = re.sub(r"^㈜?비엔케이", "BNK", re.sub(r"^케이비", "KB", re.sub(r"^엔에이치", "NH", re.sub(r"^아이비케이", "IBK", name))))
            if name and name not in names:
                names.append(name)
        if names:
            return ",".join(names)
    return None


def registration(tables, text):
    start, end = subscription(tables)
    low, high = band(tables)
    first, last = forecast_period(tables)
    return dict(start=start, end=end, band_low=low, band_high=high, forecast_start=first, forecast_end=last,
                underwriters=underwriters(tables))


def confirmation(tables, text):
    price, total = confirmed(tables)
    return dict(registration(tables, text), final_price=price, amount=total,
                inst_ratio=demand_ratio(tables), lockup_pct=demand_lockup(tables))


def unit_total(tables):
    """청약단위별 표의 청약수량 합계."""
    for rows in tables:
        if not any(squeeze(r[0]).startswith("청약단위") for r in rows[:4]):
            continue
        for row in rows:
            if squeeze(row[0]) in ("합계", "계", "총계", "소계") and len(row) > 2:
                return doc.num(row[2])
    return None


def result(tables, text):
    """증권발행실적보고서: 일반 청약 경쟁률(청약 수량 / 처음 배정 수량)과 상장 예정일."""
    ratio = None
    for rows in tables:
        if "최초배정" not in squeeze(" ".join(rows[0])):
            continue
        for row in rows:
            if re.match(r"일반(투자자|청약자|공모)", squeeze(row[0])) and len(row) >= 5:
                allotted, asked = doc.num(row[1]), doc.num(row[4])
                if allotted and asked:
                    # 청약 수량 칸에 배정 수량을 적은 보고서가 있어, 청약단위별 표의 합계가 더 크면 그 값을 쓴다
                    ratio = round(max(asked, unit_total(tables) or 0) / allotted, 2)
    m = re.search(r"상장일\s*\(\s*매매\s*개시일?\s*\)\s*[:：]?\s*(\d{4}\s*[년./-]\s*\d{1,2}\s*[월./-]\s*\d{1,2})", text)
    return dict(retail_ratio=ratio, list_date=(dates(m[1]) or [None])[0] if m else None)
