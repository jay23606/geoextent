"""
Generic ERDDAP content provider for geoextent.

ERDDAP is a data server for tabular and gridded scientific data, used by many
marine and environmental institutions, e.g. EMSO ERIC, Ifremer (Argo floats)
and CCMAR (issue #147).

Supported identifiers:
- https://{host}/erddap/tabledap/{datasetID}[.html|.csv|...]
- https://{host}/erddap/griddap/{datasetID}[.html|.nc|...]
- the same below a path prefix, e.g. https://data.pmel.noaa.gov/pmel/erddap/...

Known hosts are matched without a request. For other hosts, a URL with such a
path triggers one request to ``/erddap/version``.

Metadata extraction (metadata-only, data files are not downloaded): every
ERDDAP has a table ``allDatasets`` with the longitude, latitude and time range
of each dataset. The extent is the one of the whole dataset, also if the URL
has constraints that select a part of it.

Service pitfalls:
- The ``tabledap``/``griddap`` columns of ``allDatasets`` can point to another
  host (erddap.emso.eu lists its development server), so they are not used.
- Longitudes may be -180..180, 0..360 or something else (-242..130 at
  Ifremer); they are normalised to [-180, 180].
- Ranges may contain fill values (latitude -99.999, longitude -999.999 for
  Argo at Ifremer). The true range is then unknown, so there is no box.
- geoextent has no antimeridian support: a dataset that crosses the
  antimeridian yields an extent that spans all longitudes.
"""

import csv
import io
import json
import logging
import math
import os
import re
from datetime import date
from urllib.parse import urlparse

import requests

from geoextent.lib.content_providers.providers import (
    ContentProvider,
    RateLimitError,
    create_session,
)
from geoextent.lib.exceptions import ServiceUnavailableError

logger = logging.getLogger("geoextent")

# Known ERDDAP servers (no probe needed)
_KNOWN_HOSTS = (
    "erddap.emso.eu",
    "erddap.ifremer.fr",
    "erddap.ccmar.ualg.pt",
)

# As in ERDDAP, the text after the last dot is the file type
_PATH_RE = re.compile(
    r"(?P<base>(?:/[^/]+)*/erddap)/(?P<protocol>tabledap|griddap)/"
    r"(?P<id>[A-Za-z0-9_.-]+?)(?:\.[A-Za-z][A-Za-z0-9]*)?/?"
)

# Pages next to the datasets
_NOT_DATASETS = {"index", "documentation"}

_COLUMNS = (
    "datasetID,title,minLongitude,maxLongitude,minLatitude,maxLatitude,minTime,maxTime"
)

# Largest longitude taken as real: some ocean models count on past 360
# (e.g. 74..434), while fill values are 999 or more
_MAX_LON = 540

# Some global grids pass the poles by a rounding error (-90.00001 at NOAA)
_POLE_TOLERANCE = 0.001


def _number(text):
    """Finite float, or None (empty, ``NaN``)."""
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _date(text):
    """ISO date (YYYY-MM-DD) of an ISO date-time string, or None.

    The years 0000 (not a valid ``date``) and 0001 are placeholders in
    climatologies.
    """
    try:
        value = date.fromisoformat((text or "")[:10])
    except ValueError:
        return None
    return value.isoformat() if value.year > 1 else None


def _boxes(west, south, east, north):
    """Boxes (west, south, east, north) with longitudes in [-180, 180].

    A range across the antimeridian gives two boxes, one on each side.
    """
    if east - west >= 360:
        return [(-180.0, south, 180.0, north)]
    if west < -180 or east > 180:
        shift = 360 * math.floor((west + 180) / 360)
        west, east = west - shift, east - shift
    if east <= 180:
        return [(west, south, east, north)]
    return [(west, south, 180.0, north), (-180.0, south, east - 360, north)]


def _geometry(boxes):
    """GeoJSON geometry of ``boxes``; a Point if min and max are the same."""
    west, south, east, north = boxes[0]
    if len(boxes) == 1 and west == east and south == north:
        return {"type": "Point", "coordinates": [west, south]}
    polygons = [[[[w, s], [e, s], [e, n], [w, n], [w, s]]] for w, s, e, n in boxes]
    if len(polygons) == 1:
        return {"type": "Polygon", "coordinates": polygons[0]}
    return {"type": "MultiPolygon", "coordinates": polygons}


class ERDDAP(ContentProvider):
    """Content provider for datasets on any ERDDAP server."""

    @classmethod
    def provider_info(cls):
        return {
            "name": "ERDDAP",
            "description": (
                "Generic provider for ERDDAP servers. ERDDAP is a data server "
                "for tabular and gridded scientific data, used by many marine "
                "and environmental institutions, e.g. the EMSO ERIC, Ifremer "
                "and CCMAR. The extent comes from the longitude, latitude and "
                "time ranges that each server lists for its datasets."
            ),
            "website": "https://erddap.github.io/",
            "supported_identifiers": [
                "https://{erddap-host}/erddap/tabledap/{dataset_id}.html",
                "https://{erddap-host}/erddap/griddap/{dataset_id}.html",
            ],
            "known_hosts": list(_KNOWN_HOSTS),
            "examples": [
                "https://erddap.emso.eu/erddap/tabledap/EMSO-AZORES_SBE53_East_2016_2017.html",
                "https://erddap.ifremer.fr/erddap/griddap/SST_Anomalies_Caledonie.html",
            ],
            "notes": (
                "Metadata-only provider. The extent is that of the whole "
                "dataset, also for URLs that select a part of it. Unknown "
                "hosts are verified by requesting /erddap/version. Datasets "
                "crossing the antimeridian give an extent spanning all "
                "longitudes."
            ),
        }

    @property
    def supports_metadata_extraction(self):
        return True

    def __init__(self):
        super().__init__()
        self.name = "ERDDAP"
        self.reference = None
        self.base_url = None
        self.protocol = None  # "tabledap" or "griddap"
        self.dataset_id = None
        self.session = create_session()
        self._row = None
        # Outage without any answer during the probe; ``find_provider`` clears
        # those in ``_outages``
        self._probe_outage = None

    # --- identifiers -------------------------------------------------------

    def validate_provider(self, reference):
        """Accept dataset URLs of known hosts, and of others after a probe."""
        if not isinstance(reference, str):
            return False
        reference = reference.strip()

        parsed = urlparse(reference)
        m = _PATH_RE.fullmatch(parsed.path)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or not m
            or m.group("id") in _NOT_DATASETS
        ):
            return False

        self.reference = reference
        host = parsed.netloc.rpartition("@")[2]
        self.base_url = f"{parsed.scheme}://{host}{m.group('base')}"
        self.protocol = m.group("protocol")
        self.dataset_id = m.group("id")
        self._row = None
        self.name = f"ERDDAP ({host})"
        return parsed.hostname in _KNOWN_HOSTS or self._probe()

    def _probe(self):
        """True if the host is an ERDDAP server, is down or limits requests.

        The path leaves little doubt, so a host that is down or limits requests
        is accepted: the extraction then reports this, instead of all later
        providers asking the same host.
        """
        try:
            response = self._get(f"{self.base_url}/version", timeout=10)
        except ServiceUnavailableError as e:
            if self.no_answer:
                self._probe_outage = e
            return True
        except RateLimitError:
            return True
        except requests.RequestException as e:
            logger.debug("%s is not an ERDDAP server: %s", self.base_url, e)
            return False
        return response.ok and response.text.startswith("ERDDAP_version")

    # --- API ---------------------------------------------------------------

    def _fetch_row(self):
        """The dataset's row of ``allDatasets`` as a dict (requested once)."""
        if self._row is not None:
            return self._row
        if self._probe_outage or self.no_answer:
            raise self._probe_outage or self.outage

        url = (
            f"{self.base_url}/tabledap/allDatasets.csv?{_COLUMNS}"
            f"&datasetID=%22{self.dataset_id}%22"
        )
        response = self._get(url, timeout=60)
        if "no matching results" in response.text:
            raise requests.HTTPError(
                f"{self.name} has no public dataset '{self.dataset_id}'",
                response=response,
            )
        response.raise_for_status()

        for row in csv.DictReader(io.StringIO(response.text)):
            if row.get("datasetID") == self.dataset_id:
                self._row = row
                return row
        raise ValueError(f"{self.name}: unexpected answer from {url}")

    # --- extraction --------------------------------------------------------

    def _spatial(self, row):
        """GeoJSON geometry of the longitude and latitude range, or None."""
        west, east, south, north = (
            _number(row.get(column))
            for column in (
                "minLongitude",
                "maxLongitude",
                "minLatitude",
                "maxLatitude",
            )
        )
        if None in (west, east, south, north):
            logger.warning(
                "%s: dataset %s has no spatial metadata (no longitude and "
                "latitude range)",
                self.name,
                self.dataset_id,
            )
            return None
        max_lat = 90 + _POLE_TOLERANCE
        if not (
            -_MAX_LON <= west <= east <= _MAX_LON
            and -max_lat <= south <= north <= max_lat
        ):
            logger.warning(
                "%s: dataset %s has no usable spatial metadata: longitude %s to "
                "%s, latitude %s to %s is outside the valid range",
                self.name,
                self.dataset_id,
                west,
                east,
                south,
                north,
            )
            return None

        boxes = _boxes(west, max(south, -90.0), east, min(north, 90.0))
        if len(boxes) > 1:
            logger.warning(
                "%s: the longitudes of dataset %s (%s to %s) cross the "
                "antimeridian; the extent spans all longitudes",
                self.name,
                self.dataset_id,
                west,
                east,
            )
        return _geometry(boxes)

    def _temporal(self, row):
        """(start, end) dates, or None; the end is None for an open range.

        ERDDAP documents a table with minTime but no maxTime as near-real-time
        (comment of the maxTime column).
        """
        start, end = _date(row.get("minTime")), _date(row.get("maxTime"))
        ongoing = self.protocol == "tabledap" and not row.get("maxTime")
        if start and (end or ongoing):
            return (start, end)
        logger.warning(
            "%s: dataset %s has no usable time range (%s to %s)",
            self.name,
            self.dataset_id,
            row.get("minTime") or "unknown",
            row.get("maxTime") or "unknown",
        )
        return None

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
        """Write the dataset's extent as a GeoJSON file.

        Data files are not downloaded, whatever ``download_data`` says.
        """
        logger.info("Extracting metadata of %s from %s", self.dataset_id, self.name)
        row = self._fetch_row()

        safe_name = re.sub(r"[^\w-]", "_", self.dataset_id)
        download_dir = os.path.join(folder, f"erddap_{safe_name}")
        os.makedirs(download_dir, exist_ok=True)

        geometry = self._spatial(row)
        temporal = self._temporal(row)
        if geometry is None and temporal is None:
            return download_dir

        properties = {
            "source": self.name,
            "dataset_id": self.dataset_id,
            "title": row.get("title"),
            "url": self.reference,
        }
        if temporal:
            properties["start_time"], properties["end_time"] = temporal
        feature = {"type": "Feature", "geometry": geometry, "properties": properties}

        filepath = os.path.join(download_dir, f"erddap_{safe_name}.geojson")
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(
                {"type": "FeatureCollection", "features": [feature]},
                f,
                indent=2,
                ensure_ascii=False,
            )
        logger.debug("Created GeoJSON file: %s", filepath)
        return download_dir
