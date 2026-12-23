"""
Base class for git hosting platform content providers.

Provides a shared download orchestration for git platforms (GitHub, GitLab, etc.):
1. Parse URL → owner/repo/ref/path
2. Resolve ref if not specified (→ default branch, 1 API call)
3. List files in repo/path (1 API call)
4. Filter geospatial files using inherited _filter_geospatial_files()
5. Construct download URLs
6. Download files preserving directory structure

Subclasses implement four abstract methods:
- _parse_reference(url) → dict
- _get_default_branch(owner, repo) → str
- _list_files(owner, repo, ref, path) → list[dict]
- _get_raw_url(owner, repo, ref, path) → str
"""

import logging
import os
from abc import abstractmethod

from geoextent.lib import helpfunctions as hf
from geoextent.lib.content_providers.providers import DoiProvider
from geoextent.lib.exceptions import DownloadLimitReached

logger = logging.getLogger("geoextent")


class GitHostResponseError(Exception):
    """A git host API answered with something other than the expected JSON."""


# Environment variable with API tokens for further hosts: "host=token" pairs
# separated by commas or whitespace, e.g. "git.geomar.de=glpat-...,gitea.example.org=..."
GIT_TOKENS_ENV = "GEOEXTENT_GIT_TOKENS"


def host_tokens():
    """Tokens from ``GEOEXTENT_GIT_TOKENS`` as a dict of lower-case host to token."""
    tokens = {}
    for entry in os.environ.get(GIT_TOKENS_ENV, "").replace(",", " ").split():
        host, sep, token = entry.partition("=")
        host = host.strip().lower()
        if not sep or not host or not token:
            # Never log the entry itself: it may contain a token
            logger.warning(
                "Ignoring an entry in %s that is not of the form host=token",
                GIT_TOKENS_ENV,
            )
            continue
        tokens[host] = token
    return tokens


class GitHostProvider(DoiProvider):
    """Abstract base class for git hosting platform content providers."""

    # Git hosts are not DOI-based
    doi_prefixes = ()

    # Token handling (see _configure_auth): the environment variable with the
    # platform's own token and the only hosts that token is sent to. Tokens for
    # other hosts come from GEOEXTENT_GIT_TOKENS.
    token_env = None
    token_hosts = frozenset()

    def _auth_headers(self, token):
        """HTTP headers that authenticate API requests with ``token``."""
        return {"Authorization": f"token {token}"}

    def _token_for_host(self, hostname):
        """The API token meant for ``hostname``, or None."""
        hostname = (hostname or "").lower()
        token = host_tokens().get(hostname)
        if token:
            return token
        if self.token_env and hostname in self.token_hosts:
            return os.environ.get(self.token_env) or None
        return None

    def _configure_auth(self, scheme, hostname):
        """Add the token for ``hostname`` (if any) to ``self._api_headers``.

        Called only once the URL is accepted, so detection probes never carry
        a token, and never sends a token over plain HTTP.
        """
        token = self._token_for_host(hostname)
        if not token:
            return
        if scheme != "https":
            self.log.warning(
                "Not sending the API token for %s over unencrypted %s",
                hostname,
                scheme,
            )
            return
        self._api_headers.update(self._auth_headers(token))
        self.log.debug("Using an API token for %s", hostname)

    @staticmethod
    def _response_json(resp):
        """Parse a JSON API response, explaining HTML answers.

        Some hosts put a bot check (e.g. Anubis) in front of their API; it
        answers HTTP 200 with an HTML page that geoextent cannot pass.
        """
        try:
            return resp.json()
        except ValueError:
            content_type = resp.headers.get("Content-Type", "").lower()
            head = resp.text.lstrip()[:15].lower()
            if "html" in content_type or head.startswith(("<!doctype", "<html")):
                raise GitHostResponseError(
                    f"{resp.url} returned an HTML page instead of JSON "
                    f"(HTTP {resp.status_code}). The host probably protects its "
                    "API with a bot check that geoextent cannot pass; try again "
                    "later or use another source for this data."
                ) from None
            raise

    @property
    def supports_metadata_extraction(self):
        """Git hosts have no structured spatial metadata."""
        return False

    @abstractmethod
    def _parse_reference(self, url):
        """Parse a repository URL into components.

        Returns:
            dict with keys: owner, repo, ref (may be None), path (may be None)
        """

    @abstractmethod
    def _get_default_branch(self, owner, repo):
        """Fetch the default branch name from the API.

        Returns:
            str: branch name (e.g. "main", "master")
        """

    @abstractmethod
    def _list_files(self, owner, repo, ref, path=None):
        """List files in repository (or subdirectory).

        Returns:
            list of dict, each with keys: path, size, type
            Only blobs (files) should be returned.
        """

    @abstractmethod
    def _get_raw_url(self, owner, repo, ref, path):
        """Construct a raw file download URL (no API call).

        Returns:
            str: URL to download the file content
        """

    def download(
        self,
        folder,
        throttle=False,
        download_data=True,
        show_progress=True,
        max_size_bytes=None,
        max_download_method="ordered",
        max_download_method_seed=None,
        download_skip_nogeo=False,
        download_skip_nogeo_exts=None,
        max_download_workers=4,
        progress_callback=None,
        **kwargs,
    ):
        """Download geospatial files from a git repository.

        Orchestrates: parse URL → resolve ref → list files → filter → download.
        Preserves directory structure so co-located files (e.g. shapefile
        components) remain together.
        """
        if max_download_method_seed is None:
            max_download_method_seed = hf.DEFAULT_DOWNLOAD_SAMPLE_SEED

        if not download_data:
            self.log.warning(
                "%s provider does not have geospatial metadata. "
                "Using download_data=False may result in limited or no spatial "
                "extent information. Consider using download_data=True.",
                self.name,
            )
            return

        # 1. Parse URL
        parsed = self._parse_reference(self.reference)
        owner = parsed["owner"]
        repo = parsed["repo"]
        ref = parsed.get("ref")
        subpath = parsed.get("path")

        # 2. Resolve ref if not specified
        if not ref:
            ref = self._get_default_branch(owner, repo)
            self.log.debug("Resolved default branch: %s", ref)

        # 3. List files
        self.log.debug("Listing files in %s/%s@%s path=%s", owner, repo, ref, subpath)
        all_files = self._list_files(owner, repo, ref, subpath)
        self.log.info("Found %d files in %s/%s", len(all_files), owner, repo)

        if not all_files:
            self.log.warning("No files found in %s/%s", owner, repo)
            return

        # 4. Filter geospatial files
        # Build file list in the format expected by _filter_geospatial_files
        file_list = [{"name": f["path"], "size": f.get("size", 0)} for f in all_files]

        file_list = self._skip_large_files(file_list, subpath)

        if download_skip_nogeo:
            file_list = self._filter_geospatial_files(
                file_list,
                skip_non_geospatial=True,
                additional_extensions=download_skip_nogeo_exts,
            )
        else:
            file_list = self._filter_geospatial_files(
                file_list,
                skip_non_geospatial=False,
                additional_extensions=download_skip_nogeo_exts,
            )

        # 5. Apply size filtering if specified
        if max_size_bytes is not None:
            selected_files, total_size, skipped_files = hf.filter_files_by_size(
                file_list,
                max_size_bytes,
                max_download_method,
                max_download_method_seed,
            )
            if not selected_files:
                self.log.warning("No files can be downloaded within the size limit")
                return
            file_list = selected_files
        else:
            total_size = sum(f.get("size", 0) for f in file_list)

        if not file_list:
            self.log.warning("No files selected for download after filtering")
            return

        # 6. Download files preserving directory structure
        # Strip common subpath prefix so files are relative to the target dir
        strip_prefix = (subpath + "/") if subpath else ""

        self.log.info(
            "Starting download of %d files from %s/%s (%d bytes total)",
            len(file_list),
            owner,
            repo,
            total_size,
        )

        downloaded_count = 0
        for file_info in file_list:
            file_path = file_info["name"]
            url = self._get_raw_url(owner, repo, ref, file_path)

            # Build local path preserving directory structure
            relative_path = file_path
            if strip_prefix and relative_path.startswith(strip_prefix):
                relative_path = relative_path[len(strip_prefix) :]

            local_path = self._local_path_inside(folder, relative_path)
            if local_path is None:
                self.log.warning(
                    "Skipping %s: the path from the %s API points outside the "
                    "download folder",
                    file_path,
                    self.name,
                )
                continue
            os.makedirs(os.path.dirname(local_path), exist_ok=True)

            try:
                self._download_file_optimized(url, local_path)
                downloaded_count += 1
            except DownloadLimitReached as e:
                self._download_limit_reached(e)
                break
            except Exception as e:
                self.log.warning("Failed to download %s: %s", file_path, e)

        self.log.info(
            "Downloaded %d/%d files from %s/%s",
            downloaded_count,
            len(file_list),
            owner,
            repo,
        )
