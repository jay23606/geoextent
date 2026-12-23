"""Offline tests of the DataCite geoLocations and dates parser (#153).

``real(doi)`` gives real DataCite records (see tests/testdata/data-sources.md);
all other inputs are constructed and say so.
"""

import pytest

from geoextent.lib import datacite
from geoextent.lib.helpfunctions import geojson_to_bbox
from help_functions_test import datacite_records

_RECORDS = datacite_records()


def real(doi):
    return _RECORDS[doi]["data"]["attributes"]


def box(west, south, east, north):
    """A constructed geoLocation with a box."""
    return {
        "geoLocationBox": {
            "westBoundLongitude": west,
            "southBoundLatitude": south,
            "eastBoundLongitude": east,
            "northBoundLatitude": north,
        }
    }


def point(longitude, latitude):
    """A constructed geoLocation with a point."""
    return {
        "geoLocationPoint": {"pointLongitude": longitude, "pointLatitude": latitude}
    }


def polygon(*corners):
    """A constructed geoLocation with a polygon."""
    return {
        "geoLocationPolygon": [
            {"polygonPoint": {"pointLongitude": lon, "pointLatitude": lat}}
            for lon, lat in corners
        ]
    }


def envelopes(geometries):
    """[west, south, east, north] of each GeoJSON geometry."""
    return [geojson_to_bbox(geometry) for geometry in geometries]


# --- geoLocations -----------------------------------------------------------


def test_box_is_a_lon_lat_polygon():
    geometries = datacite.geometries(real("10.5880/gfz.4.8.2023.004")["geoLocations"])
    assert [g["type"] for g in geometries] == ["Polygon"]
    assert envelopes(geometries) == [[3.93393, 51.3167, 15.3837, 55.9148]]


def test_box_and_points_of_one_record_are_all_kept():
    geometries = datacite.geometries(real("10.5880/digis.2026.004")["geoLocations"])
    assert [g["type"] for g in geometries] == ["Polygon"] + ["Point"] * 5
    assert geometries[1]["coordinates"] == [-99.920603, 52.997376]


def test_polygon():
    geometries = datacite.geometries(real("10.5880/gipp.201924.1")["geoLocations"])
    assert [g["type"] for g in geometries] == ["Polygon"]
    ring = geometries[0]["coordinates"][0]
    assert len(ring) == 174
    assert ring[0] == ring[-1] == [-71.158656, -29.760642]


def test_constructed_open_polygon_is_closed():
    geometries = datacite.geometries([polygon((1, 2), (3, 2), (3, 4))])
    assert geometries[0]["coordinates"] == [[[1, 2], [3, 2], [3, 4], [1, 2]]]


def test_constructed_point_inside_a_polygon_is_no_corner():
    location = polygon((1, 2), (3, 2), (3, 4), (1, 2))
    location["geoLocationPolygon"].append(
        {"inPolygonPoint": {"pointLongitude": 2.5, "pointLatitude": 2.5}}
    )
    geometries = datacite.geometries([location])
    assert geometries[0]["coordinates"] == [[[1, 2], [3, 2], [3, 4], [1, 2]]]


def test_coordinates_as_text():
    geometries = datacite.geometries(real("10.5880/tr32db.1")["geoLocations"])
    assert envelopes(geometries) == [[5.1763672, 50.0831012, 7.3736328, 51.4723629]]


@pytest.mark.parametrize(
    "locations", [real("10.5880/gfz.ajph.2026.001")["geoLocations"], [], None]
)
def test_no_coordinates_give_no_geometry(locations):
    assert datacite.geometries(locations) == []


def test_box_across_the_antimeridian_spans_all_longitudes(caplog):
    geometries = datacite.geometries(real("10.5880/digis.2024.001")["geoLocations"])
    assert envelopes(geometries) == [[-180, -37.3702, 180, -14.8386]]
    assert "antimeridian" in caplog.text


@pytest.mark.parametrize(
    "locations",
    [
        # West 12.9873, east 12.946: swapped, not a box around the whole Earth
        real("10.5880/enmap.2024.001")["geoLocations"],
        # Tristan da Cunha and Samoa, both with swapped latitudes and longitudes
        real("10.5880/fidgeo.2025.077")["geoLocations"],
        # Constructed
        [box(10, 50, 9, 51)],
        [box(10, 51, 11, 50)],
        [box(10, 50, 181, 51)],
        [box(10, -91, 11, 51)],
        [box(None, 50, 11, 51)],
        [box("NaN", 50, 11, 51)],
        [{"geoLocationBox": {"westBoundLongitude": 10}}],
        [point(500000, 5700000)],
        [point(10, "unknown")],
        [polygon((1, 2), (3, 2), (3, 400), (1, 2))],
        [polygon((1, 2), (3, 2))],
        [{"geoLocationPolygon": [[{"polygonPoint": {}}]]}],
    ],
)
def test_impossible_coordinates_are_skipped_with_a_warning(caplog, locations):
    assert datacite.geometries(locations) == []
    assert "Skipping" in caplog.text


def test_constructed_valid_location_beside_an_impossible_one_is_kept():
    geometries = datacite.geometries([point(10, 95), point(10, 50)])
    assert geometries == [{"type": "Point", "coordinates": [10, 50]}]


# --- dates ------------------------------------------------------------------


@pytest.mark.parametrize(
    "doi, expected",
    [
        # Coverage and Collected; Created, Updated and Valid do not count
        ("10.5880/fidgeo.2025.110", ("2016-07-18", "2024-03-23")),
        # Coverage without an end
        ("10.5880/icgem.2026.005", ("2018-06-01", None)),
        # Four Collected ranges of years
        ("10.5880/pik.2019.013", ("1661-01-01", "2299-12-31")),
        # Only publication dates
        ("10.5880/gfz.4.8.2023.004", None),
        ("10.5880/gfz.ajph.2026.001", None),
    ],
)
def test_time_range_of_real_records(doi, expected):
    assert datacite.time_range(real(doi)["dates"]) == expected


@pytest.mark.parametrize(
    "date, expected",
    [
        ("2019", ("2019-01-01", "2019-12-31")),
        ("2020-02", ("2020-02-01", "2020-02-29")),
        ("2020-02-03", ("2020-02-03", "2020-02-03")),
        ("2020-02/2021-04", ("2020-02-01", "2021-04-30")),
        ("2024-08-09T10:00Z/2024-08-10T12:00Z", ("2024-08-09", "2024-08-10")),
        ("2020-02-03/..", ("2020-02-03", None)),
    ],
)
def test_constructed_date_formats(date, expected):
    dates = [{"date": date, "dateType": "Collected"}]
    assert datacite.time_range(dates) == expected


def test_constructed_coverage_is_used_before_collected():
    dates = [
        {"date": "2001/2002", "dateType": "Collected"},
        {"date": "1990/1995", "dateType": "Coverage"},
    ]
    assert datacite.time_range(dates) == ("1990-01-01", "1995-12-31")


def test_constructed_open_range_keeps_the_merged_range_open():
    dates = [
        {"date": "2018-06-01/", "dateType": "Coverage"},
        {"date": "2001/2030", "dateType": "Coverage"},
    ]
    assert datacite.time_range(dates) == ("2001-01-01", None)


@pytest.mark.parametrize(
    "date",
    ["/2020", "2021/2020", "2020-13-01", "summer 2020", "2019/2020/2021", "", None],
)
def test_constructed_unusable_dates_are_skipped_with_a_warning(caplog, date):
    dates = [{"date": date, "dateType": "Collected"}]
    assert datacite.time_range(dates) is None
    assert "Skipping" in caplog.text


@pytest.mark.parametrize("dates", [[], None])
def test_no_dates(dates):
    assert datacite.time_range(dates) is None
