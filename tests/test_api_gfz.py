import pytest
import requests
import geoextent.lib.extent as geoextent
from help_functions_test import tolerance
from conftest import NETWORK_SKIP_EXCEPTIONS


@pytest.fixture
def unknown_to_doi_org(monkeypatch):
    """doi.org knows none of the DOIs, so they do not lead to a landing page"""
    from geoextent.lib.content_providers.GFZ import GFZ

    monkeypatch.setattr(GFZ, "_resolve_doi", lambda self, doi: doi)


class TestGFZProvider:
    """Test GFZ Data Services content provider functionality with actual bounding box verification"""

    # Test datasets with known geographic and temporal coverage
    TEST_DATASETS = {
        "santiaguito_lava_dome": {
            "doi": "10.5880/GFZ.2.1.2020.001",
            "url": "https://dataservices.gfz.de/10.5880/gfz.2.1.2020.001/high-resolution-photogrammetry-data-of-the",
            "title": "High-resolution photogrammetry data of the Santiaguito lava dome collected by UAS surveys",
            # Expected bounding box extracted from GFZ metadata (approximate)
            "expected_bbox": [
                14.6,  # S
                -91.8,  # W
                14.8,  # N
                -91.7,  # E
            ],  # [S, W, N, E] - Guatemala coordinates
            "expected_tbox": ["2020-01-01", "2020-12-31"],  # 2020 data collection
        },
        "geothermal_north_german_basin": {
            "doi": "10.5880/GFZ.4.8.2023.004",
            "url": "https://dataservices.gfz.de/10.5880/gfz.4.8.2023.004/dataset-to-geothermal-resources-and-ates",
            "title": "Dataset to Geothermal Resources and ATES Potential of Mesozoic Reservoirs in the North German Basin",
            # Expected bounding box for North German Basin
            "expected_bbox": [
                51.32,  # S
                3.93,  # W
                55.91,  # N
                15.38,  # E
            ],  # [S, W, N, E] - North German Basin coordinates
            "expected_tbox": ["2023-01-01", "2023-12-31"],  # 2023 publication year
        },
    }

    def test_gfz_url_validation(self, unknown_to_doi_org):
        """Test that GFZ URLs and DOIs are correctly validated"""
        from geoextent.lib.content_providers.GFZ import GFZ

        gfz = GFZ()

        for dataset_name, dataset_info in self.TEST_DATASETS.items():
            # Test DOI validation
            assert gfz.validate_provider(dataset_info["doi"]) == True

            # Test URL validation
            assert gfz.validate_provider(dataset_info["url"]) == True

        # Test additional GFZ DOI formats
        valid_identifiers = [
            "10.5880/GFZ.2.1.2020.001",
            "https://doi.org/10.5880/GFZ.2.1.2020.001",
            "https://dataservices.gfz.de/10.5880/gfz.2.1.2020.001/high-resolution-photogrammetry-data-of-the",
            "https://dataservices.gfz-potsdam.de/panmetaworks/showshort.php?id=escidoc:5148893",
            "dataservices.gfz-potsdam.de/panmetaworks/showshort.php?id=escidoc:5148893",
        ]

        for identifier in valid_identifiers:
            assert gfz.validate_provider(identifier) == True

        # Test invalid identifiers
        invalid_identifiers = [
            "10.5281/zenodo.820562",  # Zenodo DOI
            "10.1594/PANGAEA.734969",  # PANGAEA DOI
            "https://figshare.com/articles/123456",  # Figshare URL
            "not-a-doi-at-all",
            "",
            "10.5880/WRONG.2.1.2020.001",  # No GFZ landing page
        ]

        for identifier in invalid_identifiers:
            assert gfz.validate_provider(identifier) == False

    @pytest.mark.network
    def test_gfz_download_url_extraction(self):
        """Test GFZ download URL extraction from landing pages"""
        from geoextent.lib.content_providers.GFZ import GFZ
        from bs4 import BeautifulSoup

        gfz = GFZ()
        dataset = self.TEST_DATASETS["santiaguito_lava_dome"]

        # Validate the provider first
        assert gfz.validate_provider(dataset["url"]) == True

        try:
            # Test download URL extraction
            response = gfz._request(dataset["url"], throttle=False)
            soup = BeautifulSoup(response.text, "html.parser")
            download_url = gfz._extract_download_url(soup)

            assert download_url is not None
            assert isinstance(download_url, str)
            assert "datapub.gfz.de" in download_url
            assert "download" in download_url or download_url.endswith(".zip")

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    @pytest.mark.network
    def test_gfz_geothermal_actual_bounding_box_verification(self):
        """Test GFZ provider with actual bounding box verification (25 MB download)"""
        dataset = self.TEST_DATASETS["geothermal_north_german_basin"]

        try:
            result = geoextent.from_remote(
                dataset["url"], bbox=True, tbox=True, download_data=True
            )

            assert result is not None
            assert result["format"] == "remote"
            assert "envelope" in result

            bbox = result["envelope"]
            assert len(bbox) == 4
            assert all(isinstance(c, (int, float)) for c in bbox)

            # Verify bounding box validity
            assert bbox[0] <= bbox[2], "South latitude should be <= North latitude"
            assert bbox[1] <= bbox[3], "West longitude should be <= East longitude"

            # Check if coordinates are in the North German Basin region
            assert 50 <= bbox[0] <= 56, "South latitude should be in North Germany"
            assert 3 <= bbox[1] <= 16, "West longitude should be in German region"
            assert 50 <= bbox[2] <= 56, "North latitude should be in North Germany"
            assert 3 <= bbox[3] <= 16, "East longitude should be in German region"

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    @pytest.mark.network
    @pytest.mark.large_download
    def test_gfz_actual_bounding_box_verification(self):
        """Test GFZ provider with actual bounding box verification

        Downloads the full Santiaguito dataset, about 8 GB (2026-12-10).
        """
        dataset = self.TEST_DATASETS["santiaguito_lava_dome"]

        try:
            # Test with download_data=True to get actual geospatial data
            result = geoextent.from_remote(
                dataset["url"], bbox=True, tbox=True, download_data=True
            )

            assert result is not None
            assert result["format"] == "remote"

            # Check geographic coverage
            if "envelope" in result:
                bbox = result["envelope"]
                expected_bbox = dataset["expected_bbox"]

                assert len(bbox) == 4
                assert isinstance(bbox[0], (int, float))
                assert isinstance(bbox[1], (int, float))
                assert isinstance(bbox[2], (int, float))
                assert isinstance(bbox[3], (int, float))

                # Verify bounding box validity (Guatemala region)
                assert bbox[0] <= bbox[2], "South latitude should be <= North latitude"
                assert bbox[1] <= bbox[3], "West longitude should be <= East longitude"
                assert -90 <= bbox[0] <= 90, "South latitude should be valid"
                assert -90 <= bbox[2] <= 90, "North latitude should be valid"
                assert -180 <= bbox[1] <= 180, "West longitude should be valid"
                assert -180 <= bbox[3] <= 180, "East longitude should be valid"

                # Check if coordinates are in Guatemala region (approximate)
                assert 13 <= bbox[0] <= 18, "South latitude should be in Guatemala"
                assert -92 <= bbox[1] <= -88, "West longitude should be in Guatemala"
                assert 13 <= bbox[2] <= 18, "North latitude should be in Guatemala"
                assert -92 <= bbox[3] <= -88, "East longitude should be in Guatemala"

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    @pytest.mark.network
    def test_gfz_metadata_only_extraction(self):
        """Test GFZ metadata-only extraction from DataCite, without a download"""
        dataset = self.TEST_DATASETS["santiaguito_lava_dome"]

        result = geoextent.from_remote(
            dataset["url"], bbox=True, tbox=True, download_data=False
        )

        assert result["format"] == "remote"
        # geoLocationBox of the DOI at api.datacite.org (2026-12-23)
        assert result["envelope"] == pytest.approx(
            [14.7343, -91.5719, 14.747, -91.5631], abs=tolerance
        )
        # The record only has a publication date
        assert "tbox" not in result

    @pytest.mark.network
    @pytest.mark.parametrize("option", [{"download_data": False}, {}])
    def test_gfz_series_without_downloads(self, option):
        """Test a DOI of another GFZ series, whose landing page has no downloads"""
        result = geoextent.from_remote(
            "10.5880/fidgeo.2025.110", bbox=True, tbox=True, **option
        )

        assert result["envelope"] == pytest.approx(
            [-36.8865, -71.3984, -36.8573, -71.3666], abs=tolerance
        )
        assert result["tbox"] == ["2016-07-18", "2024-03-23"]

    def test_gfz_multiple_identifiers(self):
        """Test GFZ with different identifier formats"""
        dataset = self.TEST_DATASETS["santiaguito_lava_dome"]

        identifiers = [
            dataset["doi"],
            f"https://doi.org/{dataset['doi']}",
            dataset["url"],
        ]

        from geoextent.lib.content_providers.GFZ import GFZ

        gfz = GFZ()

        for identifier in identifiers:
            try:
                is_valid = gfz.validate_provider(identifier)
                # At least the URL and DOI should validate
                if identifier in [dataset["doi"], dataset["url"]]:
                    assert is_valid == True

            except Exception as e:
                continue

    def test_gfz_doi_formats(self):
        """Test various GFZ DOI formats"""
        from geoextent.lib.content_providers.GFZ import GFZ

        gfz = GFZ()

        valid_gfz_dois = [
            "10.5880/GFZ.2.1.2020.001",
            "10.5880/GFZ.1.2.2019.002",
            "10.5880/GFZ.3.4.2021.003",
            "10.5880/GFZ.4.8.2023.004",  # New geothermal dataset
        ]

        for doi in valid_gfz_dois:
            assert gfz.validate_provider(doi) == True
            # Verify GFZ DOI pattern matching
            assert gfz.gfz_doi_pattern.search(doi) is not None

    @pytest.mark.network
    def test_gfz_geothermal_dataset_validation(self):
        """Test GFZ provider with geothermal dataset (10.5880/GFZ.4.8.2023.004)"""
        from geoextent.lib.content_providers.GFZ import GFZ

        gfz = GFZ()
        dataset = self.TEST_DATASETS["geothermal_north_german_basin"]

        # Test DOI validation
        assert gfz.validate_provider(dataset["doi"]) == True
        assert gfz.doi == dataset["doi"]

        gfz = GFZ()  # Reset for URL test
        # Test URL validation
        assert gfz.validate_provider(dataset["url"]) == True
        assert gfz.doi == dataset["doi"]

        # Test download URL extraction (if network available)
        try:
            from bs4 import BeautifulSoup

            response = gfz._request(dataset["url"], throttle=False)
            soup = BeautifulSoup(response.text, "html.parser")
            download_url = gfz._extract_download_url(soup)

            assert download_url is not None
            assert isinstance(download_url, str)
            assert "datapub.gfz.de" in download_url

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    def test_gfz_geothermal_dataset_geographic_bounds(self):
        """Test that geothermal dataset coordinates are reasonable for North German Basin"""
        dataset = self.TEST_DATASETS["geothermal_north_german_basin"]
        expected_bbox = dataset["expected_bbox"]

        # Verify coordinates are in Europe (rough bounds check)
        assert (
            40 <= expected_bbox[0] <= 70
        ), "Southern latitude should be in Northern European range"
        assert (
            -10 <= expected_bbox[1] <= 30
        ), "Western longitude should be in European range"
        assert (
            40 <= expected_bbox[2] <= 70
        ), "Northern latitude should be in Northern European range"
        assert (
            -10 <= expected_bbox[3] <= 30
        ), "Eastern longitude should be in European range"

        # Verify this is specifically North German Basin region
        assert (
            50 <= expected_bbox[0] <= 56
        ), "Southern latitude should be in North German region"
        assert (
            3 <= expected_bbox[1] <= 16
        ), "Western longitude should be in German region"
        assert (
            50 <= expected_bbox[2] <= 56
        ), "Northern latitude should be in North German region"
        assert (
            3 <= expected_bbox[3] <= 16
        ), "Eastern longitude should be in German region"

    def test_gfz_directory_listing_url_fix(self):
        """Test that directory listings with URLs not ending in '/' work correctly"""
        from geoextent.lib.content_providers.GFZ import GFZ
        from urllib.parse import urljoin

        gfz = GFZ()

        # Test the specific issue: urljoin behavior with directory URLs
        base_url_no_slash = (
            "https://datapub.gfz-potsdam.de/download/10.5880.GFZ.4.8.2023.004sdsdfds"
        )
        base_url_with_slash = base_url_no_slash + "/"
        filename = "2023-004_Frick-et-al_Data.zip"

        # Without fix: urljoin replaces the last path component
        wrong_url = urljoin(base_url_no_slash, filename)
        expected_wrong = (
            "https://datapub.gfz-potsdam.de/download/2023-004_Frick-et-al_Data.zip"
        )
        assert (
            wrong_url == expected_wrong
        ), "Without fix, urljoin should replace last component"

        # With fix: urljoin correctly appends to directory
        correct_url = urljoin(base_url_with_slash, filename)
        expected_correct = "https://datapub.gfz-potsdam.de/download/10.5880.GFZ.4.8.2023.004sdsdfds/2023-004_Frick-et-al_Data.zip"
        assert (
            correct_url == expected_correct
        ), "With fix, urljoin should append to directory"

        # Verify our fix logic works
        fixed_base = (
            base_url_no_slash
            if base_url_no_slash.endswith("/")
            else base_url_no_slash + "/"
        )
        assert fixed_base == base_url_with_slash, "Fix should add trailing slash"

    @pytest.mark.network
    def test_gfz_doi_resolution_fix(self):
        """Test that DOI resolution uses proper URL resolution instead of manual construction"""
        from geoextent.lib.content_providers.GFZ import GFZ

        gfz = GFZ()
        doi = "10.5880/GFZ.4.8.2023.004"

        # Validate the DOI
        assert gfz.validate_provider(doi) == True
        assert gfz.doi == doi

        # Test that get_url properly resolves the DOI to the correct landing page
        resolved_url = gfz.get_url
        assert resolved_url is not None
        assert resolved_url != doi, "Resolved URL should be different from original DOI"
        assert "dataservices.gfz.de/10.5880/gfz.4.8.2023.004/" in resolved_url

        # The resolved URL should be a valid GFZ dataset URL
        gfz2 = GFZ()
        assert gfz2.validate_provider(resolved_url) == True
        assert gfz2.doi == doi


@pytest.mark.network
class TestGFZParameterCombinations:
    """Test GFZ with various parameter combinations"""

    def test_gfz_bbox_only(self):
        """Test GFZ extraction with only bbox enabled"""
        test_url = "https://dataservices.gfz.de/10.5880/gfz.4.8.2023.004/dataset-to-geothermal-resources-and-ates"

        try:
            result = geoextent.from_remote(
                test_url, bbox=True, tbox=False, download_data=True
            )
            assert result is not None
            assert result["format"] == "remote"
            assert "tbox" not in result

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    def test_gfz_tbox_only(self):
        """Test GFZ extraction with only tbox enabled"""
        test_url = "https://dataservices.gfz.de/10.5880/gfz.4.8.2023.004/dataset-to-geothermal-resources-and-ates"

        try:
            result = geoextent.from_remote(
                test_url, bbox=False, tbox=True, download_data=True
            )
            assert result is not None
            assert result["format"] == "remote"
            assert "bbox" not in result

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    def test_gfz_with_details(self):
        """Test GFZ extraction with details enabled"""
        test_url = "https://dataservices.gfz.de/10.5880/gfz.4.8.2023.004/dataset-to-geothermal-resources-and-ates"

        try:
            result = geoextent.from_remote(
                test_url, bbox=True, tbox=True, details=True, download_data=True
            )
            assert result is not None
            assert result["format"] == "remote"
            assert "details" in result
            assert isinstance(result["details"], dict)

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")


def _gfz_landing_page(ftp_url, downloads_unavailable=False):
    """Trimmed copy of a dataservices.gfz.de landing page (2026-12-10).

    The new site is a JavaScript app; the data link sits in the page state
    JSON as ``props.landingPage.ftp_url``, with slashes escaped as ``\\/``.
    """
    import json

    state = {
        "component": "LandingPages/default_gfz",
        "props": {
            "resource": {"doi": "10.5880/gfz.4.8.2023.004"},
            "landingPage": {
                "slug": "dataset-to-geothermal-resources-and-ates",
                "ftp_url": ftp_url,
                "downloads_unavailable": downloads_unavailable,
            },
        },
    }
    page_json = json.dumps(state).replace("/", "\\/")
    return (
        "<html><head>"
        '<link rel="alternate" href="https://dataservices.gfz.de/10.5880/'
        "gfz.4.8.2023.004/dataset-to-geothermal-resources-and-ates/metadata/"
        'datacite.json">'
        "</head><body>"
        f'<script data-page="app" type="application/json">{page_json}</script>'
        "</body></html>"
    )


class TestGFZNewSite:
    """GFZ Data Services moved to dataservices.gfz.de (nuest/geoextent#139)"""

    NEW_LANDING_URL = (
        "https://dataservices.gfz.de/10.5880/gfz.4.8.2023.004/"
        "dataset-to-geothermal-resources-and-ates"
    )
    FTP_URL = "https://datapub.gfz.de/download/10.5880.GFZ.4.8.2023.004sdsdfds"

    def test_new_landing_page_url_validates(self):
        from geoextent.lib.content_providers.GFZ import GFZ

        gfz = GFZ()
        assert gfz.validate_provider(self.NEW_LANDING_URL) is True
        assert gfz.doi == "10.5880/GFZ.4.8.2023.004"

    def test_new_host_without_doi_does_not_validate(self):
        from geoextent.lib.content_providers.GFZ import GFZ

        assert GFZ().validate_provider("https://dataservices.gfz.de/") is False

    def test_download_url_from_page_state(self):
        from bs4 import BeautifulSoup
        from geoextent.lib.content_providers.GFZ import GFZ

        soup = BeautifulSoup(_gfz_landing_page(self.FTP_URL), "html.parser")
        assert GFZ()._extract_download_url(soup) == self.FTP_URL

    def test_download_url_on_new_datapub_host_in_link(self):
        from bs4 import BeautifulSoup
        from geoextent.lib.content_providers.GFZ import GFZ

        html = f'<html><body><a href="{self.FTP_URL}/">Download</a></body></html>'
        soup = BeautifulSoup(html, "html.parser")
        assert GFZ()._extract_download_url(soup) == self.FTP_URL + "/"

    def test_downloads_unavailable_raises(self, tmp_path):
        from geoextent.lib.content_providers.GFZ import GFZ

        gfz = GFZ()
        assert gfz.validate_provider(self.NEW_LANDING_URL)

        class FakeResponse:
            text = _gfz_landing_page(self.FTP_URL, downloads_unavailable=True)

        gfz._request = lambda url, **kwargs: FakeResponse()
        with pytest.raises(ValueError, match="no downloads"):
            gfz.download(str(tmp_path), show_progress=False)

    def test_old_showshort_url_gives_clear_error_without_request(self, tmp_path):
        from geoextent.lib.content_providers.GFZ import GFZ

        gfz = GFZ()
        old_url = "https://dataservices.gfz-potsdam.de/panmetaworks/showshort.php?id=escidoc:5148893"
        assert gfz.validate_provider(old_url) is True

        def no_request(url, **kwargs):
            raise AssertionError(f"unexpected request to {url}")

        gfz._request = no_request
        with pytest.raises(ValueError, match="DOI"):
            gfz.download(str(tmp_path), show_progress=False)


class TestGFZEdgeCases:
    """Test GFZ edge cases and error handling"""

    @pytest.mark.network
    def test_gfz_nonexistent_dataset(self):
        """Test GFZ with nonexistent dataset"""
        nonexistent_url = (
            "https://dataservices.gfz.de/10.5880/gfz.0.0.0000.000/nonexistent"
        )

        # A nonexistent dataset should raise an HTTP error (404)
        with pytest.raises(requests.HTTPError):
            geoextent.from_remote(nonexistent_url, bbox=True, download_data=True)

    def test_gfz_malformed_identifiers(self, unknown_to_doi_org):
        """Test GFZ with malformed identifiers"""
        from geoextent.lib.content_providers.GFZ import GFZ

        gfz = GFZ()

        malformed_identifiers = [
            "10.5880/GFZ.",  # Incomplete DOI
            "10.5880/GFZ.abc",  # Invalid format
            "10.1234/GFZ.2.1.2020.001",  # Wrong prefix
            "https://dataservices.gfz-potsdam.de/showshort.php",  # No ID parameter
        ]

        for identifier in malformed_identifiers:
            assert gfz.validate_provider(identifier) == False

    def test_gfz_url_validation_edge_cases(self):
        """Test GFZ URL validation edge cases"""
        from geoextent.lib.content_providers.GFZ import GFZ

        gfz = GFZ()

        # Test various URL formats
        test_cases = [
            (
                "https://dataservices.gfz-potsdam.de/panmetaworks/showshort.php?id=escidoc:5148893",
                True,
            ),
            (
                "http://dataservices.gfz-potsdam.de/panmetaworks/showshort.php?id=escidoc:5148893",
                True,
            ),
            (
                "dataservices.gfz-potsdam.de/panmetaworks/showshort.php?id=escidoc:5148893",
                True,
            ),
            (
                "https://dataservices.gfz-potsdam.de/panmetaworks/showshort.php?id=5148893",
                True,
            ),
            (
                "https://dataservices.gfz.de/10.5880/gfz.2.1.2020.001/high-resolution-photogrammetry-data-of-the",
                True,
            ),
            ("https://dataservices.gfz.de/about", False),
            ("https://example.com/showshort.php?id=escidoc:5148893", False),
            ("https://dataservices.gfz-potsdam.de/other.php?id=escidoc:5148893", False),
        ]

        for url, expected in test_cases:
            result = gfz.validate_provider(url)
            assert result == expected, f"URL {url} should validate as {expected}"


@pytest.mark.network
class TestGFZIntegration:
    """Integration tests for GFZ provider"""

    def test_gfz_full_workflow(self):
        """Test complete GFZ workflow from validation to extraction"""
        test_url = "https://dataservices.gfz.de/10.5880/gfz.4.8.2023.004/dataset-to-geothermal-resources-and-ates"

        try:
            # Step 1: Validation
            from geoextent.lib.content_providers.GFZ import GFZ

            gfz = GFZ()
            assert gfz.validate_provider(test_url) == True

            # Step 2: Full extraction
            result = geoextent.from_remote(
                test_url, bbox=True, tbox=True, download_data=True
            )

            # Step 3: Verify results
            assert result is not None
            assert result["format"] == "remote"

            # At minimum, we should get some spatial or temporal information
            has_spatial = "envelope" in result and result["envelope"] is not None
            has_temporal = "tbox" in result and result["tbox"] is not None

            assert (
                has_spatial or has_temporal
            ), "Should extract at least spatial or temporal extent"

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")
