import sys
import unittest
from pathlib import Path
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_dart
import institutions
from refresh_investors import update


class Institutions(unittest.TestCase):
    def test_trustee_and_direct_investor(self):
        rows = [dict(name=name, rcept_no="20260401000001", manager="한국투자증권", type="증권사")
                for name in ("한국투자증권 주식회사(본건 펀드 1의 신탁업자 지위에서)", "한국투자증권 주식회사")]
        update(rows)
        self.assertEqual([v["institution"] for v in rows], ["운용사 미확인", "한국투자증권"])
        self.assertEqual(rows[0]["manager"], "미확인")

    def test_numbered_funds_and_partnership(self):
        soup = BeautifulSoup("""<table><tr><th>발행 대상자명</th><th>발행금액(원)</th></tr>
        <tr><td>가증권(본건 펀드 1의 신탁업자)</td><td>100</td></tr>
        <tr><td>가증권(본건 펀드 10의 신탁업자)</td><td>200</td></tr>
        <tr><td>미래투자조합</td><td>300</td></tr></table>
        <table><tr><th>구분</th><th>집합투자업자</th><th>신탁업자</th></tr>
        <tr><td>펀드1</td><td>알파자산운용 주식회사</td><td>가증권</td></tr>
        <tr><td>펀드10</td><td>베타자산운용</td><td>가증권</td></tr></table>""", "html.parser")
        d = dict(id="A", group="메자닌", product="CB", kind="CB", last_rcept_no="20261201000001")
        collect_dart.enrich(d, soup)
        rows = d["investors"]
        self.assertEqual([v["institution"] for v in rows], ["알파자산운용", "베타자산운용", "미래투자조합"])
        self.assertIn("가증권", rows[0]["name"])
        update(rows, lambda _: soup)
        self.assertEqual(sum(v["amount"] for v in rows), 600)
        self.assertEqual(rows[0]["institution"], "알파자산운용")

    def test_conflicting_manager_and_inline_manager(self):
        v = dict(name="가증권(본건 펀드 1의 신탁업자)")
        institutions.identify(v, {"펀드1": {"A운용", "B운용"}})
        self.assertEqual(v["institution"], "운용사 미확인")
        v = dict(name="(본건 펀드1의 집합투자업자) 타이거자산운용투자일임 주식회사 (신탁업자) 가증권")
        institutions.identify(v)
        self.assertEqual(v["institution"], "타이거자산운용투자일임")

    def test_same_number_in_separate_documents(self):
        rows = [dict(name="가증권(본건 펀드1의 신탁업자)", rcept_no=n, amount=300)
                for n in ("20260112000001", "20260113000002")]
        def fetch(n):
            name = "갑자산운용" if n.endswith("1") else "을자산운용"
            return BeautifulSoup(f"<p>본건 펀드 1의 집합투자업자 : {name}</p>", "html.parser")
        update(rows, fetch)
        self.assertEqual([row["institution"] for row in rows], ["갑자산운용", "을자산운용"])

    def test_merged_columns_and_number_list(self):
        soup = BeautifulSoup("""<table>
        <tr><th>구분</th><th>집합투자기구</th><th>집합투자업자</th><th>신탁업자</th></tr>
        <tr><td>펀드1</td><td>알파투자신탁1호</td><td rowspan="2">알파자산운용</td><td>갑은행</td></tr>
        <tr><td>펀드2</td><td>알파투자신탁2호</td><td>을증권</td></tr></table>""", "html.parser")
        index = institutions.manager_index(soup)
        v = dict(name="을증권(본건 펀드1, 2의 신탁업자)")
        institutions.identify(v, index)
        self.assertEqual(v["institution"], "알파자산운용")
        self.assertEqual(len(v["fund_names"]), 2)
        v["name"] = "을증권(본건 펀드1, 2, 3의 신탁업자)"
        institutions.identify(v, index)
        self.assertEqual(v["institution"], "운용사 미확인")
        self.assertNotIn("펀드2", institutions.fund_keys("벤처펀드 2.0"))

    def test_unique_title_reconciliation(self):
        a = dict(name="본건펀드1", type="운용사", manager="가자산운용", fund_names=["장기투자신탁1호"])
        b = dict(name="본건펀드2", institution="운용사 미확인", fund_names=a["fund_names"])
        institutions.reconcile_funds([a,b])
        self.assertEqual(b["institution"], a["manager"])
        institutions.reconcile_funds([a,b,dict(a, manager="나자산운용")])
        self.assertEqual(b["institution"], "운용사 미확인")

    def test_inline_title_and_english_fund(self):
        rows = [dict(name=n, rcept_no="20261212000001") for n in (
            "Alpha Master Fund Limited", "인피니티투자자문 (일임업자의 지위에서)",
            "가증권(“알파 일반사모투자신탁 1호”의 신탁업자 지위에서)", "나증권 (IMA)")]
        update(rows)
        source = dict(name="펀드1", type="운용사", manager="알파자산운용", fund_names=["알파일반사모투자신탁1호"])
        institutions.reconcile_funds(rows + [source])
        self.assertEqual([r["institution"] for r in rows],
                         ["운용사 미확인", "인피니티투자자문", "알파자산운용", "나증권"])

    def test_named_only_limits_documents(self):
        rows = [dict(name=n, rcept_no=str(i)) for i, n in enumerate((
            "Alpha Fund", "가증권(본건펀드1의 신탁업자)", "나증권(알파일반사모투자신탁의 신탁업자)"))]
        fetched = []
        def fetch(receipt):
            fetched.append(receipt)
            return BeautifulSoup("<p>기타</p>", "html.parser")
        update(rows, fetch, named_only=True)
        self.assertEqual(fetched, ["0", "2"])

    def test_manager_spacing(self):
        self.assertEqual(institutions.manager_name("( 주 ) 라이노스자산운 용"), "라이노스자산운용")
        self.assertEqual(institutions.manager_name("파인밸류자산운용 주식회 사"), "파인밸류자산운용")
