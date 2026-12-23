"""Custom exceptions for geoextent."""

from urllib.parse import urlparse

import requests


class CloudflareBlockedError(Exception):
    """Raised when a content provider is blocked by Cloudflare protection.

    Lets callers distinguish a Cloudflare challenge from a genuine "page does
    not exist / has no metadata" outcome.

    Attributes:
        url: The URL that was blocked
        provider: Name of the content provider
    """

    def __init__(self, url, provider, status_code=None):
        self.url = url
        self.provider = provider
        self.status_code = status_code
        suffix = f" (status={status_code})" if status_code is not None else ""
        super().__init__(f"{provider}: Cloudflare blocked request to {url}{suffix}")


class AccessRefusedError(Exception):
    """Raised when a server refuses access (usually HTTP 401 or 403).

    Separates a refused request from an unreachable service, so callers and
    tests can tell "access refused" (a lasting problem) from a transient
    network failure.

    Attributes:
        url: The URL that was refused
        provider: Name of the content provider
        status_code: The HTTP status code, or None if the server does not offer
            the file in the first place
    """

    def __init__(self, url, provider, status_code, message=None):
        self.url = url
        self.provider = provider
        self.status_code = status_code
        super().__init__(
            message
            or f"{provider}: the server refused the request to {url} "
            f"(HTTP {status_code}); the service may have restricted access"
        )


class ServiceUnavailableError(requests.ConnectionError):
    """Raised when a service is down: HTTP 502/503/504, no connection, timeout.

    Separates an outage, which may be over later, from an answer about the
    requested resource (unknown, refused). It is a ``requests.ConnectionError``
    so that code handling unreachable hosts covers it.

    Attributes:
        url: The URL that was requested (after redirects)
        provider: Name of the content provider
        reason: Short description, e.g. ``"request timed out"``
        status_code: The HTTP status code, or None if there was no answer
    """

    def __init__(self, url, provider, reason, status_code=None, message=None, **kwargs):
        self.url = url
        self.provider = provider
        self.reason = reason
        self.status_code = status_code
        super().__init__(
            message
            or f"{provider}: {self.host} is unavailable ({reason}); try again later",
            **kwargs,
        )

    @property
    def host(self):
        """Host name of the unavailable service."""
        return urlparse(self.url).netloc or self.url


class NoDownloadsError(ValueError):
    """Raised when a repository offers no files for a dataset.

    The extraction then uses the repository's metadata, if the provider
    supports that and the metadata fallback is on.
    """


class DownloadSizeExceeded(Exception):
    """Raised when a download exceeds the configured size limit.

    Attributes:
        estimated_size: Estimated size in bytes of the download
        max_size: Current size limit in bytes
        provider: Name of the content provider
    """

    # False for DownloadLimitReached: the total size was not known in advance
    size_known = True

    def __init__(self, estimated_size, max_size, provider):
        self.estimated_size = estimated_size
        self.max_size = max_size
        self.provider = provider
        super().__init__(
            f"{provider}: estimated download size {estimated_size:,} bytes "
            f"exceeds limit of {max_size:,} bytes"
        )


class DownloadLimitReached(DownloadSizeExceeded):
    """Raised while downloading, once the bytes received pass the size limit.

    The size check before a download can only use the sizes a repository
    reports. This exception covers the rest: files of unknown size, and
    sizes that turn out larger than reported. The total size is not known,
    so ``estimated_size`` holds the bytes received when the download stopped.
    """

    size_known = False

    def __init__(self, received, max_size, provider):
        super().__init__(received, max_size, provider)
        self.args = (
            f"{provider}: download stopped after {received:,} bytes, over the "
            f"limit of {max_size:,} bytes; the total size was not known in "
            f"advance",
        )
