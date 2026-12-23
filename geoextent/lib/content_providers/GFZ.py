import json
import re
import os
import logging
from urllib.parse import quote, urljoin, urlparse
from bs4 import BeautifulSoup
from requests import HTTPError
from .providers import DoiProvider
from .. import datacite
from .. import helpfunctions as hf
from ..exceptions import DownloadLimitReached, NoDownloadsError

logger = logging.getLogger("geoextent")


class GFZ(DoiProvider):
    """Content provider for GFZ Data Services (dataservices.gfz.de)

    Supports DOIs with the prefix 10.5880 whose landing page is on
    dataservices.gfz.de (others, e.g. of the University of Cologne, share the
    prefix) and these landing pages (``/{doi}/{slug}``). Reads the data link
    from the landing page; without data files, the extent comes from the DOI's
    DataCite metadata (nuest/geoextent#153).

    The old site dataservices.gfz-potsdam.de no longer answers
    (nuest/geoextent#139); its ``showshort.php`` URLs are recognised only to
    give a clear error, because their IDs cannot be mapped to a DOI.
    """

    HOST = "dataservices.gfz.de"
    OLD_HOST = "dataservices.gfz-potsdam.de"
    DATAPUB_HOSTS = ("datapub.gfz.de", "datapub.gfz-potsdam.de")
    DATACITE_API = "https://api.datacite.org/dois/"

    doi_prefixes = ("10.5880/",)

    @classmethod
    def provider_info(cls):
        return {
            "name": "GFZ",
            "description": "GFZ Data Services is a curated research data repository for the geosciences domain, hosted at the GFZ German Research Centre for Geosciences in Potsdam. It has assigned DOIs to geoscientific datasets since 2004 and provides comprehensive consultation by domain scientists and IT specialists following FAIR principles.",
            "website": "https://dataservices.gfz.de/",
            "supported_identifiers": [
                "https://dataservices.gfz.de/{doi}/{slug}",
                "https://doi.org/10.5880/{id}",
                "10.5880/{id}",
            ],
            "doi_prefix": "10.5880",
            "examples": ["10.5880/GFZ.4.8.2023.004", "10.5880/fidgeo.2025.110"],
            "notes": "Only 10.5880 DOIs with a landing page on dataservices.gfz.de. Without data files, the extent comes from the DOI's DataCite metadata (geoLocations; Coverage or Collected dates), which not all records have.",
        }

    @property
    def supports_metadata_extraction(self):
        return True

    def __init__(self):
        super().__init__()
        self.host = {
            "hostname": [
                self.HOST,
                self.OLD_HOST,
            ]
        }
        # DOIs are case-insensitive; the new site's URLs use "gfz"
        self.gfz_doi_pattern = re.compile(
            r"10\.5880/GFZ\.(\d+\.\d+\.\d+\.\d+)", re.IGNORECASE
        )
        self.dataset_id = None
        self.doi = None
        self.landing_url = None
        self.name = "GFZ"

    def validate_provider(self, reference):
        """Validate if the reference is a supported GFZ Data Services identifier

        Args:
            reference (str): DOI, URL, or dataset identifier

        Returns:
            bool: True if valid GFZ reference, False otherwise
        """
        self.reference = reference

        # Check for GFZ DOI pattern
        doi_match = self.gfz_doi_pattern.search(reference)
        if doi_match:
            self.doi = "10.5880/GFZ." + doi_match.group(1)
            return True

        # Other DOIs with the prefix may belong to GFZ or not; the landing page
        # tells. DOIs are resolved only once per provider lookup.
        if self._type_of_reference() == "DOI":
            doi = hf.normalize_doi(reference)
            if doi.startswith("10.5880/"):
                url = self.get_url
                if urlparse(url).hostname == self.HOST:
                    self.doi, self.landing_url = doi, url
                    return True
            return False

        parsed = urlparse(reference)
        page_match = re.match(r"/(10\.5880/[^/]+)", parsed.path)
        if page_match and parsed.hostname == self.HOST:
            self.doi = page_match.group(1)
            return True

        # Old site: recognised only to fail with a clear message in download()
        if self.OLD_HOST in reference:
            # Extract dataset ID from showshort.php URLs
            showshort_match = re.search(r"showshort\.php\?id=([^&]+)", reference)
            if showshort_match:
                self.dataset_id = showshort_match.group(1)
                return True

        return False

    def _write_datacite_extent(self, folder):
        """Write the extent in the DOI's DataCite metadata as GeoJSON.

        Nothing is written if there is none.
        """
        try:
            response = self._request(self.DATACITE_API + quote(self.doi, safe=""))
        except HTTPError as e:
            if e.response.status_code != 404:
                raise
            logger.warning("DataCite has no metadata for %s", self.doi)
            return

        record = response.json()["data"]["attributes"]
        geometries = datacite.geometries(record.get("geoLocations"))
        time_range = datacite.time_range(record.get("dates"))
        if not geometries and not time_range:
            logger.warning(
                "The DataCite metadata of %s has no coordinates and no dates of "
                "the data",
                self.doi,
            )
            return

        properties = {"source": self.name, "doi": self.doi}
        if time_range:
            properties["start_time"], properties["end_time"] = time_range
        # A record with dates only gives one feature without geometry
        features = [
            {"type": "Feature", "geometry": geometry, "properties": properties}
            for geometry in geometries or [None]
        ]
        safe_doi = re.sub(r"[^a-zA-Z0-9_.-]", "_", self.doi)
        path = os.path.join(folder, f"gfz_{safe_doi}.geojson")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"type": "FeatureCollection", "features": features}, f)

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
        """Download data from GFZ Data Services

        Args:
            folder (str): Target directory for downloads
            throttle (bool): Whether to throttle requests (default: False)
            download_data (bool): Whether to download actual data (default: True);
                if not, the extent in the DataCite metadata is used
            show_progress (bool): Whether to show progress bars (default: True)

        Returns:
            str: Path to downloaded data directory
        """
        if max_download_method_seed is None:
            max_download_method_seed = hf.DEFAULT_DOWNLOAD_SAMPLE_SEED

        logger.info(f"Downloading from GFZ Data Services: {self.reference}")

        # Warning for download skip nogeo not being supported
        if download_skip_nogeo:
            logger.warning(
                "GFZ provider does not support selective file filtering. "
                "The --download-skip-nogeo option will be ignored. Files will be downloaded based on availability."
            )

        if self.dataset_id:
            raise ValueError(
                f"The old GFZ Data Services site ({self.OLD_HOST}) no longer "
                f"answers and its dataset ID {self.dataset_id} cannot be mapped "
                "to the new site. Use the dataset's DOI (10.5880/...) instead."
            )

        if not download_data:
            if self.doi:
                self._write_datacite_extent(folder)
            return folder

        # Use DOI resolution to get the correct landing page URL
        landing_url = self.landing_url or self.get_url
        logger.debug(f"Landing page URL: {landing_url}")

        # Fetch the landing page
        try:
            response = self._request(landing_url, throttle=throttle)
            soup = BeautifulSoup(response.text, "html.parser")

            # Extract DOI if not already available
            if not self.doi:
                doi_element = soup.find("meta", {"name": "citation_doi"})
                if doi_element:
                    self.doi = doi_element.get("content", "")
                    logger.debug(f"Extracted DOI: {self.doi}")

            if self._downloads_unavailable(soup):
                raise NoDownloadsError(
                    f"GFZ Data Services offers no downloads for {self.reference}"
                )

            # Find download URL
            download_url = self._extract_download_url(soup)
            if not download_url:
                message = "Could not find download URL on GFZ landing page"
                if self._landing_page_info(soup):
                    raise NoDownloadsError(message)
                # The page cannot be read, e.g. after a change of the site
                raise Exception(message)

            logger.debug(f"Download URL: {download_url}")

            # Create target directory
            if self.doi:
                folder_name = self.doi.replace("/", "_").replace(":", "_")
            else:
                folder_name = f"gfz_{self.dataset_id}"

            download_dir = os.path.join(folder, folder_name)
            os.makedirs(download_dir, exist_ok=True)

            # Download the data with size filtering
            self._download_files(
                download_url,
                download_dir,
                show_progress,
                max_size_bytes=max_size_bytes,
                max_download_method=max_download_method,
                max_download_method_seed=max_download_method_seed,
                progress_callback=progress_callback,
            )

            return download_dir

        except (DownloadLimitReached, NoDownloadsError):
            raise
        except Exception as e:
            logger.error(f"Error downloading GFZ dataset: {e}")
            raise

    @staticmethod
    def _page_state(soup):
        """Return the landing page state JSON of dataservices.gfz.de, or {}"""
        script = soup.find("script", attrs={"data-page": "app"})
        if script is None or not script.string:
            return {}
        try:
            return json.loads(script.string)
        except ValueError:
            return {}

    def _landing_page_info(self, soup):
        return self._page_state(soup).get("props", {}).get("landingPage") or {}

    def _downloads_unavailable(self, soup):
        return bool(self._landing_page_info(soup).get("downloads_unavailable"))

    def _extract_download_url(self, soup):
        """Extract download URL from GFZ landing page HTML

        Args:
            soup (BeautifulSoup): Parsed HTML of landing page

        Returns:
            str: Download URL or None if not found
        """
        ftp_url = self._landing_page_info(soup).get("ftp_url")
        if ftp_url and self._is_valid_download_url(ftp_url):
            return ftp_url

        # Look for download links in various patterns
        hosts = "|".join(re.escape(h) for h in self.DATAPUB_HOSTS)
        download_patterns = [
            # Direct download links
            rf'https://(?:{hosts})/download/[^"\'>\s]+',
            # FTP links
            rf'ftp://(?:{hosts})/[^"\'>\s]+',
        ]

        page_text = str(soup)
        for pattern in download_patterns:
            matches = re.findall(pattern, page_text)
            if matches:
                # Return the first valid download URL
                for match in matches:
                    if self._is_valid_download_url(match):
                        return match

        # Try to find download links in anchor tags
        for link in soup.find_all("a", href=True):
            href = link["href"]
            if any(domain in href for domain in self.DATAPUB_HOSTS):
                if "download" in href.lower() or href.endswith((".zip", ".tar", ".gz")):
                    return href

        return None

    def _is_valid_download_url(self, url):
        """Check if URL is a valid download URL

        Args:
            url (str): URL to validate

        Returns:
            bool: True if valid download URL
        """
        try:
            parsed = urlparse(url)
            return parsed.netloc in self.DATAPUB_HOSTS and (
                parsed.path.endswith((".zip", ".tar", ".gz", "/"))
                or "download" in parsed.path
            )
        except:
            return False

    def _download_files(
        self,
        download_url,
        target_dir,
        show_progress=True,
        max_size_bytes=None,
        max_download_method="ordered",
        max_download_method_seed=None,
        progress_callback=None,
        **kwargs,
    ):
        """Download files from the GFZ download URL

        Args:
            download_url (str): URL to download from
            target_dir (str): Target directory
            show_progress (bool): Whether to show progress bar
            **kwargs: Additional arguments
        """
        try:
            # Check if it's a directory listing or direct file
            response = self._request(download_url, throttle=True, stream=True)
            content_type = response.headers.get("content-type", "").lower()

            if "text/html" in content_type:
                # It's a directory listing, parse and download individual files
                self._download_from_directory_listing(
                    download_url,
                    target_dir,
                    show_progress,
                    max_size_bytes=max_size_bytes,
                    max_download_method=max_download_method,
                    max_download_method_seed=max_download_method_seed,
                    progress_callback=progress_callback,
                    **kwargs,
                )
            else:
                # It's a direct file download
                filename = self._get_filename_from_response(response, download_url)
                file_size = int(response.headers.get("content-length", 0))

                if self._is_too_large(filename, file_size):
                    return

                # Check size limit for single file download
                if (
                    max_size_bytes is not None
                    and file_size > 0
                    and file_size > max_size_bytes
                ):
                    logger.warning(
                        f"File {filename} ({file_size:,} bytes) exceeds size limit ({max_size_bytes:,} bytes). Skipping download."
                    )
                    return

                file_path = self._local_path_inside(target_dir, filename)
                if file_path is None:
                    logger.warning(
                        "Skipping %s: the file name from the GFZ server points "
                        "outside the download folder",
                        filename,
                    )
                    return
                try:
                    self._download_single_file(
                        response,
                        file_path,
                        show_progress,
                        progress_callback=progress_callback,
                        **kwargs,
                    )
                except DownloadLimitReached as e:
                    # Raised again with the soft limit, otherwise nothing to extract
                    self._download_limit_reached(e)

        except DownloadLimitReached:
            raise
        except Exception as e:
            logger.error(f"Error downloading files from {download_url}: {e}")
            raise

    def _download_from_directory_listing(
        self,
        listing_url,
        target_dir,
        show_progress=True,
        max_size_bytes=None,
        max_download_method="ordered",
        max_download_method_seed=None,
        progress_callback=None,
        **kwargs,
    ):
        """Download files from a directory listing page

        Args:
            listing_url (str): URL of directory listing
            target_dir (str): Target directory
            show_progress (bool): Whether to show progress bar
            **kwargs: Additional arguments
        """
        response = self._request(listing_url, throttle=True)
        soup = BeautifulSoup(response.text, "html.parser")

        # Ensure listing URL ends with / for proper urljoin behavior
        if not listing_url.endswith("/"):
            listing_url = listing_url + "/"

        # Find downloadable files (skip directories) and gather size information
        file_info = []
        for link in soup.find_all("a", href=True):
            href = link["href"]
            if not href.startswith("?") and not href.endswith("/") and href != "../":
                file_url = urljoin(listing_url, href)

                # Try to get file size by making a HEAD request
                try:
                    head_response = self._head(file_url, allow_redirects=True)
                    head_response.raise_for_status()
                    file_size = int(head_response.headers.get("content-length", 0))
                except:
                    file_size = 0  # Unknown size

                file_info.append({"name": href, "url": file_url, "size": file_size})

        if not file_info:
            logger.warning("No downloadable files found in directory listing")
            return

        logger.info(f"Found {len(file_info)} files in directory listing")

        file_info = self._skip_large_files(file_info)

        # Apply size filtering if specified
        if max_size_bytes is not None:
            if max_download_method_seed is None:
                max_download_method_seed = hf.DEFAULT_DOWNLOAD_SAMPLE_SEED

            selected_files, total_size, skipped_files = hf.filter_files_by_size(
                file_info,
                max_size_bytes,
                max_download_method,
                max_download_method_seed,
                provider_name=(
                    self.name
                    if getattr(self, "_download_size_soft_limit", False)
                    else None
                ),
            )

            if not selected_files:
                logger.warning("No files can be downloaded within the size limit")
                return

            logger.info(
                f"Size limit applied: downloading {len(selected_files)} of {len(file_info)} files ({total_size:,} bytes total)"
            )
            file_info = selected_files
        else:
            total_size = sum(f.get("size", 0) for f in file_info)
            logger.info(
                f"Downloading all {len(file_info)} files ({total_size:,} bytes total)"
            )

        # Download selected files
        for file_data in file_info:
            filename = file_data["name"]
            file_url = file_data["url"]
            try:
                logger.debug(f"Downloading file: {filename}")
                file_path = self._local_path_inside(target_dir, filename)
                if file_path is None:
                    logger.warning(
                        "Skipping %s: the file name from the GFZ server points "
                        "outside the download folder",
                        filename,
                    )
                    continue
                self._check_download_budget()
                file_response = self._request(file_url, throttle=True, stream=True)

                self._download_single_file(
                    file_response,
                    file_path,
                    show_progress,
                    progress_callback=progress_callback,
                    **kwargs,
                )

            except DownloadLimitReached as e:
                # Raised again with the soft limit, otherwise the files
                # downloaded completely are extracted
                self._download_limit_reached(e)
                break
            except Exception as e:
                logger.warning(f"Failed to download {filename}: {e}")
                continue

    def _download_single_file(
        self,
        response,
        file_path,
        show_progress=True,
        progress_callback=None,
        **kwargs,
    ):
        """Download a single file from response stream

        The bytes count against the extraction's download limit; once it is
        passed, the partial file is removed and DownloadLimitReached raised.

        Args:
            response: HTTP response object
            file_path (str): Path to save file
            show_progress (bool): Whether to show progress bar
            progress_callback: Optional ProgressCallback for structured progress events
            **kwargs: Additional arguments
        """
        total_size = int(response.headers.get("content-length", 0))

        if show_progress and total_size > 0:
            from tqdm import tqdm

            progress_bar = tqdm(
                total=total_size,
                unit="B",
                unit_scale=True,
                desc=os.path.basename(file_path),
            )
        else:
            progress_bar = None

        try:
            self._write_stream(
                response,
                file_path,
                on_chunk=progress_bar.update if progress_bar else None,
            )
        finally:
            if progress_bar:
                progress_bar.close()

        logger.debug(f"Downloaded: {file_path}")

    def _get_filename_from_response(self, response, url):
        """Extract filename from HTTP response or URL

        Args:
            response: HTTP response object
            url (str): Download URL

        Returns:
            str: Filename
        """
        # Try to get filename from Content-Disposition header
        content_disposition = response.headers.get("content-disposition", "")
        if "filename=" in content_disposition:
            filename = content_disposition.split("filename=")[1].strip("\"'")
            return filename

        # Fallback to URL path
        parsed_url = urlparse(url)
        filename = os.path.basename(parsed_url.path)
        if filename and filename != "/":
            return filename

        # Final fallback
        return "gfz_dataset.zip"
