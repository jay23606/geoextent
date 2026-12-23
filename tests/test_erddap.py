"""Offline tests for the generic ERDDAP provider (issue #147).

``testdata/erddap/allDatasets_*.csv`` hold rows of the ``allDatasets`` tables
of erddap.emso.eu and erddap.ifremer.fr as served on 2026-12-23 (a selection,
unchanged). The network test is in ``test_api_erddap.py``.
"""

import csv
import io
import logging
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

import pytest
import requests
from requests.adapters import HTTPAdapter

import geoextent.lib.extent as geoextent
from geoextent.lib.content_providers.ERDDAP import ERDDAP, _boxes
from geoextent.lib.content_providers.providers import RateLimitError, find_provider
from geoextent.lib.exceptions import ServiceUnavailableError
from geoextent.lib.extent import _get_content_providers

_TESTDATA = Path(__file__).parent / "testdata" / "erddap"
_EMSO = "https://erddap.emso.eu/erddap"
_IFREMER = "https://erddap.ifremer.fr/erddap"
_UNKNOWN = "https://data.example.org/erddap"
_AZORES = "EMSO-AZORES_SBE53_East_2016_2017"
_LISTINGS = {
    "erddap.emso.eu": "allDatasets_emso.csv",
    "erddap.ifremer.fr": "allDatasets_ifremer.csv",
    "data.example.org": "allDatasets_emso.csv",
}


def _response(request, status, text):
    r = requests.Response()
    r.status_code = status
    r.url = request.url
    r.request = request
    r.headers["Content-Type"] = "text/csv;charset=ISO-8859-1"
    r.encoding = "ISO-8859-1"
    r._content = text.encode("ISO-8859-1")
    return r


def _erddap(request):
    """Answer like an ERDDAP server: the version and one-dataset queries."""
    url = urlparse(request.url)
    if url.path == "/erddap/version":
        return _response(request, 200, "ERDDAP_version=2.29\n")
    assert url.path == "/erddap/tabledap/allDatasets.csv", request.url
    columns, _, constraint = url.query.partition("&")
    columns = columns.split(",")
    dataset_id = dict(parse_qsl(constraint))["datasetID"].strip('"')

    with open(_TESTDATA / _LISTINGS[url.hostname], encoding="ascii") as f:
        header, units, *rows = csv.reader(f)
    selected = [row for row in rows if row[0] == dataset_id]
    if not selected:
        return _response(
            request,
            404,
            'Error {\n    code=404;\n    message="Not Found: Your query produced '
            'no matching results. (nRows = 0)";\n}\n',
        )
    out = io.StringIO()
    writer = csv.writer(out)
    for row in (header, units, *selected):
        writer.writerow([row[header.index(c)] for c in columns])
    return _response(request, 200, out.getvalue())


@pytest.fixture
def serve(monkeypatch):
    """Answer every HTTP request with ``handler(request)``; returns the URLs."""

    def install(handler=_erddap):
        urls = []

        def send(self, request, **kwargs):
            urls.append(request.url)
            answer = handler(request)
            if isinstance(answer, Exception):
                answer.request = request
                raise answer
            return answer

        monkeypatch.setattr(HTTPAdapter, "send", send)
        return urls

    return install


@pytest.fixture
def log(caplog):
    # Set the level explicitly: CLI tests in the same worker may leave the
    # geoextent logger at CRITICAL
    with caplog.at_level(logging.WARNING, logger="geoextent"):
        yield caplog


def _extract(url, **kwargs):
    return geoextent.from_remote(
        url, bbox=True, tbox=True, show_progress=False, **kwargs
    )


# --- identifiers --------------------------------------------------------------


@pytest.mark.parametrize(
    "url,dataset_id",
    [
        (f"{_EMSO}/tabledap/{_AZORES}.html", _AZORES),
        (f"{_EMSO}/tabledap/{_AZORES}", _AZORES),
        (f"{_EMSO}/tabledap/{_AZORES}/", _AZORES),
        (f"{_EMSO}/tabledap/{_AZORES}.csv?time,TEMP&time>=2017-01-01", _AZORES),
        (f"{_EMSO}/tabledap/{_AZORES}.html#top", _AZORES),
        (f" {_EMSO}/tabledap/{_AZORES}.html ", _AZORES),
        (f"{_IFREMER}/griddap/OACP-Argo-Global.nc", "OACP-Argo-Global"),
        (f"{_IFREMER}/griddap/ANDRO.nc4Header?u[0][0]", "ANDRO"),
        ("http://ERDDAP.ccmar.ualg.pt/erddap/tabledap/abc_1.graph", "abc_1"),
        (f"{_EMSO}/tabledap/old.id.html", "old.id"),
    ],
)
def test_dataset_urls_of_known_hosts_need_no_request(serve, url, dataset_id):
    urls = serve()
    provider = ERDDAP()
    assert provider.validate_provider(url)
    assert provider.dataset_id == dataset_id
    assert urls == []


@pytest.mark.parametrize(
    "reference",
    [
        _AZORES,
        "10.17882/42182",
        f"{_EMSO}/",
        f"{_EMSO}/index.html",
        f"{_EMSO}/info/{_AZORES}/index.html",
        f"{_EMSO}/tabledap/",
        f"{_EMSO}/tabledap/index.html",
        f"{_EMSO}/griddap/documentation.html",
        f"{_EMSO}/files/{_AZORES}/",
        f"{_EMSO}/tabledap/{_AZORES}/more",
        f'{_EMSO}/tabledap/a"b.html',
        f"{_EMSO}/tabledap/a%22b.html",
        "https://data.example.org/tabledap/abc.html",
        "https://data.example.org/dataset/abc",
        "https://data.example.org/?next=/erddap/tabledap/abc.html",
        "ftp://erddap.emso.eu/erddap/tabledap/abc.html",
        "",
        None,
    ],
)
def test_other_references_are_rejected_without_a_request(serve, reference):
    urls = serve()
    assert not ERDDAP().validate_provider(reference)
    assert urls == []


def test_unknown_host_is_probed_once(serve):
    urls = serve()
    provider = ERDDAP()
    assert provider.validate_provider(f"{_UNKNOWN}/tabledap/{_AZORES}.html")
    assert urls == [f"{_UNKNOWN}/version"]


def test_port_and_scheme_are_kept_for_the_probe(serve):
    urls = serve()
    assert ERDDAP().validate_provider(
        "http://data.example.org:8080/erddap/tabledap/abc.html"
    )
    assert urls == ["http://data.example.org:8080/erddap/version"]


def test_server_below_a_path_prefix(serve):
    """As NOAA PMEL's https://data.pmel.noaa.gov/pmel/erddap."""

    def handler(request):
        if request.url.endswith("/version"):
            return _response(request, 200, "ERDDAP_version=2.30\n")
        return _with_row()(request)

    urls = serve(handler)
    result = _extract("https://data.example.org/pmel/erddap/griddap/abc.html")
    assert result["envelope"] == [3.0, 1.0, 4.0, 2.0]
    assert urls[0] == "https://data.example.org/pmel/erddap/version"
    base = "https://data.example.org/pmel/erddap/tabledap/allDatasets.csv?"
    assert urls[1].startswith(base)


def test_rate_limited_unknown_host_is_accepted(serve):
    """The extraction then reports the rate limit."""

    def handler(request):
        raise RateLimitError("wait 120 s", url=request.url, retry_after=120)

    urls = serve(handler)
    provider = ERDDAP()
    assert provider.validate_provider(f"{_UNKNOWN}/tabledap/abc.html")
    assert len(urls) == 1


@pytest.mark.parametrize(
    "status,text", [(200, "<!DOCTYPE html><title>Welcome</title>"), (404, "")]
)
def test_unknown_host_without_erddap_is_rejected(serve, status, text):
    serve(lambda request: _response(request, status, text))
    assert not ERDDAP().validate_provider(f"{_UNKNOWN}/tabledap/abc.html")


@pytest.mark.parametrize("host", [_EMSO, _UNKNOWN])
def test_no_other_provider_asks_the_host_first(serve, host):
    """Journal, STAC and GitLab detection would request the URL or its host."""
    urls = serve()
    provider = find_provider(
        f"{host}/tabledap/{_AZORES}.html", _get_content_providers()
    )
    assert isinstance(provider, ERDDAP)
    assert urls == ([] if host == _EMSO else [f"{_UNKNOWN}/version"])


# --- extraction ----------------------------------------------------------------


def test_fixed_mooring_gives_a_point(serve):
    """Acceptance example of issue #147; the result is in native axis order."""
    urls = serve()
    result = _extract(f"{_EMSO}/tabledap/{_AZORES}.html")
    assert result["envelope"] == [37.2831, -32.08088, 37.2831, -32.08088]
    assert result["tbox"] == ["2016-08-30", "2017-07-24"]
    # One request, to the user's host and not to the listing's erddap-dev host
    assert len(urls) == 1
    assert urls[0].startswith(f"{_EMSO}/tabledap/allDatasets.csv?datasetID,")
    assert urls[0].endswith(f"&datasetID=%22{_AZORES}%22")


def test_gridded_dataset(serve):
    serve()
    result = _extract(f"{_IFREMER}/griddap/SST_Anomalies_Caledonie.html")
    assert result["envelope"] == [-27.0, 155.01, -14.01, 175.01]
    assert result["tbox"] == ["2014-01-16", "2021-12-16"]


@pytest.mark.parametrize("dataset_id", ["PCM-Argo", "OACP-Argo-Global"])
def test_global_datasets_with_other_longitude_conventions(serve, dataset_id):
    """0..359.998 and -242.156..129.844 are both all longitudes."""
    serve()
    result = _extract(f"{_IFREMER}/tabledap/{dataset_id}.html")
    assert [result["envelope"][1], result["envelope"][3]] == [-180, 180]


@pytest.mark.parametrize(
    "west,east,expected",
    [
        (-180, 180, [(-180, 180)]),
        (155.0, 180.0, [(155.0, 180.0)]),
        (0.0, 180.0, [(0.0, 180.0)]),
        (190.0, 200.0, [(-170.0, -160.0)]),
        (190.0, 190.0, [(-170.0, -170.0)]),
        (180.0, 190.0, [(-180.0, -170.0)]),
        (190.0, 360.0, [(-170.0, 0.0)]),
        (-190.0, -185.0, [(170.0, 175.0)]),
        # across the antimeridian: one box on each side
        (170.0, 190.0, [(170.0, 180.0), (-180.0, -170.0)]),
        (-190.0, -170.0, [(170.0, 180.0), (-180.0, -170.0)]),
        # a full turn or more
        (0.0, 360.0, [(-180.0, 180.0)]),
        (74.0, 434.0, [(-180.0, 180.0)]),
    ],
)
def test_longitude_normalisation(west, east, expected):
    boxes = _boxes(west, 10.0, east, 20.0)
    assert boxes == [(w, 10.0, e, 20.0) for w, e in expected]


def _with_row(**values):
    """Answer with one constructed row."""
    row = {
        "datasetID": "abc",
        "title": "Test",
        "minLongitude": "1.0",
        "maxLongitude": "2.0",
        "minLatitude": "3.0",
        "maxLatitude": "4.0",
        "minTime": "2020-01-01T00:00:00Z",
        "maxTime": "2021-01-01T00:00:00Z",
        **values,
    }

    def handler(request):
        text = f"{','.join(row)}\n,,,,,,UTC,UTC\n{','.join(row.values())}\n"
        return _response(request, 200, text)

    return handler


def test_antimeridian_crossing_spans_all_longitudes_with_a_warning(serve, log):
    """geoextent has no antimeridian support (see GEOMAR Maps, OSIS)."""
    serve(_with_row(minLongitude="170.0", maxLongitude="190.0"))
    result = _extract(f"{_EMSO}/tabledap/abc.html")
    assert result["envelope"] == [3.0, -180.0, 4.0, 180.0]
    assert "antimeridian" in log.text


def test_near_real_time_table_has_an_open_end(serve):
    """ERDDAP: a table with minTime but no maxTime is near-real-time."""
    serve(_with_row(maxTime=""))
    assert _extract(f"{_EMSO}/tabledap/abc.html")["tbox"] == ["2020-01-01", None]


@pytest.mark.parametrize(
    "protocol,values",
    [
        ("griddap", {"maxTime": ""}),  # the near-real-time rule is for tables
        ("tabledap", {"minTime": ""}),
        ("tabledap", {"minTime": "", "maxTime": ""}),
        # climatologies
        ("tabledap", {"minTime": "0000-01-16T00:00:00Z"}),
        (
            "griddap",
            {"minTime": "0001-01-16T00:00:00Z", "maxTime": "0001-12-16T00:00:00Z"},
        ),
        ("tabledap", {"maxTime": "not a time"}),
    ],
)
def test_incomplete_time_range_gives_no_tbox(serve, protocol, values):
    serve(_with_row(**values))
    result = _extract(f"{_EMSO}/{protocol}/abc.html")
    assert result["envelope"] == [3.0, 1.0, 4.0, 2.0]
    assert not result.get("tbox")


def test_known_end_without_start_gives_no_tbox(serve, log):
    serve()
    result = _extract(f"{_IFREMER}/tabledap/SDC_BLS_AGG_V2.html")
    assert result["envelope"] == pytest.approx([40.9188, 27.4546, 47.2, 41.793])
    assert not result.get("tbox")
    assert "no usable time range" in log.text


# --- no spatial metadata -------------------------------------------------------


def test_nan_extent_keeps_the_time_range(serve, log):
    urls = serve()
    result = _extract(f"{_EMSO}/tabledap/Emso_Ligure_Dyfamed_TSCTD.html")
    assert not result.get("envelope")
    assert result["tbox"] == ["2009-08-03", "2026-03-30"]
    assert "has no spatial metadata" in log.text
    # The metadata fallback does not repeat the request
    assert len(urls) == 1


def test_dataset_without_any_extent(serve, log):
    urls = serve()
    result = _extract(f"{_IFREMER}/tabledap/ArgoFloats-reference-CTD.html")
    assert not result.get("envelope")
    assert not result.get("tbox")
    assert "has no spatial metadata" in log.text
    assert len(urls) == 1


@pytest.mark.parametrize(
    "dataset_id",
    [
        "ArgoFloats",  # latitude -99.999
        "ArgoFloats-index",  # longitude -999.999
        "OceanGlidersGDACTrajectories",  # 696970.15
    ],
)
def test_impossible_coordinates_give_no_box(serve, log, dataset_id):
    """Fill values in the server's range must not end up in a box."""
    serve()
    result = _extract(f"{_IFREMER}/tabledap/{dataset_id}.html")
    assert not result.get("envelope")
    assert "outside the valid range" in log.text


def test_rounding_error_at_the_poles_is_no_fill_value(serve):
    """As in erdNavgem05D10mWind of NOAA CoastWatch."""
    serve(
        _with_row(
            minLongitude="0.0",
            maxLongitude="359.5",
            minLatitude="-90.00001",
            maxLatitude="90.00001",
        )
    )
    result = _extract(f"{_EMSO}/griddap/abc.html")
    assert result["envelope"] == [-90.0, -180.0, 90.0, 180.0]


@pytest.mark.parametrize("south", ["-90.01", "-99.999"])
def test_latitude_beyond_a_rounding_error_gives_no_box(serve, south):
    serve(_with_row(minLatitude=south))
    assert not _extract(f"{_EMSO}/griddap/abc.html").get("envelope")


@pytest.mark.parametrize(
    "values",
    [
        {"minLongitude": "NaN"},
        {"maxLatitude": ""},
        {"minLongitude": "20.0"},  # min > max
        {"minLatitude": "20.0"},
    ],
)
def test_partial_or_reversed_ranges_give_no_box(serve, values):
    serve(_with_row(**values))
    assert not _extract(f"{_EMSO}/tabledap/abc.html").get("envelope")


# --- errors --------------------------------------------------------------------


def _download(url, folder):
    provider = ERDDAP()
    assert provider.validate_provider(url)
    return provider.download(str(folder))


def test_unknown_dataset_is_an_error(serve, tmp_path):
    serve()
    with pytest.raises(requests.HTTPError, match="no public dataset 'nope'"):
        _download(f"{_EMSO}/tabledap/nope.html", tmp_path)


@pytest.mark.parametrize("status", [400, 403, 500])
def test_other_http_errors_are_raised(serve, status, tmp_path):
    serve(lambda request: _response(request, status, "Error"))
    with pytest.raises(requests.HTTPError):
        _download(f"{_EMSO}/tabledap/abc.html", tmp_path)


def test_answer_without_the_dataset_is_an_error(serve, tmp_path):
    serve(lambda request: _response(request, 200, "<html>Maintenance</html>"))
    with pytest.raises(ValueError, match="unexpected answer"):
        _download(f"{_EMSO}/tabledap/abc.html", tmp_path)


@pytest.mark.parametrize("metadata_first", [False, True])
@pytest.mark.parametrize("host", [_EMSO, _UNKNOWN])
def test_host_without_an_answer_is_asked_once(serve, host, metadata_first):
    """Also for an unknown host: later providers must not ask it again."""
    urls = serve(lambda request: requests.ConnectionError("refused"))
    with pytest.raises(ServiceUnavailableError, match="is unavailable"):
        _extract(f"{host}/tabledap/{_AZORES}.html", metadata_first=metadata_first)
    assert len(urls) == 1


def test_unknown_host_in_maintenance_is_reported_as_unavailable(serve):
    serve(lambda request: _response(request, 503, ""))
    with pytest.raises(ServiceUnavailableError, match="HTTP 503"):
        _extract(f"{_UNKNOWN}/tabledap/{_AZORES}.html")
