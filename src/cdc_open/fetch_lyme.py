"""
Roll up CDC's Lyme disease public-use data into annual national and state series.

Source: "Lyme disease public use aggregated data with geography" on data.cdc.gov,
published as one Socrata dataset per era (1992-2007, 2008-2021, 2022-2023, ...).
Each row is a suppressed-cell count by year x state x county x case status x
sex x age group. This is finalized NNDSS data.

Why not WONDER or the weekly NNDSS table:
  - WONDER's NNDSS annual summary (D130) only covers 2016-2023.
  - NNDSS weekly (x9gk-5huc) has no Lyme rows; Lyme is reported annually.

The era datasets are found through the data.cdc.gov catalog by name, so when
CDC publishes a new era (e.g. "2024-2025") it's picked up without a code
change. The known IDs are the fallback if the catalog is unreachable.

Case definition break: from 2022, high-incidence states may report cases on
lab evidence alone, classified as *probable*. Totals jump (~35k -> 62k -> 89k)
and confirmed counts collapse; that's a surveillance change, not a change in
disease risk. Charts should mark 2022.

Outputs (data/raw/cdc_open/):
  lyme_cases_by_year.csv   year, case_status, cases   (Confirmed/Probable/Total)
  lyme_cases_by_state.csv  year, state, case_status, cases

"Suppressed"/"Unknown" states are kept in the state file so state rows sum to
the national total.

    uv run python -m cdc_open.fetch_lyme
"""

from __future__ import annotations

import csv
import os
from collections import defaultdict
from pathlib import Path

import requests

from cdc_open.client import SodaClient

CATALOG_URL = "https://data.cdc.gov/api/catalog/v1"
NAME_PREFIX = "lyme disease public use aggregated data with geography"
# Fallback when the catalog is unreachable; keep in sync with datasets.py.
KNOWN_IDS = ("84rx-ksgd", "qtbi-xd4i", "x5j9-wybp")

_OUT_DIR = Path("data/raw/cdc_open")
_TIMEOUT = 60
_STATUSES = ("Confirmed", "Probable")


def discover_dataset_ids() -> list[str]:
    """Return IDs of every Lyme aggregated-with-geography era dataset."""
    try:
        resp = requests.get(
            CATALOG_URL,
            params={
                "q": "Lyme disease public use aggregated",
                "domains": "data.cdc.gov",
                "limit": 50,
            },
            timeout=_TIMEOUT,
        )
        resp.raise_for_status()
        ids = [
            r["resource"]["id"]
            for r in resp.json().get("results", [])
            if r["resource"]["name"].lower().startswith(NAME_PREFIX)
        ]
    except (requests.RequestException, KeyError, ValueError) as exc:
        print(f"  catalog lookup failed ({exc}); using known dataset IDs")
        return list(KNOWN_IDS)

    if not ids:
        print("  catalog returned no Lyme datasets; using known dataset IDs")
        return list(KNOWN_IDS)
    new = sorted(set(ids) - set(KNOWN_IDS))
    if new:
        print(
            f"  NOTE: new Lyme dataset(s) on data.cdc.gov: {new} -- add to datasets.py"
        )
    return sorted(set(ids))


def fetch_rows(client: SodaClient, dataset_ids: list[str]) -> list[dict]:
    """Server-side sum of cases by year x state x case_status across eras."""
    rows: list[dict] = []
    for ds_id in dataset_ids:
        rows.extend(
            client.get(
                ds_id,
                select="year, state, case_status, sum(frequency) as cases",
                group="year, state, case_status",
                limit=50000,
            )
        )
    return rows


def rollup(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Build (by_year, by_state) long-format rows, each with a Total status.

    Raises ValueError on an empty result or a gap in the year sequence -- a
    missing year means an era dataset was dropped or renamed.
    """
    state_counts: dict[tuple[int, str, str], int] = defaultdict(int)
    for r in rows:
        status = r["case_status"].strip().title()
        if status not in _STATUSES:
            raise ValueError(f"unexpected case_status {r['case_status']!r}")
        key = (int(r["year"]), r["state"].strip(), status)
        state_counts[key] += int(float(r["cases"]))

    if not state_counts:
        raise ValueError("no Lyme rows returned")

    years = sorted({y for y, _, _ in state_counts})
    missing = sorted(set(range(years[0], years[-1] + 1)) - set(years))
    if missing:
        raise ValueError(f"Lyme series has missing years: {missing}")

    nat: dict[tuple[int, str], int] = defaultdict(int)
    st_total: dict[tuple[int, str], int] = defaultdict(int)
    for (year, state, status), n in state_counts.items():
        nat[(year, status)] += n
        nat[(year, "Total")] += n
        st_total[(year, state)] += n

    by_year = [
        {"year": y, "case_status": s, "cases": nat[(y, s)]}
        for y in years
        for s in (*_STATUSES, "Total")
        if (y, s) in nat
    ]
    by_state = sorted(
        [
            {"year": y, "state": st, "case_status": s, "cases": n}
            for (y, st, s), n in state_counts.items()
        ]
        + [
            {"year": y, "state": st, "case_status": "Total", "cases": n}
            for (y, st), n in st_total.items()
        ],
        key=lambda r: (r["year"], r["state"], r["case_status"]),
    )
    return by_year, by_state


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def fetch_lyme(out_dir: Path = _OUT_DIR) -> tuple[list[dict], list[dict]]:
    client = SodaClient(
        app_token=os.environ.get("CDC_DATA_APP_TOKEN"), timeout=_TIMEOUT
    )
    by_year, by_state = rollup(fetch_rows(client, discover_dataset_ids()))
    out_dir.mkdir(parents=True, exist_ok=True)
    _write(out_dir / "lyme_cases_by_year.csv", by_year)
    _write(out_dir / "lyme_cases_by_state.csv", by_state)
    return by_year, by_state


def main() -> None:
    print("  fetching Lyme disease public use data ...", flush=True)
    by_year, by_state = fetch_lyme()
    print(
        f"  {by_year[0]['year']}..{by_year[-1]['year']}: {len(by_year)} national rows, "
        f"{len(by_state)} state rows -> {_OUT_DIR}/lyme_cases_by_{{year,state}}.csv"
    )


if __name__ == "__main__":
    main()
