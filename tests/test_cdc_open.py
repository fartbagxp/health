"""
Tests for cdc_open module.

Run unit tests only (no network):
    uv run pytest tests/test_cdc_open.py -m "not integration"

Run integration tests (hits data.cdc.gov):
    uv run pytest tests/test_cdc_open.py -m integration -v
"""

import csv
import json
import subprocess
import sys
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from cdc_open.aggregate import _week_start, aggregate_series, weekly_median
from cdc_open.client import SodaClient
from cdc_open.datasets import DATASETS, Dataset
from cdc_open.download import download_all
from cdc_open.tools import TOOLS, execute_tool

# =============================================================================
# Dataset registry
# =============================================================================


class TestDatasets:
    def test_all_datasets_have_required_fields(self):
        for key, ds in DATASETS.items():
            assert isinstance(ds, Dataset), key
            assert ds.id, f"{key} missing id"
            assert ds.name, f"{key} missing name"
            assert ds.description, f"{key} missing description"
            assert ds.years, f"{key} missing years"

    def test_dataset_ids_are_unique(self):
        # nndss_weekly and nndss_measles intentionally share x9gk-5huc (same table,
        # different soql_where filters), so we allow exactly one duplicate pair.
        ids = [ds.id for ds in DATASETS.values()]
        duplicates = len(ids) - len(set(ids))
        assert duplicates <= 1, f"Unexpected duplicate dataset IDs: {duplicates} extra"

    def test_known_datasets_present(self):
        expected = [
            "leading_death",
            "life_expectancy",
            "places_county",
            "weekly_deaths",
            "drug_overdose_state",
        ]
        for key in expected:
            assert key in DATASETS, f"Missing dataset: {key}"

    def test_dataset_count(self):
        # Bump alongside any registry change -- this and the CLI's `list`
        # assertion below are the only two places the count is pinned.
        assert len(DATASETS) == 72


# =============================================================================
# SodaClient
# =============================================================================


class TestSodaClient:
    def _mock_response(self, data: list[dict]):
        resp = MagicMock()
        resp.json.return_value = data
        resp.raise_for_status = MagicMock()
        return resp

    def test_builds_correct_url(self):
        client = SodaClient()
        with patch.object(
            client.session, "get", return_value=self._mock_response([])
        ) as mock_get:
            client.get("bi63-dtpu")
            url = mock_get.call_args[0][0]
            assert url == "https://data.cdc.gov/resource/bi63-dtpu.json"

    def test_passes_limit(self):
        client = SodaClient()
        with patch.object(
            client.session, "get", return_value=self._mock_response([])
        ) as mock_get:
            client.get("bi63-dtpu", limit=42)
            params = mock_get.call_args[1]["params"]
            assert params["$limit"] == 42

    def test_passes_where_clause(self):
        client = SodaClient()
        with patch.object(
            client.session, "get", return_value=self._mock_response([])
        ) as mock_get:
            client.get("bi63-dtpu", where="year = '2015'")
            params = mock_get.call_args[1]["params"]
            assert params["$where"] == "year = '2015'"

    def test_omits_none_params(self):
        client = SodaClient()
        with patch.object(
            client.session, "get", return_value=self._mock_response([])
        ) as mock_get:
            client.get("bi63-dtpu")
            params = mock_get.call_args[1]["params"]
            assert "$where" not in params
            assert "$select" not in params
            assert "$group" not in params
            assert "$order" not in params

    def test_passes_all_soda_params(self):
        client = SodaClient()
        with patch.object(
            client.session, "get", return_value=self._mock_response([])
        ) as mock_get:
            client.get(
                "bi63-dtpu",
                where="year='2015'",
                select="year, state",
                group="year",
                order="year DESC",
                limit=50,
            )
            params = mock_get.call_args[1]["params"]
            assert params["$where"] == "year='2015'"
            assert params["$select"] == "year, state"
            assert params["$group"] == "year"
            assert params["$order"] == "year DESC"
            assert params["$limit"] == 50

    def test_returns_parsed_json(self):
        client = SodaClient()
        fake_data = [{"year": "2015", "state": "Ohio", "deaths": "100"}]
        with patch.object(
            client.session, "get", return_value=self._mock_response(fake_data)
        ):
            result = client.get("bi63-dtpu")
            assert result == fake_data

    def test_caches_identical_requests(self):
        client = SodaClient()
        fake_data = [{"year": "2015"}]
        with patch.object(
            client.session, "get", return_value=self._mock_response(fake_data)
        ) as mock_get:
            client.get("bi63-dtpu", where="year='2015'")
            client.get("bi63-dtpu", where="year='2015'")
            assert mock_get.call_count == 1

    def test_does_not_cache_different_requests(self):
        client = SodaClient()
        with patch.object(
            client.session, "get", return_value=self._mock_response([])
        ) as mock_get:
            client.get("bi63-dtpu", where="year='2015'")
            client.get("bi63-dtpu", where="year='2016'")
            assert mock_get.call_count == 2

    def test_clear_cache_forces_refetch(self):
        client = SodaClient()
        with patch.object(
            client.session, "get", return_value=self._mock_response([])
        ) as mock_get:
            client.get("bi63-dtpu")
            client.clear_cache()
            client.get("bi63-dtpu")
            assert mock_get.call_count == 2

    def test_sets_app_token_header(self):
        client = SodaClient(app_token="test-token-123")
        assert client.session.headers.get("X-App-Token") == "test-token-123"

    def test_no_app_token_header_when_omitted(self):
        client = SodaClient()
        assert "X-App-Token" not in client.session.headers


# =============================================================================
# Tools
# =============================================================================


class TestTools:
    def test_tools_is_list(self):
        assert isinstance(TOOLS, list)
        assert len(TOOLS) > 0

    def test_each_tool_has_required_keys(self):
        for tool in TOOLS:
            assert "name" in tool, f"Tool missing 'name': {tool}"
            assert "description" in tool, f"Tool {tool['name']} missing 'description'"
            assert "input_schema" in tool, f"Tool {tool['name']} missing 'input_schema'"

    def test_input_schemas_are_objects(self):
        for tool in TOOLS:
            schema = tool["input_schema"]
            assert schema["type"] == "object", f"{tool['name']} schema type != object"
            assert "properties" in schema, f"{tool['name']} schema missing properties"

    def test_query_dataset_tool_has_required_field(self):
        tool = next(t for t in TOOLS if t["name"] == "query_dataset")
        required = tool["input_schema"].get("required", [])
        assert "dataset_id" in required

    def test_tool_names_are_unique(self):
        names = [t["name"] for t in TOOLS]
        assert len(names) == len(set(names))

    def test_execute_tool_unknown_raises(self):
        with pytest.raises(ValueError, match="Unknown tool"):
            execute_tool("nonexistent_tool", {})

    def test_execute_tool_dispatches_correctly(self):
        # _DISPATCH holds direct function references captured at import time,
        # so patch the dict entry rather than the sdk module attribute.
        fake_rows = [{"year": "2015", "state": "Ohio"}]
        mock_fn = MagicMock(return_value=fake_rows)
        with patch(
            "cdc_open.tools._DISPATCH", {"get_leading_causes_of_death": mock_fn}
        ):
            result = execute_tool(
                "get_leading_causes_of_death", {"state": "Ohio", "year": 2015}
            )
            mock_fn.assert_called_once_with(state="Ohio", year=2015)
            assert result == fake_rows

    def test_execute_query_dataset_tool(self):
        fake_rows = [{"year": "2015"}]
        mock_fn = MagicMock(return_value=fake_rows)
        with patch("cdc_open.tools._DISPATCH", {"query_dataset": mock_fn}):
            result = execute_tool(
                "query_dataset", {"dataset_id": "bi63-dtpu", "limit": 10}
            )
            mock_fn.assert_called_once_with(dataset_id="bi63-dtpu", limit=10)
            assert result == fake_rows

    def test_all_tools_are_dispatchable(self):
        """Every tool in TOOLS must have a corresponding executor entry."""
        for tool in TOOLS:
            with patch("cdc_open.sdk.query_dataset", return_value=[]):
                try:
                    execute_tool(tool["name"], {"dataset_id": "bi63-dtpu"})
                except TypeError:
                    pass  # Wrong args is fine — just checking it doesn't raise ValueError


# =============================================================================
# CLI
# =============================================================================

SRC = Path(__file__).parent.parent / "src"


class TestCLI:
    def _run(self, *args, **kwargs):
        return subprocess.run(
            [sys.executable, "-m", "cdc_open", *args],
            capture_output=True,
            text=True,
            cwd=SRC,
            check=False,  # callers assert on returncode; some expect failure
            **kwargs,
        )

    def test_help(self):
        result = self._run("--help")
        assert result.returncode == 0
        assert "data.cdc.gov" in result.stdout

    def test_list_table(self):
        result = self._run("list")
        assert result.returncode == 0
        assert "leading_death" in result.stdout
        assert "bi63-dtpu" in result.stdout

    def test_list_json(self):
        result = self._run("list", "-f", "json")
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert isinstance(data, list)
        assert len(data) == len(DATASETS)
        keys = {row["key"] for row in data}
        assert "leading_death" in keys
        assert "weekly_deaths" in keys

    def test_query_help(self):
        result = self._run("query", "--help")
        assert result.returncode == 0
        assert "dataset_id" in result.stdout

    def test_analyze_help(self):
        result = self._run("analyze", "--help")
        assert result.returncode == 0
        assert "question" in result.stdout

    def test_analyze_requires_api_key(self):
        # Pass the full env but explicitly unset the key.
        # load_dotenv() won't override an already-set (empty) env var.
        import os

        env = {**os.environ, "ANTHROPIC_API_KEY": ""}
        result = self._run("analyze", "test question", env=env)
        assert result.returncode != 0
        assert "ANTHROPIC_API_KEY" in result.stderr

    def test_query_bad_dataset_returns_error(self):
        result = self._run("query", "nonexistent-id-xyz")
        assert result.returncode != 0


# =============================================================================
# Integration tests (hit real data.cdc.gov)
# =============================================================================


@pytest.mark.integration
class TestSDKIntegration:
    """Live API calls — requires network access to data.cdc.gov."""

    def test_get_leading_causes_of_death(self):
        from cdc_open.sdk import get_leading_causes_of_death

        rows = get_leading_causes_of_death(state="New York", year=2015, limit=5)
        assert len(rows) > 0
        assert "state" in rows[0]
        assert rows[0]["state"] == "New York"

    def test_get_life_expectancy(self):
        from cdc_open.sdk import get_life_expectancy

        rows = get_life_expectancy(year=2000, race="All Races", sex="Both Sexes")
        assert len(rows) > 0
        assert "average_life_expectancy" in rows[0]

    def test_get_places_county_health(self):
        from cdc_open.sdk import get_places_county_health

        rows = get_places_county_health(state="OH", measure="OBESITY", limit=10)
        assert len(rows) > 0
        assert "locationname" in rows[0]
        assert "data_value" in rows[0]

    def test_get_weekly_deaths(self):
        from cdc_open.sdk import get_weekly_deaths

        rows = get_weekly_deaths(state="California", limit=5)
        assert len(rows) > 0
        assert "total_deaths" in rows[0]

    def test_get_historical_death_rates(self):
        from cdc_open.sdk import get_historical_death_rates

        rows = get_historical_death_rates(
            cause="Heart Disease", start_year=2000, end_year=2010
        )
        assert len(rows) > 0
        assert "year" in rows[0]

    def test_query_dataset_raw(self):
        from cdc_open.sdk import query_dataset

        rows = query_dataset("bi63-dtpu", where="year='2010' AND state='Ohio'", limit=5)
        assert isinstance(rows, list)
        assert len(rows) > 0

    def test_cli_query_json(self):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "cdc_open",
                "query",
                "bi63-dtpu",
                "--where",
                "year='2010' AND state='Ohio'",
                "--limit",
                "3",
            ],
            capture_output=True,
            text=True,
            cwd=SRC,
            check=False,  # asserted on explicitly below
        )
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert isinstance(data, list)
        assert len(data) == 3

    def test_cli_query_csv(self):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "cdc_open",
                "query",
                "bi63-dtpu",
                "--where",
                "year='2010' AND state='Ohio'",
                "--limit",
                "3",
                "-f",
                "csv",
            ],
            capture_output=True,
            text=True,
            cwd=SRC,
            check=False,  # asserted on explicitly below
        )
        assert result.returncode == 0
        lines = result.stdout.strip().splitlines()
        assert len(lines) >= 2  # header + at least one row
        assert "state" in lines[0] or "year" in lines[0]


# =============================================================================
# Wastewater aggregation (raw -> weekly national rollup)
# =============================================================================


class TestWeekStart:
    def test_returns_monday_of_the_week(self):
        # 2023-01-26 is a Thursday
        assert _week_start(date(2023, 1, 26)) == date(2023, 1, 23)

    def test_monday_maps_to_itself(self):
        assert _week_start(date(2023, 1, 23)) == date(2023, 1, 23)


class TestWeeklyMedian:
    def test_odd_count_uses_middle_value(self):
        rows = [
            {"sample_collect_date": "2023-01-23", "pcr_target_flowpop_lin": "1"},
            {"sample_collect_date": "2023-01-24", "pcr_target_flowpop_lin": "5"},
            {"sample_collect_date": "2023-01-25", "pcr_target_flowpop_lin": "3"},
        ]
        result = weekly_median(rows)
        assert result == [(date(2023, 1, 23), 3.0)]

    def test_even_count_averages_middle_two(self):
        rows = [
            {"sample_collect_date": "2023-01-23", "pcr_target_flowpop_lin": "1"},
            {"sample_collect_date": "2023-01-24", "pcr_target_flowpop_lin": "2"},
            {"sample_collect_date": "2023-01-25", "pcr_target_flowpop_lin": "3"},
            {"sample_collect_date": "2023-01-26", "pcr_target_flowpop_lin": "4"},
        ]
        result = weekly_median(rows)
        assert result == [(date(2023, 1, 23), 2.5)]

    def test_skips_missing_date_or_value(self):
        rows = [
            {"sample_collect_date": "", "pcr_target_flowpop_lin": "1"},
            {"sample_collect_date": "2023-01-23", "pcr_target_flowpop_lin": ""},
            {"sample_collect_date": "not-a-date", "pcr_target_flowpop_lin": "1"},
            {"sample_collect_date": "2023-01-24", "pcr_target_flowpop_lin": "7"},
        ]
        result = weekly_median(rows)
        assert result == [(date(2023, 1, 23), 7.0)]

    def test_skips_negative_values(self):
        rows = [
            {"sample_collect_date": "2023-01-23", "pcr_target_flowpop_lin": "-5"},
            {"sample_collect_date": "2023-01-24", "pcr_target_flowpop_lin": "9"},
        ]
        result = weekly_median(rows)
        assert result == [(date(2023, 1, 23), 9.0)]

    def test_buckets_across_weeks_and_sorts_output(self):
        rows = [
            {"sample_collect_date": "2023-02-01", "pcr_target_flowpop_lin": "10"},
            {"sample_collect_date": "2023-01-23", "pcr_target_flowpop_lin": "1"},
        ]
        result = weekly_median(rows)
        assert result == [
            (date(2023, 1, 23), 1.0),
            (date(2023, 1, 30), 10.0),
        ]


class TestDownloadSkipsDisabledDatasets:
    def test_disabled_dataset_is_skipped_not_fetched(self, tmp_path):
        enabled_ds = Dataset(id="abcd-1234", name="Enabled", description="d", years="y")
        disabled_ds = Dataset(
            id="wxyz-5678", name="Disabled", description="d", years="y", enabled=False
        )
        fake_datasets = {"enabled_one": enabled_ds, "disabled_one": disabled_ds}

        with (
            patch("cdc_open.download.DATASETS", fake_datasets),
            patch("cdc_open.download.COMPOSITE_DATASETS", {}),
            patch("cdc_open.download.WCMS_DATASETS", {}),
            patch(
                "cdc_open.download._fetch_csv_paginated",
                return_value=("header\nrow", 1),
            ) as mock_fetch,
        ):
            download_all(out_dir=tmp_path)

        assert mock_fetch.call_count == 1
        fetched_url = mock_fetch.call_args.args[0]
        assert "abcd-1234" in fetched_url
        assert not (tmp_path / "disabled_one.csv").exists()
        assert (tmp_path / "enabled_one.csv").exists()


class TestDownloadWcmsDropsIncompleteRows:
    def test_placeholder_row_without_year_is_dropped(self, tmp_path):
        from cdc_open.datasets import WcmsDataset

        ds = WcmsDataset(
            url="https://example.invalid/x.json",
            name="n",
            description="d",
            years="y",
            key_columns=["year", "cases"],
        )
        payload = {
            "lastUpdated": "2026-12-10",
            "data": [
                {"cases": 1},
                {"cases": 481530, "year": "1962"},
                {"cases": 2289, "year": "2025"},
            ],
        }
        resp = MagicMock()
        resp.json.return_value = payload

        with (
            patch("cdc_open.download.DATASETS", {}),
            patch("cdc_open.download.COMPOSITE_DATASETS", {}),
            patch("cdc_open.download.WCMS_DATASETS", {"measles_x": ds}),
            patch("cdc_open.download._fetch_with_retry", return_value=resp),
        ):
            download_all(out_dir=tmp_path)

        rows = list(csv.DictReader((tmp_path / "measles_x.csv").open()))
        assert [r["year"] for r in rows] == ["1962", "2025"]


class TestAggregateSeries:
    def test_writes_weekly_csv_from_raw(self, tmp_path):
        raw_dir = tmp_path / "raw"
        out_dir = tmp_path / "processed"
        raw_dir.mkdir()

        raw_path = raw_dir / "wastewater_covid.csv"
        with raw_path.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["sample_collect_date", "pcr_target_flowpop_lin", "site"])
            writer.writerow(["2023-01-23", "100", "1"])
            writer.writerow(["2023-01-24", "200", "2"])

        n = aggregate_series("wastewater_covid", raw_dir=raw_dir, out_dir=out_dir)
        assert n == 1

        out_path = out_dir / "wastewater_covid.csv"
        assert out_path.exists()
        rows = list(csv.DictReader(out_path.open()))
        assert rows == [
            {"sample_collect_date": "2023-01-23", "pcr_target_flowpop_lin": "150.0"}
        ]


# ── fetch_flu_ve: CDC flu vaccine effectiveness table ─────────────────────────

_VE_HTML = """
<table class="table table-bordered">
  <tr><td></td><td>2009 – 10</td></tr>
  <tr><td>Adj. Overall VE (%)</td><td>56</td></tr>
</table>
<table class="table table-bordered">
  <tr><th>Influenza Season †</th><th>Reference</th><th>Study Site(s)</th>
      <th>No. of Patients ‡</th><th>Adjusted Overall VE (%)</th><th>95% CI ¶</th></tr>
  <tr><td>2008–09*†</td><td>Unpublished</td><td>WI, MI</td><td>6,713</td><td>41</td><td>30, 50</td></tr>
  <tr><td>2004–05*</td><td>Belongia 2009</td><td>WI</td><td>762</td><td>10</td><td>-36, 40</td></tr>
  <tr><td>2020–21**</td><td>n/a</td><td>n/a</td><td>n/a</td><td>n/a</td><td>n/a</td></tr>
  <tr><td>2025–26 ††</td><td>Maloney 2026</td><td>MN, WI</td><td>135,422</td><td>36</td><td>33, 39</td></tr>
</table>
"""


def test_parse_ve_table_picks_season_table_and_flags():
    from cdc_open.fetch_flu_ve import parse_ve_table

    rows = {r["season"]: r for r in parse_ve_table(_VE_HTML)}
    assert list(rows) == ["2004-05", "2008-09", "2020-21", "2025-26"]

    assert rows["2004-05"]["ve_pct"] == 10
    assert (rows["2004-05"]["ci_low"], rows["2004-05"]["ci_high"]) == (-36, 40)
    assert rows["2004-05"]["includes_inpatients"] is True
    assert rows["2004-05"]["published"] is True

    assert rows["2008-09"]["published"] is False
    assert rows["2008-09"]["patients"] == 6713

    gap = rows["2020-21"]
    assert gap["ve_pct"] is None and gap["published"] is False
    assert gap["includes_inpatients"] is False and gap["study_sites"] == ""

    latest = rows["2025-26"]
    assert latest["preliminary"] is True and latest["published"] is True
    assert latest["includes_inpatients"] is False


def test_parse_ve_table_missing_raises():
    from cdc_open.fetch_flu_ve import parse_ve_table

    with pytest.raises(ValueError):
        parse_ve_table("<table><tr><td>nothing</td></tr></table>")


# =============================================================================
# Lyme disease rollup
# =============================================================================


def _lyme_row(year, state, status, cases):
    return {"year": str(year), "state": state, "case_status": status, "cases": cases}


def test_lyme_rollup_national_and_state_totals():
    from cdc_open.fetch_lyme import rollup

    rows = [
        _lyme_row(2007, "CT", "Confirmed", "100"),
        _lyme_row(2007, "Suppressed", "Confirmed", "5"),
        _lyme_row(2008, "CT", "Confirmed", "80.0"),
        _lyme_row(2008, "CT", "Probable", "20"),
        # Same key from a second era dataset must be summed, not overwritten.
        _lyme_row(2008, "CT", "probable", "1"),
    ]
    by_year, by_state = rollup(rows)

    nat = {(r["year"], r["case_status"]): r["cases"] for r in by_year}
    assert nat == {
        (2007, "Confirmed"): 105,
        (2007, "Total"): 105,
        (2008, "Confirmed"): 80,
        (2008, "Probable"): 21,
        (2008, "Total"): 101,
    }
    st = {(r["year"], r["state"], r["case_status"]): r["cases"] for r in by_state}
    assert st[(2007, "Suppressed", "Total")] == 5
    assert st[(2008, "CT", "Total")] == 101
    # State rows sum to the national total.
    assert sum(n for (y, _, s), n in st.items() if y == 2007 and s == "Total") == 105


def test_lyme_rollup_rejects_year_gap_and_bad_status():
    from cdc_open.fetch_lyme import rollup

    with pytest.raises(ValueError, match="missing years"):
        rollup(
            [
                _lyme_row(2020, "CT", "Confirmed", "1"),
                _lyme_row(2022, "CT", "Confirmed", "1"),
            ]
        )
    with pytest.raises(ValueError, match="case_status"):
        rollup([_lyme_row(2020, "CT", "Suspect", "1")])
    with pytest.raises(ValueError):
        rollup([])
