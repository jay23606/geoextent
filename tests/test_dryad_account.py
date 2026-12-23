"""Offline tests: Dryad downloads need an API account (#158)."""

import io
import json
import logging
import zipfile
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from requests.adapters import HTTPAdapter

import geoextent.lib.extent as geoextent
from geoextent.lib.content_providers.Dryad import Dryad
from geoextent.lib.exceptions import AccessRefusedError, ServiceUnavailableError

DATASET = "https://datadryad.org/dataset/doi:10.5061/dryad.test123"
STORAGE = "https://storage.example.org"
CSV = b"lat,lon\n51.0,7.0\n52.0,8.0\n"
SECRET = "not-a-real-secret"


def _file(number, name, link=True):
    links = {"self": {"href": f"/api/v2/files/{number}"}}
    if link:
        links["stash:download"] = {"href": f"/api/v2/files/{number}/download"}
    return {"path": name, "size": len(CSV), "_links": links}


class FakeDryad:
    """Answers like datadryad.org, which redirects downloads to its storage."""

    def __init__(self):
        self.files = [_file(1, "points.csv")]
        self.token_status = 200
        self.accept_token = True
        self.requests = []

    def paths(self):
        return [urlparse(r.url).path for r in self.requests]

    def answer(self, request):
        url = urlparse(request.url)
        if url.netloc == urlparse(STORAGE).netloc:
            return 200, CSV if url.path.endswith("csv") else _zipped(CSV), {}
        if url.path == "/oauth/token":
            sent = parse_qs(request.body)
            assert request.method == "POST"
            assert sent == {
                "grant_type": ["client_credentials"],
                "client_id": ["my-id"],
                "client_secret": [SECRET],
            }
            return self.token_status, {"access_token": "my-token"}, {}
        if url.path.endswith("/download"):
            token = request.headers.get("Authorization")
            if token != "Bearer my-token" or not self.accept_token:
                return (
                    401,
                    {"error": "Unauthorized, must have current bearer token"},
                    {},
                )
            name = "file.csv" if "/files/" in url.path else "dataset.zip"
            return 302, b"", {"Location": f"{STORAGE}/{name}"}
        if url.path.endswith("/files"):
            return 200, {"_embedded": {"stash:files": self.files}}, {}
        return 200, {"_links": {"stash:version": {"href": "/api/v2/versions/1"}}}, {}

    def send(self, request, **kwargs):
        self.requests.append(request)
        status, body, headers = self.answer(request)
        response = requests.Response()
        response.status_code = status
        response.url = request.url
        response.request = request
        response.headers.update(headers)
        response.raw = io.BytesIO(
            body if isinstance(body, bytes) else json.dumps(body).encode()
        )
        return response


def _zipped(content):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("points.csv", content)
    return buffer.getvalue()


@pytest.fixture
def dryad(monkeypatch):
    monkeypatch.delenv("DRYAD_CLIENT_ID", raising=False)
    monkeypatch.delenv("DRYAD_CLIENT_SECRET", raising=False)
    server = FakeDryad()
    monkeypatch.setattr(
        HTTPAdapter, "send", lambda self, request, **kw: server.send(request, **kw)
    )
    return server


@pytest.fixture
def account(monkeypatch):
    monkeypatch.setenv("DRYAD_CLIENT_ID", "my-id")
    monkeypatch.setenv("DRYAD_CLIENT_SECRET", SECRET)


# Without filters the whole dataset is requested as a ZIP file, with a size
# limit each file on its own.
WAYS = pytest.mark.parametrize("options", [{}, {"max_download_size": "10MB"}])


@WAYS
def test_error_without_account_explains_the_setup(dryad, options):
    with pytest.raises(AccessRefusedError) as exc:
        geoextent.from_remote(DATASET, bbox=True, **options)
    message = str(exc.value)
    assert "API account" in message
    assert "https://datadryad.org/account" in message
    assert "DRYAD_CLIENT_ID" in message and "DRYAD_CLIENT_SECRET" in message
    assert exc.value.status_code == 401
    assert "/oauth/token" not in dryad.paths()


@WAYS
def test_download_with_account(dryad, account, options):
    result = geoextent.from_remote(DATASET, bbox=True, **options)
    assert result["envelope"] == [51.0, 7.0, 52.0, 8.0]
    assert dryad.paths().count("/oauth/token") == 1


def test_token_is_sent_to_dryad_only(dryad, account):
    geoextent.from_remote(DATASET, bbox=True)
    hosts = {
        urlparse(r.url).netloc for r in dryad.requests if "Authorization" in r.headers
    }
    assert hosts == {"datadryad.org"}
    assert any(r.url.startswith(STORAGE) for r in dryad.requests)


@pytest.mark.parametrize(
    "url",
    [
        "https://datadryad.org@evil.example/files",
        "https://datadryad.org.evil.example/files",
        "http://datadryad.org/files",
    ],
)
def test_token_is_not_sent_to_lookalike_addresses(dryad, account, url):
    Dryad()._request(url)
    assert dryad.paths() == ["/files"]
    assert "Authorization" not in dryad.requests[0].headers


def test_no_login_without_download(dryad, account):
    geoextent.from_remote(DATASET, bbox=True, download_data=False)
    assert "/oauth/token" not in dryad.paths()


@WAYS
def test_rejected_credentials(dryad, account, options, caplog):
    dryad.token_status = 401
    with caplog.at_level(logging.DEBUG), pytest.raises(AccessRefusedError) as exc:
        geoextent.from_remote(DATASET, bbox=True, **options)
    assert "DRYAD_CLIENT_ID" in str(exc.value)
    assert "HTTP 401" in str(exc.value)
    assert SECRET not in str(exc.value) + caplog.text


def test_redirected_login_does_not_forward_the_secret(dryad, account):
    dryad.token_status = 307
    with pytest.raises(AccessRefusedError, match="HTTP 307"):
        geoextent.from_remote(DATASET, bbox=True)
    assert dryad.paths().count("/oauth/token") == 1


def test_login_service_down_is_an_outage(dryad, account):
    dryad.token_status = 503
    with pytest.raises(ServiceUnavailableError):
        geoextent.from_remote(DATASET, bbox=True)


def test_download_refused_despite_account(dryad, account):
    dryad.accept_token = False
    with pytest.raises(AccessRefusedError) as exc:
        geoextent.from_remote(DATASET, bbox=True)
    assert "HTTP 401" in str(exc.value)
    assert "Create" not in str(exc.value)  # the account exists


def test_file_without_download_link_is_skipped(dryad, account, caplog):
    dryad.files = [_file(1, "private.csv", link=False), _file(2, "points.csv")]
    result = geoextent.from_remote(DATASET, bbox=True, max_download_size="10MB")
    assert result["envelope"] == [51.0, 7.0, 52.0, 8.0]
    assert "private.csv" in caplog.text


def test_no_file_with_a_download_link(dryad):
    dryad.files = [_file(1, "private.csv", link=False)]
    with pytest.raises(AccessRefusedError) as exc:
        geoextent.from_remote(DATASET, bbox=True, max_download_size="10MB")
    assert "no download link" in str(exc.value)
    assert "DRYAD_CLIENT_ID" in str(exc.value)
