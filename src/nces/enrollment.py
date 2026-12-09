"""
Public school enrollment by grade, U.S. national (NCES Digest Table 203.10).

Table 203.10, "Enrollment in public elementary and secondary schools, by level
and grade", is compiled from the Common Core of Data (CCD) State Nonfiscal
Survey. It covers the 50 states + DC, fall 1980, 1985, then every fall from 1990
to the latest school year, published in thousands.

Each Digest edition lives at /programs/digest/dYY/; the newest edition isn't
always the current calendar year, so we probe backwards from next year.

Columns that carry footnotes span two cells per row (the value, then a cell
holding only the footnote marker, e.g. ``<sup>3</sup>`` or nothing). We expand
the header spans into a grid and read each value from the first cell of its span.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import requests
from bs4 import BeautifulSoup, Tag

TABLE_ID = "203.10"
DIGEST_URL = "https://nces.ed.gov/programs/digest/d{yy}/tables/dt{yy}_{table}.asp"

PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = PROJECT_ROOT / "data" / "raw" / "nces"
OUTPUT_FILE = OUTPUT_DIR / "public-enrollment-by-grade.csv"

# Header label → CSV column. Order of the output columns follows this dict.
COLUMN_NAMES = {
    "All grades": "all_grades",
    "Prekindergarten through grade 8 Total": "prek_8_total",
    "Prekindergarten": "prek",
    "Kindergarten": "kindergarten",
    **{
        f"{n}{suf} grade": f"grade_{n}"
        for n, suf in [
            (1, "st"),
            (2, "nd"),
            (3, "rd"),
            (4, "th"),
            (5, "th"),
            (6, "th"),
            (7, "th"),
            (8, "th"),
        ]
    },
    "Elementary ungraded": "elementary_ungraded",
    "Grades 9 through 12 Total": "grades_9_12_total",
    **{f"{n}th grade": f"grade_{n}" for n in (9, 10, 11, 12)},
    "Secondary ungraded": "secondary_ungraded",
}


@dataclass
class DigestTable:
    edition: str  # e.g. "d25"
    url: str
    title: str
    columns: list[str]  # CSV column names, excluding "year"
    rows: dict[int, dict[str, int | None]]  # year → {column: persons}


def find_latest_edition(
    table: str = TABLE_ID, session: requests.Session | None = None, lookback: int = 4
) -> tuple[str, str]:
    """Return (edition, html) for the newest Digest edition that has ``table``."""
    http = session or requests.Session()
    start = date.today().year % 100 + 1
    tried = []
    for yy in range(start, start - lookback - 1, -1):
        url = DIGEST_URL.format(yy=f"{yy:02d}", table=table)
        resp = http.get(url, timeout=60)
        tried.append(f"{url} → {resp.status_code}")
        if resp.status_code == 200 and "<table" in resp.text:
            return f"d{yy:02d}", resp.text
    raise RuntimeError(
        "No Digest edition found for table " + table + ":\n  " + "\n  ".join(tried)
    )


def _cell_text(cell: Tag) -> str:
    return " ".join(cell.get_text(" ", strip=True).split())


def _header_text(cell: Tag) -> str:
    """Header label without footnote markers ("Ungraded<sup>1</sup>" → "Ungraded")."""
    text = "".join(s for s in cell.find_all(string=True) if not s.find_parent("sup"))
    return " ".join(text.split())


def _leaf_headers(thead: Tag) -> list[tuple[str, int]]:
    """Expand the header rows (spans included) into (label, td_index) per data column.

    Columns that carry footnotes span two grid columns (value, then footnote
    marker), so a label is recorded once, at the first grid column it covers.
    ``td_index`` counts <td> cells only, since "Year" is the row's <th>.
    """
    grid: dict[tuple[int, int], str] = {}
    header_rows = [
        tr
        for tr in thead.find_all("tr")
        # Skip the "1 2 3 …" column-number row.
        if tr.find("th")
        and not all(_cell_text(c).isdigit() for c in tr.find_all(["th", "td"]))
    ]
    for r, tr in enumerate(header_rows):
        c = 0
        for th in tr.find_all("th"):
            while (r, c) in grid:
                c += 1
            rs, cs = int(th.get("rowspan", 1)), int(th.get("colspan", 1))
            for dr in range(rs):
                for dc in range(cs):
                    grid[(r + dr, c + dc)] = _header_text(th)
            c += cs
    n_rows = len(header_rows)
    n_cols = max(c for _, c in grid) + 1

    labels: list[tuple[str, int]] = []
    prev = None
    for c in range(n_cols):
        # Path of distinct labels from top to bottom, skipping the "[In thousands]" banner.
        path: list[str] = []
        for r in range(n_rows):
            lbl = grid.get((r, c), "")
            if lbl and not lbl.startswith("[") and (not path or path[-1] != lbl):
                path.append(lbl)
        if path and path[0] == "Year":
            continue
        # "Total" and "Ungraded" are ambiguous on their own; qualify with the group.
        leaf = path[-1] if path else ""
        if leaf in ("Total",) and len(path) > 1:
            leaf = f"{path[-2]} {leaf}"
        if leaf.lower() == "ungraded" and len(path) > 1:
            leaf = ("Elementary" if "8" in path[-2] else "Secondary") + " ungraded"
        # A label spanning two grid columns is value + footnote: keep it once.
        if leaf != prev:
            labels.append((leaf, c - 1))
        prev = leaf
    return labels


def _parse_number(text: str) -> int | None:
    t = text.replace(",", "").strip()
    if not re.fullmatch(r"\d+(\.\d+)?", t):
        return None  # "†", "—", "‡" etc.
    return round(float(t) * 1000)  # table is in thousands


SUBTOTALS = {
    "prek_8_total": [
        "prek",
        "kindergarten",
        *(f"grade_{n}" for n in range(1, 9)),
        "elementary_ungraded",
    ],
    "grades_9_12_total": [*(f"grade_{n}" for n in range(9, 13)), "secondary_ungraded"],
}


def _check_subtotals(rows: dict[int, dict[str, int | None]]) -> None:
    """Grades must add up to the published subtotal (± rounding), or columns are misaligned."""
    for year, row in rows.items():
        for total_col, parts in SUBTOTALS.items():
            if row.get(total_col) is None:
                continue
            got = sum(row.get(p) or 0 for p in parts)
            tolerance = 1000 * len(parts)  # each part rounded to the nearest thousand
            if abs(got - row[total_col]) > tolerance:
                raise ValueError(
                    f"{year}: {total_col}={row[total_col]:,} but parts sum to {got:,}; "
                    "column layout may have changed"
                )


def parse_table(html: str, edition: str = "", url: str = "") -> DigestTable:
    soup = BeautifulSoup(html, "lxml")
    table = next(
        (
            t
            for t in soup.find_all("table")
            if t.find("thead") and "Kindergarten" in t.get_text()
        ),
        None,
    )
    if table is None:
        raise ValueError("Could not find the enrollment-by-grade table in the page")

    caption = table.find("caption")
    title = _cell_text(caption) if caption else ""
    if "thousands" not in table.find("thead").get_text().lower():
        raise ValueError("Expected the table to be '[In thousands]'; layout changed?")

    labels = _leaf_headers(table.find("thead"))
    unknown = [lbl for lbl, _ in labels if lbl not in COLUMN_NAMES]
    if unknown:
        raise ValueError(f"Unrecognized column headers: {unknown}")
    columns = [COLUMN_NAMES[lbl] for lbl, _ in labels]
    positions = [idx for _, idx in labels]
    n_cells = positions[-1] + 1
    for required in ("kindergarten", "grade_1"):
        if required not in columns:
            raise ValueError(f"Table is missing the {required} column")

    rows: dict[int, dict[str, int | None]] = {}
    body = table.find("tbody") or table
    for tr in body.find_all("tr"):
        th = tr.find("th")
        year_text = _cell_text(th) if th else ""
        m = re.fullmatch(r"(\d{4})", year_text)
        if not m:
            continue
        tds = tr.find_all("td")
        if len(tds) < n_cells:
            raise ValueError(f"Row {year_text}: {len(tds)} cells, expected ≥ {n_cells}")
        rows[int(m.group(1))] = {
            col: _parse_number(_cell_text(tds[i])) for col, i in zip(columns, positions)
        }

    if not rows:
        raise ValueError("No year rows parsed")
    _check_subtotals(rows)
    return DigestTable(
        edition=edition, url=url, title=title, columns=columns, rows=rows
    )


def fetch(session: requests.Session | None = None) -> DigestTable:
    edition, html = find_latest_edition(session=session)
    url = DIGEST_URL.format(yy=edition[1:], table=TABLE_ID)
    return parse_table(html, edition=edition, url=url)


def write_csv(table: DigestTable, path: Path = OUTPUT_FILE) -> Path:
    """Write wide CSV: year (fall of school year), then one column per grade, in persons."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = [c for c in dict.fromkeys(COLUMN_NAMES.values()) if c in table.columns]
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["year", *ordered])
        for year in sorted(table.rows):
            row = table.rows[year]
            writer.writerow(
                [year, *("" if row[c] is None else row[c] for c in ordered)]
            )
    return path
