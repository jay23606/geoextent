"""Tests for open-ended temporal ranges (``end_time: null``) — issue #157.

STAC Collections and STAC-like GeoJSON describe an open-ended temporal range
with a null end (``extent.temporal.interval: [start, null]``, or an Item's
``properties.end_datetime: null``). The temporal extent pipeline must preserve
that open end instead of collapsing the range to its start, and the
``open_ended_handling`` API parameter / ``--open-ended`` CLI flag controls the
representation:

- ``"none"`` (default): keep ``None`` as the tbox end — ``["2017-01-01", null]``
- ``"current"``: close the range at the current date
- ``"omit"``: drop the temporal extent entirely for open-ended ranges

All tests here are core (offline) tests: the STAC provider tests monkeypatch
the collection fetch, the vector tests use committed GeoJSON fixtures.
"""

import datetime
import json
import os
import shutil

import pytest

import geoextent.lib.extent as geoextent
from geoextent.lib import handle_vector
from geoextent.lib import helpfunctions as hf

OPEN_ENDED_FILE = "tests/testdata/geojson/open_ended_range.geojson"
CLOSED_FILE = "tests/testdata/geojson/closed_range.geojson"

TODAY = datetime.date.today().strftime("%Y-%m-%d")


def _write_geojson(path, features):
    """Write a minimal FeatureCollection with the given feature properties."""
    fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [7.0, 50.0]},
                "properties": props,
            }
            for props in features
        ],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(fc, fh)
    return path


class TestOpenEndedDetection:
    """Open-ended detection and mode handling in the vector handler."""

    def test_handler_default_keeps_null_end(self):
        """Default handling keeps the open end as None in the tbox."""
        tbox = handle_vector.get_temporal_extent(OPEN_ENDED_FILE)
        assert tbox == ["2017-01-01", None]

    def test_handler_current_mode_closes_at_today(self):
        """'current' replaces the open end with the current date."""
        tbox = handle_vector.get_temporal_extent(
            OPEN_ENDED_FILE, open_ended_handling="current"
        )
        assert tbox == ["2017-01-01", TODAY]

    def test_handler_omit_mode_drops_tbox(self):
        """'omit' returns no temporal extent for open-ended ranges."""
        tbox = handle_vector.get_temporal_extent(
            OPEN_ENDED_FILE, open_ended_handling="omit"
        )
        assert tbox is None

    def test_closed_range_unaffected_by_all_modes(self):
        """A closed range is returned unchanged in every mode."""
        for mode in ("none", "current", "omit"):
            tbox = handle_vector.get_temporal_extent(
                CLOSED_FILE, open_ended_handling=mode
            )
            assert tbox == ["2017-01-01", "2020-06-30"], f"mode {mode} changed result"

    def test_handler_invalid_mode_raises(self):
        """An unknown mode fails loudly instead of guessing."""
        with pytest.raises(ValueError):
            handle_vector.get_temporal_extent(
                OPEN_ENDED_FILE, open_ended_handling="bogus"
            )

    def test_null_in_non_end_field_is_not_open_ended(self, tmp_path):
        """A null in a non-end time field stays 'missing data', not open-ended."""
        path = _write_geojson(
            str(tmp_path / "null_non_end.geojson"),
            [{"datetime": "2017-01-01", "timestamp": None}],
        )
        tbox = handle_vector.get_temporal_extent(path)
        assert tbox == ["2017-01-01", "2017-01-01"]

    def test_null_end_without_start_has_no_tbox(self, tmp_path):
        """A file whose only time value is a null end yields no tbox."""
        path = _write_geojson(
            str(tmp_path / "null_end_only.geojson"), [{"end_time": None}]
        )
        assert handle_vector.get_temporal_extent(path) is None

    def test_partial_null_end_uses_valid_end_date(self, tmp_path):
        """If ANY end-named field has a valid value, use it (don't treat as open-ended).

        Per user decision (2026-12-22): if one end-named field has a valid value
        then that should be used. Only treat as open-ended if ALL values in
        end-named fields are null.
        """
        path = _write_geojson(
            str(tmp_path / "partial_null.geojson"),
            [
                {"start_time": "2017-01-01", "end_time": "2020-06-30"},
                {"start_time": "2019-01-01", "end_time": None},
            ],
        )
        tbox = handle_vector.get_temporal_extent(path)
        # With at least one valid end date, use the maximum (not open-ended)
        assert tbox == ["2017-01-01", "2020-06-30"]


class TestOpenEndedApi:
    """The ``open_ended_handling`` parameter on the public API."""

    def test_from_file_default_keeps_null_end(self):
        result = geoextent.from_file(
            OPEN_ENDED_FILE, bbox=False, tbox=True, show_progress=False
        )
        assert result["tbox"] == ["2017-01-01", None]

    @pytest.mark.parametrize(
        "mode,expected",
        [
            ("none", ["2017-01-01", None]),
            ("current", ["2017-01-01", TODAY]),
        ],
    )
    def test_from_file_modes(self, mode, expected):
        result = geoextent.from_file(
            OPEN_ENDED_FILE,
            bbox=False,
            tbox=True,
            show_progress=False,
            open_ended_handling=mode,
        )
        assert result["tbox"] == expected

    def test_from_file_omit_drops_tbox(self):
        result = geoextent.from_file(
            OPEN_ENDED_FILE,
            bbox=False,
            tbox=True,
            show_progress=False,
            open_ended_handling="omit",
        )
        assert "tbox" not in result

    def test_from_file_closed_range_default(self):
        result = geoextent.from_file(
            CLOSED_FILE, bbox=False, tbox=True, show_progress=False
        )
        assert result["tbox"] == ["2017-01-01", "2020-06-30"]

    def test_from_file_invalid_mode_raises(self):
        with pytest.raises(ValueError):
            geoextent.from_file(
                OPEN_ENDED_FILE,
                bbox=False,
                tbox=True,
                show_progress=False,
                open_ended_handling="bogus",
            )

    def test_from_directory_open_end_dominates_merge(self, tmp_path):
        """Directory merge: an open-ended file makes the merged end None."""
        shutil.copy(OPEN_ENDED_FILE, str(tmp_path / "open.geojson"))
        shutil.copy(CLOSED_FILE, str(tmp_path / "closed.geojson"))
        result = geoextent.from_directory(
            str(tmp_path), bbox=False, tbox=True, show_progress=False
        )
        assert result["tbox"] == ["2017-01-01", None]

    def test_from_directory_omit_drops_only_open_ended(self, tmp_path):
        """'omit' drops the open-ended file; the closed range still merges."""
        shutil.copy(OPEN_ENDED_FILE, str(tmp_path / "open.geojson"))
        shutil.copy(CLOSED_FILE, str(tmp_path / "closed.geojson"))
        result = geoextent.from_directory(
            str(tmp_path),
            bbox=False,
            tbox=True,
            show_progress=False,
            open_ended_handling="omit",
        )
        assert result["tbox"] == ["2017-01-01", "2020-06-30"]

    def test_from_directory_all_open_ended_omit_has_no_tbox(self, tmp_path):
        """With only open-ended files, 'omit' leaves no tbox at all."""
        shutil.copy(OPEN_ENDED_FILE, str(tmp_path / "open.geojson"))
        result = geoextent.from_directory(
            str(tmp_path),
            bbox=False,
            tbox=True,
            show_progress=False,
            open_ended_handling="omit",
        )
        assert "tbox" not in result


class TestTboxMergeOpenEnded:
    """``tbox_merge`` semantics for open-ended inputs."""

    def test_merge_open_end_dominates(self):
        metadata = {
            "a.geojson": {"tbox": ["2017-01-01", None]},
            "b.geojson": {"tbox": ["2010-01-01", "2020-06-30"]},
        }
        assert hf.tbox_merge(metadata, "testdir") == ["2010-01-01", None]

    def test_merge_all_open_ended(self):
        metadata = {
            "a.geojson": {"tbox": ["2017-01-01", None]},
            "b.geojson": {"tbox": ["2019-01-01", None]},
        }
        assert hf.tbox_merge(metadata, "testdir") == ["2017-01-01", None]

    def test_merge_open_end_with_time_format(self):
        metadata = {"a.geojson": {"tbox": ["2017-01-01", None]}}
        assert hf.tbox_merge(metadata, "testdir", time_format="%Y") == ["2017", None]

    def test_merge_closed_ranges_unchanged(self):
        """Regression: closed ranges merge exactly as before."""
        metadata = {
            "a.geojson": {"tbox": ["2017-01-01", "2020-06-30"]},
            "b.geojson": {"tbox": ["2010-01-01", "2015-01-01"]},
        }
        assert hf.tbox_merge(metadata, "testdir") == ["2010-01-01", "2020-06-30"]

    def test_transform_tbox_open_end(self):
        """The legacy details transform renders an open end as empty."""
        assert hf.transform_tbox(["2017-01-01", None]) == "2017-01-01/"
        assert hf.transform_tbox(["2017-01-01", "2020-06-30"]) == (
            "2017-01-01/2020-06-30"
        )


class TestStacOpenEndedParsing:
    """STAC provider parsing preserves null end times (offline)."""

    def test_collection_interval_null_end(self):
        from geoextent.lib.content_providers.STAC import STAC

        provider = STAC()
        collection = {
            "stac_version": "1.0.0",
            "id": "open-ended-test",
            "type": "Collection",
            "extent": {
                "spatial": {"bbox": [[5.87, 47.27, 15.04, 55.06]]},
                "temporal": {"interval": [["2017-01-01T00:00:00Z", None]]},
            },
        }
        assert provider._extract_temporal(collection) == ("2017-01-01", None)

    def test_collection_interval_closed_end(self):
        from geoextent.lib.content_providers.STAC import STAC

        provider = STAC()
        collection = {
            "stac_version": "1.0.0",
            "id": "closed-test",
            "type": "Collection",
            "extent": {
                "spatial": {"bbox": [[5.87, 47.27, 15.04, 55.06]]},
                "temporal": {
                    "interval": [["2010-01-01T00:00:00Z", "2022-12-31T23:59:59Z"]]
                },
            },
        }
        assert provider._extract_temporal(collection) == ("2010-01-01", "2022-12-31")

    def test_item_null_end_datetime(self):
        from geoextent.lib.content_providers.STAC import STAC

        provider = STAC()
        item = {
            "stac_version": "1.0.0",
            "id": "item-1",
            "type": "Feature",
            "properties": {
                "start_datetime": "2023-08-01T00:00:00Z",
                "end_datetime": None,
            },
        }
        assert provider._extract_temporal(item) == ("2023-08-01", None)

    def test_stac_geojson_preserves_null_end_end_to_end(self, tmp_path, monkeypatch):
        """STAC Collection -> GeoJSON -> tbox keeps the null end."""
        from geoextent.lib.content_providers.STAC import STAC

        provider = STAC()
        assert provider.validate_provider(
            "https://example.com/stac/v1/collections/open-ended-test"
        )

        collection = {
            "stac_version": "1.0.0",
            "id": "open-ended-test",
            "type": "Collection",
            "extent": {
                "spatial": {"bbox": [[5.87, 47.27, 15.04, 55.06]]},
                "temporal": {"interval": [["2017-01-01T00:00:00Z", None]]},
            },
        }
        monkeypatch.setattr(provider, "_fetch_collection", lambda: collection)

        out_dir = provider.download(str(tmp_path))
        geojson_path = os.path.join(out_dir, "stac_open-ended-test.geojson")
        assert os.path.isfile(geojson_path)
        with open(geojson_path, encoding="utf-8") as fh:
            written = json.load(fh)
        props = written["features"][0]["properties"]
        assert props["start_time"] == "2017-01-01"
        assert props["end_time"] is None

        result = geoextent.from_file(
            geojson_path, bbox=False, tbox=True, show_progress=False
        )
        assert result["tbox"] == ["2017-01-01", None]


class TestOpenEndedCli:
    """The ``--open-ended`` CLI flag."""

    def test_cli_default_keeps_null_end(self, script_runner):
        ret = script_runner.run(["geoextent", "-t", "--quiet", OPEN_ENDED_FILE])
        assert ret.success, "process should return success"
        result = json.loads(ret.stdout)
        assert result["tbox"] == ["2017-01-01", None]

    def test_cli_omit_drops_tbox(self, script_runner):
        ret = script_runner.run(
            ["geoextent", "-t", "--quiet", "--open-ended", "omit", OPEN_ENDED_FILE]
        )
        assert ret.success, "process should return success"
        result = json.loads(ret.stdout)
        assert "tbox" not in result

    def test_cli_current_closes_at_today(self, script_runner):
        ret = script_runner.run(
            [
                "geoextent",
                "-t",
                "--quiet",
                "--open-ended",
                "current",
                OPEN_ENDED_FILE,
            ]
        )
        assert ret.success, "process should return success"
        result = json.loads(ret.stdout)
        assert result["tbox"] == ["2017-01-01", TODAY]

    def test_cli_invalid_mode_rejected(self, script_runner):
        ret = script_runner.run(
            ["geoextent", "-t", "--quiet", "--open-ended", "bogus", OPEN_ENDED_FILE]
        )
        assert not ret.success, "invalid mode must be rejected"
