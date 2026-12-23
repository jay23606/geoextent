"""Offline tests for shared provider HTTP behaviour and PANGAEA outage handling.

No test leaves this machine; these tests run in the core suite.
"""

import importlib
import socket
import threading
import time
from unittest import mock

import conftest
import pytest
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from geoextent.lib.content_providers import providers
from geoextent.lib.content_providers.providers import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_READ_TIMEOUT,
)

# The package re-exports the class under the same name, so import the module explicitly.
pangaea_module = importlib.import_module("geoextent.lib.content_providers.Pangaea")


def _response(status, reason="Service Temporarily Unavailable"):
    r = requests.Response()
    r.status_code = status
    r.reason = reason
    r.url = "https://doi.pangaea.de/10.1594/PANGAEA.734969"
    r._content = b""
    return r


class TestDefaultTimeouts:
    def _sent_timeout(self, **get_kwargs):
        provider = pangaea_module.Pangaea()
        with mock.patch.object(
            HTTPAdapter, "send", return_value=_response(200, "OK")
        ) as send:
            provider.session.get("https://example.org/", **get_kwargs)
        return send.call_args.kwargs["timeout"]

    def test_default_timeouts_applied_when_none_given(self):
        assert self._sent_timeout() == (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT)

    def test_explicit_timeout_is_kept(self):
        assert self._sent_timeout(timeout=30) == 30

    def test_stalled_server_fails_instead_of_hanging(self, monkeypatch):
        """A server that accepts the connection but never answers must not
        block forever (the read timeout applies without an explicit one)."""
        from geoextent.lib.content_providers import providers

        monkeypatch.setattr(providers, "DEFAULT_READ_TIMEOUT", 0.5)
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(8)  # room for the retries, which reconnect
        accepted = []
        threading.Thread(
            target=lambda: accepted.append(server.accept()), daemon=True
        ).start()
        port = server.getsockname()[1]
        session = providers.create_session()
        start = time.monotonic()
        try:
            with pytest.raises(requests.exceptions.ConnectionError):
                session.get(f"http://127.0.0.1:{port}/")
        finally:
            for conn, _ in accepted:
                conn.close()
            server.close()
        # Retries may repeat the wait a few times, but it stays bounded
        assert time.monotonic() - start < 10


class TestTriesWithoutAnswer:
    """How often a request is sent if the server does not answer (or fails)."""

    @pytest.fixture
    def count_tries(self, monkeypatch):
        """Request a local server that hangs up or answers; returns the tries."""
        monkeypatch.setattr(Retry, "sleep", lambda self, response=None: None)

        def count(answer):
            tries = []
            with socket.create_server(("127.0.0.1", 0), backlog=8) as server:

                def serve():
                    while True:
                        try:
                            conn, _ = server.accept()
                        except OSError:
                            return  # server closed
                        with conn:
                            tries.append(conn.recv(4096))
                            conn.sendall(answer)

                threading.Thread(target=serve, daemon=True).start()
                url = f"http://127.0.0.1:{server.getsockname()[1]}/"
                try:
                    providers.create_session().get(url)
                except requests.ConnectionError:
                    pass
            return len(tries)

        return count

    def test_four_tries_by_default(self, count_tries):
        assert count_tries(b"") == 4

    def test_tries_can_be_limited_for_a_test_run(self, count_tries, monkeypatch):
        monkeypatch.setattr(providers, "NO_ANSWER_TRIES", 4)
        monkeypatch.setenv("GEOEXTENT_TEST_TRIES", "2")
        conftest.pytest_configure()
        assert count_tries(b"") == 2

    def test_limit_does_not_apply_to_server_errors(self, count_tries, monkeypatch):
        monkeypatch.setattr(providers, "NO_ANSWER_TRIES", 2)
        answer = b"HTTP/1.1 500 Oops\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        assert count_tries(answer) == 4


class TestPangaeaUnavailable:
    @pytest.fixture
    def provider(self):
        p = pangaea_module.Pangaea()
        assert p.validate_provider("10.1594/PANGAEA.734969")
        return p

    @pytest.mark.parametrize(
        "side_effect,reason",
        [
            (None, "HTTP 503 Service Temporarily Unavailable"),
            (requests.ConnectionError("refused"), "connection failed"),
            (requests.ConnectTimeout("slow"), "request timed out"),
        ],
    )
    def test_metadata_only_reports_outage_without_pangaeapy_fallback(
        self, provider, tmp_path, side_effect, reason
    ):
        get = mock.Mock(return_value=_response(503), side_effect=side_effect)
        with (
            mock.patch.object(provider.session, "get", get),
            mock.patch.object(provider, "_get_metadata") as pangaeapy_fallback,
        ):
            with pytest.raises(pangaea_module.PangaeaUnavailableError) as exc:
                provider.download(str(tmp_path), download_data=False)

        assert str(exc.value) == (
            f"PANGAEA is temporarily unavailable for dataset 734969 ({reason}); "
            "try again later"
        )
        pangaeapy_fallback.assert_not_called()

    def test_data_download_reports_outage(self, provider, tmp_path):
        # pangaeapy itself failing (e.g. pangaeapy 1.1.3 raising TypeError on a
        # 503) must still end in the clear outage error from the web fallback.
        with (
            mock.patch.object(provider.session, "get", return_value=_response(503)),
            mock.patch(
                "pangaeapy.pandataset.PanDataSet",
                side_effect=TypeError("cannot unpack non-iterable NoneType object"),
            ),
        ):
            with pytest.raises(
                pangaea_module.PangaeaUnavailableError, match="HTTP 503"
            ):
                provider.download(str(tmp_path), download_data=True)

    def test_client_error_keeps_existing_message(self, provider, tmp_path):
        with (
            mock.patch.object(
                provider.session, "get", return_value=_response(404, "Not Found")
            ),
            mock.patch.object(
                provider, "_get_metadata", side_effect=Exception("no dataset")
            ),
        ):
            with pytest.raises(Exception, match="Failed to fetch web page") as exc:
                provider.download(str(tmp_path), download_data=False)
        assert not isinstance(exc.value, pangaea_module.PangaeaUnavailableError)
