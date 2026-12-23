import json
import re
import os
import logging
from urllib.parse import urlparse
from .providers import DoiProvider
from requests import HTTPError
from ..exceptions import AccessRefusedError, DownloadLimitReached
from .. import helpfunctions as hf

logger = logging.getLogger("geoextent")

# HTTP statuses that mean the server refuses the request
REFUSED_STATUS = (401, 403)


class RADAR(DoiProvider):
    """Content provider for RADAR (Research Data Repository) by FIZ Karlsruhe.

    RADAR is a cross-disciplinary repository for archiving and publishing
    German research data. It assigns DOIs via DataCite (prefix 10.35097/)
    and delivers all datasets as .tar archives.

    Supports:
    - DOI prefix: 10.35097/
    - Hostnames: www.radar-service.eu, radar.kit.edu
    - File list from the folder listing of the landing page and archive
      version from its JSON-LD, before the download
    """

    doi_prefixes = ("10.35097/",)

    @classmethod
    def provider_info(cls):
        return {
            "name": "RADAR",
            "description": "RADAR (Research Data Repository) is a cross-disciplinary research data repository operated by FIZ Karlsruhe. It provides DOI assignment and long-term archiving for German research institutions.",
            "website": "https://www.radar-service.eu/",
            "supported_identifiers": [
                "https://www.radar-service.eu/radar/en/dataset/{doi}",
                "https://doi.org/10.35097/{id}",
                "10.35097/{id}",
            ],
            "doi_prefix": "10.35097",
            "examples": [
                "10.35097/1871",
            ],
        }

    RADAR_BASE = "https://www.radar-service.eu"

    def __init__(self):
        super().__init__()
        self.host = {
            "hostname": [
                "www.radar-service.eu",
                "radar-service.eu",
                "radar.kit.edu",
            ]
        }
        self.doi_pattern = re.compile(r"10\.35097/")
        self.record_id = None
        self.name = "RADAR"

    def validate_provider(self, reference):
        """Validate if the reference is a supported RADAR identifier.

        Args:
            reference (str): DOI, URL, or dataset identifier

        Returns:
            bool: True if valid RADAR reference, False otherwise
        """
        self.reference = reference

        # Check for RADAR DOI prefix
        if self.doi_pattern.search(reference):
            return True

        # Check for RADAR hostnames in URL
        try:
            parsed = urlparse(reference)
            hostname = parsed.hostname or ""
        except Exception:
            hostname = ""

        if any(
            hostname == h or hostname.endswith("." + h) for h in self.host["hostname"]
        ):
            # Extract record ID from URL path
            # Patterns: /radar/en/dataset/{id}, /radar/de/dataset/{id}
            dataset_match = re.search(r"/radar/(?:en|de)/dataset/([^/?#]+)", reference)
            if dataset_match:
                self.record_id = dataset_match.group(1)
                return True

            # Pattern: /radar-backend/archives/{id}
            backend_match = re.search(r"/radar-backend/archives/([^/?#/]+)", reference)
            if backend_match:
                self.record_id = backend_match.group(1)
                return True

            # Accept any URL on RADAR hosts
            return True

        return False

    def _resolve_record_id(self):
        """Resolve the RADAR record ID from the reference if not already set."""
        if self.record_id:
            return self.record_id

        # If we have a DOI, resolve it to get the landing page URL
        url = self.get_url

        # Try to extract record ID from the resolved URL
        dataset_match = re.search(r"/radar/(?:en|de)/dataset/([^/?#]+)", url)
        if dataset_match:
            self.record_id = dataset_match.group(1)
            return self.record_id

        backend_match = re.search(r"/radar-backend/archives/([^/?#/]+)", url)
        if backend_match:
            self.record_id = backend_match.group(1)
            return self.record_id

        # Fallback: try the last path segment from the DOI suffix
        doi_match = re.search(r"10\.35097/([^\s]+)", self.reference)
        if doi_match:
            self.record_id = doi_match.group(1)
            return self.record_id

        raise ValueError(f"Could not resolve RADAR record ID from: {self.reference}")

    # Rows requested per page of the public folder listing
    FOLDER_PAGE_SIZE = 100

    # The listing is a DataTables server-side source. Without these column
    # parameters the server answers HTTP 400 (or 500).
    _FOLDER_COLUMNS = ("titleName", "size", "hasMetadata", "statusHtml", "")

    def _get_checked(self, url, **kwargs):
        """GET ``url``; a refused request (401/403) raises AccessRefusedError."""
        response = self._request(url, **kwargs)
        if response.status_code in REFUSED_STATUS:
            raise AccessRefusedError(url, self.name, response.status_code)
        response.raise_for_status()
        return response

    def _get_archive_info(self, record_id):
        """Read the archive version from the landing page JSON-LD.

        The landing page carries a schema.org ``DataDownload`` node whose
        ``contentUrl`` ends in ``/versions/{n}/content``. The listing
        ``/radar-backend/archives/{id}`` that used to give the version answers
        HTTP 403 (#141).

        Returns:
            str or None: the version, None if the page has no such node.
        """
        url = f"{self.RADAR_BASE}/radar/en/dataset/{record_id}"
        logger.debug(f"Fetching RADAR landing page: {url}")
        html = self._get_checked(url).text

        for block in re.findall(
            r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", html, re.S
        ):
            try:
                data = json.loads(block)
            except ValueError:
                continue
            nodes = data.get("@graph", [data]) if isinstance(data, dict) else data
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                if node.get("type", node.get("@type")) != "DataDownload":
                    continue
                content_url = node.get("schema:contentUrl") or node.get("contentUrl")
                match = re.search(r"/versions/([^/]+)/content", content_url or "")
                if match:
                    return match.group(1)
        return None

    def _list_folder(self, folder_id, prefix=""):
        """List the files below a folder with the public DataTables source.

        Returns:
            list: dicts with 'name' (path inside the dataset) and 'size'.
        """
        url = f"{self.RADAR_BASE}/radar/ajax/getFolderContent"
        files = []
        start = 0
        while True:
            params = {"draw": "1"}
            for i, column in enumerate(self._FOLDER_COLUMNS):
                params[f"columns[{i}][data]"] = column
                params[f"columns[{i}][name]"] = ""
                params[f"columns[{i}][searchable]"] = "true"
                params[f"columns[{i}][orderable]"] = "true" if i < 2 else "false"
                params[f"columns[{i}][search][value]"] = ""
                params[f"columns[{i}][search][regex]"] = "false"
            params.update(
                {
                    "order[0][column]": "0",
                    "order[0][dir]": "asc",
                    "start": str(start),
                    "length": str(self.FOLDER_PAGE_SIZE),
                    "search[value]": "",
                    "search[regex]": "false",
                    "folderId": folder_id,
                }
            )
            body = self._get_checked(url, params=params).json()
            rows = body.get("data", [])

            for row in rows:
                name = prefix + row.get("titleName", "")
                if row.get("contentType") == "folder":
                    files.extend(self._list_folder(row["id"], name + "/"))
                    continue
                # Every row repeats the file list of its whole folder in
                # `children`; the entry with the row's own id is the file.
                size = 0
                for child in row.get("children", []):
                    if child.get("id") == row.get("id"):
                        size = (child.get("binary") or {}).get("size", 0)
                files.append({"name": name, "size": size})

            start += len(rows)
            if not rows or start >= body.get("recordsTotal", 0):
                return files

    def _get_file_metadata(self):
        """Fetch the file list and the archive version of the dataset.

        Both come from public pages: the landing page (version) and the
        folder listing the page itself uses (names and sizes).

        Returns:
            tuple: (file_list, archive_version) where file_list is a list of
                   dicts with 'name' and 'size' keys, and archive_version is
                   the version string needed for the download URL (None if
                   the landing page does not name one).
        """
        record_id = self._resolve_record_id()
        archive_version = self._get_archive_info(record_id)
        file_list = self._list_folder(record_id)

        logger.debug(
            f"RADAR metadata: {len(file_list)} files, version={archive_version}"
        )
        return file_list, archive_version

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
    ):
        """Download data from RADAR.

        RADAR delivers all datasets as a single .tar archive.

        Args:
            folder (str): Target directory for downloads
            throttle (bool): Whether to throttle requests
            download_data (bool): Whether to download actual data
            show_progress (bool): Whether to show progress bars
            max_size_bytes (int): Maximum download size in bytes
            max_download_method (str): Method for size-limited downloads
            max_download_method_seed (int): Seed for random sampling
            download_skip_nogeo (bool): Skip if no geospatial files found
            download_skip_nogeo_exts (set): Additional geospatial extensions
            max_download_workers (int): Number of parallel download workers

        Returns:
            str: Path to downloaded data directory
        """
        if max_download_method_seed is None:
            max_download_method_seed = hf.DEFAULT_DOWNLOAD_SAMPLE_SEED

        logger.info(f"Downloading from RADAR: {self.reference}")

        if not download_data:
            logger.warning(
                "RADAR provider does not support metadata-only extraction. "
                "Using download_data=False will return no spatial extent information."
            )
            return folder

        # Fetch file metadata from backend API
        try:
            file_list, archive_version = self._get_file_metadata()
        except Exception as e:
            logger.error(f"Error fetching RADAR file metadata: {e}")
            raise

        # Check if archive contains geospatial files based on backend file listing
        if download_skip_nogeo and file_list:
            geo_files = [
                f
                for f in file_list
                if self._is_geospatial_file(f["name"], download_skip_nogeo_exts)
            ]
            if not geo_files:
                logger.warning(
                    "RADAR archive contains no geospatial files based on file "
                    "metadata. Skipping download (--download-skip-nogeo is enabled)."
                )
                return folder

        # The files come in one tar archive, so its size is compared with both limits
        total_size = sum(f.get("size", 0) for f in file_list)
        if self._is_too_large("RADAR archive", total_size):
            return folder
        if (
            max_size_bytes is not None
            and total_size > 0
            and total_size > max_size_bytes
        ):
            if getattr(self, "_download_size_soft_limit", False):
                from ..exceptions import DownloadSizeExceeded

                raise DownloadSizeExceeded(total_size, max_size_bytes, self.name)
            logger.warning(
                f"RADAR archive ({total_size:,} bytes) exceeds size limit "
                f"({max_size_bytes:,} bytes). Skipping download."
            )
            return folder

        # Build download URL
        record_id = self._resolve_record_id()
        if archive_version is not None:
            download_url = (
                f"{self.RADAR_BASE}/radar-backend/archives/{record_id}"
                f"/versions/{archive_version}/content"
            )
        else:
            # Fallback without version
            download_url = (
                f"{self.RADAR_BASE}/radar-backend/archives/{record_id}/content"
            )

        logger.debug(f"RADAR download URL: {download_url}")

        # Create target directory
        folder_name = f"radar_{record_id}"
        download_dir = os.path.join(folder, folder_name)
        os.makedirs(download_dir, exist_ok=True)

        # Download the tar archive
        tar_filename = f"{record_id}.tar"
        tar_path = os.path.join(download_dir, tar_filename)

        try:
            self._download_file_optimized(
                download_url, tar_path, show_progress=show_progress
            )
            logger.info(f"Downloaded RADAR archive to: {tar_path}")
        except DownloadLimitReached as e:
            # Raised again with the soft limit, otherwise skipped like an
            # archive whose known size is over the limit
            self._download_limit_reached(e)
            return folder
        except HTTPError as e:
            status = getattr(e.response, "status_code", None)
            if status in REFUSED_STATUS:
                raise AccessRefusedError(download_url, self.name, status) from e
            logger.error(f"Error downloading RADAR archive: {e}")
            raise
        except Exception as e:
            logger.error(f"Error downloading RADAR archive: {e}")
            raise

        return download_dir
