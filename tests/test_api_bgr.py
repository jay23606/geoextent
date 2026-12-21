import pytest
import geoextent.lib.extent as geoextent
from help_functions_test import tolerance
from conftest import NETWORK_SKIP_EXCEPTIONS


class TestBGRProvider:
    """Test BGR Geoportal content provider functionality with actual bounding box verification"""

    # Test datasets with known geographic and temporal coverage
    # Reference bboxes retrieved from BGR CSW API on 2025-01-16
    TEST_DATASETS = {
        "langeoog_hem": {
            "uuid": "d764e73b-27e4-4aaa-b187-b6141c115eb4",
            "url": "https://geoportal.bgr.de/mapapps/resources/apps/geoportal/index.html?lang=de#/datasets/portal/d764e73b-27e4-4aaa-b187-b6141c115eb4",
            "csw_url": "https://geoportal.bgr.de/smartfindersdi-csw/api?service=CSW&version=2.0.2&request=GetRecordById&Id=d764e73b-27e4-4aaa-b187-b6141c115eb4",
            "title": "Helicopter-borne Electromagnetics (HEM) Area 149 Langeoog2",
            "title_de": "Hubschrauber-Elektromagnetik (HEM) Gebiet 149 Langeoog2",
            # Reference bbox from BGR metadata (Langeoog island, Germany) - Retrieved 2025-01-16
            "expected_bbox": [53.74, 7.48, 53.76, 7.62],  # [S, W, N, E]
            # Extent of the downloaded GeoTIFFs, wider than the catalogue's
            # rectangle (retrieved 2026-12-08)
            "expected_data_bbox": [53.681182, 7.353038, 53.849428, 7.737772],
            "expected_tbox": ["2017-03-31", "2017-03-31"],  # Survey date
            "distribution_urls": [
                "https://download.bgr.de/bgr/aerogeophysik/149Langeoog2HEM/geotiff/149Langeoog2HEM.zip",
                "https://download.bgr.de/bgr/aerogeophysik/149Langeoog2HEM/pdf/149Langeoog2HEM.zip",
            ],
        },
        "hk1000": {
            "doi": "10.25928/HK1000",
            "doi_url": "https://doi.org/10.25928/HK1000",
            "uuid": "3e7bf95c-eaa2-46df-8df6-cfc68729a6a1",
            "title": "Hydrogeologische Karte von Deutschland 1:1.000.000 (HK1000)",
            # Reference bbox from BGR metadata (Germany) - Retrieved 2025-01-16
            "expected_bbox": [47.0, 6.0, 55.0, 15.0],  # [S, W, N, E]
        },
        "medkam": {
            "doi": "10.25928/MEDKAM.1",
            "doi_url": "https://doi.org/10.25928/MEDKAM.1",
            "uuid": "65f58412-4a78-4808-9ef6-6b6d9182db8f",
            "title": "Mediterranean Karst Aquifer Map 1:5,000,000 (MEDKAM)",
            # Reference bbox from BGR metadata (Mediterranean region) - Retrieved 2025-01-16
            "expected_bbox": [26.0, -17.5, 51.0, 47.5],  # [S, W, N, E]
        },
    }

    @pytest.mark.network
    def test_bgr_uuid_validation(self):
        """Test that BGR UUIDs and URLs are correctly validated"""
        from geoextent.lib.content_providers.BGR import BGR

        bgr = BGR()

        for dataset_name, dataset_info in self.TEST_DATASETS.items():
            # Test UUID validation
            if "uuid" in dataset_info:
                bgr_instance = BGR()
                assert bgr_instance.validate_provider(dataset_info["uuid"]) == True

            # Test URL validation (if present)
            if "url" in dataset_info:
                bgr_instance = BGR()
                assert bgr_instance.validate_provider(dataset_info["url"]) == True

            # Test CSW URL validation (if present)
            if "csw_url" in dataset_info:
                bgr_instance = BGR()
                assert bgr_instance.validate_provider(dataset_info["csw_url"]) == True

            # Test DOI validation (if present)
            if "doi" in dataset_info:
                bgr_instance = BGR()
                assert bgr_instance.validate_provider(dataset_info["doi"]) == True

        # Test additional BGR URL formats
        valid_identifiers = [
            "d764e73b-27e4-4aaa-b187-b6141c115eb4",
            "https://geoportal.bgr.de/mapapps/resources/apps/geoportal/index.html?lang=de#/datasets/portal/d764e73b-27e4-4aaa-b187-b6141c115eb4",
            "https://resource.bgr.de/d764e73b-27e4-4aaa-b187-b6141c115eb4",
            "geoportal.bgr.de/mapapps/resources/apps/geoportal/index.html?id=d764e73b-27e4-4aaa-b187-b6141c115eb4",
        ]

        for identifier in valid_identifiers:
            bgr_instance = BGR()
            result = bgr_instance.validate_provider(identifier)
            assert result == True, f"Failed to validate: {identifier}"

        # Test invalid identifiers
        invalid_identifiers = [
            "10.5281/zenodo.820562",  # Zenodo DOI
            "10.1594/PANGAEA.734969",  # PANGAEA DOI
            "https://figshare.com/articles/123456",  # Figshare URL
            "not-a-valid-identifier",
            "",
            "https://example.com/dataset/123",
        ]

        for identifier in invalid_identifiers:
            bgr_instance = BGR()
            assert bgr_instance.validate_provider(identifier) == False

    @pytest.mark.network
    def test_bgr_csw_metadata_extraction(self):
        """Test BGR CSW metadata extraction"""
        from geoextent.lib.content_providers.BGR import BGR

        bgr = BGR()
        dataset = self.TEST_DATASETS["langeoog_hem"]

        # Validate the provider first
        assert bgr.validate_provider(dataset["uuid"]) == True

        try:
            # Test CSW GetRecordById
            xml_root = bgr._get_record_by_id(dataset["uuid"])
            assert xml_root is not None

            # Extract metadata from ISO XML
            metadata = bgr._extract_metadata_from_iso(xml_root)
            assert metadata is not None

            # Check title
            assert metadata.get("title") is not None
            assert (
                dataset["title"] in metadata["title"]
                or dataset["title_de"] in metadata["title"]
            )

            # Check bounding box
            assert metadata.get("envelope") is not None
            bbox = metadata["envelope"]
            expected_bbox = dataset["expected_bbox"]

            # Internal function returns [minlon, minlat, maxlon, maxlat];
            # expected_bbox is in public API format [minlat, minlon, maxlat, maxlon]
            assert len(bbox) == 4
            assert abs(bbox[0] - expected_bbox[1]) < tolerance  # minlon
            assert abs(bbox[1] - expected_bbox[0]) < tolerance  # minlat
            assert abs(bbox[2] - expected_bbox[3]) < tolerance  # maxlon
            assert abs(bbox[3] - expected_bbox[2]) < tolerance  # maxlat

            # Check distribution URLs
            assert metadata.get("distribution_urls") is not None
            assert len(metadata["distribution_urls"]) > 0

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    @pytest.mark.network
    def test_bgr_metadata_only_extraction(self):
        """Test BGR metadata-only extraction (no data download)"""
        dataset = self.TEST_DATASETS["langeoog_hem"]

        try:
            # Test with download_data=False to only extract metadata
            result = geoextent.from_remote(
                dataset["uuid"], bbox=True, tbox=True, download_data=False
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

                # Verify bounding box is close to expected (Langeoog island)
                assert bbox[0] == pytest.approx(expected_bbox[0], abs=0.5)
                assert bbox[1] == pytest.approx(expected_bbox[1], abs=0.5)
                assert bbox[2] == pytest.approx(expected_bbox[2], abs=0.5)
                assert bbox[3] == pytest.approx(expected_bbox[3], abs=0.5)

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    @pytest.mark.network
    def test_bgr_actual_bounding_box_verification(self):
        """Test BGR provider with actual bounding box verification"""
        dataset = self.TEST_DATASETS["langeoog_hem"]

        try:
            # Test with download_data=True to get actual geospatial data
            result = geoextent.from_remote(
                dataset["uuid"], bbox=True, tbox=True, download_data=True
            )

            assert result is not None
            assert result["format"] == "remote"

            # Check geographic coverage
            if "envelope" in result:
                bbox = result["envelope"]
                expected_bbox = dataset["expected_data_bbox"]

                # Compare against precise reference values
                assert len(bbox) == 4
                assert abs(bbox[0] - expected_bbox[0]) < tolerance
                assert abs(bbox[1] - expected_bbox[1]) < tolerance
                assert abs(bbox[2] - expected_bbox[2]) < tolerance
                assert abs(bbox[3] - expected_bbox[3]) < tolerance

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    @pytest.mark.network
    def test_bgr_multiple_identifier_formats(self):
        """Test BGR with different identifier formats"""
        dataset = self.TEST_DATASETS["langeoog_hem"]

        identifiers = [
            dataset["uuid"],
            dataset["url"],
            dataset["csw_url"],
        ]

        from geoextent.lib.content_providers.BGR import BGR

        for identifier in identifiers:
            bgr = BGR()
            try:
                is_valid = bgr.validate_provider(identifier)
                assert is_valid == True, f"Should validate: {identifier}"
                assert bgr.dataset_id == dataset["uuid"]

            except Exception as e:
                pytest.fail(f"Failed to validate {identifier}: {e}")

    @pytest.mark.network
    def test_bgr_uuid_formats(self):
        """Test various BGR UUID formats"""
        from geoextent.lib.content_providers.BGR import BGR

        bgr = BGR()

        # A bare UUID is accepted only if the BGR catalogue knows it, so that
        # UUIDs of other repositories are not claimed by BGR
        assert BGR().validate_provider("d764e73b-27e4-4aaa-b187-b6141c115eb4")

        for uuid in [
            "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
            "12345678-1234-1234-1234-123456789012",
        ]:
            assert not BGR().validate_provider(uuid), f"UUID {uuid} is not in BGR"

    def test_bgr_langeoog_dataset_geographic_bounds(self):
        """Test that Langeoog dataset coordinates are reasonable for North Sea region"""
        dataset = self.TEST_DATASETS["langeoog_hem"]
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

        # Verify this is specifically North Sea / German coast region
        assert (
            53 <= expected_bbox[0] <= 55
        ), "Southern latitude should be in North Sea region"
        assert (
            6 <= expected_bbox[1] <= 9
        ), "Western longitude should be in German coast region"
        assert (
            53 <= expected_bbox[2] <= 55
        ), "Northern latitude should be in North Sea region"
        assert (
            6 <= expected_bbox[3] <= 9
        ), "Eastern longitude should be in German coast region"


@pytest.mark.network
class TestBGRParameterCombinations:
    """Test BGR with various parameter combinations"""

    def test_bgr_bbox_only(self):
        """Test BGR extraction with only bbox enabled"""
        test_uuid = "d764e73b-27e4-4aaa-b187-b6141c115eb4"

        try:
            result = geoextent.from_remote(
                test_uuid, bbox=True, tbox=False, download_data=False
            )
            assert result is not None
            assert result["format"] == "remote"
            # tbox might still be present if temporal metadata is available
            # but we didn't explicitly request it

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    def test_bgr_tbox_only(self):
        """Test BGR extraction with only tbox enabled"""
        test_uuid = "d764e73b-27e4-4aaa-b187-b6141c115eb4"

        try:
            result = geoextent.from_remote(
                test_uuid, bbox=False, tbox=True, download_data=False
            )
            assert result is not None
            assert result["format"] == "remote"
            assert "bbox" not in result

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    def test_bgr_with_details(self):
        """Test BGR extraction with details enabled"""
        test_uuid = "d764e73b-27e4-4aaa-b187-b6141c115eb4"

        try:
            result = geoextent.from_remote(
                test_uuid, bbox=True, tbox=True, details=True, download_data=False
            )
            assert result is not None
            assert result["format"] == "remote"
            assert "details" in result
            assert isinstance(result["details"], dict)

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")


class TestBGREdgeCases:
    """Test BGR edge cases and error handling"""

    @pytest.mark.network
    def test_bgr_nonexistent_dataset(self):
        """Test BGR with nonexistent dataset"""
        nonexistent_uuid = "00000000-0000-0000-0000-000000000000"

        try:
            result = geoextent.from_remote(
                nonexistent_uuid, bbox=True, download_data=False
            )
            # Should either raise exception or return error indicator
            if result is not None:
                assert isinstance(result, dict)

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")
        except Exception:
            # Any non-network exception is the expected "not found" signal.
            pass

    def test_bgr_malformed_identifiers(self):
        """Test BGR with malformed identifiers"""
        from geoextent.lib.content_providers.BGR import BGR

        bgr = BGR()

        malformed_identifiers = [
            "not-a-uuid",
            "12345",  # Too short
            "https://other-portal.com/dataset/123",
            "",
            None,
        ]

        for identifier in malformed_identifiers:
            if identifier is not None:
                bgr_instance = BGR()
                result = bgr_instance.validate_provider(identifier)
                assert result == False, f"Should not validate: {identifier}"

    def test_bgr_url_validation_edge_cases(self):
        """Test BGR URL validation edge cases"""
        from geoextent.lib.content_providers.BGR import BGR

        # Test various URL formats
        test_cases = [
            (
                "https://geoportal.bgr.de/mapapps/resources/apps/geoportal/index.html?id=d764e73b-27e4-4aaa-b187-b6141c115eb4",
                True,
            ),
            (
                "http://geoportal.bgr.de/mapapps/resources/apps/geoportal/index.html?id=d764e73b-27e4-4aaa-b187-b6141c115eb4",
                True,
            ),
            (
                "geoportal.bgr.de/dataset/d764e73b-27e4-4aaa-b187-b6141c115eb4",
                True,
            ),
            (
                "https://resource.bgr.de/d764e73b-27e4-4aaa-b187-b6141c115eb4",
                True,
            ),
            ("https://example.com/d764e73b-27e4-4aaa-b187-b6141c115eb4", False),
            ("https://geoportal.bgr.de/other", False),  # 'other' is not a valid UUID
        ]

        for url, expected in test_cases:
            bgr = BGR()
            result = bgr.validate_provider(url)
            assert result == expected, f"URL {url} should validate as {expected}"


class TestBGRIntegration:
    """Integration tests for BGR provider"""

    @pytest.mark.network
    def test_bgr_full_workflow(self):
        """Test complete BGR workflow from validation to extraction"""
        test_uuid = "d764e73b-27e4-4aaa-b187-b6141c115eb4"

        try:
            # Step 1: Validation
            from geoextent.lib.content_providers.BGR import BGR

            bgr = BGR()
            assert bgr.validate_provider(test_uuid) == True

            # Step 2: Full extraction with metadata only
            result = geoextent.from_remote(
                test_uuid, bbox=True, tbox=True, download_data=False
            )

            # Step 3: Verify results
            assert result is not None
            assert result["format"] == "remote"

            # At minimum, we should get spatial information from BGR
            has_spatial = "envelope" in result and result["envelope"] is not None

            assert has_spatial, "Should extract spatial extent from BGR metadata"

            # Verify bbox is reasonable
            if has_spatial:
                bbox = result["envelope"]
                assert len(bbox) == 4
                assert bbox[0] <= bbox[2]  # south <= north
                assert bbox[1] <= bbox[3]  # west <= east

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    def test_bgr_provider_can_be_used(self):
        """Test that BGR provider is available in the content providers list"""
        from geoextent.lib.content_providers.BGR import BGR

        bgr = BGR()
        assert bgr is not None
        assert bgr.name == "BGR"
        assert hasattr(bgr, "validate_provider")
        assert hasattr(bgr, "download")


class TestBGRFullPortalURL:
    """Test BGR full portal URL support"""

    def test_bgr_full_portal_url_validation(self):
        """Test that BGR full portal URLs are correctly validated"""
        from geoextent.lib.content_providers.BGR import BGR

        bgr = BGR()

        # Test HYRAUM dataset with full portal URL
        full_url = "https://geoportal.bgr.de/mapapps/resources/apps/geoportal/index.html?lang=en#/datasets/portal/b73b55f1-14ec-4b7c-aa59-49b997ce7bbd"
        assert bgr.validate_provider(full_url) == True
        assert bgr.catalog_record_uuid == "b73b55f1-14ec-4b7c-aa59-49b997ce7bbd"

        # Test Langeoog dataset with full portal URL (German)
        bgr2 = BGR()
        full_url_de = "https://geoportal.bgr.de/mapapps/resources/apps/geoportal/index.html?lang=de#/datasets/portal/d764e73b-27e4-4aaa-b187-b6141c115eb4"
        assert bgr2.validate_provider(full_url_de) == True
        assert bgr2.catalog_record_uuid == "d764e73b-27e4-4aaa-b187-b6141c115eb4"

    @pytest.mark.network
    def test_bgr_full_portal_url_extraction(self):
        """Test BGR metadata extraction from full portal URL"""
        try:
            import geoextent.lib.extent as geoextent

            # Test with HYRAUM dataset (covers all of Germany)
            full_url = "https://geoportal.bgr.de/mapapps/resources/apps/geoportal/index.html?lang=en#/datasets/portal/b73b55f1-14ec-4b7c-aa59-49b997ce7bbd"
            result = geoextent.from_remote(full_url, bbox=True, download_data=False)

            assert result is not None
            assert result["format"] == "remote"
            assert "envelope" in result

            bbox = result["envelope"]
            # HYRAUM reference bbox (retrieved 2025-01-16)
            expected_bbox = [47.141752, 5.565029, 55.058629, 15.571236]
            assert abs(bbox[0] - expected_bbox[0]) < tolerance
            assert abs(bbox[1] - expected_bbox[1]) < tolerance
            assert abs(bbox[2] - expected_bbox[2]) < tolerance
            assert abs(bbox[3] - expected_bbox[3]) < tolerance

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    @pytest.mark.network
    def test_bgr_dataset_uuid_extraction(self):
        """Test that dataset UUID (file identifier) is extracted from metadata"""
        from geoextent.lib.content_providers.BGR import BGR

        bgr = BGR()
        catalog_uuid = "b73b55f1-14ec-4b7c-aa59-49b997ce7bbd"

        try:
            # Fetch metadata
            xml_root = bgr._get_record_by_id(catalog_uuid)
            metadata = bgr._extract_metadata_from_iso(xml_root)

            # Check that dataset UUID was extracted. The record's file
            # identifier is now the catalogue UUID; the former file identifier
            # 6f4e0e16-9218-4b5d-9f3f-ac6269293e37 is its MD_Identifier code
            # (checked 2026-12-08)
            assert metadata.get("dataset_uuid") is not None
            assert metadata["dataset_uuid"] == catalog_uuid

            # Check that it was also stored in the instance
            assert bgr.dataset_uuid == catalog_uuid

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")


class TestBGRDOISupport:
    """Test BGR DOI support"""

    @pytest.mark.network
    def test_bgr_doi_validation(self):
        """Test that BGR DOIs are correctly validated and resolved"""
        from geoextent.lib.content_providers.BGR import BGR

        test_dois = [
            ("10.25928/HK1000", "3e7bf95c-eaa2-46df-8df6-cfc68729a6a1"),
            ("https://doi.org/10.25928/HK1000", "3e7bf95c-eaa2-46df-8df6-cfc68729a6a1"),
            ("http://doi.org/10.25928/HK1000", "3e7bf95c-eaa2-46df-8df6-cfc68729a6a1"),
            ("10.25928/MEDKAM.1", "65f58412-4a78-4808-9ef6-6b6d9182db8f"),
            (
                "https://doi.org/10.25928/MEDKAM.1",
                "65f58412-4a78-4808-9ef6-6b6d9182db8f",
            ),
        ]

        for doi, expected_uuid in test_dois:
            bgr = BGR()
            result = bgr.validate_provider(doi)
            assert result == True, f"Failed to validate DOI: {doi}"
            assert bgr.catalog_record_uuid == expected_uuid, f"UUID mismatch for {doi}"

    def test_bgr_doi_invalid(self):
        """Test that non-BGR DOIs are rejected"""
        from geoextent.lib.content_providers.BGR import BGR

        invalid_dois = [
            "10.5281/zenodo.820562",  # Zenodo DOI
            "10.1594/PANGAEA.734969",  # PANGAEA DOI
            "10.25929/HK1000",  # Wrong BGR prefix
            "10.25928",  # Incomplete
        ]

        for doi in invalid_dois:
            bgr = BGR()
            assert bgr.validate_provider(doi) == False

    @pytest.mark.network
    def test_bgr_hk1000_doi_extraction(self):
        """Test BGR DOI extraction with HK1000 dataset (10.25928/HK1000)"""
        try:
            import geoextent.lib.extent as geoextent

            # Test with bare DOI
            doi = "10.25928/HK1000"
            result = geoextent.from_remote(doi, bbox=True, download_data=False)

            assert result is not None
            assert result["format"] == "remote"
            assert "envelope" in result

            bbox = result["envelope"]
            # HK1000 reference bbox (Germany) - Retrieved 2025-01-16
            expected_bbox = [47.0, 6.0, 55.0, 15.0]

            assert len(bbox) == 4
            assert abs(bbox[0] - expected_bbox[0]) < tolerance
            assert abs(bbox[1] - expected_bbox[1]) < tolerance
            assert abs(bbox[2] - expected_bbox[2]) < tolerance
            assert abs(bbox[3] - expected_bbox[3]) < tolerance

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    @pytest.mark.network
    def test_bgr_medkam_doi_extraction(self):
        """Test BGR DOI extraction with MEDKAM dataset (10.25928/MEDKAM.1)"""
        try:
            import geoextent.lib.extent as geoextent

            # Test with DOI URL
            doi_url = "https://doi.org/10.25928/MEDKAM.1"
            result = geoextent.from_remote(doi_url, bbox=True, download_data=False)

            assert result is not None
            assert result["format"] == "remote"
            assert "envelope" in result

            bbox = result["envelope"]
            # MEDKAM reference bbox (Mediterranean) - Retrieved 2025-01-16
            expected_bbox = [26.0, -17.5, 51.0, 47.5]

            assert len(bbox) == 4
            assert abs(bbox[0] - expected_bbox[0]) < tolerance
            assert abs(bbox[1] - expected_bbox[1]) < tolerance
            assert abs(bbox[2] - expected_bbox[2]) < tolerance
            assert abs(bbox[3] - expected_bbox[3]) < tolerance

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    @pytest.mark.network
    def test_bgr_doi_resolution_method(self):
        """Test BGR DOI resolution helper method"""
        from geoextent.lib.content_providers.BGR import BGR

        bgr = BGR()

        try:
            # Test DOI resolution
            doi = "10.25928/HK1000"
            resolved_url = bgr._resolve_doi_to_url(doi)

            assert resolved_url is not None
            assert "geoportal.bgr.de" in resolved_url
            assert "3e7bf95c-eaa2-46df-8df6-cfc68729a6a1" in resolved_url

        except NETWORK_SKIP_EXCEPTIONS as e:
            pytest.skip(f"Network error: {e}")

    @pytest.mark.network
    def test_bgr_doi_with_underscores_dots(self):
        """Test BGR DOI with special characters like underscores and dots"""
        from geoextent.lib.content_providers.BGR import BGR

        # Test DOI with underscores, dots, and version numbers
        dois_with_special_chars = [
            "10.25928/MEDKAM.1",  # Dots
            "10.25928/b2.21_sfkq-r406",  # Dots, underscores, hyphens
        ]

        for doi in dois_with_special_chars:
            bgr = BGR()
            result = bgr.validate_provider(doi)
            assert result == True, f"Failed to validate DOI with special chars: {doi}"
            assert bgr.catalog_record_uuid is not None


class TestBGRDownloadFiles:
    """Offline checks of the file download step (no network)."""

    def test_progress_callback_reaches_batch_download(self, tmp_path, monkeypatch):
        from geoextent.lib.content_providers.BGR import BGR

        provider = BGR()
        batches = []
        monkeypatch.setattr(
            provider, "_head", lambda *a, **k: (_ for _ in ()).throw(OSError())
        )
        monkeypatch.setattr(
            provider,
            "_download_files_batch",
            lambda files, folder, **kwargs: batches.append(kwargs),
        )

        def callback(*args, **kwargs):
            pass

        provider._download_files(
            ["https://example.org/data.zip"],
            str(tmp_path),
            progress_callback=callback,
        )

        assert batches and batches[0]["progress_callback"] is callback


class TestBGRPDFArchives:
    """Test BGR provider with PDF files in archives (issue #154)"""

    def test_no_headers_error_on_pdf_files(self, tmp_path, monkeypatch, caplog):
        """Test that PDF files in BGR archives don't print 'Headers Error' log lines

        This is a regression test for issue #154 where PDF files in BGR archives
        (e.g., Langeoog HEM download) would print 'ERROR: Headers Error' messages
        when GDAL tried to process them.
        """
        import logging
        import os

        # Create a test ZIP archive containing a PDF file (not actually geospatial)
        import zipfile

        zip_path = tmp_path / "test_archive.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            # Add a simple PDF file (minimal valid PDF)
            pdf_content = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>\nendobj\nxref\n0 4\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \ntrailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n193\n%%EOF\n"
            zf.writestr("test.pdf", pdf_content)
            # Add a simple CSV file with coordinates
            zf.writestr("data.csv", "Latitude,Longitude\n53.7,7.5\n53.8,7.6\n")

        # Test the raster handler's check_file_supported with the PDF
        from geoextent.lib import handle_raster

        # Capture log output
        handler = logging.getLogger("geoextent")
        old_level = handler.level
        handler.setLevel(logging.DEBUG)

        # Check that PDF handling doesn't produce "Headers Error" messages
        pdf_path = tmp_path / "test.pdf"
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extract("test.pdf", tmp_path)

        # This should not raise any errors or produce "Headers Error" messages
        result = handle_raster.check_file_supported(str(pdf_path))

        # Check that "Headers Error" is not in the log output
        # (even if GDAL's PDF driver supports the test PDF)
        log_content = "\n".join(
            record.getMessage()
            for record in caplog.records
            if record.levelno >= logging.ERROR
        )
        assert (
            "Headers Error" not in log_content
        ), "GDAL should not produce 'Headers Error' messages when checking PDF files"

        # Test vector handler as well - it should not produce "Headers Error" either
        from geoextent.lib import handle_vector

        result_vector = handle_vector.check_file_supported(str(pdf_path))
        # Vector handler should return False (PDF is not a vector format)
        # but the important check is no "Headers Error" log

        # Verify the CSV file is handled correctly
        csv_path = tmp_path / "data.csv"
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extract("data.csv", tmp_path)

        result_csv_raster = handle_raster.check_file_supported(str(csv_path))
        # CSV might be supported by vector handler, but raster should handle it
        # (depending on whether it has coordinate columns)

        # Restore log level
        handler.setLevel(old_level)
