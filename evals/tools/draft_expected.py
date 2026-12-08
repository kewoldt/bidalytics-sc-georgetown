"""
Draft expected.json for a real county PDF WITHOUT using the model.

pdfplumber reads the table deterministically, and the address/city rules from
the prompt are applied in plain Python. That keeps the answer key independent
of the system under test. The draft is written with "verified": false; a
person must check every row against the PDF before flipping it to true.

Usage:
    python evals/tools/draft_expected.py <pdf> <case_id> "<auction_date>" [--notes "..."]

auction_date must be the exact string the Lambda puts in the prompt, i.e.
str(datetime), e.g. "2025-09-02 00:00:00".
"""

import argparse
import json
import re
import shutil
from pathlib import Path

import pdfplumber

CASES_DIR = Path(__file__).resolve().parents[1] / "cases"
CASE_NUMBER = re.compile(r"^\d{4}-\w+")


def split_address(cell):
    """Mirror the prompt's rules: split on the LAST comma; Gtown -> Georgetown;
    no comma -> whole cell is the address and the city is Georgetown."""
    cell = re.sub(r"\s+", " ", cell or "").strip()
    if "," in cell:
        address, city = cell.rsplit(",", 1)
        address, city = address.strip(), city.strip()
    else:
        address, city = cell, "Georgetown"
    if city == "Gtown":
        city = "Georgetown"
    return address, city


def extract_rows(pdf_path):
    rows = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables():
                for row in table:
                    cells = [re.sub(r"\s+", " ", c or "").strip() for c in row]
                    # Data rows start with a case number like 2024-551; this skips
                    # the (watermarked) header row and the disclaimer page.
                    if len(cells) >= 5 and CASE_NUMBER.match(cells[0]):
                        rows.append(cells[:5])
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("case_id")
    ap.add_argument("auction_date")
    ap.add_argument("--notes", default="")
    args = ap.parse_args()

    records = []
    for case_number, plaintiff, defendant, tms, address_cell in extract_rows(args.pdf):
        address, city = split_address(address_cell)
        records.append({
            "caseNumber": case_number,
            "plaintiff": plaintiff,
            "defendant": defendant,
            "tms": tms,
            "address": address,
            "county": "Georgetown",
            "city": city,
            "auctionDate": args.auction_date,
            "state": "SC",
        })

    case_dir = CASES_DIR / args.case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(args.pdf, case_dir / "input.pdf")
    (case_dir / "expected.json").write_text(json.dumps(records, indent=2) + "\n")
    (case_dir / "meta.json").write_text(json.dumps({
        "auction_date": args.auction_date,
        "source": "real",
        "verified": False,
        "notes": args.notes,
    }, indent=2) + "\n")
    print(f"Drafted {len(records)} records into {case_dir}. Verify each row against the PDF, "
          f"then set \"verified\": true in meta.json.")


if __name__ == "__main__":
    main()
