"""
eLTER Digital Asset Register (DAR) content provider for geoextent.

The DAR (https://dar.elter-ri.eu/) is the eLTER catalogue of datasets, built
on Invenio. It took over eLTER's dataset records when DEIMS-SDR stopped
serving them (nuest/geoextent#140, #146). It has two record types with their
own APIs (not InvenioRDM's ``/api/records``):

- ``datasets``: data held in the DAR, DOI prefix 10.71900
- ``external-datasets``: descriptions of data held elsewhere (e.g. B2SHARE)

Supported identifiers:
- https://dar.elter-ri.eu/datasets/{id}, https://dar.elter-ri.eu/external-datasets/{id}
- the same under https://dar.elter-ri.eu/api/
- DOIs 10.71900/...

The extent comes from the record metadata: ``geoLocations`` (points and
bounding boxes) and ``temporalCoverages`` (earliest start, latest end). For
``datasets`` the data files (``/api/datasets/{id}/files``) are downloaded too
(with ``download_data``) and the metadata extent is written next to them.
A record without ``geoLocations`` falls back to the boundary of its DEIMS-SDR
site (``siteReferences``) when the metadata is used; the result then has a
``followed`` entry.

With ``download_data`` and ``follow`` (the defaults), the references of a record
to the data held elsewhere (DOIs in ``alternateIdentifiers``, a record URI in
``externalSourceInformation``) are followed to supported providers, such as
B2SHARE, and the extent comes from the data files. If no reference can be
followed, the record metadata is used. Disable with ``--no-follow``.
"""

import json
import logging
import os
import re
import shutil
from urllib.parse import urlparse

import requests
from tqdm import tqdm

from geoextent.lib import helpfunctions as hf
from geoextent.lib.exceptions import (
    DownloadLimitReached,
    DownloadSizeExceeded,
    ServiceUnavailableError,
)

from geoextent.lib.content_providers.providers import (
    DoiProvider,
    create_session,
)

logger = logging.getLogger("geoextent")

_DAR_BASE = "https://dar.elter-ri.eu"

# Invenio record IDs look like "3a22g-vn835"
_RECORD_URL_RE = re.compile(
    r"https?://dar\.elter-ri\.eu/(?:api/)?(datasets|external-datasets)/"
    r"([a-z0-9]{5}-[a-z0-9]{5})/?(?:[?#].*)?$",
    re.IGNORECASE,
)
_DOI_RE = re.compile(r"(?:^|doi\.org/)(10\.71900/[^\s/?#]+)$", re.IGNORECASE)


class ELTERDAR(DoiProvider):
    """Content provider for the eLTER Digital Asset Register."""

    doi_prefixes = ("10.71900/",)

    @classmethod
    def provider_info(cls):
        return {
            "name": "eLTER DAR",
            "description": "The eLTER Digital Asset Register (DAR) is the catalogue of datasets of the European Long-Term Ecosystem, critical zone and socio-ecological Research Infrastructure (eLTER RI). It holds datasets of its own and describes datasets held in other repositories, with their locations (points, bounding boxes) and temporal coverage.",
            "website": "https://dar.elter-ri.eu/",
            "supported_identifiers": [
                "https://dar.elter-ri.eu/datasets/{id}",
                "https://dar.elter-ri.eu/external-datasets/{id}",
                "https://dar.elter-ri.eu/api/datasets/{id}",
                "https://dar.elter-ri.eu/api/external-datasets/{id}",
                "10.71900/{id}",
            ],
            "doi_prefix": "10.71900",
            "examples": [
                "10.71900/n7gp-1794",
                "https://dar.elter-ri.eu/external-datasets/ab96a-fyv60",
            ],
            "notes": "The extent comes from the record's geoLocations and temporalCoverages. References to data held elsewhere (e.g. B2SHARE DOIs) are followed to supported providers; disable with --no-follow.",
        }

    @property
    def supports_metadata_extraction(self):
        return True

    def __init__(self):
        super().__init__()
        self.name = "eLTER DAR"
        self.reference = None
        self.record_type = None  # "datasets" or "external-datasets"
        self.record_id = None
        self.doi = None
        self.session = create_session()
        self.session.headers.update({"Accept": "application/json"})

    def validate_provider(self, reference):
        """Check if the reference is a DAR record URL or DOI (no network)."""
        self.reference = reference
        self.record_type = None
        self.record_id = None
        self.doi = None

        m = _RECORD_URL_RE.search(reference.strip())
        if m:
            self.record_type = m.group(1).lower()
            self.record_id = m.group(2).lower()
            return True

        m = _DOI_RE.search(reference.strip())
        if m:
            self.doi = m.group(1).lower()
            return True

        return False

    def _resolve_doi(self):
        """Find the record a DOI points to by following doi.org."""
        response = self._get(f"https://doi.org/{self.doi}", timeout=30)
        response.raise_for_status()
        m = _RECORD_URL_RE.search(response.url)
        if not m:
            raise ValueError(
                f"DOI {self.doi} does not resolve to an eLTER DAR record "
                f"({response.url})"
            )
        self.record_type = m.group(1).lower()
        self.record_id = m.group(2).lower()

    def _fetch_record(self):
        """Return the record JSON from the DAR API."""
        if self.record_id is None:
            self._resolve_doi()
        url = f"{_DAR_BASE}/api/{self.record_type}/{self.record_id}"
        logger.debug("Fetching eLTER DAR record from %s", url)
        response = self._get(url, timeout=30)
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _parse_files(files_response):
        """Return ``{name, url, size}`` for the completed files of a files listing."""
        files = []
        for entry in files_response.get("entries") or []:
            content_url = (entry.get("links") or {}).get("content")
            if entry.get("status") != "completed" or not content_url:
                continue
            files.append(
                {
                    "name": entry["key"],
                    "url": content_url,
                    "size": entry.get("size") or 0,
                }
            )
        return files

    def _list_files(self):
        """Return the files of a ``datasets`` record from the DAR files API."""
        url = f"{_DAR_BASE}/api/{self.record_type}/{self.record_id}/files"
        logger.debug("Listing eLTER DAR files from %s", url)
        response = self._get(url, timeout=30)
        response.raise_for_status()
        return self._parse_files(response.json())

    def _download_own_files(
        self,
        folder,
        throttle,
        show_progress,
        max_size_bytes,
        max_download_method,
        max_download_method_seed,
        download_skip_nogeo,
        download_skip_nogeo_exts,
    ):
        """Download the data files of a DAR ``datasets`` record into ``folder``."""
        try:
            files = self._list_files()
        except requests.RequestException as e:
            logger.warning(
                "eLTER DAR: could not list the files of %s (%s), using the record "
                "metadata",
                self.record_id,
                e,
            )
            return
        if not files:
            logger.info("eLTER DAR record %s has no public files", self.record_id)
            return

        files = self._skip_large_files(files)

        if download_skip_nogeo:
            files = self._filter_geospatial_files(
                files,
                skip_non_geospatial=download_skip_nogeo,
                max_size_mb=None,
                additional_extensions=download_skip_nogeo_exts,
            )
        if max_size_bytes is not None:
            if max_download_method_seed is None:
                max_download_method_seed = hf.DEFAULT_DOWNLOAD_SAMPLE_SEED
            files, _, _ = hf.filter_files_by_size(
                files,
                max_size_bytes,
                max_download_method,
                max_download_method_seed,
                provider_name=(
                    self.name
                    if getattr(self, "_download_size_soft_limit", False)
                    else None
                ),
            )
        if not files:
            logger.warning("eLTER DAR: no files selected for download")
            return

        total = sum(f["size"] for f in files)
        with tqdm(
            total=total,
            desc=f"Downloading eLTER DAR record {self.record_id}",
            unit="B",
            unit_scale=True,
            disable=not show_progress,
        ) as pbar:
            for file_info in files:
                filepath = self._local_path_inside(folder, file_info["name"])
                if filepath is None:
                    logger.warning(
                        "Skipping %s: the name from the eLTER DAR API points "
                        "outside the download folder",
                        file_info["name"],
                    )
                    continue
                try:
                    self._check_download_budget()
                    response = self._request(
                        file_info["url"], throttle=throttle, stream=True
                    )
                    os.makedirs(os.path.dirname(filepath), exist_ok=True)
                    self._write_stream(response, filepath, on_chunk=pbar.update)
                except DownloadLimitReached as e:
                    # Raised again with the soft limit, otherwise the files
                    # downloaded completely are extracted
                    self._download_limit_reached(e)
                    break

    @staticmethod
    def _extract_geometries(metadata):
        """Return GeoJSON geometries (lon/lat) for the record's geoLocations."""
        geometries = []
        for location in metadata.get("geoLocations") or []:
            point = location.get("point")
            if point and point.get("longitude") is not None:
                geometries.append(
                    {
                        "type": "Point",
                        "coordinates": [point["longitude"], point["latitude"]],
                    }
                )
            box = location.get("boundingBox")
            if box and box.get("westBoundLongitude") is not None:
                west = box["westBoundLongitude"]
                east = box["eastBoundLongitude"]
                south = box["southBoundLatitude"]
                north = box["northBoundLatitude"]
                geometries.append(
                    {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [west, south],
                                [east, south],
                                [east, north],
                                [west, north],
                                [west, south],
                            ]
                        ],
                    }
                )
        return geometries

    @staticmethod
    def _extract_temporal(metadata):
        """Return (earliest start, latest end) of temporalCoverages, or None."""
        starts, ends = [], []
        for coverage in metadata.get("temporalCoverages") or []:
            if coverage.get("startDate"):
                starts.append(coverage["startDate"])
            if coverage.get("endDate"):
                ends.append(coverage["endDate"])
        if not starts and not ends:
            return None
        start = min(starts) if starts else min(ends)
        end = max(ends) if ends else max(starts)
        return (start, end)

    @staticmethod
    def _extract_external_references(metadata):
        """Return the references to the record's data held elsewhere.

        DOIs and URLs from ``alternateIdentifiers``, then
        ``externalSourceInformation.externalSourceURI`` if it names a record
        rather than a repository's homepage. Placeholders such as
        ``NotDefined`` and Handles (which point to single files) are skipped.
        """
        references = []
        for identifier in metadata.get("alternateIdentifiers") or []:
            value = (identifier.get("alternateID") or "").strip()
            if identifier.get("alternateIDType") not in ("DOI", "URL"):
                continue
            if hf.doi_regexp.match(value) or hf.https_regexp.match(value):
                references.append(value)

        source = metadata.get("externalSourceInformation") or {}
        uri = (source.get("externalSourceURI") or "").strip()
        if uri and urlparse(uri).path.strip("/"):
            references.append(uri)

        return list(dict.fromkeys(references))

    def _try_follow_reference(self, reference, folder, download_kwargs):
        """Try to follow a reference to a supported provider.

        Returns:
            dict or None: Follow info on success, None on failure
        """
        from geoextent.lib.extent import _get_content_providers
        from geoextent.lib.content_providers.providers import find_provider

        try:
            provider = find_provider(reference, _get_content_providers())
        except ServiceUnavailableError as e:
            logger.warning("eLTER DAR: reference not followed: %s", e)
            return None
        if provider is None:
            logger.info(
                "eLTER DAR: reference %s not matched by any provider, skipping",
                reference,
            )
            return None
        if isinstance(provider, ELTERDAR):
            logger.debug("eLTER DAR: skipping self-reference to %s", reference)
            return None

        logger.info(
            "eLTER DAR record %s references %s -> following to %s",
            self.record_id,
            reference,
            provider.name,
        )
        self._share_download_limit(provider)
        try:
            provider.download(folder, **download_kwargs)
            if os.listdir(folder):
                return {"from": "eLTER DAR", "to": provider.name, "via": reference}
            logger.warning("eLTER DAR -> %s: follow produced no files", provider.name)
            return None
        except DownloadSizeExceeded:
            # The CLI asks the user; this is not a failed follow
            raise
        except Exception as e:
            logger.warning("eLTER DAR -> %s: follow failed: %s", provider.name, e)
            for name in os.listdir(folder):
                path = os.path.join(folder, name)
                try:
                    if os.path.isdir(path):
                        shutil.rmtree(path)
                    else:
                        os.remove(path)
                except OSError:
                    pass
            return None

    def _site_extent(self, metadata):
        """Return the DEIMS-SDR site boundary of a record without locations.

        Returns:
            tuple: (geometries, temporal, follow info, site id), or None if no
            site of the record can be read
        """
        from geoextent.lib.content_providers.DEIMSSDR import DEIMSSDR

        geometries, temporals, vias, site_ids = [], [], [], []
        for reference in metadata.get("siteReferences") or []:
            site_id = (reference.get("siteID") or "").strip()
            site_url = f"https://deims.org/sites/{site_id}"
            site = DEIMSSDR()
            if not site_id or not site.validate_provider(site_url):
                continue
            try:
                data = site._fetch_metadata()
            except requests.RequestException as e:
                logger.warning("eLTER DAR: could not read site %s: %s", site_url, e)
                continue
            geom = site._extract_geographic(data)
            if geom is None:
                continue
            geometries.append(json.loads(geom.ExportToJson()))
            temporals.append(site._extract_temporal(data))
            vias.append(site_url)
            site_ids.append(site_id)
        if not geometries:
            return None
        temporals = [t for t in temporals if t]
        temporal = (
            (min(t[0] for t in temporals), max(t[1] for t in temporals))
            if temporals
            else None
        )
        info = {"from": "eLTER DAR", "to": "DEIMS-SDR", "via": ", ".join(vias)}
        return geometries, temporal, info, site_ids

    def _create_geojson(self, geometries, temporal, record, folder, extra=None):
        """Write the extent as GeoJSON, one feature per geometry."""
        titles = record.get("metadata", {}).get("titles") or [{}]
        properties = {
            "source": "eLTER DAR",
            "title": titles[0].get("titleText", ""),
            "record_type": self.record_type,
            "record_id": self.record_id,
            "url": self.reference,
        }
        if temporal:
            properties["start_time"] = temporal[0]
            properties["end_time"] = temporal[1]
        properties.update(extra or {})

        geojson = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "geometry": geometry, "properties": properties}
                for geometry in geometries
            ],
        }
        path = os.path.join(folder, f"elterdar_{self.record_id}.geojson")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(geojson, f, indent=2, ensure_ascii=False)
        logger.debug("Created GeoJSON file: %s", path)
        return path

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
        follow=True,
    ):
        """Follow the record to its data, or write its extent as GeoJSON.

        Args:
            folder (str): Target directory
            follow (bool): Follow references to data held elsewhere (default
                True, only with ``download_data``). Disable with
                ``--no-follow`` or ``follow=False``.
            (the download options are passed on to the followed provider)

        Returns:
            str: Path to the output directory
        """
        try:
            record = self._fetch_record()
        except requests.RequestException as e:
            logger.error("Error fetching eLTER DAR record: %s", e)
            raise

        metadata = record.get("metadata", {})
        download_dir = os.path.join(folder, f"elterdar_{self.record_id}")
        os.makedirs(download_dir, exist_ok=True)

        self._follow_info = None
        if follow and download_data:
            download_kwargs = {
                "throttle": throttle,
                "download_data": download_data,
                "show_progress": show_progress,
                "max_size_bytes": max_size_bytes,
                "max_download_method": max_download_method,
                "max_download_method_seed": max_download_method_seed,
                "download_skip_nogeo": download_skip_nogeo,
                "download_skip_nogeo_exts": download_skip_nogeo_exts,
                "max_download_workers": max_download_workers,
            }
            for reference in self._extract_external_references(metadata):
                result = self._try_follow_reference(
                    reference, download_dir, download_kwargs
                )
                if result is not None:
                    self._follow_info = result
                    return download_dir
        elif not follow:
            logger.info("eLTER DAR: follow disabled (--no-follow), using metadata")

        if download_data and self.record_type == "datasets":
            self._download_own_files(
                download_dir,
                throttle,
                show_progress,
                max_size_bytes,
                max_download_method,
                max_download_method_seed,
                download_skip_nogeo,
                download_skip_nogeo_exts,
            )

        geometries = self._extract_geometries(metadata)
        temporal = self._extract_temporal(metadata)

        extra = None
        if not geometries:
            site = self._site_extent(metadata)
            if site is not None:
                geometries, site_temporal, self._follow_info, site_ids = site
                temporal = temporal or site_temporal
                extra = {"site_id": ", ".join(site_ids)}
                logger.info(
                    "eLTER DAR record %s has no geoLocations, using its DEIMS-SDR "
                    "site",
                    self.record_id,
                )

        if not geometries:
            # A feature needs a geometry; without one the time alone is lost
            logger.warning(
                "eLTER DAR record %s has no geoLocations with coordinates",
                self.record_id,
            )
            return download_dir

        self._create_geojson(geometries, temporal, record, download_dir, extra)
        return download_dir
