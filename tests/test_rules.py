"""검증 사례: 실제 공시 구조를 흉내 낸 가짜 데이터로 집계 규칙을 확인한다.
실행: python -m unittest discover -s tests -v   (저장소 루트에서)
"""
import datetime as dt, os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
from bs4 import BeautifulSoup
import collect_dart as c
from aggregate import monthly

TODAY = dt.date(2027, 1, 10)


def filing(no, corp, name, date, cls="K", code=None):
    return dict(rcept_no=no, corp_code=code or corp, corp_name=corp, stock_code="000000", corp_cls=cls, report_nm=name, rcept_dt=date)


CB = "주요사항보고서(전환사채권발행결정)"
CBC = "[기재정정]주요사항보고서(전환사채권발행결정)"
RI = "주요사항보고서(유상증자결정)"
INV3 = """<table><tr><th>발행 대상자명</th><th>회사 또는 최대주주와의 관계</th><th>발행권면 총액(원)</th><th>비고</th></tr>
<tr><td>에이원자산운용(주)(에이원메자닌1호)</td><td>-</td><td>10,000,000,000</td><td>-</td></tr>
<tr><td>K-메자닌 투자조합</td><td>-</td><td>10,000,000,000</td><td>업무집행사원 케이벤처캐피탈㈜</td></tr>
<tr><td>그로스 신기술사업투자조합</td><td>-</td><td>10,000,000,000</td><td>-</td></tr></table>
<table><tr><th>조기상환청구기간</th><th>시작일</th><th>종료일</th><th>조기상환일</th></tr>
<tr><td>1차</td><td>2028년 01월 01일</td><td>2028년 01월 31일</td><td>2028년 03월 01일</td></tr></table>"""
RCPS = """<p>기타주식: 상환전환우선주. 전환가액은 1주당 5,000원, 최초 전환가액의 70% 이상</p>
<table><tr><th>제3자배정 대상자</th><th>관계</th><th>배정주식수(주)</th><th>비고</th></tr>
<tr><td>미래에셋증권</td><td>-</td><td>1,000,000</td><td>-</td></tr></table>"""


def run(filings, detail, docs=None, withdraw=(), old=None, payments=(), manual=()):
    import lifecycle as lc
    deals = c.classify(c.build_deals([f for f in filings if c.is_target(f)], detail))
    c.apply_withdrawals(deals, list(withdraw))
    for d in deals.values(): c.set_status(d, TODAY.isoformat())
    lc.apply_payments(deals, list(payments), list(manual))
    fetch = (lambda rno: BeautifulSoup(docs[rno], "html.parser") if rno in docs else None) if docs else None
    rows = c.finalize(deals, old or {}, TODAY, dt.date(2026, 1, 1), fetch)
    return rows, monthly(rows, {}, TODAY)["official"]


def month(m, k):
    return next(r for r in m["rows"] if r["month"] == k)


class Rules(unittest.TestCase):
    def test_cb_multi_investors_counted_once(self):
        rows, m = run([filing("20261201000001", "가", CB, "20261201")],
                      {"20261201000001": dict(bd_tm="3", bd_fta="30,000,000,000", cv_prc="10,000", bd_mtd="2029.12.01", pymd="2026.12.20")},
                      docs={"20261201000001": INV3})
        d = rows[0]
        self.assertEqual(d["investor_count"], 3)
        self.assertNotIn("CB", month(m, "2026-12")["paid"])                          # 납입 근거가 없으면 실적 아님
        self.assertEqual(month(m, "2026-12")["pending"]["CB"], {"amt": 300, "cnt": 1})  # 미확인으로 따로, 900억이 아니라 300억
        self.assertEqual(d["status"], "납입 미확인")
        mgrs = [v["manager"] for v in d["investors"]]
        self.assertEqual(mgrs, ["에이원자산운용", "케이벤처캐피탈", "미확인"])  # GP 없는 조합은 미확인
        self.assertNotIn("인수자 합계와 발행액 불일치", d["flags"])
        self.assertEqual(d["puts"][0]["start"], "2028-01-01")

    def test_third_party_rcps_is_mezzanine_only(self):
        rows, m = run([filing("20261205000001", "나", RI, "20261205")],
                      {"20261205000001": dict(nstk_estk_cnt="1,000,000", fdpp_op="5,000,000,000", ic_mthn="제3자배정증자", pymd="2026.12.28")},
                      docs={"20261205000001": RCPS})
        d = rows[0]
        self.assertEqual((d["group"], d["product"], d["report_nm"]), ("메자닌", "RCPS", RI))  # 원문 제목은 보존
        dec = month(m, "2026-12")["decided"]
        self.assertEqual(dec["메자닌"]["cnt"], 1)
        self.assertNotIn("유상증자", dec)  # 유상증자 합계에 다시 들어가지 않음
        self.assertEqual(d["refix_floor"], 3500)

    def test_third_party_common_excluded_and_rights_products(self):
        rows, m = run([filing("20261203000001", "다", RI, "20261203"), filing("20261203000002", "라", RI, "20261203"),
                       filing("20261203000003", "마", RI, "20261203")],
                      {"20261203000001": dict(nstk_ostk_cnt="500,000", fdpp_op="3,000,000,000", ic_mthn="제3자배정증자"),
                       "20261203000002": dict(nstk_ostk_cnt="1,000,000", fdpp_op="10,000,000,000", ic_mthn="주주배정후 실권주 일반공모", pymd="2027.01.05"),
                       "20261203000003": dict(nstk_ostk_cnt="100,000", fdpp_op="900,000,000", ic_mthn="일반공모", pymd="2026.12.30")})
        self.assertEqual(sorted((d["corp_name"], d["product"]) for d in rows),
                         [("라", "주주배정후 실권주 일반공모"), ("마", "일반공모")])

    def test_postponed_payment_moves_month_and_correction_not_double_counted(self):
        rows, m = run([filing("20261201000001", "바", CB, "20261201"), filing("20261214000001", "바", CBC, "20261214")],
                      {"20261201000001": dict(bd_tm="5", bd_fta="30,000,000,000", cv_prc="1,000", pymd="2026.12.15"),
                       "20261214000001": dict(bd_tm="5", bd_fta="25,000,000,000", cv_prc="1,000", pymd="2027.01.05")},
                      manual=[dict(deal_id="바-CB-5", date="2027-01-06", note="정기보고서 미상환사채 표로 확인")])
        d = rows[0]
        self.assertEqual(len(rows), 1)
        self.assertTrue(d["postponed"])
        self.assertIn(dict(date="2026-12-14", field="납입일", key="pay_date", before="2026-12-15", after="2027-01-05"), d["changes"])
        self.assertEqual(month(m, "2026-12")["decided"]["CB"], {"amt": 300, "cnt": 1})  # 결정: 12월, 최초 300억
        self.assertNotIn("CB", month(m, "2026-12")["paid"])
        self.assertEqual(month(m, "2027-01")["paid"]["CB"], {"amt": 250, "cnt": 1})   # 실적: 1월, 정정된 250억 (납입 확인분)
        self.assertEqual(d["status"], "납입 확인")

    def test_withdrawn_excluded_from_paid(self):
        rows, m = run([filing("20261202000001", "사", CB, "20261202")],
                      {"20261202000001": dict(bd_tm="1", bd_fta="10,000,000,000", cv_prc="1,000", pymd="2026.12.20")},
                      withdraw=[filing("20261218000001", "사", "전환사채권발행결정철회", "20261218")])
        self.assertEqual(rows[0]["status"], "철회")
        self.assertEqual(month(m, "2026-12")["decided"]["CB"]["cnt"], 1)
        self.assertNotIn("CB", month(m, "2026-12")["paid"])

    def test_unlisted_and_subsidiary_filtered(self):
        self.assertFalse(c.is_target(filing("1", "비상장", CB, "20261201", cls="E")))
        self.assertFalse(c.is_target(filing("2", "모회사", "유상증자결정(종속회사의주요경영사항)", "20261201")))
        self.assertTrue(c.is_target(filing("3", "상장", CB, "20261201", cls="Y")))

    def test_ipo_reit_excluded_spac_included(self):
        ipo = dict(listings=[dict(name="가나리츠", date="2026-12-05"), dict(name="다라스팩1호", date="2026-12-06"), dict(name="마바", date="2026-12-07")],
                   forecasts=[dict(name="가나리츠", amount_mil=50000), dict(name="다라스팩1호", amount_mil=10000), dict(name="마바", amount_mil=30000)])
        m = monthly([], ipo, TODAY)["official"]
        r = month(m, "2026-12") if any(x["month"] == "2026-12" for x in m["rows"]) else None
        cell = (r or {}).get("ipo") or {}
        self.assertEqual(cell.get("IPO"), {"amt": 400, "cnt": 2})
        self.assertEqual(cell.get("스팩"), {"amt": 100, "cnt": 1})


class Telegram(unittest.TestCase):
    def test_no_duplicate_send(self):
        import notify_telegram as n
        today = dt.date(2026, 12, 10)
        deals = [dict(id="x", group="메자닌", product="CB", corp_name="가", first_rcept_no="1", first_rcept_dt="2026-12-10",
                      last_rcept_no="1", last_rcept_dt="2026-12-10", revisions=0, changes=[], amount=1e10, conv_price=1000,
                      pay_date="2026-12-11", status="납입 예정")]
        text, keys = n.build(today, deals, [], {}, set())
        self.assertIn("오늘 신규 발행", text); self.assertIn("다음 영업일", text)
        text2, keys2 = n.build(today, deals, [], {}, set(keys))
        self.assertEqual((text2, keys2), ("", []))



class Krx(unittest.TestCase):
    def test_pick_by_code_or_name_and_parity(self):
        import collect_krx as k
        rows = {"코스닥": [
            dict(ISU_CD="123450", ISU_NM="가나전자", TDD_CLSPRC="12,300", CMPPREVDD_PRC="-200", FLUC_RT="-1.60", ACC_TRDVOL="1,000"),
            dict(ISU_CD="KR7543210009", ISU_NM="신규상장", TDD_CLSPRC="8000", CMPPREVDD_PRC="0", FLUC_RT="0.00", ACC_TRDVOL="5"),
            dict(ISU_CD="999990", ISU_NM="관련없음", TDD_CLSPRC="100"),
            dict(ISU_CD="888880", ISU_NM="거래정지", TDD_CLSPRC="-")]}
        items, by_name = k.pick(rows, {"123450", "888880"}, {"신규상장"})
        self.assertEqual(set(items), {"123450", "543210"})          # 이름으로도 찾고, 종가 없는 종목은 뺀다
        self.assertEqual(items["123450"]["close"], 12300)
        self.assertEqual(items["123450"]["rate"], -1.6)
        self.assertEqual(by_name["신규상장"], "543210")
        deals = [dict(stock_code="123450", conv_price=10000), dict(stock_code=None, conv_price=5000)]
        k.reparity(deals, items)
        self.assertEqual(deals[0]["parity"], 123.0)
        self.assertNotIn("parity", deals[1])


INV_A = """<table><tr><th>발행 대상자명</th><th>관계</th><th>발행권면 총액(원)</th><th>비고</th></tr>
<tr><td>가 투자조합</td><td>-</td><td>6,000,000,000</td><td>업무집행사원 에이파트너스</td></tr>
<tr><td>나 투자조합</td><td>-</td><td>4,000,000,000</td><td>-</td></tr></table>"""
INV_B = """<table><tr><th>발행 대상자명</th><th>관계</th><th>발행권면 총액(원)</th><th>비고</th></tr>
<tr><td>가 투자조합</td><td>-</td><td>3,000,000,000</td><td>업무집행사원 에이파트너스</td></tr>
<tr><td>다 신기술조합</td><td>-</td><td>2,000,000,000</td><td>-</td></tr></table>"""
REFIX_DOC = """<table><tr><th>회차</th><th>미전환사채 권면총액(원)</th><th>조정전 전환가액(원)</th><th>조정후 전환가액(원)</th></tr>
<tr><td>7</td><td>5,000,000,000</td><td>10,000</td><td>8,000</td></tr></table>
<p>조정사유 : 시가하락에 따른 전환가액 조정 조정가액 적용일 2027년 01월 08일</p>"""


class Lifecycle(unittest.TestCase):
    def test_one_cb_life_investor_swap_postpones_and_refix(self):
        import lifecycle as lc
        fs = [filing("20261201000001", "아", CB, "20261201"), filing("20261208000001", "아", CBC, "20261208"),
              filing("20261222000001", "아", CBC, "20261222")]
        det = {"20261201000001": dict(bd_tm="7", bd_fta="10,000,000,000", cv_prc="10,000", pymd="2026.12.15"),
               "20261208000001": dict(bd_tm="7", bd_fta="5,000,000,000", cv_prc="10,000", pymd="2026.12.29"),
               "20261222000001": dict(bd_tm="7", bd_fta="5,000,000,000", cv_prc="10,000", pymd="2027.01.05")}
        deals = c.classify(c.build_deals(fs, det))
        for d in deals.values(): d["corp_code"] = "아"
        lc.apply_refixes(deals, [dict(corp_code="아", kind="CB", rcept_no="20270105000009", rcept_dt="2027-01-05",
                                      report_nm="전환가액의조정", rows=__import__("dart_document").refix(BeautifulSoup(REFIX_DOC, "html.parser")))])
        docs = {"20261222000001": INV_B, "20261201000001": INV_A}
        rows = c.finalize(deals, {}, TODAY, dt.date(2026, 1, 1), lambda r: BeautifulSoup(docs[r], "html.parser") if r in docs else None)
        d = rows[0]
        self.assertEqual(len(rows), 1)                                   # 거래 1건
        self.assertEqual([f["type"] for f in d["filings"]], ["최초 결정", "기재정정", "기재정정", "가격 조정"])   # 공시 4건
        self.assertEqual(d["postpone_count"], 2)
        self.assertEqual(d["pay_date"], "2027-01-05")                    # 최신 납입일 하나
        self.assertEqual(d["conv_price"], 8000)
        self.assertEqual(d["conv_price_issue"], 10000)
        adj = d["filings"][-1]["changes"]
        self.assertIn(dict(field="전환 가능 주식 수", key="shares", before=500000, after=625000), adj)
        self.assertEqual(d["filings"][-1]["apply_date"], "2027-01-08")
        ic = {(x["name"], x["kind"]) for x in d["filings"][2]["investor_changes"]}
        self.assertEqual(ic, {("나 투자조합", "빠짐"), ("다 신기술조합", "추가"), ("가 투자조합", "금액 변경")})
        ga = next(v for v in d["investors"] if v["name"] == "가 투자조합")
        self.assertEqual((ga["amount_first"], ga["amount"], ga["share_pct"]), (6e9, 3e9, 60.0))   # 배정 예정 → 최종, 회차 내 비중
        self.assertIn(dict(date="2027-01-08", label="조정 전환가 8,000원 적용"), d["schedule"])

    def test_rights_price_confirmed(self):
        import lifecycle as lc
        deals = c.classify(c.build_deals([filing("20261201000002", "자", RI, "20261201")],
                                         {"20261201000002": dict(nstk_ostk_cnt="1,000,000", fdpp_op="10,000,000,000", ic_mthn="주주배정후 실권주 일반공모", pymd="2027.01.20")}))
        for d in deals.values(): d["corp_code"] = "자"
        lc.apply_rights_terms(deals, [
            dict(corp_code="자", rcept_no="20261201000003", rcept_dt="2026-12-01", report_nm="증권신고서(지분증권)", price=10000, amount=1e10, sub_date="2027-01-12"),
            dict(corp_code="자", rcept_no="20270108000001", rcept_dt="2027-01-08", report_nm="[발행조건확정]증권신고서(지분증권)", price=8500, amount=8.5e9, sub_date="2027-01-12")])
        rows = c.finalize(deals, {}, TODAY, dt.date(2026, 1, 1), None)
        d = rows[0]
        self.assertEqual((d["issue_price_first"], d["issue_price"]), (10000, 8500))
        f = d["filings"][-1]
        self.assertEqual(f["type"], "발행가 확정")
        self.assertIn(dict(field="모집금액", key="amount", before=1e10, after=8.5e9), f["changes"])
        self.assertEqual(d["schedule"][0], dict(date="2027-01-12", label="구주주 청약"))

    def test_point_in_time_records_only_changes(self):
        import tempfile, pit
        with tempfile.TemporaryDirectory() as tmp:
            pit.ROOT = tmp; pit.reset_cache()
            self.assertTrue(pit.record("ipo_forecast", "가나", {"inst_ratio": 800}, "2026-12-01T09:00:00+09:00"))
            self.assertFalse(pit.record("ipo_forecast", "가나", {"inst_ratio": 800}, "2026-12-02T09:00:00+09:00"))
            self.assertTrue(pit.record("ipo_forecast", "가나", {"inst_ratio": 950}, "2026-12-03T09:00:00+09:00"))
            pit.reset_cache()
            self.assertEqual(pit.first_seen("ipo_forecast", "가나"), "2026-12-01T09:00:00+09:00")
            self.assertEqual(len(pit.history("ipo_forecast", "가나")), 2)


class Brief(unittest.TestCase):
    def test_concentration_and_draft_sentence(self):
        from aggregate import brief
        mk = lambda i, m, amt: dict(id=f"d{i}", corp_name=f"사{i}", group="메자닌", product="CB", first_rcept_dt=f"{m}-01",
                                    status="납입 확인", pay_date=f"{m}-20", amount=amt * 1e8, filings=[])
        deals = [mk(1, "2026-11", 3000), mk(2, "2026-12", 2200), mk(3, "2026-12", 1400), mk(4, "2026-12", 800), mk(5, "2026-12", 600)]
        invs = [dict(deal_id="d2", manager="에이운용", amount=2200e8), dict(deal_id="d3", manager="미확인", amount=1400e8)]
        b = brief(deals, invs, "2026-12", "paid")
        s = b["series"]["CB"]
        self.assertEqual((s["amt"], s["cnt"], s["mom_pct"], s["ex_largest"], s["median"], s["top3_share"]), (5000, 4, 66.7, 2800, 1100, 88.0))
        self.assertEqual(s["largest"]["share"], 44.0)
        self.assertIn("전월 대비 66.7% 증가함. 최대 딜 1건(사2 CB)이 전체의 44%를 차지하며, 이를 제외한 당월 납입액은 2,800억원임.", b["sentences"][1])
        self.assertEqual(b["participants"]["unknown_share"], 38.9)


class Accuracy(unittest.TestCase):
    """세 번째 리뷰 지적 사항: 납입 확인, 오래된 회차의 후속 공시, 타사주 EB, IPO 일부 수집 실패."""

    def test_old_cb_refix_today_is_linked(self):
        import lifecycle as lc
        old = {"가-CB-2": dict(id="가-CB-2", kind="CB", group="메자닌", product="CB", corp_name="가", corp_code="가", series="2",
                               first_rcept_no="20251201000001", first_rcept_dt="2025-12-01", last_rcept_no="20251201000001", last_rcept_dt="2025-12-01",
                               amount=1e10, conv_price=10000, pay_date="2025-12-15", pay_date_first="2025-12-15", status="납입 확인",
                               paid_confirmed=dict(source="수동 확인"), filings=[dict(rcept_no="20251201000001", rcept_dt="2025-12-01", report_nm=CB, type="최초 결정", changes=[])])}
        new = {}                                                    # 최근 60일 창에는 이 회차의 발행결정이 없다
        book = {**old, **new}
        lc.apply_refixes(book, [dict(corp_code="가", kind="CB", rcept_no="20261210000001", rcept_dt="2026-12-10", report_nm="전환가액의조정",
                                     rows=[dict(series="2", before=10000, after=8000, outstanding=1e10, shares_before=1000000, shares_after=1250000, apply_date="2026-12-11", reason="시가하락")])])
        rows = c.finalize(new, old, dt.date(2026, 12, 10), dt.date(2026, 10, 11), None, ledger={k: v for k, v in old.items()})
        d = rows[0]
        self.assertEqual((d["conv_price"], d["conv_price_issue"]), (8000, 10000))
        self.assertEqual(d["filings"][-1]["type"], "가격 조정")
        self.assertEqual(d["status"], "납입 확인")

    def test_payment_confirmation_needs_evidence(self):
        import lifecycle as lc
        mk = lambda i, pay: dict(id=f"d{i}", corp_code="가", product="CB", group="메자닌", pay_date=pay, status="납입 미확인", method="사모")
        one = {"d1": mk(1, "2026-11-01")}
        lc.apply_payments(one, [dict(kind="exercise", corp_code="가", rcept_no="20261201000001", rcept_dt="2026-12-01", report_nm="전환청구권행사")])
        self.assertEqual(one["d1"]["paid_confirmed"]["source"], "권리행사 공시로 발행 사실 확인")
        two = {"d1": mk(1, "2026-10-01"), "d2": mk(2, "2026-11-01")}
        lc.apply_payments(two, [dict(kind="exercise", corp_code="가", rcept_no="20261201000001", rcept_dt="2026-12-01", report_nm="전환청구권행사")])
        self.assertFalse(any(d.get("paid_confirmed") for d in two.values()))   # 어느 회차인지 모호하면 확인하지 않는다

    def test_eb_parity_uses_exchange_target(self):
        import lifecycle as lc, dart_document as dd
        other = dd.exchange_target(BeautifulSoup("<p>교환대상 종류 (주)나다전자 기명식 보통주 주식수 100,000</p>", "html.parser"), "가나홀딩스")
        self.assertEqual(other, dict(self=False, name="나다전자"))
        own = dd.exchange_target(BeautifulSoup("<p>교환대상: 당사 자기주식 기명식 보통주</p>", "html.parser"), "가나홀딩스")
        self.assertTrue(own["self"])
        eb = dict(product="EB", stock_code="111110", exchange_target=other)
        self.assertEqual(lc.price_code(eb, {"나다전자": "222220"}), "222220")
        self.assertIsNone(lc.price_code(eb, {}))                                   # 대상 종목 모르면 패리티 공란
        self.assertIsNone(lc.price_code(dict(product="EB", stock_code="111110")))
        import collect_krx as k
        d = dict(product="EB", group="메자닌", stock_code="111110", conv_price=10000, exchange_target=other, parity=150.0)
        k.reparity([d], {"111110": dict(close=30000), "222220": dict(close=12000)}, by_name={"나다전자": "222220"})
        self.assertEqual(d["parity"], 120.0)
        unknown = dict(product="EB", group="메자닌", stock_code="111110", conv_price=10000, parity=150.0)
        k.reparity([unknown], {"111110": dict(close=30000)}, by_name={})
        self.assertNotIn("parity", unknown)

    def test_ipo_document_values(self):
        import ipo_document as x
        T = [
            [["주당 공모희망가액", "9,000원 ~ 11,000원"]],      # 정정 전
            [["주당 공모희망가액", "8,000원 ~ 10,000원"]],
            [["항목", "내용"], ["주당 모집가액 또는 매출가액", "예정가액", "8,000원"], ["확정가액", "9,500원"],
             ["모집총액 또는 매출총액", "예정가액", "8,000,000,000원"], ["확정가액", "9,500,000,000원"],
             ["청약기일", "기관투자자", "개시일", "2026년 12월 9일"], ["종료일", "2026년 12월 9일"],
             ["일반청약자", "개시일", "2026년 12월 9일(수)"], ["종료일", "2026년 12월 10일(목)"]],
            [["구분", "공모", "합계"], ["건수", "1", "2"], ["수량", "10", "20"], ["경쟁률", "10.5", "1,234.56"]],
            [["구분", "국내"], ["건수", "수량", "신청가격"], ["15일 확약", "1", "100", "9,000"], ["미확약", "1", "300", "9,000"], ["합 계", "2", "400", "9,000"]],
            [["외국", "합 계"], ["건수", "수량", "신청가격", "건수", "수량", "신청가격"], ["-", "-", "-", "1", "100", "9,000"],
             ["1", "600", "9,000", "2", "900", "9,000"], ["1", "600", "9,000", "3", "1,000", "9,000"]],
            [["인수인", "증권의 종류", "인수수량", "인수금액", "인수대가"], ["대표", "㈜비엔케이투자증권", "보통주", "1", "1"], ["인수회사", "KB증권㈜", "보통주", "1", "1"]],
        ]
        v = x.confirmation(T, "")
        self.assertEqual((v["band_low"], v["band_high"], v["final_price"], v["amount"]), (8000, 10000, 9500, 9.5e9))
        self.assertEqual((v["start"], v["end"]), ("2026-12-09", "2026-12-10"))
        self.assertEqual((v["inst_ratio"], v["lockup_pct"]), (1234.56, 10.0))      # 합계 열이 따로 떨어진 표
        self.assertEqual(v["underwriters"], "BNK투자증권,KB증권")
        r = x.result([[["구 분", "최초 배정", "청약 현황"], ["일반투자자", "100", "25.0", "7", "250", "1"]]], "3. 상장일(매매개시일) 2026년 12월 24일 (예정)")
        self.assertEqual(r, dict(retail_ratio=2.5, list_date="2026-12-24"))
        self.assertTrue(x.is_ipo("상장예비심사 수요예측 희망 공모가액"))
        self.assertFalse(x.is_ipo("일반공모 유상증자 수요예측"))

    def test_lockup_release_rows(self):
        import dart_document as dd
        html = """<table><tr><th>구분</th><th>배정수량(주)</th><th>비율</th></tr><tr><td>15일 확약</td><td>10,000</td><td>1%</td></tr>
        <tr><td>1개월 확약</td><td>120,000</td><td>5%</td></tr><tr><td>3개월 확약</td><td>50,000</td><td>2%</td></tr><tr><td>6개월 확약</td><td>0</td><td>0%</td></tr>
        <tr><td>미확약</td><td>500,000</td><td>40%</td></tr><tr><td>합계</td><td>680,000</td><td>100%</td></tr></table>"""
        rows = dd.lockup_allocation(BeautifulSoup("<p>의무보유확약 기간별 배정현황</p>" + html, "html.parser"))
        self.assertEqual(rows, [dict(period="15일", shares=10000), dict(period="1개월", shares=120000), dict(period="3개월", shares=50000)])

    def test_cron_is_weekday_kst_08_18(self):
        import yaml
        with open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "collect.yml"), encoding="utf-8") as f:
            wf = yaml.safe_load(f)
        crons = sorted(x["cron"] for x in wf[True]["schedule"])
        self.assertEqual(crons, ["0 23 * * 0-4", "0 9 * * 1-5"])   # UTC 23시 일~목 = KST 08시 월~금, UTC 9시 월~금 = KST 18시


class RealApiShape(unittest.TestCase):
    """실제 DART 응답 모양(12/10 진단): 상세 API는 회차별 최신 정정본 한 행만, 접수번호도 최신본 것."""
    def test_original_and_corrections_join_latest_row(self):
        fs = [filing("20261207000397", "링", CB, "20261207"), filing("20261209000510", "링", CBC, "20261209")]
        det = {"20261209000510": dict(corp_code="링", _kind="CB", bd_tm="3", bd_fta="2,020,000,000", cv_prc="1,000", pymd="2026년 12월 24일")}
        deals = c.build_deals(fs, det)
        self.assertEqual(len(deals), 1)
        d = next(iter(deals.values()))
        self.assertEqual((d["amount"], d["pay_date"], d["revisions"], d["has_detail"]), (2.02e9, "2026-12-24", 1, True))
        self.assertEqual([f["type"] for f in d["filings"]], ["최초 결정", "기재정정"])
        self.assertFalse(d.get("link_guess"))

    def test_two_series_resolved_by_document(self):
        fs = [filing("20261208000345", "다", CBC, "20261208"), filing("20261208000350", "다", CB, "20261208"),
              filing("20261210000338", "다", CBC, "20261210"), filing("20261210000350", "다", CBC, "20261210")]
        det = {"20261210000338": dict(corp_code="다", _kind="CB", bd_tm="4", bd_fta="3,000,000,000"),
               "20261210000350": dict(corp_code="다", _kind="CB", bd_tm="5", bd_fta="15,000,000,000")}
        series = {"20261208000345": "4", "20261208000350": "5"}
        deals = c.build_deals(fs, det, series.get)
        self.assertEqual(sorted(len(d["filings"]) for d in deals.values()), [2, 2])
        by = {d["amount"]: [f["rcept_no"] for f in d["filings"]] for d in deals.values()}
        self.assertEqual(by[3e9], ["20261208000345", "20261210000338"])
        self.assertEqual(by[1.5e10], ["20261208000350", "20261210000350"])
        self.assertFalse(any(d.get("link_guess") for d in deals.values()))
        # 원문으로 회차를 못 읽으면 가장 가까운 회차에 붙이고 '추정' 표시
        guess = c.build_deals(fs, det, lambda r: None)
        self.assertTrue(any(d.get("link_guess") for d in guess.values()))

    def test_attachment_only_correction_without_row_is_skipped(self):
        fs = [filing("20261207000460", "롤", "[첨부정정]주요사항보고서(전환사채권발행결정)", "20261208")]
        self.assertEqual(c.build_deals(fs, {}), {})

    def test_latest_row_outside_list_still_fills_values(self):
        fs = [filing("20261105000474", "씨", CBC, "20261105")]
        det = {"20261120000001": dict(corp_code="씨", _kind="CB", bd_tm="9", bd_fta="7,000,000,000", cv_prc="2,000", pymd="2026.12.01")}
        d = next(iter(c.build_deals(fs, det).values()))
        self.assertEqual((d["amount"], d["conv_price"], d["pay_date"], d["has_detail"]), (7e9, 2000, "2026-12-01", True))
        self.assertNotIn("_target", d)

    def test_document_series(self):
        import dart_document as dd
        soup = BeautifulSoup("<p>정정사항 3. 납입일</p><table><tr><td>1. 사채의 종류</td><td>회차</td><td>5</td><td>종류</td><td>무기명식</td></tr></table>", "html.parser")
        self.assertEqual(dd.series(soup), "5")


class Review1210(unittest.TestCase):
    """외부 검수(12/10 3개월 백필) 지적 사항."""
    def test_combined_investor_table_capped_to_series(self):
        d = dict(amount=1.75e11, investors=[dict(name="(주)대한항공", amount=4.75e11)])
        c.check_investor_total(d)
        self.assertEqual(d["investors"][0]["amount"], 1.75e11)
        self.assertEqual(d["investors"][0]["amount_table"], 4.75e11)
        self.assertIn("다른 회차 합산", d["investor_table_note"])
        m = dict(amount=1e10, investors=[dict(name="가", amount=8e9), dict(name="나", amount=8e9)])
        c.check_investor_total(m)
        self.assertEqual([v["amount"] for v in m["investors"]], [None, None])
        ok = dict(amount=1e10, investors=[dict(name="가", amount=6e9), dict(name="나", amount=4e9)])
        c.check_investor_total(ok)
        self.assertNotIn("investor_table_note", ok)

    def test_old_series_correction_goes_to_original_decision_month(self):
        fs = [filing("20261202000387", "아시", CBC, "20261202"), filing("20261105000001", "새", CB, "20261105")]
        det = {"20261202000387": dict(corp_code="아시", _kind="CB", bd_tm="105", bd_fta="175,000,000,000", bddd="2024년 06월 18일", pymd="2024.06.26"),
               "20261105000001": dict(corp_code="새", _kind="CB", bd_tm="1", bd_fta="10,000,000,000", bddd="2026년 11월 05일", pymd="2026.11.20")}
        deals = c.build_deals(fs, det)
        old = next(d for d in deals.values() if d["corp_name"] == "아시")
        self.assertTrue(old["first_is_correction"])
        self.assertEqual(old["decided_dt"], "2024-06-18")
        rows = list(c.classify(deals).values())
        for d in rows: d["group"] = "메자닌"; d["product"] = "CB"; d["status"] = "납입 예정"
        m = monthly(rows, {}, TODAY)["official"]
        self.assertEqual(m["coverage_from"], "2026-11")
        self.assertEqual(month(m, "2026-11")["decided"]["CB"], {"amt": 100, "cnt": 1})   # 아시아나식 기존 회차는 12월 신규로 안 셈
        self.assertEqual(m["outside"]["cnt"], 1)

    def test_original_date_from_correction_document(self):
        import dart_document as dd
        soup = BeautifulSoup("<p>정 정 신 고 (보고) 1. 정정대상 공시서류 : 주요사항보고서 2. 정정대상 공시서류의 최초제출일 : 2024년 06월 18일</p>", "html.parser")
        self.assertEqual(dd.original_filing_date(soup), "2024-06-18")

    def test_unknown_amount_counted_separately(self):
        rows = [dict(id="x", corp_name="가", group="메자닌", product="CB", first_rcept_dt="2026-12-01", decided_dt="2026-12-01", status="결정"),
                dict(id="y", corp_name="나", group="메자닌", product="CB", first_rcept_dt="2026-12-02", decided_dt="2026-12-02", amount=5e9, status="결정")]
        r = month(monthly(rows, {}, TODAY)["official"], "2026-12")["decided"]["CB"]
        self.assertEqual(r, {"amt": 50, "cnt": 2, "unk": 1})


class Screens1211(unittest.TestCase):
    def test_call_ratio(self):
        import dart_document as dd
        soup = lambda h: BeautifulSoup(h, "html.parser")
        self.assertEqual(dd.call_ratio(soup("<p>매도청구권(Call Option)에 관한 사항: 발행회사는 본 사채 권면총액의 30%에 해당하는 사채를 매수할 수 있다.</p>")), 30.0)
        self.assertEqual(dd.call_ratio(soup("<p>매도청구권 행사 한도는 권면(전자등록)총액의 27.5% 이내로 한다.</p>")), 27.5)
        self.assertIsNone(dd.call_ratio(soup("<p>조기상환청구권(Put Option): 발행일로부터 24개월</p>")))
        self.assertEqual(dd.call_ratio(soup("<p>[매도청구권(Call Option)에 관한 사항] 가. 제3자의 성명 : 미정 다. 취득규모 : 최대 15,000,000,000원(Call option 30%)</p>")), 30.0)
        self.assertEqual(dd.call_ratio(soup("<p>매도청구권(Call Option)에 관한 사항은 23번 참고</p><p>(중략)</p><p>23. 기타 매도청구권[Call option] 인수인이 인수한 본 사채 권면금액의 35%에 대하여 매도 청구</p>")), 35.0)

    def test_series_on_deal(self):
        fs = [filing("20261207000397", "링", CB, "20261207")]
        det = {"20261207000397": dict(corp_code="링", _kind="CB", bd_tm="제3회", bd_fta="2,020,000,000")}
        d = next(iter(c.build_deals(fs, det).values()))
        self.assertEqual(d["series"], "3")

    def test_first_day_close(self):
        import collect_krx as k
        ipo = {"listings": [dict(name="새상장", date="2026-12-08", offer=10000), dict(name="오래됨", date="2026-11-01", offer=5000)]}
        rows = {"코스닥": [dict(ISU_NM="새상장", ISU_CD="123450", TDD_OPNPRC="15,000", TDD_CLSPRC="13,000")]}
        got = k.first_days("x", ipo, dt.date(2026, 12, 10), {}, fetch=lambda d: rows)
        self.assertEqual(got, {"새상장": dict(date="2026-12-08", offer=10000, open=15000, close=13000, open_vs_offer_pct=50.0, close_vs_offer_pct=30.0)})


class Resilience(unittest.TestCase):
    def test_dart_get_retries_timeout(self):
        import requests
        calls = []
        class R:
            ok = True
            def json(self): return {"status": "000", "list": []}
        def fake(*a, **k):
            calls.append(1)
            if len(calls) < 3: raise requests.exceptions.ReadTimeout("slow")
            return R()
        orig_get, orig_sleep = c.requests.get, c.time.sleep
        c.requests.get, c.time.sleep = fake, lambda s: None
        try:
            self.assertEqual(c.get("list")["status"], "000")
        finally:
            c.requests.get, c.time.sleep = orig_get, orig_sleep
        self.assertEqual(len(calls), 3)


class Chunks(unittest.TestCase):
    def test_window_from_to(self):
        os.environ.update(BACKFILL_FROM="2025-07", BACKFILL_TO="2025-12")
        try:
            self.assertEqual(c.window(), (dt.date(2025, 7, 1), dt.date(2025, 12, 31)))
            os.environ["BACKFILL_TO"] = "2025-02"
            os.environ["BACKFILL_FROM"] = "2025-01"
            self.assertEqual(c.window()[1], dt.date(2025, 2, 28))
        finally:
            os.environ.pop("BACKFILL_FROM"); os.environ.pop("BACKFILL_TO")

    def test_merge_older_keeps_ledger_and_adds_first(self):
        f = lambda r, d: {"rcept_no": r, "rcept_dt": d, "type": "결정"}
        old = {"X": {"last_rcept_no": "20260105000001", "first_rcept_no": "20250901000001",
                     "first_rcept_dt": "2025-09-01", "filings": [f("20250901000001", "2025-09-01"), f("20260105000001", "2026-01-05")]}}
        new = {"X": {"last_rcept_no": "20250901000001", "first_rcept_no": "20250801000001", "first_rcept_dt": "2025-08-01",
                     "first_is_correction": False, "decided_dt": "2025-08-01", "amount_first": 100,
                     "filings": [f("20250801000001", "2025-08-01"), f("20250901000001", "2025-09-01")]},
               "Y": {"last_rcept_no": "20250702000001", "first_rcept_no": "20250702000001", "filings": []}}
        out = c.merge_older(new, old)
        self.assertEqual(list(out), ["Y"])
        self.assertEqual(old["X"]["last_rcept_no"], "20260105000001")
        self.assertEqual(old["X"]["first_rcept_dt"], "2025-08-01")
        self.assertEqual(old["X"]["decided_dt"], "2025-08-01")
        self.assertEqual(len(old["X"]["filings"]), 3)
        self.assertEqual(old["X"]["revisions"], 2)


MSDI_REFIX = """<table>
<tr><td rowspan="2">1. 조정에 관한 사항</td><td>회차</td><td>상장여부</td><td>조정전 전환가액 (원)</td><td>조정후 전환가액 (원)</td></tr>
<tr><td>8</td><td>비상장</td><td>3,355</td><td>2,992</td></tr>
<tr><td rowspan="2">2. 전환가능주식수 변동</td><td>회차</td><td colspan="2">미전환사채의 권면(전자등록)총액 (통화단위)</td><td>조정전 전환가능 주식수 (주)</td><td>조정후 전환가능 주식수 (주)</td></tr>
<tr><td>8</td><td>6,000,000,000</td><td>KRW : South-Korean Won</td><td>1,788,375</td><td>2,005,347</td></tr>
<tr><td>3. 조정사유</td><td>시가하락에 따른 조정</td></tr>
<tr><td>5. 조정가액 적용일</td><td>2026-12-11</td></tr></table>"""


class RefixTable(unittest.TestCase):
    def test_price_and_share_sections_are_not_mixed(self):
        import dart_document as dd
        rows = dd.refix(BeautifulSoup(MSDI_REFIX, "html.parser"))
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["series"], r["before"], r["after"]), ("8", 3355, 2992))
        self.assertEqual((r["shares_before"], r["shares_after"]), (1788375, 2005347))
        self.assertEqual(r["outstanding"], 6000000000)
        self.assertEqual(r["reason"], "시가하락에 따른 조정")

    def test_apply_date_row_is_not_a_price(self):
        import dart_document as dd
        doc = """<table><tr><td>조정전 전환가액 (원)</td><td>조정후 전환가액 (원)</td></tr>
<tr><td>1,869</td><td>1,500</td></tr><tr><td>5. 조정가액 적용일</td><td colspan="2">2026-12-16</td></tr></table>"""
        rows = dd.refix(BeautifulSoup(doc, "html.parser"))
        self.assertEqual([(r["before"], r["after"], r["apply_date"]) for r in rows], [(1869, 1500, "2026-12-16")])

    def test_run_together_digits_are_ignored(self):
        import dart_document as dd
        rows = dd.refix(BeautifulSoup(MSDI_REFIX.replace("1,788,375", "1,788,375 " * 60), "html.parser"))
        self.assertEqual((rows[0]["before"], rows[0]["after"]), (3355, 2992))
        self.assertIsNone(rows[0]["shares_before"])   # 틀린 숫자보다 빈칸


if __name__ == "__main__":
    unittest.main()
