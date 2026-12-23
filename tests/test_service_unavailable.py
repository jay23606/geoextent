"""Offline tests: an unavailable service is reported as such.

HTTP 502/503/504, refused connections and timeouts end in a
ServiceUnavailableError, also where a provider swallows the error, instead of
"check for typos" or an empty result.
"""

import argparse
import importlib
import json
from unittest import mock
from urllib.parse import urlparse

import pytest
import requests
from requests.adapters import HTTPAdapter

import geoextent.lib.extent as geoextent
from geoextent.lib.content_providers.Dataverse import Dataverse
from geoextent.lib.content_providers.ELTERDAR import ELTERDAR
from geoextent.lib.content_providers.NFDI4Earth import NFDI4Earth
from geoextent.lib.content_providers.Opara import Opara
from geoextent.lib.content_providers.providers import DoiProvider, find_provider
from geoextent.lib.exceptions import (
    AccessRefusedError,
    CloudflareBlockedError,
    DownloadSizeExceeded,
    ServiceUnavailableError,
)
from geoextent.lib.extent import _get_content_providers
from geoextent.lib.features import validate_remote_identifier

URL = "https://api.example.org/data"
OPARA_DOI = "10.25532/OPARA-581"
OPARA_UUID = "4cdf08d6-2738-4c9e-9d27-345a0647ff7c"
OPARA_HOST = "opara.zih.tu-dresden.de"
GEOMAR_URL = "https://maps.geomar.de/mapgen_ds/expeditions/SO255"
HALODB_URL = "https://halo-db.pa.op.dlr.de/dataset/745"
TRACK = {
    "type": "Feature",
    "geometry": {"type": "LineString", "coordinates": [[7.0, 54.0], [8.0, 55.0]]},
}


class _Provider(DoiProvider):
    def __init__(self):
        super().__init__()
        self.name = "Example"


def _response(request, status=200, body=None):
    r = requests.Response()
    r.status_code = status
    r.reason = {502: "Bad Gateway", 503: "Service Unavailable"}.get(status, "")
    r.url = request.url
    r.request = request
    r._content = b"" if body is None else json.dumps(body).encode()
    r.headers["Content-Type"] = "application/json"
    return r


@pytest.fixture
def serve(monkeypatch):
    """Answer every HTTP request with ``handler(request)``; returns the URLs."""

    def install(handler):
        urls = []

        def send(self, request, **kwargs):
            urls.append(request.url)
            answer = handler(request)
            if isinstance(answer, Exception):
                answer.request = request
                raise answer
            if isinstance(answer, requests.Response):
                return answer
            status, body = answer if isinstance(answer, tuple) else (answer, None)
            return _response(request, status, body)

        monkeypatch.setattr(HTTPAdapter, "send", send)
        return urls

    return install


# --- classification of a single request --------------------------------------


@pytest.mark.parametrize("status", [502, 503, 504])
def test_gateway_and_maintenance_errors_are_outages(serve, status):
    serve(lambda request: status)
    with pytest.raises(ServiceUnavailableError) as exc:
        _Provider()._request(URL)
    assert exc.value.status_code == status
    assert exc.value.provider == "Example"
    assert exc.value.url == URL
    assert "api.example.org is unavailable" in str(exc.value)
    assert f"HTTP {status}" in str(exc.value)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 500])
def test_other_http_errors_stay_http_errors(serve, status):
    serve(lambda request: status)
    with pytest.raises(requests.HTTPError):
        _Provider()._request(URL)


@pytest.mark.parametrize(
    "error,reason",
    [
        (requests.ConnectionError("refused"), "connection failed"),
        (requests.ConnectTimeout("slow"), "request timed out"),
        (requests.ReadTimeout("slow"), "request timed out"),
        # what requests raises once the retries of a read timeout are used up
        (requests.ConnectionError("Read timed out."), "request timed out"),
    ],
)
def test_unreachable_hosts_are_outages(serve, error, reason):
    serve(lambda request: error)
    with pytest.raises(ServiceUnavailableError, match=reason) as exc:
        _Provider()._request(URL)
    assert exc.value.status_code is None
    assert exc.value.__cause__ is error


def test_certificate_problem_is_not_an_outage(serve):
    serve(lambda request: requests.exceptions.SSLError("certificate expired"))
    with pytest.raises(requests.exceptions.SSLError):
        _Provider()._request(URL)


def test_error_type_fits_existing_handlers():
    """Code that handles unreachable hosts also handles this; 404 handling not."""
    assert issubclass(ServiceUnavailableError, requests.ConnectionError)
    assert not issubclass(ServiceUnavailableError, requests.HTTPError)


def test_message_names_the_host_a_redirect_led_to(serve):
    def handler(request):
        if "doi.org" in request.url:
            r = _response(request, 302)
            r.headers["Location"] = f"https://{OPARA_HOST}/items/x"
            return r
        return 503

    serve(handler)
    with pytest.raises(ServiceUnavailableError, match=f"{OPARA_HOST} is unavail"):
        _Provider()._request("https://doi.org/10.1234/x")


def test_head_answers_are_returned_unchanged(serve):
    """Providers probe sizes with HEAD and cope with any status."""
    serve(lambda request: 503)
    assert _Provider()._head(URL).status_code == 503


# --- provider lookup ----------------------------------------------------------


@pytest.mark.parametrize(
    "reference",
    [
        OPARA_DOI,
        f"https://doi.org/{OPARA_DOI}",
        f"https://{OPARA_HOST}/handle/123456789/821",
        OPARA_UUID,
    ],
)
def test_lookup_reports_the_outage(serve, reference):
    serve(lambda request: 503 if OPARA_HOST in request.url else 404)
    with pytest.raises(ServiceUnavailableError) as exc:
        find_provider(reference, _get_content_providers())
    assert reference in str(exc.value)
    assert f"{OPARA_HOST} is unavailable (HTTP 503" in str(exc.value)


def test_lookup_reports_an_outage_of_a_csw_catalogue(serve):
    """MDI-DE is queried through OWSLib, not through the provider's session."""
    host = "mdi-de-dienste.org"
    serve(lambda request: 503 if host in request.url else 404)
    with pytest.raises(ServiceUnavailableError, match=host):
        find_provider(OPARA_UUID, _get_content_providers())


def test_unknown_identifier_is_still_not_an_outage(serve):
    serve(lambda request: 404)
    assert find_provider(OPARA_DOI, _get_content_providers()) is None


def test_opara_validation_raises_the_outage(serve):
    serve(lambda request: 503)
    with pytest.raises(ServiceUnavailableError):
        Opara().validate_provider(OPARA_DOI)


def test_feature_check_reports_the_outage(serve):
    serve(lambda request: 503 if OPARA_HOST in request.url else 404)
    result = validate_remote_identifier(OPARA_DOI)
    assert result["valid"] is False
    assert result["provider"] is None
    assert f"{OPARA_HOST} is unavailable" in result["message"]


@pytest.mark.parametrize("provider_class", [ELTERDAR, NFDI4Earth])
def test_unavailable_reference_is_not_followed(serve, tmp_path, provider_class):
    """The record's own metadata is still used, as for any failed follow."""
    serve(lambda request: 503 if OPARA_HOST in request.url else 404)
    provider = provider_class()
    assert provider._try_follow_reference(OPARA_DOI, str(tmp_path), {}) is None


# --- extraction ---------------------------------------------------------------


def _extract(reference, **kwargs):
    return geoextent.from_remote(
        reference, bbox=True, tbox=True, show_progress=False, **kwargs
    )


def test_from_remote_reports_the_outage(serve):
    serve(lambda request: 503 if OPARA_HOST in request.url else 404)
    with pytest.raises(ServiceUnavailableError, match=f"{OPARA_HOST} is unavailable"):
        _extract(OPARA_DOI)


@pytest.mark.parametrize("metadata_first", [False, True])
def test_outage_is_not_an_empty_result(serve, metadata_first):
    serve(lambda request: 502)
    with pytest.raises(ServiceUnavailableError, match="maps.geomar.de"):
        _extract(GEOMAR_URL, metadata_first=metadata_first)


def test_partial_outage_keeps_the_extent_that_was_found(serve):
    serve(lambda request: (200, TRACK) if "trackPostGis" in request.url else 503)
    result = _extract(GEOMAR_URL)
    assert result["envelope"] == pytest.approx([54.0, 7.0, 55.0, 8.0])


@pytest.mark.parametrize("url", [GEOMAR_URL, HALODB_URL])
def test_host_that_does_not_answer_is_asked_only_once(serve, url):
    """Each further request would wait for its timeouts, minutes in total."""
    urls = serve(lambda request: requests.ReadTimeout("timed out"))
    with pytest.raises(ServiceUnavailableError, match=urlparse(url).hostname):
        _extract(url)
    assert len(urls) == 1


def test_halodb_url_is_not_probed_as_ckan(serve):
    urls = serve(lambda request: 404)
    assert find_provider(HALODB_URL, _get_content_providers()).name == "HALO DB"
    assert urls == []


def test_halodb_reads_the_dates_from_the_page_if_the_search_is_down(serve):
    """An answer, even HTTP 503, shows that other requests can work."""
    page = requests.Response()
    page.status_code = 200
    page._content = (
        b'<div><p style="font-weight:bold">Time period</p>'
        b'<div class="ltab">Begin</div><div class="rtab">2010-10-19*</div>'
        b'<div class="ltab">End</div><div class="rtab">2010-11-02*</div></div>'
    )
    serve(lambda request: 503 if "/search" in request.url else page)
    assert _extract(HALODB_URL)["tbox"] == ["2010-10-19", "2010-11-02"]


def test_service_without_extent_is_an_empty_result(serve):
    serve(lambda request: (200, {}))
    assert "envelope" not in _extract(GEOMAR_URL)


def test_outage_that_a_repeated_request_overcame_is_forgotten(serve):
    answers = iter([503])
    serve(lambda request: next(answers, (200, {})))
    provider = _Provider()
    with pytest.raises(ServiceUnavailableError):
        provider._request(URL)
    assert provider.outage is not None
    provider._request(URL)
    assert provider.outage is None


def test_reworded_provider_errors_keep_the_outage(serve):
    """Figshare turns any metadata error into "does not exist"."""
    serve(lambda request: 503)
    with pytest.raises(ServiceUnavailableError, match="figshare.com is unavailable"):
        _extract("https://figshare.com/articles/dataset/x/12345678")


@pytest.mark.parametrize(
    "module,reference,method",
    [
        ("BGR", None, "_get_record_by_id"),
        ("CKAN", "https://open.canada.ca/data/en/dataset/abc", "_get_metadata"),
        (
            "Dataverse",
            "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/X",
            "_get_dataset_metadata",
        ),
        ("Dryad", "https://datadryad.org/dataset/doi:10.5061/dryad.x", "_get_metadata"),
        ("Figshare", "https://figshare.com/articles/dataset/x/123", "_get_metadata"),
        ("FourTU", None, "_get_metadata"),
        ("InvenioRDM", None, "_get_metadata"),
        ("MendeleyData", None, "_get_metadata"),
        ("OSF", None, "_get_metadata_via_api"),
        ("OSF", None, "_get_file_metadata_via_api"),
    ],
)
def test_providers_do_not_reword_an_outage(serve, module, reference, method):
    """Also without from_remote, which would recover the reworded error."""
    serve(lambda request: 503)
    providers = importlib.import_module("geoextent.lib.content_providers")
    provider = getattr(getattr(providers, module), module)()
    if reference:
        assert provider.validate_provider(reference)
    else:
        provider.reference = "https://example.org/x"
        provider.record_id = provider.project_id = "abcde"
        provider.host = {"api": "https://example.org/api/"}
    args = ("abc",) if module == "BGR" else ()
    with pytest.raises(ServiceUnavailableError):
        getattr(provider, method)(*args)


@pytest.mark.parametrize(
    "answer",
    [
        DownloadSizeExceeded(2000, 1000, "Example"),
        AccessRefusedError(URL, "Example", 403),
        CloudflareBlockedError(URL, "Example", 403),
    ],
    ids=lambda e: type(e).__name__,
)
def test_definite_answer_after_an_outage_is_kept(answer):
    """E.g. the size check of a fallback, which makes the CLI ask the user."""

    def process(**kwargs):
        try:
            raise ServiceUnavailableError(URL, "Example", "HTTP 503")
        except ServiceUnavailableError:
            raise answer

    with pytest.raises(type(answer)):
        geoextent._report_outage(process)(repository=_Provider())


def test_bulk_extraction_reports_the_outage_per_resource(serve):
    serve(lambda request: 502)
    result = _extract([GEOMAR_URL])
    assert "is unavailable" in result["details"][GEOMAR_URL]["error"]


@pytest.mark.parametrize("answer", [503, requests.ConnectTimeout("slow")])
def test_dataverse_does_not_ask_harvard_about_an_unavailable_host(serve, answer):
    landing = "https://data.fdz.ioer.de/citation?persistentId=doi:10.71830/VDMUWW"

    def handler(request):
        if "doi.org" in request.url:
            r = _response(request, 302)
            r.headers["Location"] = landing
            return r
        return answer

    urls = serve(handler)
    with pytest.raises(ServiceUnavailableError, match="data.fdz.ioer.de"):
        _extract("10.71830/VDMUWW")
    assert not [u for u in urls if "harvard" in u]


# --- command line -------------------------------------------------------------


def _cli_accepts(candidate):
    from geoextent.__main__ import get_arg_parser

    return get_arg_parser().parse_args(["-b", candidate]).files


def test_cli_accepts_an_identifier_it_cannot_look_up(serve):
    """The extraction then reports the outage, not "not a valid file"."""
    serve(lambda request: 503 if OPARA_HOST in request.url else 404)
    assert _cli_accepts(OPARA_UUID) == [OPARA_UUID]


def test_cli_still_rejects_an_unknown_identifier(serve):
    serve(lambda request: 404)
    with pytest.raises(argparse.ArgumentTypeError, match="not a valid"):
        _cli_accepts(OPARA_UUID)
