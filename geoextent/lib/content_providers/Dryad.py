from pathlib import Path
from requests import HTTPError
import urllib.parse
from .providers import DoiProvider
from ..exceptions import (
    AccessRefusedError,
    DownloadLimitReached,
    ServiceUnavailableError,
)
from .. import helpfunctions as hf
from ..extent import *

_ACCOUNT_HELP = (
    "Dryad requires an API account for downloads. Create one at "
    "https://datadryad.org/account and set the environment variables "
    "DRYAD_CLIENT_ID and DRYAD_CLIENT_SECRET."
)


class Dryad(DoiProvider):
    doi_prefixes = ("10.5061/dryad",)
    _token_url = "https://datadryad.org/oauth/token"

    @classmethod
    def provider_info(cls):
        return {
            "name": "Dryad",
            "description": "Dryad is a nonprofit curated general-purpose repository that makes research data discoverable, freely reusable, and citable with DOIs. It specializes in data underlying scientific publications and accepts data in any file format from any field of research under Creative Commons Zero waiver.",
            "website": "https://datadryad.org/",
            "supported_identifiers": [
                "https://datadryad.org/stash/dataset/doi:{doi}",
                "https://doi.org/10.5061/dryad.{id}",
                "10.5061/dryad.{id}",
            ],
            "doi_prefix": "10.5061/dryad",
            "examples": [
                "https://datadryad.org/stash/dataset/doi:10.5061/dryad.0k6djhb7x"
            ],
        }

    def __init__(self):
        super().__init__()
        self.log = logging.getLogger("geoextent")
        self.host = {
            "hostname": [
                "https://datadryad.org/stash/dataset/",
                "http://datadryad.org/stash/dataset/",
                "https://datadryad.org/dataset/",
                "http://datadryad.org/dataset/",
            ],
            "api": "https://datadryad.org/api/v2/datasets/",
        }
        self.reference = None
        self.record_id = None
        self.record_id_html = None
        self.name = "Dryad"
        self.throttle = False
        self._token = None

    @property
    def _credentials(self):
        """Client ID and secret of the user's Dryad API account, or None."""
        client_id = os.environ.get("DRYAD_CLIENT_ID")
        secret = os.environ.get("DRYAD_CLIENT_SECRET")
        return (client_id, secret) if client_id and secret else None

    def _get_token(self):
        """Log in with the API account, once per provider instance.

        Tokens last 10 hours. Redirects are not followed, so that the secret
        is sent to this address only.
        """
        if self._token is None:
            client_id, secret = self._credentials
            response = self._send_with_rate_limit(
                "post",
                self._token_url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": secret,
                },
                allow_redirects=False,
            )
            if response.status_code != 200:
                raise AccessRefusedError(
                    self._token_url,
                    self.name,
                    response.status_code,
                    "Dryad: login with the API account failed (HTTP "
                    f"{response.status_code}). Check the environment variables "
                    "DRYAD_CLIENT_ID and DRYAD_CLIENT_SECRET.",
                )
            self._token = response.json()["access_token"]
        return self._token

    def _request(self, url, **kwargs):
        """GET ``url``, logged in if an API account is configured.

        Dryad only allows downloads with an API account (#158). The token goes
        to Dryad only: requests drops it when a download is redirected to the
        file storage.
        """
        address = urllib.parse.urlparse(url)
        if (
            self._credentials
            and address.scheme == "https"
            and address.netloc == "datadryad.org"
        ):
            kwargs["headers"] = {
                **(kwargs.get("headers") or {}),
                "Authorization": f"Bearer {self._get_token()}",
            }
        try:
            return super()._request(url, **kwargs)
        except HTTPError as e:
            if e.response is None or e.response.status_code != 401:
                raise
            e.response.close()
            # With an account, the default message of the exception fits
            message = None if self._credentials else _ACCOUNT_HELP
            raise AccessRefusedError(url, self.name, 401, message) from e

    def _downloadable_files(self, files):
        """The files that have a download link, as (file, URL) pairs.

        Dryad leaves out the link if the current user may not download a file.
        """
        available = []
        for file_data in files:
            link = file_data["_links"].get("stash:download")
            if link is None:
                self.log.warning(
                    "Skipping %s: Dryad offers no download link", file_data["path"]
                )
                continue
            available.append((file_data, "https://datadryad.org" + link["href"]))
        if files and not available:
            message = (
                f"Dryad: there is no download link for the files of {self.record_id}."
            )
            if not self._credentials:
                message += f" {_ACCOUNT_HELP}"
            raise AccessRefusedError(self.get_url, self.name, None, message)
        return available

    def validate_provider(self, reference):
        self.reference = reference
        url = self.get_url
        if any([url.startswith(p) for p in self.host["hostname"]]):
            # Extract the part after the hostname
            for hostname in self.host["hostname"]:
                if url.startswith(hostname):
                    remaining_path = url[len(hostname) :]
                    break

            # Check if there's actually a DOI or meaningful identifier
            if (
                not remaining_path
                or remaining_path == "/"
                or len(remaining_path.strip("/")) == 0
            ):
                return False

            # Check if it looks like a valid DOI pattern
            if "doi:" in remaining_path:
                # Extract DOI after "doi:" prefix
                doi_part = remaining_path.split("doi:")[-1].strip("/")
                if not doi_part or len(doi_part) < 5:  # Minimal DOI length
                    return False
                # Remove the doi: prefix and use just the DOI
                self.record_id = "doi:" + doi_part
            elif remaining_path.startswith("10."):
                # Check for complete DOI starting with "10."
                if len(remaining_path.split(".")) < 2 or len(remaining_path) < 10:
                    return False
                # Extract DOI from the last two path components
                self.record_id = url.rsplit("/")[-2] + "/" + url.rsplit("/")[-1]
            else:
                return False

            self.record_id_html = urllib.parse.quote(self.record_id, safe="")
            return True
        else:
            return False

    def _get_metadata(self):
        if self.validate_provider:
            try:
                resp = self._request(
                    "{}{}".format(
                        self.host["api"],
                        self.record_id_html,
                    ),
                    headers={"accept": "application/json"},
                    throttle=self.throttle,
                )
                self.record = resp.json()
            except (AccessRefusedError, ServiceUnavailableError):
                raise
            except Exception:
                m = "The Dryad dataset : " + self.get_url + " does not exist"
                self.log.warning(m)
                raise HTTPError(m)

            latest_version = self.record["_links"]["stash:version"]["href"]

            try:
                resp = self._request(
                    "{}{}{}".format(
                        "https://datadryad.org",
                        latest_version,
                        "/files",
                    ),
                    headers={"accept": "application/json"},
                    throttle=self.throttle,
                )
                self.record2 = resp.json()
            except Exception as e:
                self.log.debug("Dryad API error: %s", e)
                raise

            return self.record2

        else:
            raise ValueError("Invalid content provider")

    @property
    def _get_file_links(self):
        try:
            record = self._get_metadata()
        except ValueError as e:
            raise Exception(e)

        try:
            files = record["_embedded"]["stash:files"]
        except Exception:
            m = "This record does not have Open Access files. Verify the Access rights of the record."
            self.log.warning(m)
            raise ValueError(m)

        return [[link, j["path"]] for j, link in self._downloadable_files(files)]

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
        from tqdm import tqdm

        if max_download_method_seed is None:
            max_download_method_seed = hf.DEFAULT_DOWNLOAD_SAMPLE_SEED

        self.throttle = throttle

        # Dryad now supports selective file filtering when bulk ZIP download is not available!

        if not download_data:
            self.log.warning(
                "Dryad provider does not have geospatial metadata. "
                "Using download_data=False may result in limited or no spatial extent information. "
                "Consider using download_data=True to download actual data files for better geospatial extraction."
            )
            return

        self.log.debug("Downloading Dryad dataset id: {} ".format(self.record_id))
        # Check if filtering is requested and try individual file download first for filtering
        use_individual_files = (
            download_skip_nogeo
            or max_size_bytes is not None
            or self._max_file_size is not None
            or max_download_method != "ordered"
        )

        if not use_individual_files:
            # Try bulk ZIP download first if no filtering is needed
            try:
                download_url = self.host["api"] + self.record_id_html + "/download"

                with tqdm(
                    desc=f"Downloading Dryad dataset {self.record_id}",
                    unit="B",
                    unit_scale=True,
                ) as pbar:
                    pbar.set_postfix_str("Downloading dataset.zip (bulk)")

                    self._check_download_budget()
                    resp = self._request(
                        download_url,
                        throttle=self.throttle,
                        stream=True,
                    )
                    filename = "dataset.zip"
                    filepath = os.path.join(folder, filename)

                    self._write_stream(resp, filepath, on_chunk=pbar.update)

                self.log.info(f"Downloaded Dryad dataset {self.record_id} as ZIP file")
                return

            except DownloadLimitReached as e:
                # Raised again with the soft limit, otherwise nothing to extract
                self._download_limit_reached(e)
                return
            except HTTPError as e:
                if (
                    e.response.content
                    != b"The dataset is too large for zip file generation. Please download each file individually."
                ):
                    m = "The Dryad dataset : " + self.get_url + " cannot be accessed"
                    self.log.warning(m)
                    raise HTTPError(m)
                # Continue to individual file download
                self.log.info(
                    "Dataset too large for ZIP, downloading individual files..."
                )
            except ValueError as e:
                raise Exception(e)

        # Download individual files (with filtering support)
        self.log.info("Downloading individual files with filtering support...")

        try:
            # Get file information with sizes from metadata
            try:
                metadata = self._get_metadata()
                files = self._downloadable_files(
                    metadata.get("_embedded", {}).get("stash:files", [])
                )

                # Build file info list with proper structure for filtering
                file_info = []
                with tqdm(
                    total=len(files),
                    desc=f"Processing Dryad metadata for {self.record_id}",
                    unit="file",
                    leave=False,
                ) as metadata_pbar:
                    for file_data, file_link in files:
                        file_path = file_data["path"]
                        file_size = file_data.get("size", 0)  # Size in bytes
                        file_name = Path(file_path).name

                        file_info.append(
                            {
                                "name": file_name,
                                "url": file_link,
                                "path": file_path,
                                "size": file_size,
                            }
                        )

                        metadata_pbar.set_postfix_str(
                            f"Processing {file_name} ({file_size:,} bytes)"
                        )
                        metadata_pbar.update(1)

            except AccessRefusedError:
                raise
            except Exception as metadata_error:
                self.log.warning(
                    f"Could not get file metadata: {metadata_error}, falling back to simple download"
                )
                # Fallback to original method without filtering
                download_links = self._get_file_links
                file_info = [
                    {"name": Path(path).name, "url": link, "path": path, "size": 0}
                    for link, path in download_links
                ]

            if not file_info:
                self.log.warning(f"No files found for Dryad dataset {self.record_id}")
                return

            # Files belong together by their path, "name" has no folder
            kept = self._skip_large_files(
                [{"name": f["path"], "size": f["size"], "file": f} for f in file_info]
            )
            file_info = [f["file"] for f in kept]

            # Apply geospatial filtering if requested
            if download_skip_nogeo:
                filtered_files = self._filter_geospatial_files(
                    file_info,
                    skip_non_geospatial=download_skip_nogeo,
                    max_size_mb=None,  # Don't apply size limit here
                    additional_extensions=download_skip_nogeo_exts,
                )
            else:
                filtered_files = file_info

            # Apply size filtering if specified
            if max_size_bytes is not None:
                selected_files, filtered_total_size, skipped_files = (
                    hf.filter_files_by_size(
                        filtered_files,
                        max_size_bytes,
                        max_download_method,
                        max_download_method_seed,
                        provider_name=(
                            self.name
                            if getattr(self, "_download_size_soft_limit", False)
                            else None
                        ),
                    )
                )
                if not selected_files:
                    self.log.warning("No files can be downloaded within the size limit")
                    return
                file_info = selected_files
                total_size = filtered_total_size
            else:
                file_info = filtered_files
                total_size = sum(f.get("size", 0) for f in file_info)

            if not file_info:
                self.log.warning(f"No files selected for download after filtering")
                return

            # Log download summary before starting
            self.log.info(
                f"Starting download of {len(file_info)} files from Dryad dataset {self.record_id} ({total_size:,} bytes total)"
            )

            # Download individual files with progress bar
            with tqdm(
                total=total_size,
                desc=f"Downloading Dryad dataset {self.record_id}",
                unit="B",
                unit_scale=True,
            ) as pbar:
                downloaded_count = 0
                for i, file_data in enumerate(file_info, 1):
                    file_link = file_data["url"]
                    file_path = file_data["path"]
                    file_size = file_data.get("size", 0)
                    file_name = file_data.get("name", Path(file_path).name)

                    pbar.set_postfix_str(f"File {i}/{len(file_info)}: {file_name}")

                    filepath = self._local_path_inside(folder, file_path)
                    if filepath is None:
                        self.log.warning(
                            "Skipping %s: the path from the Dryad API points "
                            "outside the download folder",
                            file_path,
                        )
                        continue

                    try:
                        self._check_download_budget()
                        resp = self._request(
                            file_link,
                            throttle=self.throttle,
                            stream=True,
                        )
                        os.makedirs(os.path.dirname(filepath), exist_ok=True)

                        self._write_stream(resp, filepath, on_chunk=pbar.update)
                    except DownloadLimitReached as e:
                        # Raised again with the soft limit, otherwise the
                        # files downloaded completely are extracted
                        self._download_limit_reached(e)
                        break

                    downloaded_count += 1
                    self.log.debug(
                        f"Downloaded Dryad file {i}/{len(file_info)}: {file_path}"
                    )

            self.log.info(
                f"Downloaded {downloaded_count} of {len(file_info)} files from Dryad dataset {self.record_id} ({total_size} bytes selected)"
            )

        except ValueError as e:
            raise Exception(e)
