"""DART 공시 원문(document.xml)에서 정형 API에 없는 항목을 뽑는다.

- 인수자(발행 대상자) 표: 이름, 회사와의 관계, 금액(또는 주식수), 비고의 업무집행사원(GP)
- 인수 법인·조합의 최대주주(최대출자자)
- 우선주 종류(RCPS/CPS)와 전환가·리픽싱 하한 (유상증자 원문)
원문 표 모양은 회사마다 조금씩 달라서, 표 머리글의 낱말로 열을 찾고 못 찾으면 빈 값으로 둔다.
"""
import io, re, time, zipfile
import datetime as dt
import requests
import institutions
from bs4 import BeautifulSoup

URL = "https://opendart.fss.or.kr/api/document.xml"
MAX_DIGITS = 15   # 원 단위 금액으로 999조원까지. 이보다 길면 숫자 하나가 아니다


def fetch_text(key, rcept_no):
    """원문 zip을 받아 본문 XML들을 하나의 BeautifulSoup으로 돌려준다."""
    for i in range(3):   # 일시적인 지연은 다시 시도
        try:
            r = requests.get(URL, params={"crtfc_key": key, "rcept_no": rcept_no}, timeout=60)
            break
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if i == 2:
                raise RuntimeError("DART 원문 연결 실패") from None
            time.sleep(15 * (i + 1))
        except requests.RequestException:
            raise RuntimeError("DART 원문 요청 실패") from None
    if not r.ok:
        raise RuntimeError(f"DART 원문 HTTP {r.status_code}")
    if not r.content.startswith(b"PK"):  # 오류 응답은 zip이 아니라 XML 메시지
        return None
    z = zipfile.ZipFile(io.BytesIO(r.content))
    parts = []
    for name in sorted(z.namelist()):
        raw = z.read(name)
        for enc in ("utf-8", "euc-kr", "cp949"):
            try:
                parts.append(raw.decode(enc)); break
            except UnicodeDecodeError:
                continue
    return BeautifulSoup("\n".join(parts), "html.parser")


def clean(t):
    return re.sub(r"\s+", " ", t or "").strip()


def num(t):
    t = re.sub(r"[^\d.]", "", t or "")
    if len(t.split(".")[0]) > MAX_DIGITS:   # 여러 칸의 숫자가 한 칸에 이어 붙은 경우. 그대로 읽으면 무한대까지 커진다
        return None
    try:
        return float(t) if t else None
    except ValueError:
        return None


def rows_of(table):
    out = []
    for tr in table.find_all("tr"):
        cells = [clean(c.get_text(" ")) for c in tr.find_all(["td", "th", "te", "tu"])]
        if any(cells):
            out.append(cells)
    return out


def find_col(header, *words):
    for i, h in enumerate(header):
        hs = h.replace(" ", "")
        if any(w in hs for w in words):
            return i
    return None


def investor_table(soup):
    """대상자 열과 수량/금액 열이 별개인 표만 허용한다."""
    target = []
    for table in soup.find_all("table"):
        rows = rows_of(table)
        for index, header in enumerate(rows[:2]):
            name = find_col(header, "대상자", "배정대상")
            value = find_col(header, "총액", "금액", "주식수", "배정주식")
            if name is not None and value is not None and name != value:
                target = rows[index:]
                break
    return target


def quantity(value, header):
    # 날짜·비고·각주 숫자가 금액에 섞이지 않도록 셀 전체를 검사한다.
    match = re.fullmatch(r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.0+)?\s*(백만원|천원|원|주)?", value.strip())
    if not match:
        return None
    unit = match[2] or header.replace(" ", "")
    scale = 1000000 if "백만원" in unit else 1000 if "천원" in unit else 1
    return int(match[1].replace(",", "")) * scale


def issue_terms(soup):
    """결정 본문에서 원화 권면총액과 납입일을 보완한다."""
    terms = {}
    for table in soup.find_all("table"):
        for row in rows_of(table):
            if len(row) != 2:
                continue
            label, value = row
            label = re.sub(r"^\d+[.)]?", "", label.replace(" ", ""))
            if re.fullmatch(r"(?:사채의?)?권면(?:\(전자등록\))?총액\((?:원|천원|백만원)\)", label):
                amount = quantity(value, label)
                if amount:
                    terms["amount"] = amount
            if label in ("납입일", "납입기일", "납입예정일"):
                match = re.fullmatch(r"(\d{4})[년./-]\s*(\d{1,2})[월./-]\s*(\d{1,2})일?", value)
                if match:
                    try:
                        terms["pay_date"] = dt.date(*map(int, match.groups())).isoformat()
                    except ValueError:
                        continue
    return terms


def payment_sentence(name):
    return bool(re.search(r"\d{4}년.*납입.*(?:예정|진행)", name))


def investors(soup):
    target = investor_table(soup)
    if not target:
        return []
    head = target[0]
    c_name = find_col(head, "대상자명", "대상자", "배정대상", "성명", "명칭")
    c_rel = find_col(head, "관계")
    c_amt = find_col(head, "총액", "금액")
    c_shr = find_col(head, "주식수", "배정주식")
    c_note = find_col(head, "비고")
    out = []
    for r in target[1:]:
        if len(r) < 2 or (c_name is not None and c_name >= len(r)):
            continue
        name = r[c_name or 0]
        if not name or payment_sentence(name) or name in ("-", "합계", "계") or "합계" in name:
            continue
        note = r[c_note] if c_note is not None and c_note < len(r) else ""
        gp = re.search(r"업무집행(?:사원|조합원|자)\s*[:：]?\s*([^\s,()]+(?:\([^)]*\))?[^\s,]*)", note)
        out.append(dict(
            name=name,
            relation=(r[c_rel] if c_rel is not None and c_rel < len(r) else "") or "-",
            amount=quantity(r[c_amt], head[c_amt]) if c_amt is not None and c_amt < len(r) else None,
            shares=quantity(r[c_shr], head[c_shr]) if c_shr is not None and c_shr < len(r) else None,
            gp=gp[1].strip() if gp else None, note=note,
        ))
    return out


def major_holders(soup):
    """'권리 행사로 주주가 되는 경우' 기본정보 표에서 법인·조합별 최대주주를 뽑는다 (이름 → (최대주주, 지분%))."""
    res = {}
    for t in soup.find_all("table"):
        rs = rows_of(t)
        if len(rs) < 3:
            continue
        head = " ".join(rs[0] + rs[1]).replace(" ", "")
        if "최대주주" not in head and "최대출자자" not in head:
            continue
        for r in rs[2:]:
            vals = [v for v in r if v and v != "-"]
            if len(vals) >= 3 and re.fullmatch(r"[\d.]+", vals[-1] or ""):
                res.setdefault(r[0], (vals[-2], num(vals[-1])))
    return res


def preferred_terms(soup):
    """유상증자 원문에서 우선주 종류와 전환가·리픽싱 하한을 찾는다."""
    text = clean(soup.get_text(" "))
    kind = "RCPS" if re.search(r"상환\s*전환\s*우선주|RCPS", text) else "CPS" if re.search(r"전환\s*우선주|CPS", text) else None
    conv = re.search(r"전환\s*(?:가액|가격)[^\d]{0,15}(?:1\s*주당\s*)?([\d,]{3,})\s*원", text)
    floor = re.search(r"(?:최저\s*조정\s*가액|하한)[^\d]{0,40}([\d,]{3,})\s*원", text)
    floor_pct = re.search(r"(?:최초\s*)?전환\s*가액의\s*(\d{2})\s*%", text)
    return dict(kind=kind, conv_price=num(conv[1]) if conv else None,
                refix_floor=num(floor[1]) if floor else None,
                refix_floor_pct=float(floor_pct[1]) if floor_pct else None)


TYPES = [
    (r"증권(?!금융)", "증권사"),
    (r"자산운용|투자자문", "운용사"),
    (r"신기술", "신기사 조합"),
    (r"벤처캐피탈|인베스트먼트|창업투자|벤처투자", "VC"),
    (r"캐피탈", "캐피탈"),
    (r"은행|보험|저축", "금융기관"),
    (r"사모투자합자|PEF|사모투자전문", "PEF"),
    (r"조합|펀드|투자신탁", "조합·펀드"),
    (r"\(주\)|주식회사|㈜|유한회사|Ltd|Inc|Corp", "일반법인"),
]


def classify(name, gp=None):
    if gp:  # 조합·펀드는 운용하는 GP의 업종으로 분류
        g = classify(gp)
        return f"{g} 조합" if g not in ("기타", "일반법인") else "조합·펀드"
    for pat, label in TYPES:
        if re.search(pat, name, re.I):
            return label
    if re.fullmatch(r"[가-힣]{2,4}", name.replace(" ", "")):
        return "개인"
    return "기타"


FUNDLIKE = r"조합|펀드|투자신탁|사모|합자회사|PEF|신탁|유한회사"
UNCONFIRMED = "미확인"


def strip_corp(t):
    return re.sub(r"\(주\)|㈜|주식회사", "", t or "").strip()


def split_fund(inv):
    """공시상 인수자명을 (운용사·GP, 펀드·조합명)으로 나눈다.
    - 비고에 업무집행사원이 있으면 그것이 GP
    - 'X자산운용(Y펀드)'처럼 운용사 이름이 앞에 있으면 X가 운용사, Y가 펀드
    - 펀드·조합인데 운용사를 못 찾으면 '미확인' (운용사 순위가 왜곡되지 않게)
    - 증권사·운용사·일반법인·개인이 직접 인수하면 자기 자신이 운용 주체
    """
    name = inv["name"]
    if institutions.TRUST.search(institutions.compact(name)):
        return institutions.explicit_manager(name) or UNCONFIRMED, name
    if inv.get("gp"):
        return strip_corp(inv["gp"]), name
    m = re.match(r"(.*?(?:자산운용|투자자문|증권|캐피탈|인베스트먼트|파트너스|벤처캐피탈|창업투자))\s*(?:\(주\)|㈜|주식회사)?\s*[\(（](.+)[\)）]\s*$", name)
    if m:
        return strip_corp(m[1]), m[2].strip()
    if re.search(FUNDLIKE, name):
        return UNCONFIRMED, name
    return strip_corp(name), ""


def manager_of(inv):
    return split_fund(inv)[0]


def puts(soup):
    """조기상환청구권(Put) 표에서 (청구 시작일, 종료일) 목록을 뽑는다."""
    out = []
    date = r"(\d{4})\D{1,3}(\d{1,2})\D{1,3}(\d{1,2})"
    for t in soup.find_all("table"):
        rs = rows_of(t)
        if not rs:
            continue
        head = " ".join(" ".join(r) for r in rs[:2]).replace(" ", "")
        if "조기상환" not in head or not ("청구기간" in head or "시작" in head or "부터" in head):
            continue
        for r in rs[1:]:
            ds = re.findall(date, " ".join(r))
            if len(ds) >= 2:
                f = lambda d: f"{d[0]}-{int(d[1]):02d}-{int(d[2]):02d}"
                out.append(dict(start=f(ds[0]), end=f(ds[1]), pay=f(ds[2]) if len(ds) > 2 else None))
        if out:
            break
    return out


CALL_PATS = [
    r"Call\s*option\s*\(?\s*(\d{1,3}(?:\.\d+)?)\s*%",                                        # '최대 150억원(Call option 30%)'
    r"(?:권면|전자등록|발행)\s*(?:\(전자등록\))?\s*(?:총\s*액|총\s*금액|금액|원금)\s*(?:의|중)?\s*(\d{1,3}(?:\.\d+)?)\s*%",
    r"(\d{1,3}(?:\.\d+)?)\s*%\s*(?:에\s*해당|를\s*초과|이내|범위|한도|에\s*대하여)",
]


def call_ratio(soup):
    """매도청구권(Call Option) 한도(권면 대비 %). 조항이 여러 곳(요약 표·옵션 사항·기타 참고사항)에 나오므로
    나오는 곳마다 앞에서부터 찾는다. 조항이 없거나 비율을 못 찾으면 None."""
    t = clean(soup.get_text(" "))
    for m in list(re.finditer(r"매도\s*청구권|콜\s*옵션|Call\s*Option", t, re.I))[:12]:
        w = t[m.start(): m.start() + 900]
        for pat in CALL_PATS:
            r = re.search(pat, w, re.I)
            if r and 0 < float(r[1]) <= 100:
                return float(r[1])
    return None


def _table_rows(soup, test):
    """머리글이 test(머리글 문자열)를 만족하는 마지막 표의 행들."""
    found = None
    for t in soup.find_all("table"):
        rs = rows_of(t)
        if rs and test(" ".join(" ".join(r) for r in rs[:2]).replace(" ", "")):
            found = rs
    return found or []


def evidence(soup):
    """값 옆에 보여 줄 '근거 표' (원문 그대로의 셀 텍스트). site/data/evidence/<접수번호>.json 으로 저장된다."""
    inv = investor_table(soup)
    put = _table_rows(soup, lambda h: "조기상환" in h and any(w in h for w in ("청구기간", "시작", "부터")))
    call = _table_rows(soup, lambda h: "매도청구" in h or "콜옵션" in h.lower())
    out = {"investors": inv[:40], "puts": put[:30], "calls": call[:30]}
    return {k: v for k, v in out.items() if v}


def disclosed_discount(soup):
    """증권신고서·결정 공시 본문에 적힌 할인율(%). '공시상 할인율'로만 쓰고, 시장가 대비 할인율과 섞지 않는다."""
    m = re.search(r"할인율\s*[:：]?\s*(\d{1,2}(?:\.\d+)?)\s*%", clean(soup.get_text(" ")))
    return float(m[1]) if m else None


def _span_rows(table):
    """colspan을 펼친 행들. 머리글 칸과 값 칸의 위치를 맞추는 데 쓴다."""
    out = []
    for tr in table.find_all("tr"):
        cells = []
        for c in tr.find_all(["td", "th", "te", "tu"]):
            try:
                n = max(1, min(int(c.get("colspan") or 1), 20))
            except ValueError:
                n = 1
            cells += [clean(c.get_text(" "))] * n
        if any(cells):
            out.append(cells)
    return out


def _series_cell(v):
    m = re.fullmatch(r"\D{0,3}?(\d{1,4})\s*(?:회차?)?", (v or "").strip())
    return m[1] if m else None


DATE_CELL = re.compile(r"(?:19|20)\d{2}\s*[-./년]\s*\d{1,2}\s*[-./월]\s*\d{1,2}")


def refix(soup):
    """'전환가액의조정'·'행사가액조정' 공시에서 회차별 조정 전후 가격과 전환 가능 주식 수를 뽑는다.
    한 표 안에 '1. 조정에 관한 사항(가액)'과 '2. 전환가능주식수 변동'이 같이 있고, 두 머리글 모두 '조정전·조정후'라서
    머리글이 '가액'인지 '주식수'인지로 구분한다. 맨 앞 구역 이름 칸(rowspan)이 값 행에는 없으므로 머리글을 오른쪽 끝에 맞춘다."""
    text = clean(soup.get_text(" "))
    apply = re.search(r"조정\s*가액\s*적용\s*일[^\d]{0,10}(\d{4})\D{1,3}(\d{1,2})\D{1,3}(\d{1,2})", text)
    reason = re.search(r"조정\s*사유\s*[:：]?\s*(.{2,60}?)(?:\s\d\.|\s조정\s*가액|$)", text)
    by = {}
    order = []
    for table in soup.find_all("table"):
        head, kind = None, None
        for r in _span_rows(table):
            joined = "".join(r).replace(" ", "")
            if "조정전" in joined and "조정후" in joined:
                head = r
                kind = "shares" if "주식수" in joined else "price" if ("가액" in joined or "가격" in joined) else None
                continue
            if head is None or kind is None:
                continue
            h = head[-len(r):] if len(head) > len(r) else head
            ci, bi, ai = find_col(h, "회차"), find_col(h, "조정전"), find_col(h, "조정후")
            if bi is None or ai is None or bi >= len(r) or ai >= len(r):
                continue
            if DATE_CELL.search(r[bi]) or DATE_CELL.search(r[ai]):   # 같은 표 아래쪽의 '조정가액 적용일' 줄
                continue
            b, a = num(r[bi]), num(r[ai])
            if not (b and a):
                continue
            ser = _series_cell(r[ci]) if ci is not None and ci < len(r) else None
            if ser not in by:
                by[ser] = dict(series=ser, before=None, after=None, outstanding=None, shares_before=None, shares_after=None)
                order.append(ser)
            row = by[ser]
            if kind == "price":
                row["before"], row["after"] = b, a
            else:
                row["shares_before"], row["shares_after"] = int(b), int(a)
            oi = find_col(h, "권면", "잔액", "미전환사채", "미행사", "미교환")
            if oi is not None and oi < len(r) and oi not in (bi, ai) and num(r[oi]):
                row["outstanding"] = num(r[oi])
    out = [by[k] for k in order if by[k]["before"] and by[k]["after"]]
    if not out:  # 표 대신 문장으로 적힌 경우: '조정전 전환가액 : 3,355원'
        b = re.search(r"조정\s*전\s*(?:전환|행사|교환)\s*가액[^\d]{0,15}([\d,]{2,})", text)
        a = re.search(r"조정\s*후\s*(?:전환|행사|교환)\s*가액[^\d]{0,15}([\d,]{2,})", text)
        s = re.search(r"(\d+)\s*회차?", text)
        bal = re.search(r"미(?:전환|행사|교환)\s*사채[^\d]{0,30}([\d,]{4,})", text)
        if b and a:
            out.append(dict(series=s[1] if s else None, before=num(b[1]), after=num(a[1]),
                            outstanding=num(bal[1]) if bal else None, shares_before=None, shares_after=None))
    for o in out:
        if o["outstanding"]:
            o["shares_before"] = o["shares_before"] or int(o["outstanding"] // o["before"])
            o["shares_after"] = o["shares_after"] or int(o["outstanding"] // o["after"])
        o["apply_date"] = f"{apply[1]}-{int(apply[2]):02d}-{int(apply[3]):02d}" if apply else None
        o["reason"] = reason[1].strip() if reason else None
    return out


def original_filing_date(soup):
    """정정신고서 앞부분의 '정정대상 공시서류의 최초제출일 : 2024년 06월 18일'을 읽는다."""
    t = clean(soup.get_text(" "))[:3000]
    m = re.search(r"최초\s*제출일\s*[:：]?\s*(\d{4})\s*[년.\-]\s*(\d{1,2})\s*[월.\-]\s*(\d{1,2})", t)
    return f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}" if m else None


def series(soup):
    """주요사항보고서(사채 발행결정) 원문에서 회차를 읽는다. 정정공시는 앞의 정정표를 건너뛰고 본문 표를 본다."""
    t = clean(soup.get_text(" "))
    m = re.search(r"사채의\s*종류.{0,60}?회\s*차\s*[:|]?\s*(\d+)", t, re.S) or re.search(r"회\s*차\s*[:|]?\s*(\d+)", t)
    return m[1] if m else None


def exchange_target(soup, issuer):
    """EB 교환대상이 자기주식(발행사 주식)인지, 다른 회사 주식인지. 못 찾으면 self=None."""
    text = clean(soup.get_text(" "))
    for table in reversed(soup.find_all("table")):
        for row in rows_of(table):
            if len(row) < 2 or not re.search(r"교환대상|교환할주식", row[0].replace(" ", "")):
                continue
            value = row[-1].strip()
            match = re.fullmatch(r"(.{1,40}?)\s*(?:기명식\s*)?(?:보통주식|보통주)(?:\s*\((\d{6})\))?", value)
            if match:
                name = strip_corp(match[1]).strip()
                if name in ("자기주식", "당사", "자사", "자사주", strip_corp(issuer)):
                    return dict(self=True, name=strip_corp(issuer))
                if name and name not in ("기명식", "종류", "주식") and "보유" not in name:
                    return dict(self=False, name=name)
    m = re.search(r"교환\s*대상(.{0,250})", text)
    if not m:
        return dict(self=None, name=None)
    seg = m[1]
    base = strip_corp(issuer).replace(" ", "")
    if "자기주식" in seg or "자사주" in seg:
        return dict(self=True, name=strip_corp(issuer))
    generic = {"종류", "주식", "보통주", "우선주", "기명식", "대상", "교환대상", "주식수", "회사명", "발행회사"}
    names = re.findall(r"(?:\(주\)|㈜|주식회사)\s*([가-힣A-Za-z0-9&]{2,20})", seg)        # '(주)회사명' 형태 우선
    names += re.findall(r"([가-힣A-Za-z0-9&]{2,20})\s*(?:\(주\)|㈜)", seg)                 # '회사명(주)' 형태
    names = [strip_corp(n) for n in names if n not in generic]
    if any(n.replace(" ", "") == base for n in names):
        return dict(self=True, name=strip_corp(issuer))
    if names:
        return dict(self=False, name=names[0])
    return dict(self=None, name=None)


PERIOD = re.compile(r"(15\s*일|1\s*개월|3\s*개월|6\s*개월)")


def lockup_allocation(soup):
    """IPO 증권발행실적보고서의 '의무보유확약 기간별 배정' 표에서 기간별 배정 주식 수(0주 제외)."""
    best = []
    for t in soup.find_all("table"):
        rs = rows_of(t)
        found = []
        for r in rs:
            m = PERIOD.search(r[0]) if r else None
            if not m or "미확약" in r[0]:
                continue
            nums = [num(c) for c in r[1:] if re.search(r"\d", c or "")]
            shares = next((x for x in nums if x is not None), None)
            if shares:
                found.append(dict(period=m[1].replace(" ", ""), shares=int(shares)))
        if found and ("확약" in clean(t.get_text(" ")) or "확약" in clean(soup.get_text(" "))):
            best = found
    return best
