"""Shared test configuration: the core and network test suites.

Tests that need the internet carry an explicit ``network`` marker (on the
test, its class, or the module via ``pytestmark``). Every other test is a
``core`` test: it runs by default and must work offline. The ``no_network``
fixture below enforces that by refusing outgoing connections in core tests,
so a core test that starts to need the internet fails instead of silently
depending on it.

``large_download`` tests are always also ``network`` tests. One test per
provider is additionally marked ``provider_sample`` for CI smoke tests.

Usage:
    pytest                                     # core suite (default)
    pytest -m network                          # network tests
    pytest -m provider_sample                  # one network test per provider
    pytest -m "network and not large_download" # network tests without big downloads
    pytest -m ""                               # everything
"""

import socket

import pytest
import requests

# Exceptions that indicate a network/connectivity issue (not a code bug).
# Use this in tests to skip on transient network failures without hiding real errors.
# NOTE: requests.HTTPError (e.g., 404, 403) is intentionally NOT included here
# because it represents an expected HTTP response, not a network failure.
# HTTPError is a subclass of OSError, so it must be handled explicitly before
# catching OSError to prevent HTTP errors from being treated as transient failures.
NETWORK_SKIP_EXCEPTIONS = (
    # Network/connection failures (transient)
    ConnectionError,
    TimeoutError,
    # requests exceptions that indicate network issues (not HTTP errors)
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    # OSError is included but HTTPError must be checked first in test code
    # because HTTPError is a subclass of OSError
)

# One representative real-network test per provider for smoke-testing.
# Mostly metadata-only tests. Providers without metadata-only extraction make no
# request in that mode, so their sample is a small download test instead.
_PROVIDER_SAMPLE_TESTS = {
    "test_zenodo_metadata_only_extraction",
    "test_pangaea_repository_extraction_oceanography_dataset",
    "test_osf_metadata_extraction",
    "test_real_dataset_metadata_extraction",
    "test_gfz_bbox_only",
    "test_pensoft_coordinate_extraction",
    "test_ojs_metadata_only_extraction_tib_demo",
    "test_opara_metadata_retrieval",
    "test_senckenberg_metadata_retrieval",
    "test_figshare_metadata_only_extraction",
    "test_dryad_bbox_only",
    "test_bgr_metadata_only_extraction",
    "test_mendeley_data_metadata_only_extraction",
    "test_ioer_data_geotiff_extraction",
    "test_heidata_geotiff_extraction",
    "test_edmond_csv_extraction",
    "test_wikidata_metadata_only_extraction",
    "test_fourtu_metadata_only_extraction",
    "test_radar_actual_bbox_extraction",
    "test_adc_metadata_only_extraction",
    "test_dataone_metadata_only_extraction",
    "test_inveniordm_metadata_only_extraction",
    "test_gkhub_package_metadata_fallback",
    "test_deimssdr_site_zobelboden_austria",
    "test_elterdar_native_dataset_doi",
    "test_baw_metadata_only_extraction",
    "test_mdide_metadata_only_extraction",
    "test_gdide_metadata_only_extraction",
    "test_b2share_tainan_extraction",
    "test_halodb_metadata_only_extraction",
    "test_geomar_maps_metadata_only_extraction",
    "test_osis_metadata_only_extraction",
    "test_gbif_metadata_only_extraction",
    "test_seanoe_metadata_only_extraction",
    "test_gsw_metadata_only_extraction",
    "test_ukceh_metadata_only_extraction",
    "test_ckan_metadata_only_extraction",
    "test_stac_metadata_only_extraction",
    "test_nfdi4earth_metadata_only_extraction",
    "test_github_metadata_only_extraction",
    "test_gitlab_metadata_only_extraction",
    "test_forgejo_metadata_only_extraction",
    "test_swh_metadata_only_extraction",
    "test_zenodo_laz_utm32n_asiago",
    "test_remote_raster_metadata_only_extraction",
}


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """Mark tests as core or network before ``-m`` selection runs."""
    for item in items:
        if item.get_closest_marker("large_download"):
            item.add_marker(pytest.mark.network)
        if item.get_closest_marker("network"):
            if item.originalname in _PROVIDER_SAMPLE_TESTS:
                item.add_marker(pytest.mark.provider_sample)
        else:
            item.add_marker(pytest.mark.core)


def _is_local(host):
    """Return True for loopback hosts and Unix socket paths."""
    if not isinstance(host, str):
        return False
    return host in ("localhost", "::1") or host.startswith(("127.", "/"))


@pytest.fixture(autouse=True)
def no_network(request, monkeypatch):
    """Refuse outgoing connections in core tests (not in subprocesses)."""
    if request.node.get_closest_marker("network"):
        return

    connect = socket.socket.connect
    getaddrinfo = socket.getaddrinfo

    def _refuse(host):
        raise OSError(
            f"core test tried to reach {host!r}; mock the request or mark the "
            "test with @pytest.mark.network"
        )

    def guarded_connect(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if not _is_local(host):
            _refuse(host)
        return connect(sock, address)

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host is not None and not _is_local(str(host)):
            _refuse(host)
        return getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
