"""Comprehensive multi-format Turkish/ERP trial balance & deduplication test suite."""

import io
import os
import sys
import pandas as pd
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import app, to_number_scalar, normalize_hierarchy_code
from finance_engine.numeric_utils import parse_number


def _post_file(filename: str, content: bytes, mime: str = "application/octet-stream"):
    client = TestClient(app)
    res = client.post("/api/mizan/analyze", files={"file": (filename, content, mime)})
    assert res.status_code == 200, f"{filename} failed: {res.status_code} {res.text}"
    return res.json()


def test_real_xlsx_mixed_int_and_dotted_codes_no_double_count():
    """Excel stores 100 as int/float (100.0) and 100.01 as text. Must deduplicate cleanly."""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Mizan"
    ws.append(["ORNEK A.S. - 2026 ARALIK MIZANI", "", "", ""])
    ws.append(["Tarih: 28.12.2026", "", "", ""])
    ws.append(["", "", "", ""])
    ws.append(["Hesap Kodu", "Hesap Adi", "Borc Bakiye", "Alacak Bakiye"])
    ws.append([100, "KASA", 100000, 0])
    ws.append(["100.01", "Merkez TL Kasa", 100000, 0])
    ws.append([120, "ALICILAR", 900000, 0])
    ws.append(["120.01", "Yurt Ici Alicilar", 600000, 0])
    ws.append(["120.02", "Yurt Disi Alicilar", 300000, 0])
    ws.append([153, "TICARI MALLAR", 450000, 0])
    ws.append([320, "SATICILAR", 0, 300000])
    ws.append([500, "SERMAYE", 0, 1150000])
    ws.append(["", "GENEL TOPLAM", 2450000, 1450000])

    buf = io.BytesIO()
    wb.save(buf)

    d = _post_file("tuzak_mizan.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    bs = d["statements"]["balance_sheet"]
    k = d["statements"]["kpis"]
    assert bs["Total assets"] == 1_450_000.0
    assert bs["Total liabilities & equity"] == 1_450_000.0
    assert abs(bs["Balance check difference"]) < 0.01
    assert k["cash"] == 100_000.0
    assert k["receivables"] == 900_000.0
    assert d["business_partner"]["calculation_audit"]["status"] == "PASS"
    assert d["account_count"] == 6  # 100.01, 120.01, 120.02, 153, 320, 500


def test_csv_preserves_trailing_zero_subaccount_codes():
    """CSV dtype=str prevents 100.10 from collapsing to float 100.1."""
    csv_bytes = (
        "Hesap Kodu;Hesap Adı;Borç Bakiye;Alacak Bakiye\n"
        "100;KASA;200.000,00;0,00\n"
        "100.10;USD Kasa;150.000,00;0,00\n"
        "100.20;EUR Kasa;50.000,00;0,00\n"
        "500;SERMAYE;0,00;200.000,00\n"
    ).encode("utf-8")
    d = _post_file("trailing_zero.csv", csv_bytes, "text/csv")
    codes = {r["account_code"] for r in d["top_accounts_by_abs_balance"]}
    assert "100.10" in codes
    assert "100.20" in codes
    assert "100" not in codes
    assert d["statements"]["balance_sheet"]["Total assets"] == 200_000.0
    assert abs(d["statements"]["balance_sheet"]["Balance check difference"]) < 0.01


def test_dash_and_space_separators_normalized_and_deduplicated():
    csv_bytes = (
        "Hesap Kodu,Hesap Adi,Borc Bakiye,Alacak Bakiye\n"
        "100,KASA,100000,0\n"
        "100-01,Merkez Kasa,60000,0\n"
        "100 02,Sube Kasa,40000,0\n"
        "500,SERMAYE,0,100000\n"
    ).encode("utf-8")
    d = _post_file("separators.csv", csv_bytes, "text/csv")
    assert d["statements"]["balance_sheet"]["Total assets"] == 100_000.0
    assert abs(d["statements"]["balance_sheet"]["Balance check difference"]) < 0.01
    codes = {r["account_code"] for r in d["top_accounts_by_abs_balance"]}
    assert codes == {"100.01", "100.02", "500"}


def test_flat_numeric_hierarchy_deduplicated():
    """Logo/Zirve flat sub-accounts without dots: 100 + 10001 + 10002."""
    csv_bytes = (
        "Hesap Kodu,Hesap Adi,Borc Bakiye,Alacak Bakiye\n"
        "100,KASA,100000,0\n"
        "10001,TL Kasa,60000,0\n"
        "10002,Doviz Kasa,40000,0\n"
        "500,SERMAYE,0,100000\n"
    ).encode("utf-8")
    d = _post_file("flat_codes.csv", csv_bytes, "text/csv")
    assert d["statements"]["balance_sheet"]["Total assets"] == 100_000.0
    assert abs(d["statements"]["balance_sheet"]["Balance check difference"]) < 0.01
    assert d["account_count"] == 3


def test_luca_cp1254_semicolon_turkish_numbers():
    """Luca TÜRMOB export: cp1254 encoding, semicolon, Borç Kalan / Alacak Kalan."""
    text = (
        "LUCA MİZAN RAPORU\n"
        "Hesap Kodu;Hesap Adı;Borç Tutarı;Alacak Tutarı;Borç Kalan;Alacak Kalan\n"
        "100;KASA;2.000.000,00;550.000,00;1.450.000,00;0,00\n"
        "100.01;Merkez Kasa;2.000.000,00;550.000,00;1.450.000,00;0,00\n"
        "320;SATICILAR;100.000,00;400.000,00;0,00;300.000,00\n"
        "500;SERMAYE;0,00;1.150.000,00;0,00;1.150.000,00\n"
        "GENEL TOPLAM;GENEL TOPLAM;4.100.000,00;2.650.000,00;2.900.000,00;1.450.000,00\n"
    ).encode("cp1254")
    d = _post_file("luca_mizan.csv", text, "text/csv")
    bs = d["statements"]["balance_sheet"]
    assert bs["Total assets"] == 1_450_000.0
    assert bs["Total liabilities & equity"] == 1_450_000.0
    assert abs(bs["Balance check difference"]) < 0.01
    assert d["business_partner"]["calculation_audit"]["status"] == "PASS"


def test_mikro_six_col_and_netsis_zirve_headers():
    mikro_csv = (
        "Hesap No,Hesap İsmi,Borç Toplam,Alacak Toplam,Borç Bakiye,Alacak Bakiye\n"
        "100,KASA,500000,200000,300000,0\n"
        "500,SERMAYE,0,300000,0,300000\n"
        ",GENEL TOPLAM,500000,500000,300000,300000\n"
    ).encode("utf-8")
    dm = _post_file("mikro.csv", mikro_csv, "text/csv")
    assert dm["statements"]["balance_sheet"]["Total assets"] == 300_000.0
    assert abs(dm["statements"]["balance_sheet"]["Balance check difference"]) < 0.01

    netsis_csv = (
        "Kodu;Adı;B_BAKIYE;A_BAKIYE\n"
        "102;Bankalar;250.000,00;0,00\n"
        "500;Sermaye;0,00;250.000,00\n"
    ).encode("utf-8")
    dn = _post_file("netsis.csv", netsis_csv, "text/csv")
    assert dn["statements"]["balance_sheet"]["Total assets"] == 250_000.0
    assert abs(dn["statements"]["balance_sheet"]["Balance check difference"]) < 0.01


def test_headerless_with_dotted_subaccounts():
    headerless_csv = (
        "100,KASA,100000,0\n"
        "100.01,Merkez Kasa,100000,0\n"
        "120,ALICILAR,400000,0\n"
        "120.01,Musteri A,400000,0\n"
        "500,SERMAYE,0,500000\n"
    ).encode("utf-8")
    d = _post_file("headerless_dotted.csv", headerless_csv, "text/csv")
    bs = d["statements"]["balance_sheet"]
    assert bs["Total assets"] == 500_000.0
    assert bs["Total liabilities & equity"] == 500_000.0
    assert abs(bs["Balance check difference"]) < 0.01
    codes = {r["account_code"] for r in d["top_accounts_by_abs_balance"]}
    assert "100.01" in codes
    assert "120.01" in codes


def test_multisheet_and_same_sheet_duplicate_rows():
    import openpyxl

    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Mizan"
    ws1.append(["Hesap Kodu", "Hesap Adi", "Borc Bakiye", "Alacak Bakiye"])
    ws1.append(["100", "KASA", 100000, 0])
    ws1.append(["100", "KASA", 100000, 0])  # page-break repeat inside same sheet
    ws1.append(["120", "ALICILAR", 500000, 0])
    ws1.append(["500", "SERMAYE", 0, 600000])

    ws2 = wb.create_sheet("Muavin")
    ws2.append(["Hesap Kodu", "Hesap Adi", "Borc Bakiye", "Alacak Bakiye"])
    ws2.append(["100.01", "Merkez TL Kasa", 100000, 0])
    ws2.append(["120", "ALICILAR", 500000, 0])

    buf = io.BytesIO()
    wb.save(buf)

    d = _post_file("multi_sheet_dup.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    bs = d["statements"]["balance_sheet"]
    assert bs["Total assets"] == 600_000.0
    assert bs["Total liabilities & equity"] == 600_000.0
    assert abs(bs["Balance check difference"]) < 0.01


def test_number_and_code_helpers():
    assert parse_number("1.450.000") == 1_450_000.0
    assert parse_number("12.345.678") == 12_345_678.0
    assert parse_number("1.450.000,50") == 1_450_000.50
    assert parse_number("1,450,000.50") == 1_450_000.50
    assert to_number_scalar("₺2.500.000,00") == 2_500_000.0
    assert to_number_scalar("(300.000,00)") == -300_000.0
    assert to_number_scalar("125.000,00 B") == 125_000.0
    assert to_number_scalar("125.000,00 A") == -125_000.0
    assert normalize_hierarchy_code(100.0) == "100"
    assert normalize_hierarchy_code("100.0") == "100"
    assert normalize_hierarchy_code("100.01") == "100.01"
    assert normalize_hierarchy_code("100.10") == "100.10"
    assert normalize_hierarchy_code("100-01/002") == "100.01.002"
