"""실데이터 검수에서 발견된 재수집·파싱 오류."""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_dart as collector
import collect_ipo as ipo
import dart_document as doc
import lifecycle


def soup(html):
    return BeautifulSoup(html, 'html.parser')


def rights(day, correction=False):
    title = ("[기재정정]" if correction else "") + "주요사항보고서(유상증자결정)"
    return dict(corp_code="A", corp_name="가", corp_cls="K", report_nm=title,
                rcept_dt=day, rcept_no=day + "000001")


class Collection(unittest.TestCase):
    def test_plan_is_not_an_investor(self):
        plan = """<table><tr><td>정정 사유</td><td>발행대상자, 발행금액, 납입일 변경</td></tr>
        <tr><td>향후 계획</td><td>2024년 4월 26일 납입 진행 예정</td></tr></table>"""
        self.assertEqual(doc.investors(soup(plan)), [])
        valid = """<table><tr><th>발행 대상자명</th><th>발행금액(백만원)</th></tr>
        <tr><td>가조합</td><td>1,200</td></tr></table>"""
        source = soup(valid + plan)
        self.assertEqual(doc.investors(source)[0]["amount"], 1200000000)
        self.assertEqual(doc.evidence(source)["investors"][1][0], "가조합")

    def test_separate_decisions_across_windows_and_replay(self):
        first, second, correction = rights("20250424"), rights("20260904"), rights("20260915", True)
        data = {f["rcept_no"]: dict(ic_mthn="일반공모증자", fdpp_op=str(amt), bddd=date)
                for f, amt, date in [(first, 100, "20250424"), (second, 200, "20260904"),
                                     (correction, 300, "20260904")]}
        latest = collector.build_deals([second, correction], data)
        old = collector.build_deals([first], data, old=latest)
        self.assertTrue(set(old).isdisjoint(latest))
        merged = {**old, **latest}
        replay = collector.build_deals([first, second, correction], data, old=merged)
        self.assertEqual(set(replay), set(merged))
        self.assertEqual(sorted(d["amount"] for d in replay.values()), [100, 300])
        self.assertEqual(len(next(iter(latest.values()))["filings"]), 2)

    def test_split_legacy_without_losing_latest(self):
        a, b = rights("20250424"), rights("20260904")
        details = {x["rcept_no"]: dict(ic_mthn="일반공모증자", fdpp_op=amount)
                   for x, amount in [(a, 100), (b, 200)]}
        old = collector.build_deals([b], details)
        latest = next(iter(old.values()))
        first = next(iter(collector.build_deals([a], details).values()))
        latest["filings"][:0] = first["filings"]
        latest.update(first_rcept_no=a["rcept_no"], first_rcept_dt="2025-04-24", amount_first=100)
        new = collector.build_deals([a], details, old=old)
        collector.detach_recollected(old, new)
        self.assertEqual(latest["decided_dt"], "2026-09-04")
        self.assertEqual(latest["amount"], 200)
        self.assertEqual(len(latest["filings"]), 1)
        self.assertTrue(set(new).isdisjoint(old))

    def test_missing_bond_terms_and_other_issuer(self):
        source = soup("""<table><tr><td>2. 사채의 권면(전자등록)총액 (원)</td><td>2,000,000,000</td></tr>
        <tr><td>납입일</td><td>2026년 12월 10일</td></tr>
        <tr><td>교환대상 주식 종류</td><td>전진건설로봇 기명식 보통주</td></tr></table>""")
        deal = dict(kind="EB", product="EB", group="메자닌", corp_name="모트렉스")
        collector.enrich(deal, source)
        self.assertEqual(deal["amount"], 2000000000)
        self.assertEqual(deal["pay_date"], "2026-12-10")
        self.assertEqual(lifecycle.price_code(deal, {"전진건설로봇": "123456"}), "123456")

    def test_evidence_is_not_reused_for_another_series(self):
        deals = {n: dict(series=n, corp_code="A", pay_date="2026-01-01", product="CB") for n in ("1", "2")}
        event = dict(kind="exercise", report_nm="전환청구권행사", rcept_no="123", corp_code="A", rcept_dt="2026-11-01")
        source = soup("<table><tr><th>회차</th><th>청구일</th></tr><tr><td>제2회</td><td>2026.11.01</td></tr></table>")
        lifecycle.resolve_exercises(deals, [event], lambda _: source)
        lifecycle.apply_payments(deals, [event])
        self.assertIn("paid_confirmed", deals["2"])
        lifecycle.apply_payments(deals, [event])
        self.assertNotIn("paid_confirmed", deals["1"])

    def test_ipo_failed_document_is_retried(self):
        row = dict(corp_code="1", corp_name="가", report_nm="증권신고서(지분증권)", rcept_dt="20261201", rcept_no="20261201000001")
        now = dt.datetime(2026, 12, 1, tzinfo=ipo.KST)
        html = """<p>상장예비심사 수요예측 희망공모가액</p><table><tr><td>주당 공모희망가액</td><td>1,000원 ~ 1,500원</td></tr></table>"""

        def broken(no):
            raise RuntimeError("연결 실패")
        with tempfile.TemporaryDirectory() as tmp, patch.object(ipo, "STATE", str(Path(tmp) / "s.json")), patch.object(collector, "listing", return_value=[row]):
            filings = {}
            self.assertEqual(ipo.collect(filings, now.date(), now.date(), now, broken), 1)
            self.assertEqual(filings, {})
            self.assertEqual(ipo.collect(filings, now.date(), now.date(), now, lambda no: soup(html)), 0)
            self.assertEqual(filings["20261201000001"]["values"]["band_high"], 1500)
            self.assertEqual(ipo.collect(filings, now.date(), now.date(), now, broken), 0)   # 읽은 원문은 다시 받지 않는다

    def test_ipo_refiled_after_withdrawal_is_new_issue(self):
        def f(kind, day, **values):
            return dict(corp_code="1", corp_name="가나기업인수목적 주식회사", kind=kind, rcept_dt=day, ipo=True, seen_at=day, values=values)
        filings = {"1": f("new", "2026-10-01", start="2026-11-12", end="2026-11-13", band_low=20.0, band_high=30.0),
                   "2": f("withdraw", "2026-11-11"),
                   "3": f("new", "2026-12-15", start="2027-01-13", end="2027-01-14"),
                   "4": f("final", "2027-01-11", final_price=2000.0, amount=1e10),
                   "5": f("report", "2027-01-18", list_date="2027-01-25", retail_ratio=3.0)}
        rows = ipo.issues(filings)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("band_low", rows[0])
        lists = ipo.build(rows)
        self.assertEqual(lists["subscriptions"][0]["name"], "가나스팩")
        self.assertTrue(lists["listings"][0]["spac"])
        self.assertEqual(lists["listings"][0]["offer"], 2000)
        self.assertEqual(lists["forecasts"][0]["amount_mil"], 10000)
