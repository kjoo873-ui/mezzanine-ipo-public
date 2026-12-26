"""인수 명의는 보존하고, 공시 안에서 확인되는 운용 주체만 표시한다."""
import re
from collections import defaultdict

UNKNOWN = "미확인"
TRUST = re.compile(r"신탁업|수탁|신탁회사|신탁사|신탁기관|신탁자의?지위")
FUND = re.compile(r"펀드|투자신탁|집합투자기구|사모투자(?:합자|전문)|PEF|Fund(?!ing|amental|raiser)", re.I)
NUMBER = re.compile(r"(?:본건|^|[(（])펀드(?:제)?0*(\d+)(?![\d.])")
ROLE = re.compile(r"집합투자업자|집합투자회사|운용회사|운용사|업무집행사원")
ASSET = re.compile(r"([가-힣A-Za-z0-9&]+(?:자산운용(?:투자일임)?|투자자문))")


def compact(value):
    return re.sub(r"\s+", "", value or "")


def legal_name(value):
    return re.sub(r"주식회사|㈜|\(\s*주\s*\)", "", value).strip()


def manager_name(value):
    name = legal_name(value)
    if name.endswith(")") and "(" not in name:
        name = name[:-1]
    if "자산운용" in compact(name):
        return legal_name(compact(name))
    return re.sub(r"\s+", " ", name)


def direct_name(raw):
    name = re.sub(r"[(（]\s*(?:(?:본건\s*)?(?:투자)?일임업자|[^()（）]*IMA\b|[^()（）]*IMA(?=\d))[^)）]*[)）]", "", raw)
    return legal_name(name) or raw


def inline_title(name):
    """수탁 명의 안에 적힌 정식 명칭에서 역할 설명만 제거."""
    match = re.search(r"[(（](.+?)의(?:신탁업자|수탁사|수탁자)(?:의?지위에서)?[)）]$", compact(name))
    if match:
        title = match[1].strip('"“”')
        if "투자신탁" in title and len(title) >= 8 and not NUMBER.search(title):
            return title


def explicit_manager(value):
    names = set(ASSET.findall(legal_name(value or "")))
    if len(names) == 1:
        name = next(iter(names))
        if re.search(re.escape(name) + r"\s*(?:의\s*)?(?:신탁업자|수탁사)", value or ""):
            return None
        return name
    return None


def fund_keys(text):
    value = compact(text)
    numbers = NUMBER.findall(value)
    if numbers:
        for tail in re.findall(r"펀드\d+((?:[,·및]\d+)+)", value):
            numbers.extend(re.findall(r"\d+", tail))
        return {"펀드" + n for n in numbers}
    return {value.strip('"“”')} if FUND.search(value) else set()


def expanded_rows(table):
    """XML 표의 세로·가로 병합을 복원해 신탁업자 열이 앞으로 당겨지지 않게 한다."""
    pending = {}
    for tr in table.find_all("tr"):
        if tr.find_parent("table") is not table:
            continue
        row = {col: value for col, (_, value) in pending.items()}
        pending = {col: (left-1, value) for col, (left, value) in pending.items() if left > 1}
        col = 0
        for cell in tr.find_all(["td", "th", "te", "tu"], recursive=False):
            while col in row:
                col += 1
            value = " ".join(cell.get_text(" ").split())
            width = str(cell.get("colspan", 1))
            height = str(cell.get("rowspan", 1))
            width = max(1, min(128, int(width))) if width.isdecimal() else 1
            height = int(height) if height.isdecimal() else 1
            for _ in range(width):
                row[col] = value
                if height > 1:
                    pending[col] = (height-1, value)
                col += 1
        if row:
            yield [row.get(i, "") for i in range(max(row)+1)]


class ManagerIndex(defaultdict):
    def __init__(self):
        super().__init__(set)
        self.funds = defaultdict(set)


def manager_index(soup):
    """한 공시의 펀드 번호·정식 명칭별 후보. 상충하는 후보는 확정하지 않는다."""
    index = ManagerIndex()
    for table in soup.find_all("table"):
        rows = list(expanded_rows(table))
        if not rows:
            continue
        headers = [compact(x) for x in rows[0]]
        manager_cols = [i for i, h in enumerate(headers)
                        if ROLE.fullmatch(re.sub(r"\(.*?\)|명$", "", h)) and not TRUST.search(h)]
        fund_cols = [i for i, h in enumerate(headers)
                     if re.fullmatch(r"구분|명칭|약칭|(?:본건)?펀드(?:명칭|명|번호|구분)?|집합투자기구(?:명칭|명)?|투자신탁명", h)]
        for row in rows[1:]:
            if len(row) != len(headers):
                continue
            numbers = {key for j in fund_cols for key in fund_keys(row[j]) if NUMBER.fullmatch(key)}
            titles = {compact(row[j]).strip('"“”') for j in fund_cols
                      if len(compact(row[j])) >= 6 and FUND.search(compact(row[j]))
                      and not NUMBER.search(compact(row[j]))}
            if len(titles) == 1:
                for number in numbers:
                    index.funds[number].update(titles)
            for col in manager_cols:
                if col >= len(row):
                    continue
                manager = legal_name(row[col])
                if not manager or manager in ("-", UNKNOWN) or TRUST.search(compact(manager)) or FUND.search(compact(manager)):
                    continue
                for j in fund_cols:
                    if j < len(row):
                        keys = fund_keys(row[j])
                        if compact(row[j]).isdigit() and "펀드" in headers[j]:
                            keys.add("펀드" + compact(row[j]))
                        for key in keys:
                            index[key].add(manager_name(manager))
        # 세로 표에서 각 열이 펀드이고, 행 제목이 집합투자업자인 경우
        for row in rows:
            if row and ROLE.fullmatch(compact(row[0])):
                for label, value in zip(headers[1:], row[1:]):
                    if value and value != "-" and not TRUST.search(compact(value)):
                        for key in fund_keys(label):
                            index[key].add(manager_name(value))
    for block in soup.find_all(["p", "li"]):
        text = block.get_text(" ", strip=True)
        keys = fund_keys(text)
        manager = explicit_manager(text)
        if len(keys) == 1 and NUMBER.search(compact(text)) and manager and ROLE.search(compact(text)):
            index[next(iter(keys))].add(manager)
    return index


def identify(row, index=None, note="", gp=None):
    """기관 표시명, 운용사, 유형을 갱신한다. name은 원문 대조와 배정 변경 비교에 사용한다."""
    row.pop("manager_source", None)
    raw = row["name"]
    name = compact(raw)
    if re.search(r"납입.*(?:진행|예정)|정정사유", name):
        row["institution"] = None
        return
    if "조합" in name.split("업무집행")[0] and not TRUST.search(name):
        partnership = re.search(r"[(（]([^()]+조합)\s*업무집행조합원", raw)
        row["institution"] = partnership[1] if partnership else re.split(r"[(（]\s*업무집행", raw)[0].strip()
        return
    if TRUST.search(name) or FUND.search(name):
        candidates = set()
        gp_match = re.search(r"업무집행(?:조합원|사원)\s*[:：]?\s*([^,()]+)", legal_name(raw))
        prefix = re.match(r"^(.+?(?:인베스트먼트|벤처캐피탈|파트너스))\s*[(（]", legal_name(raw))
        if prefix and not TRUST.search(name):
            candidates.add(prefix[1])
        if gp:
            candidates.add(legal_name(gp))
        elif gp_match and "공동업무집행" not in name and not gp_match[1].startswith("인 "):
            candidates.add(gp_match[1].strip())
        elif (not TRUST.search(name) and row.get("manager") not in (None, UNKNOWN, "")
              and "institution" not in row and not re.search("증권|은행|신탁", row["manager"])):
            candidates.add(row["manager"])
        for source in (raw, note):
            manager = explicit_manager(source)
            if manager:
                candidates.add(manager)
        title = inline_title(name)
        keys = {title} if title else fund_keys(raw)
        if title:
            row["fund_names"] = [title]
        elif isinstance(index, ManagerIndex):
            titles = {title for key in keys for title in index.funds.get(key, ())}
            if titles and all(len(index.funds.get(k, ())) == 1 for k in keys):
                row["fund_names"] = sorted(titles)
            else:
                row.pop("fund_names", None)
        if index:
            for key in keys:
                candidates.update(index.get(key, ()))
            # 정식 펀드명만 괄호 안에 기재된 수탁 명의
            for key, managers in index.items():
                if not NUMBER.fullmatch(key) and len(key) >= 6 and key in re.findall(r"[(（]([^()（）]+)[)）]", name):
                    candidates.update(managers)
        if len(candidates) > 1:
            row.pop("fund_names", None)
        if len(keys) > 1 and not all(index and index.get(key) for key in keys):
            candidates.clear()
        manager = next(iter(candidates)) if len(candidates) == 1 else None
        if manager:
            manager = manager_name(manager)
        if manager and (TRUST.search(compact(manager)) or FUND.search(compact(manager))):
            manager = None
        if manager and TRUST.search(name) and re.search("증권|은행|증권금융", manager):
            manager = None
        row.update(institution=manager or "운용사 미확인", manager=manager or UNKNOWN,
                   type="운용사" if manager else "펀드")
    elif row.get("type") == "개인":
        row["institution"] = None
    else:
        row["institution"] = direct_name(raw)


def reconcile_funds(rows):
    """다른 공시에서 정식 펀드명 전체가 같고 운용사가 유일한 경우에만 보완."""
    known = defaultdict(set)
    for row in rows:
        if row.get("manager_source") == "동일 펀드명":
            row.update(institution="운용사 미확인", manager=UNKNOWN, type="펀드")
            row.pop("manager_source")
        if row.get("type") == "운용사" and row.get("institution") == row.get("manager") and row.get("manager"):
            manager = manager_name(row["manager"])
            row.update(manager=manager, institution=manager)
        if (row.get("type") == "운용사" and row.get("manager") not in (None, UNKNOWN)
                and not re.search("은행|증권|수탁|신탁업", compact(row["manager"]))):
            for name in row.get("fund_names", []):
                known[name].add(row["manager"])
    for row in rows:
        names = row.get("fund_names")
        if not names or row.get("institution") != "운용사 미확인":
            continue
        if all(len(known[n]) == 1 for n in names):
            matches = set.union(*(known[n] for n in names))
            if len(matches) == 1:
                manager = next(iter(matches))
                row.update(institution=manager, manager=manager, type="운용사", manager_source="동일 펀드명")


def label(row):
    if "institution" in row:
        return row["institution"]
    copy = dict(row)
    identify(copy)
    return copy["institution"]
