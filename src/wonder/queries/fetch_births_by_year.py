"""
U.S. Annual Births, 1995–latest (single merged series)

Source: CDC WONDER Natality, which splits years across three datasets:

    D10  1995–2002  births-by-year-1995-2002-req.xml
    D27  2003–2006  births-by-year-2003-2006-req.xml
    D66  2007–latest  births-by-year-2007-2024-req.xml  (asks for all years,
                                                         so it picks up each new
                                                         final year when CDC loads it;
                                                         2025 landed in late 2026)

Each query groups by Year (V20) and returns the Births count (M1).

Outputs:
  births-by-year.csv   — year, births  (1995 through D66's latest year, no totals row)

The older per-epoch CSVs (births-by-year-1995-2002.csv etc.) were exported by
hand and are still read by health-charts; this script leaves them alone.

Usage:
    uv run python src/wonder/queries/fetch_births_by_year.py
"""

import csv
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from wonder.client import WonderClient
from wonder.queries._merge_guard import require_complete

QUERY_DIR = Path(__file__).parent
OUTPUT = PROJECT_ROOT / "data" / "raw" / "wonder" / "births-by-year.csv"

EPOCHS = [
    ("D10 (1995–2002)", "births-by-year-1995-2002-req.xml", 2002),
    ("D27 (2003–2006)", "births-by-year-2003-2006-req.xml", 2006),
    ("D66 (2007–latest)", "births-by-year-2007-2024-req.xml", 2025),
]

# WONDER asks for ~15s between requests.
PAUSE_SECONDS = 16


def parse(client: WonderClient, xml: str) -> list[dict]:
    """Rows are [Year, Births]; skip the totals row."""
    records = []
    for row in client.parse_response_table(xml):
        if row.is_total or len(row.cells) < 2:
            continue
        label = (row.cells[0].label or "").strip()
        births = row.cells[1].get_numeric_value()
        if not (len(label) == 4 and label.isdigit()) or births is None:
            continue
        records.append({"year": int(label), "births": int(births)})
    return records


def main() -> None:
    client = WonderClient(timeout=120)
    results = []

    for i, (label, query_file, _) in enumerate(EPOCHS):
        if i:
            time.sleep(PAUSE_SECONDS)
        print(f"Fetching births {label} …")
        try:
            xml = client.execute_query_file(str(QUERY_DIR / query_file))
            records = parse(client, xml)
        except RuntimeError as exc:
            print(f"  ERROR: {exc}", file=sys.stderr)
            records = []
        print(f"  {len(records)} years")
        results.append(records)

    require_complete(
        *(
            (label, recs, must_year)
            for (label, _, must_year), recs in zip(EPOCHS, results)
        )
    )

    merged: dict[int, int] = {}
    for records in results:
        for r in records:
            merged.setdefault(r["year"], r["births"])

    with open(OUTPUT, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["year", "births"])
        for year in sorted(merged):
            writer.writerow([year, merged[year]])

    years = sorted(merged)
    print(f"  ✓ Wrote {OUTPUT.name}  ({years[0]}–{years[-1]}, {len(years)} years)")
    for y in years[-3:]:
        print(f"    {y}: {merged[y]:,}")


if __name__ == "__main__":
    main()
