"""
Generate synthetic foreclosure PDFs whose correct extraction is known by
construction, so they can be marked verified without hand-checking.

They target the parts of the prompt most likely to regress:
  - synthetic-address-rules: every address/city rule (last-comma split, Gtown,
    no comma, commas inside names) in one 8-column table shaped like the
    county's real PDF.
  - synthetic-two-page: a 25-row table that spans a page break, to catch
    dropped rows and output truncation (max_tokens).

All names, case numbers and parcels are fictional.

Usage: python evals/tools/make_synthetic_cases.py
"""

import json
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

CASES_DIR = Path(__file__).resolve().parents[1] / "cases"
HEADER = ["Case Number", "Plaintiff", "Defendant", "TMS", "Address",
          "Date of Compliance", "Interest Rate", "Deficiency"]


def expected_record(row, auction_date, address, city):
    return {
        "caseNumber": row[0], "plaintiff": row[1], "defendant": row[2], "tms": row[3],
        "address": address, "county": "Georgetown", "city": city,
        "auctionDate": auction_date, "state": "SC",
    }


def build_pdf(path, title, rows):
    styles = getSampleStyleSheet()
    cell = styles["BodyText"]
    cell.fontSize = 8
    cell.leading = 10
    data = [HEADER] + [[Paragraph(c, cell) for c in r] for r in rows]
    table = Table(data, repeatRows=1, colWidths=[62, 120, 120, 92, 150, 62, 52, 52])
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
        ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
        ("FONTSIZE", (0, 0), (-1, 0), 8),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    doc = SimpleDocTemplate(str(path), pagesize=landscape(letter),
                            leftMargin=30, rightMargin=30, topMargin=30, bottomMargin=30)
    doc.build([Paragraph(title, styles["Heading2"]), Spacer(1, 8), table])


def write_case(case_id, title, auction_date, rows_with_truth, notes):
    case_dir = CASES_DIR / case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    rows = [r for r, _, _ in rows_with_truth]
    build_pdf(case_dir / "input.pdf", title, rows)
    expected = [expected_record(r, auction_date, a, c) for r, a, c in rows_with_truth]
    (case_dir / "expected.json").write_text(json.dumps(expected, indent=2) + "\n")
    (case_dir / "meta.json").write_text(json.dumps({
        "auction_date": auction_date, "source": "synthetic", "verified": True, "notes": notes,
    }, indent=2) + "\n")
    print(f"Wrote {case_id}: {len(expected)} records")


def address_rules_case():
    tail = ["20 days", "in Note", "No"]
    rows = [
        # (row cells, expected address, expected city)
        (["2026-101", "Coastal Federal Credit Union", "Alan R. Ward", "02-0111-022-00-00",
          "12 Oak Street, Gtown"] + tail, "12 Oak Street", "Georgetown"),
        (["2026-102", "Palmetto Mortgage Co.", "Brenda Lyle", "04-0222-031-00-00",
          "400 Main Street"] + tail, "400 Main Street", "Georgetown"),
        (["2026-103", "Harbor Bank, N.A.", "Carl Ives, Dana Ives, and Any Heirs", "04-0187-115-00-00",
          "Unit 4, 55 Front St., Murrells Inlet"] + tail, "Unit 4, 55 Front St.", "Murrells Inlet"),
        (["2026-104", "Lowcountry Servicing LLC", "Evan T. Brooks", "03-0415-019-00-00",
          "9 Pine Rd., Andrews"] + tail, "9 Pine Rd.", "Andrews"),
        (["2026-105", "Sandhill Loan Trust", "Faye Morgan", "04-195E-201",
          "77 Marsh View Dr., Pawleys Island"] + tail, "77 Marsh View Dr.", "Pawleys Island"),
        (["2026-106", "Waccamaw Neck POA", "Glen O'Neal", "03-416-022-05-00(lot)",
          "Lot 12 Cypress Run, Hemingway"] + tail, "Lot 12 Cypress Run", "Hemingway"),
        (["2026-107", "First Tidewater Bank", "Hal Jenkins Jr.", "01-0205-077-00-00",
          "1500 Highmarket St, Gtown"] + tail, "1500 Highmarket St", "Georgetown"),
        (["2026-108", "Inlet Credit Union", "Ivy Salters", "02-0160-009-00-00",
          "Tract B Old Pee Dee Rd"] + tail, "Tract B Old Pee Dee Rd", "Georgetown"),
    ]
    write_case(
        "synthetic-address-rules",
        "Master-in-Equity Foreclosure Sales (synthetic test data)",
        "2026-03-02 00:00:00",
        rows,
        "Covers last-comma split, Gtown expansion, no-comma default, and commas inside names/addresses.",
    )


def two_page_case():
    plaintiffs = ["Coastal Federal Credit Union", "Palmetto Mortgage Co.", "Harbor Bank, N.A.",
                  "Lowcountry Servicing LLC", "Sandhill Loan Trust"]
    first = ["Ann", "Ben", "Cora", "Dale", "Edna", "Finn", "Gail", "Hugh", "Iris", "Jack",
             "Kay", "Luis", "Mae", "Ned", "Opal", "Pete", "Rosa", "Sam", "Tess", "Vic",
             "Wade", "Yvette", "Zack", "Bea", "Cal"]
    last = ["Abbott", "Barnes", "Cole", "Dunn", "Ellis", "Ford", "Grant", "Hale", "Irby", "Joyner"]
    streets = ["Bay St.", "Church St.", "Fraser St.", "Prince St.", "Duke St.", "Queen St."]
    cities = ["Gtown", "Andrews", "Pawleys Island", "Murrells Inlet", "Hemingway"]

    rows = []
    for i in range(25):
        city_cell = cities[i % len(cities)]
        street = f"{100 + i * 7} {streets[i % len(streets)]}"
        row = [f"2026-{300 + i}", plaintiffs[i % len(plaintiffs)],
               f"{first[i]} {last[i % len(last)]}", f"0{1 + i % 6}-0{300 + i}-0{10 + i}-00-00",
               f"{street}, {city_cell}", "30 days", "in Note", "Yes" if i % 3 == 0 else "No"]
        rows.append((row, street, "Georgetown" if city_cell == "Gtown" else city_cell))

    write_case(
        "synthetic-two-page",
        "Master-in-Equity Foreclosure Sales (synthetic test data, 25 rows)",
        "2026-04-06 00:00:00",
        rows,
        "25 rows across a page break: catches dropped rows and max_tokens truncation.",
    )


if __name__ == "__main__":
    address_rules_case()
    two_page_case()
