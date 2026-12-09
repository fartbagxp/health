"""
Tests for the NCES module (Digest Table 203.10 parser).

Run unit tests only (no network):
    uv run pytest tests/test_nces.py -m "not integration"

Run integration tests (hits nces.ed.gov):
    uv run pytest tests/test_nces.py -m integration -v
"""

import csv
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from nces import enrollment

FIXTURE = Path(__file__).parent / "fixtures" / "nces_digest_203.10.html"


@pytest.fixture(scope="module")
def table():
    return enrollment.parse_table(FIXTURE.read_text(), edition="d25")


class TestParseTable:
    def test_years(self, table):
        assert sorted(table.rows) == [1980, 2019, 2024]

    def test_columns_in_header_order(self, table):
        assert table.columns[:5] == [
            "all_grades",
            "prek_8_total",
            "prek",
            "kindergarten",
            "grade_1",
        ]
        assert table.columns[-1] == "secondary_ungraded"
        assert len(table.columns) == 19

    def test_values_scaled_from_thousands(self, table):
        assert table.rows[2024]["kindergarten"] == 3_479_000
        assert table.rows[2024]["grade_1"] == 3_417_000
        assert table.rows[2024]["all_grades"] == 49_387_000

    def test_footnote_cells_skipped(self, table):
        # 2019 has <sup>3</sup> footnote cells after all_grades, prek_8_total and prek;
        # 1980 has empty footnote cells in the same spots. Both must line up.
        assert table.rows[2019]["prek"] == 1_586_000
        assert table.rows[2019]["kindergarten"] == 3_716_000
        assert table.rows[1980]["prek"] == 96_000
        assert table.rows[1980]["kindergarten"] == 2_593_000

    def test_title(self, table):
        assert table.title.startswith("Table 203.10.")

    def test_unknown_header_rejected(self):
        html = FIXTURE.read_text().replace(">Kindergarten<", ">Kindergarten_x<", 1)
        with pytest.raises(ValueError, match="Unrecognized column headers"):
            enrollment.parse_table(html)

    def test_subtotal_mismatch_rejected(self):
        rows = {
            2024: {"prek_8_total": 10_000_000, "prek": 1_000, "kindergarten": 1_000}
        }
        with pytest.raises(ValueError, match="column layout may have changed"):
            enrollment._check_subtotals(rows)


class TestWriteCsv:
    def test_round_trip(self, table, tmp_path):
        out = enrollment.write_csv(table, tmp_path / "enrollment.csv")
        with open(out) as f:
            rows = list(csv.DictReader(f))
        assert [r["year"] for r in rows] == ["1980", "2019", "2024"]
        assert rows[-1]["kindergarten"] == "3479000"
        assert next(iter(rows[0])) == "year"


@pytest.mark.integration
def test_live_latest_edition():
    table = enrollment.fetch()
    assert max(table.rows) >= 2024
    assert table.rows[max(table.rows)]["kindergarten"] > 2_000_000
