"""
NCES (National Center for Education Statistics) CLI.

Usage:
    uv run python -m nces enrollment            # fetch Digest Table 203.10 → data/raw/nces/
    uv run python -m nces enrollment -o out.csv
"""

import argparse
import sys
from pathlib import Path

from nces import enrollment


def cmd_enrollment(args: argparse.Namespace) -> None:
    print(
        f"Fetching NCES Digest Table {enrollment.TABLE_ID} (public enrollment by grade) …"
    )
    try:
        table = enrollment.fetch()
    except (RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    out = enrollment.write_csv(table, Path(args.output))
    years = sorted(table.rows)
    print(f"  {table.edition}: {table.title}")
    print(f"  ✓ Wrote {out}  ({years[0]}–{years[-1]}, {len(years)} years)")
    for y in years[-3:]:
        r = table.rows[y]
        print(
            f"    fall {y}: kindergarten {r['kindergarten']:,}  grade 1 {r['grade_1']:,}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(prog="nces", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser(
        "enrollment", help="Public school enrollment by grade, national (Table 203.10)"
    )
    p.add_argument(
        "-o", "--output", default=str(enrollment.OUTPUT_FILE), help="CSV path"
    )
    p.set_defaults(func=cmd_enrollment)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
