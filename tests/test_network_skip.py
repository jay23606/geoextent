"""Which errors skip a network test: outages do, refusals and bugs do not."""

import socket
from types import SimpleNamespace

import pytest
import requests

import conftest
from conftest import NETWORK_SKIP_EXCEPTIONS
from geoextent.lib.content_providers.providers import RateLimitError
from geoextent.lib.exceptions import (
    AccessRefusedError,
    CloudflareBlockedError,
    ServiceUnavailableError,
)

OUTAGE = ServiceUnavailableError("https://example.org/x", "Example", "HTTP 503")


@pytest.mark.parametrize(
    "error",
    [
        OUTAGE,
        RateLimitError("wait"),
        requests.ConnectionError("refused"),
        requests.ConnectTimeout("slow"),
        requests.ReadTimeout("slow"),
        requests.exceptions.ChunkedEncodingError("connection broken"),
        ConnectionResetError("reset"),
        TimeoutError("slow"),
        socket.gaierror("no DNS"),
    ],
    ids=lambda e: type(e).__name__,
)
def test_outages_skip(error):
    assert isinstance(error, NETWORK_SKIP_EXCEPTIONS)


@pytest.mark.parametrize(
    "error",
    [
        requests.HTTPError("403 Client Error"),
        requests.HTTPError("404 Client Error"),
        AccessRefusedError("https://example.org/x", "Example", 403),
        CloudflareBlockedError("https://example.org/x", "Example", 403),
        requests.exceptions.InvalidURL("bug"),
        FileNotFoundError("bug"),
        PermissionError("bug"),
        ValueError("bug"),
    ],
    ids=lambda e: f"{type(e).__name__}-{e}"[:40],
)
def test_refusals_and_bugs_do_not_skip(error):
    assert not isinstance(error, NETWORK_SKIP_EXCEPTIONS)


def _run_hook(error, network):
    """Drive the ``pytest_runtest_call`` wrapper with a test raising ``error``."""
    item = SimpleNamespace(
        get_closest_marker=lambda name: network if name == "network" else None
    )
    hook = conftest.pytest_runtest_call(item)
    next(hook)
    hook.throw(error)


def test_uncaught_outage_skips_a_network_test():
    with pytest.raises(pytest.skip.Exception, match="example.org is unavailable"):
        _run_hook(OUTAGE, network=True)


def test_uncaught_outage_fails_a_core_test():
    with pytest.raises(ServiceUnavailableError):
        _run_hook(OUTAGE, network=False)


def test_other_errors_fail_a_network_test():
    with pytest.raises(requests.HTTPError):
        _run_hook(requests.HTTPError("404"), network=True)
