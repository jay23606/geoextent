"""Offline tests: GFZ DOI matching and extents from DataCite metadata (#153).

DataCite answers are real records (see tests/testdata/data-sources.md); the
landing pages are reduced to the page state that the provider reads.
"""

import io
import json
import tempfile
from urllib.parse import unquote

import pytest
import requests

import geoextent.lib.extent as geoextent
from geoextent.lib.content_providers import providers
from geoextent.lib.content_providers.GFZ import GFZ
from geoextent.lib.content_providers.providers import find_provider
from geoextent.lib.exceptions import NoDownloadsError, ServiceUnavailableError
from geoextent.lib.extent import _get_content_providers
from help_functions_test import datacite_records

_RECORDS = datacite_records()
_DATACITE = "https://api.datacite.org/dois/"
_DATA_URL = "https://datapub.gfz.de/download/data.geojson"

BOX_AND_DATES = "10.5880/fidgeo.2025.110"
BOX_ONLY = "10.5880/gfz.2.1.2020.001"
DATES_ONLY = "10.5880/gipp.201305.1"


def _response(url, status=200, text="", content_type="text/html"):
    r = requests.Response()
    r.status_code = status
    r.url = url
    r.raw = io.BytesIO(text.encode("utf-8"))
    r.headers["content-type"] = content_type
    r.headers["content-length"] = str(len(text.encode("utf-8")))
    return r


def _landing_page(ftp_url=None, downloads_unavailable=False):
    state = {
        "props": {
            "landingPage": {
                "ftp_url": ftp_url,
                "downloads_unavailable": downloads_unavailable,
            }
        }
    }
    return f'<script data-page="app">{json.dumps(state)}</script>'


@pytest.fixture
def web(monkeypatch):
    """Answer requests from memory; returns the settings and the URLs asked."""

    class Web:
        urls = []  # of all requests, in order
        datacite_status = 200
        landing = _landing_page(downloads_unavailable=True)
        data = ""
        landing_urls = {}  # DOI -> landing URL other than that of the record

        def count(self, start):
            return sum(url.startswith(start) for url in self.urls)

    web = Web()

    def send(session, method, url, max_wait=None, **kwargs):
        web.urls.append(url)
        if url.startswith(_DATACITE):
            doi = unquote(url[len(_DATACITE) :]).lower()
            if web.datacite_status != 200 or doi not in _RECORDS:
                return _response(url, web.datacite_status if doi in _RECORDS else 404)
            return _response(url, text=json.dumps(_RECORDS[doi]))
        if url.startswith("https://doi.org/"):
            doi = url[len("https://doi.org/") :].lower()
            if doi in web.landing_urls:
                return _response(web.landing_urls[doi])
            if doi in _RECORDS:
                landing_url = _RECORDS[doi]["data"]["attributes"]["url"]
                return _response(landing_url, text=web.landing)
            return _response(url, 404)
        if url == _DATA_URL:
            return _response(url, text=web.data, content_type="application/json")
        if url.startswith("https://dataservices.gfz.de/10.5880/"):
            return _response(url, text=web.landing)
        return _response(url, 404)

    monkeypatch.setattr(providers, "send_with_rate_limit", send)
    return web


# --- Matching ---------------------------------------------------------------


@pytest.mark.parametrize(
    "reference",
    [
        BOX_AND_DATES,
        f"https://doi.org/{BOX_AND_DATES}",
        "doi:10.5880/icgem.2026.005",
        "10.5880/gipp.201924.1",
        "10.5880/digis.2026.004",
        "10.5880/GFZ.ajph.2026.001",
    ],
)
def test_doi_with_gfz_landing_page_is_resolved_once(web, reference):
    provider = find_provider(reference, _get_content_providers())
    assert isinstance(provider, GFZ)
    assert provider.doi == reference[reference.index("10.5880") :]
    assert web.count("https://doi.org/") == 1


@pytest.mark.parametrize(
    "reference",
    [
        "10.5880/GFZ.4.8.2023.004",
        "10.5880/gfz.4.8.2023.004",
        "10.5880/Gfz.4.8.2023.004",
    ],
)
def test_known_doi_form_needs_no_request(web, reference):
    provider = find_provider(reference, _get_content_providers())
    assert isinstance(provider, GFZ)
    assert provider.doi == "10.5880/GFZ.4.8.2023.004"
    assert web.urls == []


def test_landing_page_url_needs_no_request(web):
    provider = GFZ()
    url = _RECORDS[BOX_AND_DATES]["data"]["attributes"]["url"]
    assert provider.validate_provider(url)
    assert provider.doi == BOX_AND_DATES
    assert web.urls == []


def test_doi_that_leads_to_another_site_is_rejected(web):
    """A real 10.5880 DOI of the CRC 1211 database (uni-koeln.de)."""
    assert not GFZ().validate_provider("10.5880/crc1211db.9")
    assert find_provider("10.5880/crc1211db.9", _get_content_providers()) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/dataservices.gfz.de/10.5880/x",
        "https://dataservices.gfz.de.example.org/10.5880/x",
    ],
)
def test_constructed_look_alike_landing_pages_are_rejected(web, url):
    web.landing_urls = {"10.5880/x": url}
    assert not GFZ().validate_provider("10.5880/x")
    assert not GFZ().validate_provider(url)


def test_constructed_doi_that_leads_to_another_provider_reaches_it(web):
    web.landing_urls = {"10.5880/x": "https://zenodo.org/records/820562"}
    provider = find_provider("10.5880/x", _get_content_providers())
    assert provider.name == "Zenodo"


def test_other_dois_are_not_resolved_by_gfz(web):
    assert not GFZ().validate_provider("10.5281/zenodo.820562")
    assert web.urls == []


def test_doi_resolver_down_is_reported(web, monkeypatch):
    def down(session, method, url, max_wait=None, **kwargs):
        return _response(url, 503)

    monkeypatch.setattr(providers, "send_with_rate_limit", down)
    with pytest.raises(ServiceUnavailableError, match="doi.org"):
        find_provider(BOX_AND_DATES, _get_content_providers())


# --- Metadata-only extraction -----------------------------------------------


def _extract(doi, bbox=True, tbox=True, **kwargs):
    return geoextent.from_remote(
        doi, bbox=bbox, tbox=tbox, show_progress=False, **kwargs
    )


def test_gfz_supports_metadata_extraction():
    assert GFZ().supports_metadata_extraction is True


def test_metadata_only_extraction(web):
    result = _extract(BOX_AND_DATES, download_data=False)
    # Output order is latitude, longitude
    assert result["envelope"] == pytest.approx([-36.8865, -71.3984, -36.8573, -71.3666])
    assert result["tbox"] == ["2016-07-18", "2024-03-23"]
    assert web.count(_DATACITE) == 1
    assert web.count("https://datapub") == 0


def test_metadata_only_extraction_legacy_order(web):
    result = _extract(BOX_AND_DATES, download_data=False, legacy=True)
    assert result["envelope"] == pytest.approx([-71.3984, -36.8865, -71.3666, -36.8573])


def test_landing_page_url_metadata_only(web):
    url = _RECORDS[BOX_AND_DATES]["data"]["attributes"]["url"]
    result = _extract(url, download_data=False)
    assert result["envelope"] == pytest.approx([-36.8865, -71.3984, -36.8573, -71.3666])


def test_several_locations_are_merged(web):
    result = _extract("10.5880/digis.2026.004", download_data=False)
    assert result["envelope"] == pytest.approx(
        [52.997376, -100.057834, 53.078467, -99.751768]
    )
    assert "tbox" not in result


def test_open_ended_coverage(web):
    result = _extract("10.5880/icgem.2026.005", download_data=False)
    assert result["tbox"] == ["2018-06-01", None]


def test_box_across_the_antimeridian_spans_all_longitudes(web):
    result = _extract("10.5880/digis.2024.001", download_data=False)
    assert result["envelope"] == pytest.approx([-37.3702, -180, -14.8386, 180])


def test_dates_without_coordinates_give_a_time_range(web):
    result = _extract(DATES_ONLY, download_data=False)
    assert result["tbox"] == ["2013-03-01", "2014-11-30"]
    assert not result.get("envelope")


def test_convex_hull_of_a_polygon(web):
    result = _extract("10.5880/gipp.201924.1", download_data=False, convex_hull=True)
    assert result["convex_hull"] is True


@pytest.mark.parametrize("doi", ["10.5880/gfz.ajph.2026.001", "10.5880/GFZ.0.0.0.0"])
def test_record_without_extent_or_unknown_to_datacite(web, caplog, doi):
    result = _extract(doi, download_data=False)
    assert not result.get("envelope")
    assert not result.get("tbox")
    assert "DataCite" in caplog.text


def test_datacite_down(web):
    web.datacite_status = 503
    with pytest.raises(ServiceUnavailableError, match="api.datacite.org"):
        _extract(BOX_AND_DATES, download_data=False)


# --- Metadata next to data files --------------------------------------------

# Constructed data file
_DATA = json.dumps(
    {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [10.0, 50.0]},
        "properties": {},
    }
)


@pytest.fixture
def web_with_data(web):
    web.landing = _landing_page(_DATA_URL)
    web.data = _DATA
    return web


def test_data_files_come_first(web_with_data):
    result = _extract(BOX_AND_DATES, tbox=False)
    assert result["envelope"] == pytest.approx([50, 10, 50, 10])
    assert web_with_data.count(_DATACITE) == 0


def test_missing_time_range_comes_from_datacite(web_with_data):
    result = _extract(BOX_AND_DATES)
    assert result["envelope"] == pytest.approx([50, 10, 50, 10])
    assert result["tbox"] == ["2016-07-18", "2024-03-23"]


@pytest.mark.parametrize("status", [403, 429, 500, 503])
def test_datacite_error_keeps_the_extent_of_the_files(web_with_data, status):
    web_with_data.datacite_status = status
    result = _extract(BOX_AND_DATES)
    assert result["envelope"] == pytest.approx([50, 10, 50, 10])
    assert not result.get("tbox")


@pytest.mark.parametrize("status", [403, 500])
def test_datacite_error_is_reported_without_another_extent(web, status):
    web.datacite_status = status
    with pytest.raises(requests.HTTPError):
        _extract(BOX_AND_DATES)


def test_metadata_first_needs_no_download(web_with_data):
    result = _extract(BOX_AND_DATES, metadata_first=True)
    assert result["extraction_method"] == "metadata"
    assert result["envelope"] == pytest.approx([-36.8865, -71.3984, -36.8573, -71.3666])
    assert web_with_data.count("https://datapub") == 0


@pytest.mark.parametrize(
    "landing", [_landing_page(downloads_unavailable=True), _landing_page()]
)
def test_record_without_downloads_falls_back_to_datacite(web, landing):
    web.landing = landing
    result = _extract(BOX_AND_DATES)
    assert result["extraction_method"] == "metadata_fallback"
    assert result["tbox"] == ["2016-07-18", "2024-03-23"]


def test_landing_page_is_requested_only_once_more_for_the_download(web):
    _extract(BOX_AND_DATES)
    assert web.count("https://doi.org/") == 1


def test_unreadable_landing_page_is_an_error_without_fallback(web):
    """Constructed: a page without the state JSON, e.g. after a site change."""
    web.landing = "<html></html>"
    with pytest.raises(Exception, match="Could not find download URL"):
        _extract(BOX_AND_DATES)
    assert web.count(_DATACITE) == 0


def test_record_without_downloads_fails_if_the_fallback_is_off(web):
    with pytest.raises(Exception, match="no downloads"):
        _extract(BOX_AND_DATES, metadata_fallback=False)


@pytest.mark.parametrize("keep_files", [False, True])
def test_metadata_first_keeps_a_partial_result_without_downloads(
    web, monkeypatch, tmp_path, keep_files
):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    result = _extract(BOX_ONLY, metadata_first=True, keep_files=keep_files)
    assert result["envelope"] == pytest.approx([14.7343, -91.5719, 14.747, -91.5631])
    assert not result.get("tbox")
    assert result["extraction_method"] == "metadata_fallback"


def test_metadata_first_keeps_a_partial_result_if_files_have_no_extent(web_with_data):
    web_with_data.data = '{"no": "extent"}'
    result = _extract(BOX_ONLY, metadata_first=True)
    assert result["envelope"] == pytest.approx([14.7343, -91.5719, 14.747, -91.5631])
    assert result["extraction_method"] == "metadata_fallback"


def test_metadata_first_prefers_the_files_to_a_partial_result(web_with_data):
    result = _extract(BOX_ONLY, metadata_first=True)
    assert result["envelope"] == pytest.approx([50, 10, 50, 10])
    assert result["extraction_method"] == "download"


def test_metadata_first_reports_an_outage_without_downloads(web):
    web.datacite_status = 503
    with pytest.raises(ServiceUnavailableError, match="api.datacite.org"):
        _extract(BOX_AND_DATES, metadata_first=True)


def test_metadata_first_without_any_extent_or_downloads_fails(web):
    with pytest.raises(Exception, match="no downloads"):
        _extract("10.5880/gfz.ajph.2026.001", metadata_first=True)


def test_old_site_url_gives_the_clear_error_without_download_too(web):
    url = "https://dataservices.gfz-potsdam.de/panmetaworks/showshort.php?id=escidoc:1"
    with pytest.raises(Exception, match="DOI"):
        _extract(url, download_data=False)
    assert web.urls == []


def test_no_downloads_error_is_a_value_error():
    assert issubclass(NoDownloadsError, ValueError)
