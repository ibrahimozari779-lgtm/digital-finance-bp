"""Regression tests for tuzak_mizan.xlsx / dotted-hierarchy trial balance audit findings."""

import os
import sys
from html.parser import HTMLParser
import pandas as pd
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import app, deduplicate_hierarchy
from finance_engine.validation_engine import build_calculation_audit


TUZAK_MIZAN_CSV = """ORNEK A.S. - 2026 ARALIK MIZANI,,,
Tarih: 28.12.2026,,,
,,,
Hesap Kodu,Hesap Adi,Borc Bakiye,Alacak Bakiye
100,KASA,100000,0
100.01,Merkez TL Kasa,100000,0
120,ALICILAR,900000,0
120.01,Yurt Ici Alicilar,900000,0
153,TICARI MALLAR,450000,0
320,SATICILAR,0,300000
500,SERMAYE,0,1150000
""".encode("utf-8")


def test_tuzak_mizan_hierarchy_deduplication_and_honesty():
    client = TestClient(app)
    res = client.post(
        "/api/mizan/analyze",
        files={"file": ("tuzak_mizan.csv", TUZAK_MIZAN_CSV, "text/csv")},
    )
    assert res.status_code == 200
    d = res.json()

    bs = d["statements"]["balance_sheet"]
    k = d["statements"]["kpis"]
    bp = d["business_partner"]

    # 1. Hierarchy deduplication: zero double counting, dotted codes preserved
    assert bs["Current assets"] == 1_450_000.0
    assert bs["Total assets"] == 1_450_000.0
    assert bs["Current liabilities"] == 300_000.0
    assert bs["Total equity incl. current result"] == 1_150_000.0
    assert bs["Total liabilities & equity"] == 1_450_000.0
    assert abs(bs["Balance check difference"]) < 0.01
    assert k["cash"] == 100_000.0
    assert k["receivables"] == 900_000.0
    assert k["inventory"] == 450_000.0
    assert k["payables"] == 300_000.0
    assert d["account_count"] == 5

    trace_codes = {r["account_code"] for r in d["top_accounts_by_abs_balance"]}
    assert "100.01" in trace_codes
    assert "120.01" in trace_codes
    assert "10001" not in trace_codes
    assert "12001" not in trace_codes

    # 2. Audit status matches reality
    audit = bp["calculation_audit"]
    assert audit["status"] == "PASS"
    assert audit["failed_count"] == 0
    assert d["quality"]["score"] == 100

    # 3. No fabricated P&L / debt / interest stories when P&L is absent
    kp = bp["kobi_patron_engine"]
    assert kp["has_pl_data"] is False
    kp_str = str(kp)
    assert "800.000 TL" not in kp_str
    assert "1.200.000 TL" not in kp_str
    assert "400.000 TL" not in kp_str

    # 4. No fabricated 13-week cash inflows when net sales == 0
    p13 = bp["cash_flow_engine"]["thirteen_week_projection"]
    assert p13["available"] is False
    assert p13["weeks"] == []
    assert p13["summary"]["ending_cash_week_13"] == 100_000.0

    # 5. No fabricated burn rate / runway when COGS == 0
    stress = bp["liquidity_stress_testing_engine"]
    assert stress["monthly_burn_rate"] is None
    assert stress["runway_days_normal"] is None


def test_multilevel_and_partial_hierarchy_deduplication():
    df = pd.DataFrame([
        {"account_code": "100", "account_name": "KASA", "debit_balance": 100.0, "credit_balance": 0.0, "balance": 100.0},
        {"account_code": "100.01", "account_name": "TL Kasa", "debit_balance": 60.0, "credit_balance": 0.0, "balance": 60.0},
        {"account_code": "100.01.001", "account_name": "Merkez", "debit_balance": 40.0, "credit_balance": 0.0, "balance": 40.0},
        {"account_code": "100.01.002", "account_name": "Sube", "debit_balance": 20.0, "credit_balance": 0.0, "balance": 20.0},
        {"account_code": "100.02", "account_name": "Doviz Kasa", "debit_balance": 40.0, "credit_balance": 0.0, "balance": 40.0},
        # Partial mismatch: parent 120=500, only child 120.01=300
        {"account_code": "120", "account_name": "ALICILAR", "debit_balance": 500.0, "credit_balance": 0.0, "balance": 500.0},
        {"account_code": "120.01", "account_name": "Kismi", "debit_balance": 300.0, "credit_balance": 0.0, "balance": 300.0},
    ])
    out, removed, mismatches = deduplicate_hierarchy(df)
    kept_codes = set(out["account_code"])
    assert kept_codes == {"100.01.001", "100.01.002", "100.02", "120"}
    assert abs(out["balance"].sum() - 600.0) < 0.01
    assert any(r["account_code"] == "100" for r in removed)
    assert any(m["account_code"] == "120" and m["type"] == "hierarchy_mismatch" for m in mismatches)


def test_validation_engine_catches_unbalanced_balance_sheet():
    stmts = {
        "profit_and_loss": {"Revenue": 0.0, "Sales deductions": 0.0, "Net sales": 0.0, "COGS": 0.0, "Gross profit": 0.0, "Operating expenses": 0.0, "Operating profit": 0.0, "Pre-tax profit": 0.0, "Net profit": 0.0},
        "balance_sheet": {"Total assets": 2_450_000.0, "Total liabilities & equity": 1_450_000.0, "Balance check difference": 1_000_000.0},
        "kpis": {"cash": 200_000.0, "financial_debt": 0.0, "net_debt": -200_000.0},
    }
    audit = build_calculation_audit(stmts)
    assert audit["status"] == "FAIL"
    assert audit["failed_count"] >= 1
    bs_chk = next(c for c in audit["checks"] if c["name"] == "Balance sheet equation")
    assert bs_chk["status"] == "failed"
    assert bs_chk["difference"] == 1_000_000.0


def test_frontend_contract_audit_escaping_and_nesting():
    import frontend_template as ft

    path = os.path.join(BACKEND_DIR, "frontend_template.py")
    with open(path, encoding="utf-8") as f:
        code = f.read()

    # No hardcoded unconditional "%100 Bilanço Denkliği" badges in dynamic report/UI code
    assert "auditStatusEl.innerHTML = '✓ %100 Bilanço Denkliği Doğrulandı';" not in code
    assert "✓ %100 Bilanço Denkliği Mührü" not in code
    assert "✓ %100 Matematiksel Mutabakat" not in code

    # No fake customer names in credit action report
    assert "Kuzey Dağıtım & Lojistik A.Ş." not in code
    assert "Marmara Endüstriyel Çözümler" not in code

    # No double escaping on stress concentration basis
    assert "metric(isEn ? 'Concentration Exposure' : 'İlk 3 Müşteri Kredi Riski', money(stress.top_shock_amount), esc(stress.concentration_basis))" not in code

    # k?.cash fallback present in single-period summary table
    assert "k?.cash ?? wim.cash_amount" in code

    # No nested flowStep_ sections (prevents duplicate sections in PDF export)
    html = ft.APP_HTML
    dash = html[html.find('<div id="dashboard"'):html.find("</main>")]

    class NestCheck(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = []
            self.issues = []
            self.step_parents = {}

        def handle_starttag(self, tag, attrs):
            if tag in ("input", "br", "hr", "img", "meta", "link", "col"):
                return
            tid = dict(attrs).get("id", "")
            if tid.startswith("flowStep_"):
                self.step_parents[tid] = [i for _, i in self.stack if i.startswith("flowStep_")]
            self.stack.append((tag, tid))

        def handle_endtag(self, tag):
            if tag in ("input", "br", "hr", "img", "meta", "link", "col"):
                return
            if not self.stack or self.stack[-1][0] != tag:
                self.issues.append((tag, self.stack[-2:]))
                return
            self.stack.pop()

    checker = NestCheck()
    checker.feed(dash)
    assert not checker.issues, f"HTML tag mismatches: {checker.issues}"
    assert not checker.stack, f"Unclosed HTML tags: {checker.stack}"
    assert len(checker.step_parents) == 7
    for sid, parents in checker.step_parents.items():
        assert parents == [], f"{sid} is nested inside {parents}"
