import pytest
from help_functions_test import (
    assert_bbox_result,
    assert_tbox_result,
    assert_bbox_and_tbox_result,
    assert_empty_result,
    assert_no_bbox,
    assert_no_tbox,
    extract_bbox_only,
    extract_tbox_only,
    extract_bbox_and_tbox,
    tolerance,
)
from test_data_config import (
    get_test_file,
    get_expected_envelope,
    get_expected_tbox,
)

# Test data constants
NL_CITIES_BBOX = [51.434444, 4.3175, 53.217222, 6.574722]
NL_CITIES_TBOX = ["2017-08-01", "2019-09-30"]


class TestCSVBboxExtraction:
    """Test spatial extent extraction from CSV files"""

    def test_extract_bbox_lat_long_columns(self):
        """Test bbox extraction from CSV with lat/long columns"""
        result = extract_bbox_only(get_test_file("csv", "cities_nl_lat_long"))
        assert_bbox_result(result, get_expected_envelope("csv", "cities_nl"))
        assert_no_tbox(result)

    def test_extract_bbox_standard_format(self):
        """Test bbox extraction from standard CSV format"""
        result = extract_bbox_only(get_test_file("csv", "cities_nl"))
        assert_bbox_result(result, get_expected_envelope("csv", "cities_nl"))


class TestCSVTboxExtraction:
    """Test temporal extent extraction from CSV files"""

    def test_extract_tbox_only(self):
        """Test tbox extraction without bbox"""
        result = extract_tbox_only(get_test_file("csv", "cities_nl"))
        assert_tbox_result(result, get_expected_tbox("csv", "cities_nl"))
        assert_no_bbox(result)


class TestCSVCombinedExtraction:
    """Test combined spatial and temporal extent extraction"""

    def test_extract_bbox_and_tbox(self):
        """Test extraction of both spatial and temporal extents"""
        result = extract_bbox_and_tbox(get_test_file("csv", "cities_nl"))
        assert_bbox_and_tbox_result(
            result,
            get_expected_envelope("csv", "cities_nl"),
            get_expected_tbox("csv", "cities_nl"),
        )


class TestCSVDelimiters:
    """Test CSV parsing with different delimiters"""

    def test_semicolon_delimiter(self):
        """Test CSV parsing with semicolon delimiter"""
        result = extract_bbox_and_tbox(get_test_file("csv", "semicolon_delimiter"))
        assert_bbox_and_tbox_result(
            result,
            get_expected_envelope("csv", "cities_nl"),
            get_expected_tbox("csv", "cities_nl"),
        )

    def test_comma_delimiter(self):
        """Test CSV parsing with comma delimiter"""
        result = extract_bbox_and_tbox(get_test_file("csv", "comma_delimiter"))
        assert_bbox_and_tbox_result(
            result,
            get_expected_envelope("csv", "cities_nl"),
            get_expected_tbox("csv", "cities_nl"),
        )


class TestCSVColumnVariations:
    """Test CSV files with different column naming and order variations"""

    def test_datetime_column(self):
        """Test CSV with datetime column"""
        result = extract_bbox_and_tbox("tests/testdata/csv/cities_NL_Datetime.csv")
        assert_bbox_and_tbox_result(result, NL_CITIES_BBOX, NL_CITIES_TBOX)

    def test_latitude_column_name(self):
        """Test CSV with LATITUDE column name"""
        result = extract_bbox_and_tbox("tests/testdata/csv/cities_NL_LATITUDE.csv")
        assert_bbox_and_tbox_result(result, NL_CITIES_BBOX, NL_CITIES_TBOX)

    def test_lat_column_name(self):
        """Test CSV with LAT column name"""
        result = extract_bbox_and_tbox("tests/testdata/csv/cities_NL_LAT.csv")
        assert_bbox_and_tbox_result(result, NL_CITIES_BBOX, NL_CITIES_TBOX)

    def test_time_date_columns(self):
        """Test CSV with TIME_DATE columns"""
        result = extract_bbox_and_tbox("tests/testdata/csv/cities_NL_TIME_DATE.csv")
        expected_tbox = ["2010-09-01", "2019-09-30"]
        assert_bbox_and_tbox_result(result, NL_CITIES_BBOX, expected_tbox)

    def test_columns_different_order_case1(self):
        """Test CSV with columns in different order - case 1"""
        result = extract_bbox_and_tbox("tests/testdata/csv/cities_NL_case1.csv")
        assert_bbox_and_tbox_result(result, NL_CITIES_BBOX, NL_CITIES_TBOX)

    def test_columns_different_order_case2(self):
        """Test CSV with columns in different order - case 2 (caps)"""
        result = extract_bbox_and_tbox("tests/testdata/csv/cities_NL_case2.csv")
        assert_bbox_and_tbox_result(result, NL_CITIES_BBOX, NL_CITIES_TBOX)

    def test_columns_alternative_names_case3(self):
        """Test CSV with alternative column names - case 3"""
        result = extract_bbox_and_tbox("tests/testdata/csv/cities_NL_case3.csv")
        assert_bbox_and_tbox_result(result, NL_CITIES_BBOX, NL_CITIES_TBOX)

    def test_columns_alternative_names_case4(self):
        """Test CSV with alternative column names - case 4"""
        result = extract_bbox_and_tbox("tests/testdata/csv/cities_NL_case4.csv")
        assert_bbox_and_tbox_result(result, NL_CITIES_BBOX, NL_CITIES_TBOX)

    def test_columns_alternative_names_case5(self):
        """Test CSV with alternative column names - case 5"""
        result = extract_bbox_and_tbox("tests/testdata/csv/cities_NL_case5.csv")
        assert_bbox_and_tbox_result(result, NL_CITIES_BBOX, NL_CITIES_TBOX)


class TestCSVTimeFormats:
    """Test CSV files with different time formats"""

    def test_iso8601_time_format(self):
        """Test CSV with ISO8601 time format"""
        result = extract_tbox_only("tests/testdata/csv/3DCMTcatalog_TakemuraEPS.csv")
        expected_tbox = ["2017-04-08", "2020-02-06"]
        assert_tbox_result(result, expected_tbox)
        assert_no_bbox(result)

    def test_dd_mm_yyyy_time_format(self):
        """Test CSV with dd/mm/yyyy time format"""
        result = extract_tbox_only(
            "tests/testdata/csv/3DCMTcatalog_TakemuraEPS_dd_mm_yyyy.csv"
        )
        expected_tbox = ["2017-01-08", "2018-10-01"]
        assert_tbox_result(result, expected_tbox)
        assert_no_bbox(result)

    def test_month_abbreviation_format(self):
        """Test CSV with month abbreviation format"""
        result = extract_tbox_only(
            "tests/testdata/csv/3DCMTcatalog_TakemuraEPS_month_abbr_dd_yyyy_time_format.csv"
        )
        expected_tbox = ["2017-04-09", "2017-07-20"]
        assert_tbox_result(result, expected_tbox)
        assert_no_bbox(result)

    def test_mixed_time_formats(self):
        """Test CSV with mixed time formats"""
        result = extract_tbox_only(
            "tests/testdata/csv/3DCMTcatalog_TakemuraEPS_mixed_time_formats.csv"
        )
        expected_tbox = ["2017-04-09", "2018-01-31"]
        assert_tbox_result(result, expected_tbox)
        assert_no_bbox(result)


class TestCSVSampling:
    """Test CSV sampling functionality"""

    def test_random_sample_valid(self):
        """Test temporal extraction with valid random sampling"""
        import geoextent.lib.extent as geoextent

        result = geoextent.from_file(
            "tests/testdata/csv/3DCMTcatalog_TakemuraEPS.csv",
            bbox=False,
            tbox=True,
            num_sample=5,
        )
        expected_tbox = ["2017-04-08", "2020-02-06"]
        assert_tbox_result(result, expected_tbox)
        assert_no_bbox(result)

    def test_random_sample_invalid_negative(self):
        """Test temporal extraction with invalid negative sample size"""
        import geoextent.lib.extent as geoextent

        result = geoextent.from_file(
            "tests/testdata/csv/3DCMTcatalog_TakemuraEPS.csv",
            bbox=False,
            tbox=True,
            num_sample=-1,
        )
        assert_no_bbox(result)
        assert_no_tbox(result)

    def test_random_sample_larger_than_data(self):
        """Test temporal extraction with sample size larger than data"""
        import geoextent.lib.extent as geoextent

        result = geoextent.from_file(
            "tests/testdata/csv/3DCMTcatalog_TakemuraEPS.csv",
            bbox=False,
            tbox=True,
            num_sample=1000000,
        )
        expected_tbox = ["2017-04-08", "2020-02-06"]
        assert_tbox_result(result, expected_tbox)
        assert_no_bbox(result)


class TestCSVGeometryColumns:
    """Test CSV files with geometry columns (WKT/WKB format)"""

    def test_extract_bbox_from_geometry_column_opara_sample(self):
        """Test extraction from WKT geometry column using real Opara repository data"""
        result = extract_bbox_only("tests/testdata/csv_with_geometry_sample.csv")

        assert result is not None
        assert "envelope" in result
        envelope = result["envelope"]

        # Expected bbox based on the 20 sample rows from mc_registry_v6.csv
        # These coordinates cover parts of Africa based on the sample data
        # Native EPSG:4326 order: [minlat, minlon, maxlat, maxlon]
        assert envelope[0] < envelope[2]  # minlat < maxlat
        assert envelope[1] < envelope[3]  # minlon < maxlon

        # Check that we get reasonable coordinates for African continent
        assert -40 <= envelope[0] <= 41  # Latitude range for Africa
        assert -30 <= envelope[1] <= 50  # Longitude range for Africa
        assert -40 <= envelope[2] <= 41  # Latitude range for Africa
        assert -30 <= envelope[3] <= 50  # Longitude range for Africa

    def test_extract_bbox_wkt_geometry_column(self):
        """Test extraction from WKT geometry column"""
        result = extract_bbox_only("tests/testdata/csv_wkt_geometry.csv")
        assert_bbox_result(result, [18.0, 8.0, 25.0, 15.0])

    def test_extract_bbox_coordinates_column(self):
        """Test extraction from coordinates column"""
        result = extract_bbox_only("tests/testdata/csv_coordinates_column.csv")
        assert_bbox_result(result, [0.0, 0.0, 22.0, 12.0])

    def test_extract_bbox_coords_column(self):
        """Test extraction from coords column"""
        result = extract_bbox_only("tests/testdata/csv_coords_column.csv")
        assert_bbox_result(result, [0.0, 0.0, 14.0, 10.0])

    def test_extract_bbox_geom_column(self):
        """Test extraction from geom column"""
        result = extract_bbox_only("tests/testdata/csv_geom_column.csv")
        assert_bbox_result(result, [1.0, 1.0, 23.0, 13.0])

    def test_extract_bbox_wkb_column(self):
        """Test extraction from WKB (hex-encoded) column"""
        result = extract_bbox_only("tests/testdata/csv_wkb_column.csv")
        assert_bbox_result(result, [2.0, 2.0, 19.0, 11.0])

    def test_geometry_fallback_to_coordinate_columns(self):
        """Test that extraction falls back to coordinate columns when no geometry column exists"""
        # Test with traditional lat/lon CSV that doesn't have geometry column
        result = extract_bbox_only("tests/testdata/csv/cities_NL_lat_lon_alt.csv")

        assert result is not None
        assert "envelope" in result
        envelope = result["envelope"]

        # Should still work with traditional coordinate extraction
        assert pytest.approx(envelope[0], tolerance) == 51.434444
        assert pytest.approx(envelope[1], tolerance) == 4.3175
        assert pytest.approx(envelope[2], tolerance) == 53.217222
        assert pytest.approx(envelope[3], tolerance) == 6.574722

    def test_invalid_geometry_handling(self):
        """Test that invalid WKT/WKB geometries are handled gracefully"""
        import geoextent.lib.handle_csv as handle_csv
        import csv
        import tempfile
        import os

        # Create a temporary CSV with some invalid geometry data
        test_data = [
            ["id", "geometry"],
            ["1", "POINT (10.0 20.0)"],  # Valid WKT
            ["2", "INVALID WKT DATA"],  # Invalid
            ["3", "POINT (15.0 25.0)"],  # Valid WKT
            ["4", ""],  # Empty
            ["5", "deadbeef"],  # Invalid hex
        ]

        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as f:
            writer = csv.writer(f)
            writer.writerows(test_data)
            temp_path = f.name

        try:
            result = handle_csv._extract_bbox_from_geometry_column(temp_path)
            assert result is not None
            # Internal helper returns canonical GeospatialExtent.
            assert "envelope" in result
            envelope = result["envelope"]
            # Should extract bbox from valid geometries only
            assert envelope == [
                10.0,
                20.0,
                15.0,
                25.0,
            ]  # internal order: minlon, minlat, maxlon, maxlat
        finally:
            os.unlink(temp_path)

    def test_mixed_geometry_types(self):
        """Test CSV with mixed geometry types (POINT, POLYGON, LINESTRING)"""
        import csv
        import tempfile
        import os

        # Create a temporary CSV with mixed geometry types
        test_data = [
            ["id", "geom_type", "geometry"],
            ["1", "point", "POINT (5.0 10.0)"],
            ["2", "polygon", "POLYGON ((0 0, 5 0, 5 5, 0 5, 0 0))"],
            ["3", "linestring", "LINESTRING (0 0, 10 10)"],
            ["4", "point", "POINT (15.0 20.0)"],
        ]

        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as f:
            writer = csv.writer(f)
            writer.writerows(test_data)
            temp_path = f.name

        try:
            result = extract_bbox_only(temp_path)
            assert result is not None
            assert "envelope" in result
            envelope = result["envelope"]
            # Should encompass all geometries
            assert envelope == pytest.approx(
                [0.0, 0.0, 20.0, 15.0], abs=1e-6
            )  # minlat, minlon, maxlat, maxlon
        finally:
            os.unlink(temp_path)


class TestCSVGdalColumnNames:
    """Test CSV files with GDAL-recognized column naming conventions (issue #53)"""

    def test_gdal_xy_columns(self):
        """Test bbox extraction from CSV with X/Y column names"""
        result = extract_bbox_only(get_test_file("csv", "cities_nl_xy"))
        assert_bbox_result(result, NL_CITIES_BBOX)

    def test_gdal_easting_northing_columns(self):
        """Test bbox extraction from CSV with Easting/Northing column names"""
        result = extract_bbox_only(get_test_file("csv", "cities_nl_easting_northing"))
        assert_bbox_result(result, NL_CITIES_BBOX)

    def test_gdal_the_geom_column(self):
        """Test bbox extraction from CSV with the_geom WKT column (PostGIS convention)"""
        result = extract_bbox_only(get_test_file("csv", "cities_nl_the_geom"))
        assert_bbox_result(result, NL_CITIES_BBOX)

    def test_gdal_csvt_sidecar(self):
        """Test bbox extraction from CSV with CSVT sidecar file specifying CoordX/CoordY"""
        result = extract_bbox_only(get_test_file("csv", "cities_nl_csvt"))
        assert_bbox_result(result, NL_CITIES_BBOX)

    def test_gdal_xy_columns_with_tbox(self):
        """Test combined extraction from CSV with X/Y columns"""
        result = extract_bbox_and_tbox(get_test_file("csv", "cities_nl_xy"))
        assert_bbox_and_tbox_result(result, NL_CITIES_BBOX, NL_CITIES_TBOX)

    def test_existing_columns_still_work_via_gdal(self):
        """Test that standard Latitude/Longitude columns are now handled by GDAL path"""
        result = extract_bbox_only(get_test_file("csv", "cities_nl"))
        assert_bbox_result(result, get_expected_envelope("csv", "cities_nl"))

    def test_gdal_direct_function(self):
        """Test the _extract_bbox_via_gdal function directly.

        The internal helper returns a canonical
        :class:`~geoextent.lib.geospatial_extent.GeospatialExtent`. The legacy
        ``bbox``/``crs`` shape is only assembled at handler boundaries
        (``get_bounding_box`` / ``get_convex_hull``).
        """
        import geoextent.lib.handle_csv as handle_csv

        result = handle_csv._extract_bbox_via_gdal(get_test_file("csv", "cities_nl_xy"))
        assert result is not None
        assert "envelope" in result

        envelope = result["envelope"]
        assert pytest.approx(envelope[0], tolerance) == 4.3175  # minlon
        assert pytest.approx(envelope[1], tolerance) == 51.434444  # minlat
        assert pytest.approx(envelope[2], tolerance) == 6.574722  # maxlon
        assert pytest.approx(envelope[3], tolerance) == 53.217222  # maxlat

    def test_gdal_returns_none_for_unrecognized_columns(self):
        """Test that GDAL path returns None for CSV with unrecognized column names"""
        import geoextent.lib.handle_csv as handle_csv

        # case_flip has columns no_Latitude and no_Longitude — not in GDAL name lists
        result = handle_csv._extract_bbox_via_gdal(
            "tests/testdata/csv/cities_NL_case_flip.csv"
        )
        assert result is None


class TestCSVConvexHull:
    """Test convex hull extraction from CSV files"""

    def test_convex_hull_from_csv(self):
        """Test convex hull extraction from CSV with X/Y columns.

        Canonical output: ``envelope`` is the 4-tuple axis-aligned envelope,
        ``geometry`` is the actual hull polygon, ``convex_hull=True``.
        """
        import geoextent.lib.extent as geoextent

        result = geoextent.from_file(
            get_test_file("csv", "cities_nl_xy"),
            bbox=True,
            tbox=False,
            convex_hull=True,
        )
        assert result is not None
        assert "envelope" in result
        assert "geometry" in result
        assert result.get("convex_hull") is True
        ring = result["geometry"]["coordinates"][0]
        assert isinstance(ring, list)
        assert len(ring) >= 3
        assert isinstance(ring[0], list)

    def test_convex_hull_from_wkt_csv(self):
        """Test convex hull extraction from CSV with the_geom WKT column."""
        import geoextent.lib.extent as geoextent

        result = geoextent.from_file(
            get_test_file("csv", "cities_nl_the_geom"),
            bbox=True,
            tbox=False,
            convex_hull=True,
        )
        assert result is not None
        assert "geometry" in result
        assert result.get("convex_hull") is True
        ring = result["geometry"]["coordinates"][0]
        assert isinstance(ring, list)
        assert len(ring) >= 3
        assert isinstance(ring[0], list)

    def test_convex_hull_coords_are_not_rectangle(self):
        """Verify that convex hull for non-rectangular point distribution is not a simple bbox rectangle.

        cities_NL has cities scattered across the Netherlands — the convex hull
        should have more than 5 vertices (4 corners + closing point of a rectangle).
        """
        import geoextent.lib.extent as geoextent

        result = geoextent.from_file(
            get_test_file("csv", "cities_nl"),
            bbox=True,
            tbox=False,
            convex_hull=True,
            legacy=True,
        )
        assert result is not None
        assert result.get("convex_hull") is True
        ring = result["geometry"]["coordinates"][0]
        assert isinstance(ring, list)
        assert isinstance(ring[0], list)
        # A rectangle has exactly 5 points (4 corners + closing).
        # A real convex hull of scattered points should have more.
        assert len(ring) > 5, (
            "Convex hull should have more than 5 vertices for non-rectangular "
            "point distribution, got {}".format(len(ring))
        )


class TestGeoCSV:
    """Test GeoCSV format variants (issue #52)

    Covers:
    - giswiki.ch/OST GeoCSV: semicolon delimiter, CoordX/CoordY, CSVT+PRJ sidecars
    - EarthScope GeoCSV: #-prefixed metadata header lines
    - WKT polygon geometries in CSV
    """

    def test_geocsv_semicolon_coordxy(self):
        """Test semicolon-delimited GeoCSV with CoordX/CoordY columns"""
        result = extract_bbox_and_tbox(get_test_file("csv", "geocsv_semicolon"))
        assert_bbox_and_tbox_result(
            result,
            get_expected_envelope("csv", "geocsv_semicolon"),
            get_expected_tbox("csv", "geocsv_semicolon"),
        )

    def test_geocsv_coordxy_via_gdal(self):
        """Test that CoordX/CoordY columns are detected by GDAL open options"""
        import geoextent.lib.handle_csv as handle_csv

        result = handle_csv._extract_bbox_via_gdal(
            get_test_file("csv", "geocsv_semicolon")
        )
        assert result is not None, "GDAL should detect CoordX/CoordY columns"
        # Internal helper returns canonical GeospatialExtent.
        assert "envelope" in result

    def test_geocsv_prj_sidecar(self):
        """Test GeoCSV with CSVT and PRJ sidecar files"""
        result = extract_bbox_and_tbox(get_test_file("csv", "geocsv_prj"))
        assert_bbox_and_tbox_result(
            result,
            get_expected_envelope("csv", "geocsv_prj"),
            get_expected_tbox("csv", "geocsv_prj"),
        )

    def test_geocsv_prj_crs_detection(self):
        """Test that PRJ sidecar file provides CRS information"""
        import geoextent.lib.handle_csv as handle_csv

        result = handle_csv._extract_bbox_via_gdal(get_test_file("csv", "geocsv_prj"))
        assert result is not None
        # PRJ file specifies WGS84

    def test_geocsv_earthscope_headers(self):
        """Test EarthScope GeoCSV with #-prefixed metadata header lines"""
        result = extract_bbox_and_tbox(get_test_file("csv", "geocsv_earthscope"))
        assert_bbox_and_tbox_result(
            result,
            get_expected_envelope("csv", "geocsv_earthscope"),
            get_expected_tbox("csv", "geocsv_earthscope"),
        )

    def test_geocsv_earthscope_file_supported(self):
        """Test that EarthScope GeoCSV files are recognized as supported CSV"""
        import geoextent.lib.handle_csv as handle_csv

        assert handle_csv.check_file_supported(
            get_test_file("csv", "geocsv_earthscope")
        ), "EarthScope GeoCSV should be recognized as CSV"

    def test_geocsv_earthscope_header_stripping(self):
        """Test that _strip_geocsv_headers correctly parses EarthScope metadata"""
        import geoextent.lib.handle_csv as handle_csv

        path, meta = handle_csv._strip_geocsv_headers(
            get_test_file("csv", "geocsv_earthscope")
        )
        try:
            assert path != get_test_file(
                "csv", "geocsv_earthscope"
            ), "Should create temp file"
            assert "dataset" in meta, "Should parse 'dataset' header"
            assert "GeoCSV 2.0" in meta["dataset"]
            assert "delimiter" in meta, "Should parse 'delimiter' header"
        finally:
            import os

            if path != get_test_file("csv", "geocsv_earthscope"):
                os.unlink(path)

    def test_geocsv_wkt_polygons_bbox(self):
        """Test bbox extraction from CSV with WKT polygon geometries"""
        result = extract_bbox_only(get_test_file("csv", "geocsv_wkt_polygons"))
        assert_bbox_result(
            result,
            get_expected_envelope("csv", "geocsv_wkt_polygons"),
        )

    def test_geocsv_wkt_polygons_tbox(self):
        """Test temporal extraction from CSV with WKT polygon geometries"""
        result = extract_bbox_and_tbox(get_test_file("csv", "geocsv_wkt_polygons"))
        assert_bbox_and_tbox_result(
            result,
            get_expected_envelope("csv", "geocsv_wkt_polygons"),
            get_expected_tbox("csv", "geocsv_wkt_polygons"),
        )

    def test_geocsv_wkt_polygons_convex_hull(self):
        """Test convex hull extraction from CSV with WKT polygon geometries"""
        import geoextent.lib.extent as geoextent

        result = geoextent.from_file(
            get_test_file("csv", "geocsv_wkt_polygons"),
            bbox=True,
            tbox=False,
            convex_hull=True,
        )
        assert result is not None
        assert "envelope" in result
        assert "geometry" in result
        assert result.get("convex_hull") is True
        ring = result["geometry"]["coordinates"][0]
        assert isinstance(ring, list)
        assert len(ring) >= 3  # At least 3 points for a polygon
        assert isinstance(ring[0], list)  # Each element is a coordinate pair

    def test_geocsv_earthscope_wkt_combined(self):
        """Test EarthScope GeoCSV with #-headers AND WKT polygon geometries"""
        result = extract_bbox_only(get_test_file("csv", "geocsv_earthscope_wkt"))
        assert_bbox_result(
            result,
            get_expected_envelope("csv", "geocsv_earthscope_wkt"),
        )

    def test_earthscope_real_world_data(self):
        """Test real-world EarthScope FDSNWS station data in GeoCSV 2.0 format.

        Uses authentic data from service.earthscope.org with pipe delimiter,
        #-prefixed headers, and Latitude/Longitude columns.
        Source: https://service.earthscope.org/fdsnws/station/1/query?format=geocsv
        """
        result = extract_bbox_only(get_test_file("csv", "earthscope_stations"))
        assert_bbox_result(
            result,
            get_expected_envelope("csv", "earthscope_stations"),
        )

    def test_earthscope_pipe_delimiter_detected(self):
        """Test that pipe delimiter is correctly detected after header stripping"""
        import geoextent.lib.handle_csv as handle_csv

        path, meta = handle_csv._strip_geocsv_headers(
            get_test_file("csv", "earthscope_stations")
        )
        try:
            assert "delimiter" in meta
            assert meta["delimiter"] == "|"
        finally:
            import os

            if path != get_test_file("csv", "earthscope_stations"):
                os.unlink(path)

    def test_normal_csv_not_affected_by_geocsv_preprocessing(self):
        """Test that normal CSV files pass through GeoCSV preprocessing unchanged"""
        import geoextent.lib.handle_csv as handle_csv

        path, meta = handle_csv._strip_geocsv_headers(get_test_file("csv", "cities_nl"))
        assert path == get_test_file(
            "csv", "cities_nl"
        ), "Normal CSV should not be modified"
        assert meta == {}, "Normal CSV should have no GeoCSV metadata"

    def test_prj_sidecar_projected_crs(self):
        """Test CSV with PRJ sidecar in projected CRS (EPSG:28992 RD New).

        Verifies that when AutoIdentifyEPSG() fails but WKT is available,
        the WKT-based CRS transformation correctly converts coordinates to WGS84.
        """
        result = extract_bbox_and_tbox(get_test_file("csv", "rd_new_prj"))
        assert_bbox_and_tbox_result(
            result,
            get_expected_envelope("csv", "rd_new_prj"),
            get_expected_tbox("csv", "rd_new_prj"),
        )

    def test_prj_sidecar_projected_crs_wkt_detection(self):
        """Test that _extract_bbox_via_gdal returns crs_wkt for projected PRJ sidecar"""
        import geoextent.lib.handle_csv as handle_csv

        result = handle_csv._extract_bbox_via_gdal(get_test_file("csv", "rd_new_prj"))
        assert result is not None
        assert (
            "crs_wkt" in result
        ), "Projected CRS should return crs_wkt when AutoIdentifyEPSG fails"
        assert "crs" not in result, "Should not have crs key when crs_wkt is used"
        assert "PROJCS" in result["crs_wkt"], "WKT should describe a projected CRS"

    def test_prj_sidecar_projected_crs_convex_hull(self):
        """Test convex hull extraction with projected PRJ sidecar CRS transformation"""
        import geoextent.lib.extent as geoextent

        result = geoextent.from_file(
            get_test_file("csv", "rd_new_prj"),
            bbox=True,
            tbox=False,
            convex_hull=True,
        )
        assert result is not None
        assert "envelope" in result
        assert "geometry" in result
        assert result.get("convex_hull") is True


class TestCSVEdgeCases:
    """Test CSV edge cases and error conditions"""

    def test_empty_csv_file(self):
        """Test handling of empty CSV file"""
        result = extract_bbox_only(get_test_file("csv", "empty"))
        assert_empty_result(result)


class TestCSVSpaceSeparatedDatetime:
    """Date-times written as ``YYYY-MM-DD HH:MM:SS`` (a space between date and time)."""

    def _write(self, tmp_path, timestamps):
        path = tmp_path / "track.csv"
        rows = ["time,lat,lon"] + [
            f"{t},{10 + i * 0.1},{-20 - i * 0.1}" for i, t in enumerate(timestamps)
        ]
        path.write_text("\n".join(rows) + "\n")
        return str(path)

    def test_space_separated_datetime_gives_tbox(self, tmp_path):
        path = self._write(
            tmp_path,
            ["2024-08-16 02:54:00", "2024-08-17 11:30:00", "2024-08-20 23:59:59"],
        )
        result = extract_tbox_only(path)
        assert_tbox_result(result, ["2024-08-16", "2024-08-20"])

    def test_space_separated_datetime_keeps_time_of_day_in_iso8601(self, tmp_path):
        import geoextent.lib.extent as geoextent

        path = self._write(tmp_path, ["2024-08-16 02:54:00", "2024-08-16 03:10:30"])
        result = geoextent.from_file(path, tbox=True, time_format="iso8601")
        assert result["tbox"] == ["2024-08-16T02:54:00Z", "2024-08-16T03:10:30Z"]


class TestShapefileAuxiliaryExclusion:
    """Shapefile sidecar files must not be parsed as CSV (issue #155).

    GDAL's CSV driver opens text sidecars such as ``.cpg`` without
    complaints, and the extraction then fails downstream with
    ``min() iterable argument is empty``. The CSV handler must reject
    shapefile auxiliary files by extension, like it already rejects
    ``.shp`` and other vector formats.
    """

    @pytest.mark.parametrize(
        "extension",
        [
            ".cpg",
            ".shx",
            ".dbf",
            ".prj",
            ".qpj",
            ".qix",
            ".sbn",
            ".sbx",
            ".fbn",
            ".fbx",
            ".ain",
            ".aih",
            ".ixs",
            ".mxs",
            ".atx",
            ".shp.xml",
        ],
    )
    def test_csv_handler_rejects_shapefile_aux_extensions(self, tmp_path, extension):
        import geoextent.lib.handle_csv as handle_csv

        aux_file = tmp_path / f"layer{extension}"
        aux_file.write_text("UTF-8")
        assert not handle_csv.check_file_supported(
            str(aux_file)
        ), f"{extension} is a shapefile sidecar and must not be claimed by the CSV handler"

    def test_lone_cpg_sidecar_is_not_extracted(self):
        """Regression for #155: a ``.cpg`` file (e.g. from a GFZ dataset
        with a shapefile) used to be claimed by the CSV handler and fail
        with ``min() iterable argument is empty``. No handler claims the
        sidecar on its own, so the extraction returns None instead."""
        result = extract_bbox_and_tbox(
            "tests/testdata/shapefile/Abgrabungen_Kreis_Kleve_Shape.cpg"
        )
        assert_empty_result(result)
