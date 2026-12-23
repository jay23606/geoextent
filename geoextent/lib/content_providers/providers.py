import requests
from requests import Session, HTTPError, RequestException
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from geoextent.lib import helpfunctions as hf
import logging
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

logger = logging.getLogger("geoextent")
import time
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

from geoextent.lib.exceptions import (
    CloudflareBlockedError,
    DownloadLimitReached,
    ServiceUnavailableError,
)

# Seconds to wait for a TCP connection before giving up (per attempt; the
# session's Retry policy may retry).
DEFAULT_CONNECT_TIMEOUT = 10

# Seconds a request may wait for the next data from the server, for metadata
# and file downloads alike. This bounds silence, not total duration: a large
# download that keeps receiving data is never cut off, a stalled one fails.
DEFAULT_READ_TIMEOUT = 120

# How often a request is sent before giving up if the server does not answer
# (no connection, timeout, connection lost).
NO_ANSWER_TRIES = 4

# Total seconds one request may spend waiting for HTTP 429 (rate limit) answers.
# Override per provider (``rate_limit_max_wait``) or per request (``max_wait=``).
DEFAULT_RATE_LIMIT_MAX_WAIT = 60

# Wait used when a 429 answer gives no hint about how long to wait
_UNKNOWN_RATE_LIMIT_WAIT = 60


# HTTP status codes that mean "the service is down", not "the request is wrong"
_OUTAGE_STATUS = (502, 503, 504)


# File names (without extension, lower case) of documentation files that are
# never geospatial; names starting with "readme" are matched as well
_DOCUMENTATION_FILE_STEMS = frozenset(
    {
        "authors",
        "changelog",
        "changes",
        "citation",
        "code_of_conduct",
        "contributing",
        "copying",
        "licence",
        "license",
        "notice",
    }
)


class RateLimitError(RequestException):
    """A server's rate limit asks for a longer wait than we are allowed to spend."""

    def __init__(self, message, url=None, retry_after=None, max_wait=None, **kwargs):
        super().__init__(message, **kwargs)
        self.url = url
        self.retry_after = retry_after
        self.max_wait = max_wait


def as_service_unavailable(exc, url, provider):
    """Return ``exc`` as a ServiceUnavailableError, or None if it is no outage.

    Args:
        exc: The exception a request raised
        url: The requested URL, used if ``exc`` does not know it
        provider: Name of the content provider
    """
    if isinstance(exc, ServiceUnavailableError):
        return exc

    response = getattr(exc, "response", None)
    request = getattr(exc, "request", None)
    # The URL after redirects, e.g. of the landing page instead of doi.org
    url = getattr(response, "url", None) or getattr(request, "url", None) or url

    if isinstance(exc, HTTPError):
        status = getattr(response, "status_code", None)
        if status not in _OUTAGE_STATUS:
            return None
        reason = f"HTTP {status} {response.reason or ''}".strip()
    elif isinstance(exc, requests.exceptions.SSLError):
        return None  # e.g. an expired certificate; waiting does not help
    elif isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        status = None
        # A read timeout is a ConnectionError once its retries are used up
        timed_out = isinstance(exc, requests.Timeout) or "timed out" in str(exc)
        reason = "request timed out" if timed_out else "connection failed"
    else:
        return None

    error = ServiceUnavailableError(
        url, provider, reason, status, request=request, response=response
    )
    error.__cause__ = exc
    return error


class _DefaultTimeoutAdapter(HTTPAdapter):
    """HTTPAdapter that applies the default timeouts when the caller sets none."""

    def send(self, request, timeout=None, **kwargs):
        if timeout is None:
            timeout = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT)
        return super().send(request, timeout=timeout, **kwargs)


def find_provider(reference, content_providers):
    """Select a provider, resolving the DOI via doi.org at most once (#138).

    Returns:
        A provider instance that accepts ``reference``, or None.

    Raises:
        ServiceUnavailableError: If no provider accepts ``reference``, but one
            of them could not check it because a service is down.
    """
    # One dict per lookup, shared by all provider instances tried (like
    # ``gazetteer_cache`` in ``from_remote``); it maps DOI to landing URL.
    doi_cache = {}
    outages = []
    provider = _find_provider(reference, content_providers, doi_cache, outages)
    if provider is not None:
        provider._doi_cache = None  # later get_url calls resolve afresh
        provider._outages = {}  # those of the lookup do not matter any more
    elif outages:
        outage = outages[0]
        raise ServiceUnavailableError(
            outage.url,
            outage.provider,
            outage.reason,
            outage.status_code,
            message=(
                f"'{reference}' could not be looked up: {outage.host} is "
                f"unavailable ({outage.reason}); try again later"
            ),
            request=outage.request,
            response=outage.response,
        ) from outage
    return provider


def _find_provider(reference, content_providers, doi_cache, outages):
    """Two-phase provider selection: fast DOI prefix match, then full validation.

    Phase 1 checks each provider's ``doi_prefixes`` class attribute against the
    reference string.  This is a pure string comparison — no network calls —
    so it is instant even when the target service is unreachable.

    Phase 2 falls back to calling ``validate_provider()`` on every provider,
    which may trigger DOI resolution via doi.org.  Exceptions (e.g. from an
    unreachable host) are caught and logged so that the next provider is tried.
    Outages the providers ran into are appended to the list ``outages``, those
    of the provider that owns the DOI prefix first.

    Returns:
        A provider instance whose ``validate_provider()`` returned True, or None.
    """
    # Phase 1 — fast offline DOI prefix matching
    for provider_class in content_providers:
        prefixes = getattr(provider_class, "doi_prefixes", ())
        if prefixes and any(p in reference for p in prefixes):
            provider = provider_class()
            provider._doi_cache = doi_cache
            try:
                if provider.validate_provider(reference):
                    logger.debug(
                        "Provider %s matched %s via DOI prefix (fast path)",
                        provider_class.__name__,
                        reference,
                    )
                    return provider
            except Exception:
                logger.debug(
                    "Provider %s DOI prefix matched but validate_provider "
                    "raised an exception, continuing",
                    provider_class.__name__,
                )
            if provider.outage:
                outages.append(provider.outage)
            # Prefix matched this provider; no other provider should share it.
            break

    # Phase 2 — full validation (may involve network calls)
    for provider_class in content_providers:
        provider = provider_class()
        provider._doi_cache = doi_cache
        try:
            if provider.validate_provider(reference):
                logger.debug(
                    "Provider %s matched %s (full validation)",
                    provider_class.__name__,
                    reference,
                )
                return provider
            else:
                logger.debug(
                    "Provider %s did not match %s",
                    provider_class.__name__,
                    reference,
                )
        except Exception:
            logger.debug(
                "Provider %s raised an exception during validation, skipping",
                provider_class.__name__,
            )
        if provider.outage:
            outages.append(provider.outage)

    return None


class _Session(Session):
    """Session that also drops custom token headers on cross-host redirects.

    requests removes ``Authorization`` when a redirect leads to another host,
    but not custom headers such as GitLab's ``PRIVATE-TOKEN``.
    """

    _token_headers = ("PRIVATE-TOKEN",)

    def rebuild_auth(self, prepared_request, response):
        if self.should_strip_auth(response.request.url, prepared_request.url):
            for name in self._token_headers:
                prepared_request.headers.pop(name, None)
        super().rebuild_auth(prepared_request, response)


def user_agent():
    """The User-Agent of all geoextent HTTP requests.

    Some hosts (e.g. ioerDATA) refuse the default ``python-requests/*`` agent
    with HTTP 403, and Wikimedia and others ask clients to identify themselves.
    """
    from geoextent import __version__

    return f"geoextent/{__version__} (+https://github.com/nuest/geoextent)"


def create_session():
    """A requests session with connection pooling, 5xx retries and default timeouts.

    The session sends the geoextent User-Agent (see :func:`user_agent`).
    """
    session = _Session()
    session.headers["User-Agent"] = user_agent()

    # 429 is handled in send_with_rate_limit (bounded wait, clear error), not
    # here, and Retry-After is not honoured: urllib3 would sleep for it up to
    # three times (hours for some hosts) without any message.
    retry_strategy = Retry(
        total=3,
        connect=NO_ANSWER_TRIES - 1,
        read=NO_ANSWER_TRIES - 1,
        status_forcelist=[500, 502, 503, 504],
        backoff_factor=0.5,
        raise_on_status=False,
        respect_retry_after_header=False,
    )
    adapter = _DefaultTimeoutAdapter(
        pool_connections=10,  # Number of connection pools
        pool_maxsize=20,  # Maximum number of connections in pool
        max_retries=retry_strategy,
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def _seconds_until_reset(value):
    """Seconds until a rate limit reset header, or None if it is unusable.

    Hosts send either an epoch timestamp (Zenodo, GitLab) or a number of
    seconds; values above 1e9 are taken as epoch timestamps.
    """
    try:
        reset = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(reset):  # "nan", "inf"
        return None
    seconds = reset - time.time() if reset > 1e9 else reset
    return max(1, math.ceil(seconds))


def rate_limit_wait(response):
    """Seconds a 429 answer asks us to wait (at least 1)."""
    retry_after = response.headers.get("Retry-After")
    if retry_after is not None:
        try:
            seconds = float(retry_after)
        except ValueError:
            try:
                when = parsedate_to_datetime(retry_after)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                seconds = (when - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError):
                seconds = None
        if seconds is not None and math.isfinite(seconds):  # not "nan", "inf"
            return max(1, math.ceil(seconds))

    for name in ("x-ratelimit-reset", "ratelimit-reset"):  # Zenodo, Dryad/GitLab
        seconds = _seconds_until_reset(response.headers.get(name))
        if seconds is not None:
            return seconds

    return _UNKNOWN_RATE_LIMIT_WAIT


def _until(wait):
    """`` (until <UTC time>)`` for a wait in seconds, or "" if out of range."""
    try:
        until = datetime.fromtimestamp(time.time() + wait, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return ""
    return f" (until {until:%Y-%m-%d %H:%M:%S} UTC)"


def send_with_rate_limit(session, method, url, max_wait=None, **kwargs):
    """Send a request, waiting out HTTP 429 answers within ``max_wait`` seconds.

    The response is returned as it is, also for other HTTP errors, so callers
    keep their own status handling. A 429 whose wait would exceed the budget
    (default: ``DEFAULT_RATE_LIMIT_MAX_WAIT``) raises :class:`RateLimitError`.
    Other keyword arguments go to ``session.<method>``.
    """
    budget = DEFAULT_RATE_LIMIT_MAX_WAIT if max_wait is None else max_wait
    waited = 0
    send = getattr(session, method)

    while True:
        response = send(url, **kwargs)
        if response.status_code != 429:
            return response

        wait = rate_limit_wait(response)
        response.close()
        if waited + wait > budget:
            host = urlparse(url).netloc or url
            raise RateLimitError(
                f"Rate limit exceeded for {host}: the server asks to wait "
                f"{wait} s{_until(wait)}, more than the "
                f"maximum of {budget} s per request ({waited} s already "
                "waited). Try again later, or allow a longer wait for this "
                "request with max_wait.",
                url=url,
                retry_after=wait,
                max_wait=budget,
                response=response,
            )

        logger.info(
            "Rate limited by %s, waiting %d s (%d of %d s used)...",
            urlparse(url).netloc,
            wait,
            waited,
            budget,
        )
        time.sleep(wait)
        waited += wait


class ContentProvider:
    @classmethod
    def provider_info(cls):
        """Return metadata dict for --list-features. Override in subclasses."""
        return None

    @property
    def supports_metadata_extraction(self):
        """Whether this provider can extract spatial/temporal extent from repository metadata alone."""
        return False

    # Total seconds a single request may wait for rate limit (429) answers
    rate_limit_max_wait = DEFAULT_RATE_LIMIT_MAX_WAIT

    # URL -> ServiceUnavailableError of requests that met an outage and did not
    # succeed since. Many callers continue without the answer; this lets
    # ``find_provider`` and the extraction tell "down" from "not found".
    _outages = None

    # Files in the repository's file list larger than this (bytes) are not
    # downloaded; set per extraction, None for no limit
    _max_file_size = None

    def __init__(self):
        self.log = logging.getLogger("geoextent")

    @property
    def outage(self):
        """The first unresolved outage this provider met, or None."""
        return next(iter((self._outages or {}).values()), None)

    @property
    def no_answer(self):
        """True if a request ended without any answer from the server.

        For providers with several requests to one server: each further one
        would wait for its timeouts and retries, minutes in total.
        """
        return self.outage is not None and self.outage.status_code is None

    def _note_outage(self, exc, url):
        """Remember ``exc`` if it is an outage; return it as such, else None."""
        error = as_service_unavailable(exc, url, getattr(self, "name", "geoextent"))
        if error is not None:
            if self._outages is None:
                self._outages = {}
            self._outages[url] = error
        return error

    def _get(self, url, max_wait=None, **kwargs):
        """``session.get`` with the bounded 429 wait.

        Raises :class:`ServiceUnavailableError` if the service is down (HTTP
        502/503/504, no connection, timeout); other errors are returned.
        """
        return self._send_with_rate_limit("get", url, max_wait=max_wait, **kwargs)

    def _head(self, url, max_wait=None, **kwargs):
        """``session.head`` with the bounded 429 wait.

        Raises :class:`ServiceUnavailableError` if there is no answer; HTTP
        errors are returned.
        """
        return self._send_with_rate_limit("head", url, max_wait=max_wait, **kwargs)

    def _send_with_rate_limit(self, method, url, max_wait=None, **kwargs):
        """Send with ``self.session``; see :func:`send_with_rate_limit`."""
        budget = self.rate_limit_max_wait if max_wait is None else max_wait
        try:
            response = send_with_rate_limit(
                self.session, method, url, max_wait=budget, **kwargs
            )
            if response.status_code in _OUTAGE_STATUS:
                # A Cloudflare challenge can be a 503, but is not an outage
                self._raise_for_cloudflare_challenge(response, url)
                response.raise_for_status()
        except RequestException as e:
            error = self._note_outage(e, url)
            if error is None:
                raise
            if e.response is not None:
                if method == "head":
                    return e.response
                if kwargs.get("stream"):
                    # Nobody reads an error body; give the connection back
                    e.response.close()
            raise error
        if self._outages:
            self._outages.pop(url, None)
        return response

    def _raise_for_cloudflare_challenge(self, response, url):
        """Raise CloudflareBlockedError if ``response`` is a Cloudflare challenge.

        Cloudflare marks its bot check ("Just a moment...") with the response
        header ``cf-mitigated: challenge``; a plain 403 is not a challenge.
        """
        if (
            response.status_code in (403, 503)
            and response.headers.get("cf-mitigated", "").lower() == "challenge"
        ):
            raise CloudflareBlockedError(url, self.name, response.status_code)

    _seconds_until_reset = staticmethod(_seconds_until_reset)

    def _rate_limit_wait(self, response):
        """Seconds a 429 answer asks us to wait (at least 1)."""
        return rate_limit_wait(response)

    @staticmethod
    def _local_path_inside(folder, relative_path):
        """Local path for a repository file, or None if it would leave ``folder``.

        File names and paths come from the repository (its API, a directory
        listing, a Content-Disposition header), so a malicious or broken host
        could send absolute paths or ``..`` components; such files must not be
        written outside the download folder. Providers that save a file under
        a name from the server use this and skip the file on ``None``.
        """
        if not relative_path or os.path.isabs(relative_path):
            return None
        base = os.path.realpath(folder)
        local_path = os.path.realpath(os.path.join(base, relative_path))
        if os.path.commonpath([base, local_path]) != base or local_path == base:
            return None
        return local_path

    def _skip_large_files(self, files, subpath=None):
        """Leave out files over ``--max-file-size`` from a file list.

        Every provider that downloads calls this on its file list before the
        selection for ``--max-download-size``. A file of unknown size is kept.

        ``subpath`` is the path in the repository that the user asked for. If it
        is a single file, or (in) a File Geodatabase or Zarr store, the user
        named the dataset explicitly and its size does not matter.
        """
        if subpath:
            file_name = subpath.rsplit("/", 1)[-1]
            is_file = [f["name"].rsplit("/", 1)[-1] for f in files] == [file_name]
            if is_file or hf.directory_dataset_of(f"{subpath}/"):
                return files
        return hf.skip_large_files(files, self._max_file_size)[0]

    def _is_too_large(self, name, size):
        """True if a single download, such as an archive, is over ``--max-file-size``."""
        return not self._skip_large_files([{"name": name, "size": size}])

    def _share_download_limit(self, other):
        """Give a provider this one hands over to the same download limits.

        For providers that follow a reference to another provider (NFDI4Earth):
        the other provider downloads on behalf of the same
        extraction, so it counts against the same budget and, with the soft
        limit, raises for the CLI to ask the user.
        """
        other._download_budget = getattr(self, "_download_budget", None)
        other._download_size_soft_limit = getattr(
            self, "_download_size_soft_limit", False
        )
        other._max_file_size = self._max_file_size


class DoiProvider(ContentProvider):
    # Known DOI prefixes for this provider.  Used for fast offline matching
    # during provider selection — avoids slow DOI resolution via doi.org when
    # the target service is unreachable.  Override in subclasses.
    doi_prefixes = ()

    # DOI -> landing URL dict shared by the providers tried in one
    # ``find_provider`` call; ``None`` resolves via doi.org on every read.
    _doi_cache = None

    def __init__(self):
        super().__init__()  # Initialize parent class (includes logging)
        self.session = self._create_optimized_session()
        # Default chunk size for downloads (1MB)
        self.download_chunk_size = 1024 * 1024
        # Initialize parallel download manager (will be configured per provider)
        self.parallel_manager = None

    def _create_optimized_session(self):
        """Create an optimized session with connection pooling and retry strategy"""
        return create_session()

    def _check_download_budget(self):
        """Raise DownloadLimitReached if this extraction's limit is passed."""
        budget = getattr(self, "_download_budget", None)
        if budget is not None:
            budget.check()

    def _count_downloaded(self, nbytes):
        """Count received bytes against this extraction's download limit."""
        budget = getattr(self, "_download_budget", None)
        if budget is not None:
            budget.add(nbytes)

    def _download_limit_reached(self, exc):
        """Handle DownloadLimitReached from a download.

        With the soft limit (the CLI asks the user) the exception is raised
        again. Otherwise downloading stops, like files skipped by the size
        filter, and extraction goes on with the files already complete.
        """
        if getattr(self, "_download_size_soft_limit", False):
            raise exc
        budget = getattr(self, "_download_budget", None)
        if budget is None or not budget.reported:
            if budget is not None:
                budget.reported = True
            self.log.warning(
                "%s: stopped downloading after %s bytes, over the limit of %s "
                "bytes (--max-download-size); the size of some files was not "
                "known in advance. Extracting from the files downloaded "
                "completely.",
                self.name,
                f"{exc.estimated_size:,}",
                f"{exc.max_size:,}",
            )

    def _write_stream(self, response, filepath, chunk_size=8192, on_chunk=None):
        """Write a streamed response to ``filepath``, counting the bytes.

        For providers that make the request themselves (``self._request`` with
        a throttle, custom headers, ...) but should still respect the
        extraction's download limit. Call ``_check_download_budget()`` before
        making the request. Once the limit is passed, or if anything else
        fails, the partial file is removed and the exception raised.

        Args:
            response: streamed ``requests`` response
            filepath: local file path to save to
            chunk_size: size of the chunks to read
            on_chunk: optional function called with the size of each chunk
                (e.g. a progress bar update)

        Returns:
            int: number of bytes written
        """
        written = 0
        try:
            with open(filepath, "wb") as f:
                for chunk in response.iter_content(chunk_size=chunk_size):
                    if chunk:  # Filter out keep-alive chunks
                        f.write(chunk)
                        written += len(chunk)
                        self._count_downloaded(len(chunk))
                        if on_chunk is not None:
                            on_chunk(len(chunk))
        except BaseException:
            if os.path.exists(filepath):
                os.remove(filepath)
            raise
        finally:
            response.close()
        return written

    def _download_file_optimized(
        self, url, filepath, chunk_size=None, show_progress=False
    ):
        """
        Optimized file download with proper buffering and streaming.

        Received bytes count against the extraction's download limit; once it
        is passed, the partial file is removed and DownloadLimitReached raised.

        Args:
            url: URL to download from
            filepath: Local file path to save to
            chunk_size: Size of chunks to download (default: 1MB)
            show_progress: Whether to show download progress
        """
        if chunk_size is None:
            chunk_size = self.download_chunk_size

        self.log.debug(f"Downloading {url} to {filepath} with {chunk_size} byte chunks")
        self._check_download_budget()

        try:
            # Use streaming to avoid loading entire file into memory
            with self._get_with_rate_limit(url, stream=True) as response:
                # Get file size if available
                total_size = int(response.headers.get("content-length", 0))

                with open(filepath, "wb") as f:
                    downloaded = 0
                    for chunk in response.iter_content(chunk_size=chunk_size):
                        if chunk:  # Filter out keep-alive chunks
                            f.write(chunk)
                            downloaded += len(chunk)
                            self._count_downloaded(len(chunk))

                            if show_progress and total_size > 0:
                                progress = (downloaded / total_size) * 100
                                self.log.debug(f"Download progress: {progress:.1f}%")

                self.log.debug(f"Download completed: {downloaded} bytes")
                return downloaded

        except Exception as e:
            if not isinstance(e, DownloadLimitReached):
                self.log.error(f"Failed to download {url}: {e}")
            # Clean up partial file
            if os.path.exists(filepath):
                os.remove(filepath)
            raise

    def _is_geospatial_file(self, filename, additional_extensions=None):
        """
        Check if a file is likely to contain geospatial data based on its extension.

        Based on officially documented supported formats in README.md and CLI help,
        plus commonly encountered geospatial extensions.

        Args:
            filename: Name of the file to check
            additional_extensions: Set of additional file extensions to consider geospatial

        Returns:
            bool: True if file extension suggests geospatial content and the
            file is not a documentation file such as a README or LICENSE
        """
        # Single comprehensive list of geospatial file extensions
        geospatial_extensions = {
            # Core officially supported formats (documented in README.md and CLI)
            ".geojson",  # GeoJSON
            ".csv",  # Tabular data (potential coordinates)
            ".txt",  # Tab-delimited text (e.g. Darwin Core Archive occurrence files)
            ".shp",
            ".shx",
            ".dbf",
            ".prj",  # Shapefile components
            ".tif",
            ".tiff",
            ".geotiff",  # GeoTIFF
            ".gpkg",  # GeoPackage
            ".gpx",  # GPS Exchange Format
            ".gml",  # Geography Markup Language
            ".kml",
            ".kmz",  # Keyhole Markup Language
            ".fgb",  # FlatGeobuf
            # Additional commonly encountered geospatial extensions
            ".json",  # JSON files that might be GeoJSON
            ".nc",
            ".netcdf",  # NetCDF (often used for atmospheric/ocean data)
            ".asc",  # ASCII Grid (raster format)
            ".zip",
            ".tar",
            ".gz",
            ".rar",  # Archives that might contain geospatial data
            ".sqlite",
            ".db",  # Spatial databases (might be GeoPackage or SpatiaLite)
            ".las",
            ".laz",  # Point cloud (LAS/LAZ)
        }

        # Add any additional extensions provided by user
        if additional_extensions:
            geospatial_extensions = geospatial_extensions.union(
                {
                    ext.lower() if ext.startswith(".") else f".{ext.lower()}"
                    for ext in additional_extensions
                }
            )

        # Documentation files (README.txt, LICENSE, ...) are skipped by name,
        # even with an extension that is otherwise geospatial (.txt, .csv)
        stem = Path(filename).stem.lower()
        if stem in _DOCUMENTATION_FILE_STEMS or stem.startswith("readme"):
            return False

        file_ext = Path(filename).suffix.lower()
        return file_ext in geospatial_extensions

    def _filter_geospatial_files(
        self,
        files,
        skip_non_geospatial=False,
        max_size_mb=None,
        additional_extensions=None,
    ):
        """
        Filter files based on geospatial relevance and size constraints.

        Args:
            files: List of file dictionaries with 'name' and optionally 'size' keys
            skip_non_geospatial: If True, skip files that don't appear to be geospatial
            max_size_mb: Maximum total size in MB for all files combined
            additional_extensions: Set of additional file extensions to consider geospatial

        Returns:
            list: Filtered list of files
        """
        filtered_files = []
        total_size_bytes = 0
        max_size_bytes = max_size_mb * 1024 * 1024 if max_size_mb else None

        # First, separate geospatial and non-geospatial files
        geo_files = []
        non_geo_files = []

        for file_info in files:
            filename = file_info.get("name", "")
            if self._is_geospatial_file(filename, additional_extensions):
                geo_files.append(file_info)
            else:
                non_geo_files.append(file_info)

        # Sort by size (smaller files first for better sampling)
        def get_file_size(f):
            return f.get("size", 0)

        geo_files.sort(key=get_file_size)
        non_geo_files.sort(key=get_file_size)

        # Add geospatial files first (priority)
        for file_info in geo_files:
            file_size = file_info.get("size", 0)

            if (
                max_size_bytes is None
                or (total_size_bytes + file_size) <= max_size_bytes
            ):
                filtered_files.append(file_info)
                total_size_bytes += file_size
            else:
                self.log.warning(f"Skipping {file_info.get('name')} due to size limit")
                break

        # Add non-geospatial files if not skipping them and we have remaining space
        if not skip_non_geospatial:
            for file_info in non_geo_files:
                file_size = file_info.get("size", 0)

                if (
                    max_size_bytes is None
                    or (total_size_bytes + file_size) <= max_size_bytes
                ):
                    filtered_files.append(file_info)
                    total_size_bytes += file_size
                else:
                    self.log.warning(
                        f"Skipping {file_info.get('name')} due to size limit"
                    )
                    break

        if skip_non_geospatial and len(non_geo_files) > 0:
            self.log.info(
                f"Skipped {len(non_geo_files)} non-geospatial files due to --download-skip-nogeo option"
            )

        self.log.info(
            f"Selected {len(filtered_files)} files totaling {total_size_bytes / (1024*1024):.1f} MB"
        )
        return filtered_files

    def _setup_parallel_manager(self, max_workers=4):
        """Set up the parallel download manager with provider-specific settings."""

        class ProviderParallelManager(ParallelDownloadManager):
            def __init__(self, provider, max_workers, chunk_size):
                super().__init__(max_workers, chunk_size)
                self.provider = provider

            def _download_single_file(self, task):
                """Use the provider's optimized download method."""
                url, filepath, expected_size = task
                return self.provider._download_file_optimized(
                    url, filepath, self.chunk_size
                )

        self.parallel_manager = ProviderParallelManager(
            self, max_workers, self.download_chunk_size
        )

    def _should_use_parallel_downloads(self, file_list, max_workers):
        """
        Determine if parallel downloads would be beneficial.

        Criteria:
        - Parallel downloads enabled (max_workers > 1)
        - Multiple files (>= 2)
        - Total size > 10MB OR average file size > 1MB
        - Not too many files (to avoid overwhelming servers)
        """
        if max_workers <= 1:
            return False

        if len(file_list) < 2:
            return False

        if len(file_list) > 20:
            return False  # Too many files might overwhelm server

        total_size = sum(f.get("size", 0) for f in file_list)
        avg_size = total_size / len(file_list) if file_list else 0

        # Use parallel if total > 10MB or average file > 1MB
        return total_size > 10 * 1024 * 1024 or avg_size > 1024 * 1024

    def _download_files_batch(
        self,
        file_list,
        target_folder,
        show_progress=True,
        max_workers=4,
        progress_callback=None,
    ):
        """
        Download multiple files with automatic parallel/sequential selection.

        Args:
            file_list: List of file dictionaries with 'url', 'name', 'size'
            target_folder: Target directory
            show_progress: Whether to show progress bars
            max_workers: Maximum number of parallel workers
            progress_callback: Optional ProgressCallback for structured progress events

        Returns:
            Download statistics and results
        """
        if not file_list:
            return []

        # Set up parallel manager
        self._setup_parallel_manager(max_workers)

        # Prepare download tasks
        download_tasks = []
        for file_info in file_list:
            # Different providers have different URL structures
            url = (
                file_info.get("url")
                or file_info.get("download_url")
                or file_info.get("link")
            )
            name = file_info.get("name") or file_info.get("filename")
            size = file_info.get("size", 0)

            if url and name:
                # Sanitize filename to avoid directory traversal issues
                safe_name = name.replace("/", "_").replace("\\", "_")
                filepath = os.path.join(target_folder, safe_name)
                download_tasks.append((url, filepath, size))

        if not download_tasks:
            self.log.warning("No valid download tasks found")
            return []

        # Decide parallel vs sequential
        use_parallel = self._should_use_parallel_downloads(file_list, max_workers)

        if use_parallel:
            self.log.info(
                f"Using parallel downloads with {max_workers} workers for {len(download_tasks)} files"
            )
        else:
            self.log.info(f"Using sequential downloads for {len(download_tasks)} files")

        # Progress tracking
        total_bytes = sum(task[2] for task in download_tasks)

        if progress_callback:
            from geoextent.lib.progress import ProgressEvent, ProgressPhase

            completed_count = 0
            bytes_so_far = 0

            def _internal_progress_cb(task, result):
                nonlocal completed_count, bytes_so_far
                if result["success"]:
                    bytes_so_far += result["bytes_downloaded"]
                completed_count += 1
                progress_callback(
                    ProgressEvent(
                        phase=ProgressPhase.DOWNLOAD,
                        message="Downloading files",
                        current=completed_count,
                        total=len(download_tasks),
                        detail=os.path.basename(task[1]),
                        bytes_current=bytes_so_far,
                        bytes_total=total_bytes,
                    )
                )

            results = self.parallel_manager.download_files_parallel(
                download_tasks, _internal_progress_cb
            )
        elif show_progress:
            from tqdm import tqdm

            progress_bar = tqdm(
                total=total_bytes,
                desc="Downloading files",
                unit="B",
                unit_scale=True,
            )

            completed_count = 0

            def _tqdm_progress_cb(task, result):
                nonlocal completed_count
                if result["success"]:
                    progress_bar.update(result["bytes_downloaded"])
                completed_count += 1
                progress_bar.set_postfix(
                    {
                        "files": f"{completed_count}/{len(download_tasks)}",
                    }
                )

            results = self.parallel_manager.download_files_parallel(
                download_tasks, _tqdm_progress_cb
            )
            progress_bar.close()
        else:
            results = self.parallel_manager.download_files_parallel(download_tasks)

        # Files stopped by the download limit are not failures
        stopped = [
            r for r in results if isinstance(r.get("exception"), DownloadLimitReached)
        ]
        if stopped:
            self._download_limit_reached(stopped[0]["exception"])

        # Log results
        successful = sum(1 for r in results if r["success"])
        failed = len(results) - successful - len(stopped)

        self.log.info(f"Downloaded {successful} files successfully, {failed} failed")
        if stopped:
            self.log.info(
                f"Not downloaded because of the size limit: {len(stopped)} files"
            )

        if failed > 0:
            failed_files = [
                r["task"][1] for r in results if not r["success"] and r not in stopped
            ]
            self.log.warning(
                f"Failed downloads: {[os.path.basename(f) for f in failed_files]}"
            )

        return results

    def _request(self, url, throttle=False, max_wait=None, **kwargs):
        """GET ``url`` and raise for HTTP errors.

        HTTP 429 answers are waited out as long as the total waiting time of this
        call stays within ``max_wait`` seconds (default: ``rate_limit_max_wait``,
        60). If the server asks for more, :class:`RateLimitError` is raised at once
        instead of blocking. All other keyword arguments go to ``session.get``.
        """
        response = self._get_with_rate_limit(url, max_wait=max_wait, **kwargs)

        if throttle:
            budget = self.rate_limit_max_wait if max_wait is None else max_wait
            self._throttle(response, max_wait=budget)

        return response

    def _get_with_rate_limit(self, url, max_wait=None, **kwargs):
        """GET ``url`` (raising for HTTP errors), waiting out 429 within a budget."""
        response = self._get(url, max_wait=max_wait, **kwargs)
        if not response.ok:
            logger.debug("HTTP %s for %s", response.status_code, url)
            if kwargs.get("stream"):
                # Nobody reads an error body; give the connection back to the pool
                response.close()
            self._raise_for_cloudflare_challenge(response, url)
        response.raise_for_status()
        return response

    def _throttle(self, response, max_wait=None):
        """Pause between requests (``throttle=True``).

        Waits one second, or until the rate limit resets when the remaining quota
        is nearly used up. Never longer than ``max_wait``; a request that then
        hits the limit gets a clear error from :meth:`_request`.
        """
        if max_wait is None:
            max_wait = self.rate_limit_max_wait
        headers = response.headers

        remaining = None
        for name in ("x-ratelimit-remaining", "ratelimit-remaining"):  # Zenodo, Dryad
            try:
                remaining = int(headers[name])
                break
            except (KeyError, ValueError):
                continue

        wait = 1
        if remaining is not None and remaining < 2:
            for name in ("x-ratelimit-reset", "ratelimit-reset"):
                seconds = self._seconds_until_reset(headers.get(name))
                if seconds is not None:
                    wait = seconds
                    break

        wait = min(wait, max_wait)
        if wait > 0:
            logger.info("Throttling, sleeping %d s...", wait)
            time.sleep(wait)

    def _type_of_reference(self):
        if hf.doi_regexp.match(self.reference):
            return "DOI"
        elif hf.https_regexp.match(self.reference):
            return "Link"

    @property
    def get_url(self):

        if self._type_of_reference() == "DOI":
            doi = hf.doi_regexp.match(self.reference).group(2)

            cache = self._doi_cache
            if cache is not None:
                if doi not in cache:
                    cache[doi] = self._resolve_doi(doi)
                return cache[doi]
            return self._resolve_doi(doi)

        else:
            return self.reference

    def _resolve_doi(self, doi):
        """Request doi.org; return the landing URL, or the raw DOI on failure."""
        try:
            resp = self._request("https://doi.org/{}".format(doi))
            resp.raise_for_status()
        except HTTPError:
            return doi
        except Exception:
            # Network errors (ConnectionError, Timeout, etc.) during DOI
            # resolution — return the raw DOI so callers can still attempt
            # offline matching (prefix, hostname) without crashing.
            logger.debug("DOI resolution failed for %s, returning raw DOI", doi)
            return doi

        return resp.url


class DownloadBudget:
    """Count the bytes one extraction downloads against ``max_download_size``.

    The size filter before a download only knows the sizes a repository
    reports, and lets files of unknown size through uncounted. The budget
    counts the bytes as they arrive, so downloads stop once the total passes
    the limit. It is shared by parallel downloads, hence the lock.
    """

    def __init__(self, max_bytes, provider):
        self.max_bytes = max_bytes
        self.provider = provider
        self.received = 0
        self.exceeded = False
        self.reported = False
        self._lock = Lock()

    def check(self):
        """Raise DownloadLimitReached if the limit has been passed."""
        if self.exceeded:
            raise DownloadLimitReached(self.received, self.max_bytes, self.provider)

    def add(self, nbytes):
        """Count ``nbytes`` received; raise once the total passes the limit."""
        with self._lock:
            self.received += nbytes
            if self.received > self.max_bytes:
                self.exceeded = True
        self.check()


class ParallelDownloadManager:
    """Manager for parallel file downloads with progress tracking and error handling."""

    def __init__(self, max_workers=4, chunk_size=1024 * 1024):
        self.max_workers = max_workers
        self.chunk_size = chunk_size
        self.progress_lock = Lock()

    def download_files_parallel(self, download_tasks, progress_callback=None):
        """
        Download multiple files in parallel.

        Args:
            download_tasks: List of (url, filepath, expected_size) tuples
            progress_callback: Function to call with progress updates

        Returns:
            List of download results with success/failure status
        """
        if self.max_workers <= 1:
            # Fall back to sequential downloads
            return self._download_files_sequential(download_tasks, progress_callback)

        results = []

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            # Submit all download tasks
            future_to_task = {
                executor.submit(self._download_single_file, task): task
                for task in download_tasks
            }

            # Collect results as they complete
            for future in as_completed(future_to_task):
                task = future_to_task[future]
                try:
                    result = future.result()
                    results.append(
                        {
                            "task": task,
                            "success": True,
                            "bytes_downloaded": result,
                            "error": None,
                        }
                    )
                except Exception as e:
                    results.append(
                        {
                            "task": task,
                            "success": False,
                            "bytes_downloaded": 0,
                            "error": str(e),
                            "exception": e,
                        }
                    )

                # Update progress
                if progress_callback:
                    with self.progress_lock:
                        progress_callback(task, results[-1])

        return results

    def _download_files_sequential(self, download_tasks, progress_callback=None):
        """Fallback sequential download implementation."""
        results = []

        for task in download_tasks:
            try:
                result = self._download_single_file(task)
                download_result = {
                    "task": task,
                    "success": True,
                    "bytes_downloaded": result,
                    "error": None,
                }
            except Exception as e:
                download_result = {
                    "task": task,
                    "success": False,
                    "bytes_downloaded": 0,
                    "error": str(e),
                    "exception": e,
                }

            results.append(download_result)

            # Update progress
            if progress_callback:
                progress_callback(task, download_result)

        return results

    def _download_single_file(self, task):
        """
        Download a single file with error handling.
        This method should be overridden by providers to use their optimized download method.
        """
        url, filepath, expected_size = task
        # This is a placeholder - providers should override with their own download method
        raise NotImplementedError(
            "Providers should implement their own download method"
        )
