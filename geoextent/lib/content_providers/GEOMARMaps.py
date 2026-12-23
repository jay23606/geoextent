"""
GEOMAR Maps (expedition tracks) content provider for geoextent.

The GEOMAR Helmholtz Centre for Ocean Research Kiel publishes ship tracks and
research areas of its expeditions (cruise legs) through the "mapgen_ds"
service at https://maps.geomar.de/maps_docu/ (issue #125).

Supported identifiers:
- Expedition URLs: https://maps.geomar.de/mapgen_ds/expeditions/{leg}[/track|/researchArea|/webinfo]
- Track URLs: https://maps.geomar.de/mapgen_ds/expeditions/trackPostGis/{leg}

Bare leg labels (``SO255``) are not accepted: about half of them look like
OSF project ids, and a bare word would otherwise be sent to the service.

Metadata extraction (metadata-only; the service has no data files):
- Spatial: the ship track (``/expeditions/trackPostGis/{leg}``, a simplified
  GeoJSON LineString), with longitudes normalised to [-180, 180]. Fallback:
  the ``researchArea`` polygon.
- Temporal: ``researchArea`` ``start_date``/``end_date``. Fallback: ``webinfo``
  ``departure``/``arrival`` (epoch seconds).

Service pitfalls:
- Leg labels with a slash (``AL328/1``) must be percent-encoded twice in the
  path (``AL328%252F1``).
- The ``/expeditions/{leg}/track`` shortcut redirects with the slash decoded
  and fails, so the track is requested from ``trackPostGis`` directly.
- Track longitudes may exceed 180 (SO255 reaches 183.86).
- geoextent has no antimeridian support: a track that crosses the
  antimeridian yields an extent that spans all longitudes.
"""

import json
import logging
import os
import re
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlparse

from geoextent.lib.content_providers.providers import ContentProvider, create_session
from geoextent.lib.exceptions import ServiceUnavailableError

logger = logging.getLogger("geoextent")

_HOST = "maps.geomar.de"
_API_BASE = f"https://{_HOST}/mapgen_ds"

# Path of expedition URLs after /mapgen_ds (or /mapgen_ds-<version>)
_PATH_RE = re.compile(
    r"^/mapgen_ds(?:-[\d.]+)?/expeditions/"
    r"(?:trackPostGis/(?P<track_leg>.+?)"
    r"|(?P<leg>.+?)(?:/(?:track|researchArea|webinfo))?)/?$"
)


def _full_unquote(text):
    """Percent-decode until stable (URLs may carry ``%252F`` for ``/``)."""
    for _ in range(3):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    return text


def _encode_label(label):
    """Encode a leg label for a path segment; the service needs a double encoding."""
    return quote(quote(label, safe=""), safe="")


def _normalise_lon(lon):
    """Longitude in [-180, 180]."""
    if -180 <= lon <= 180:
        return lon
    return ((lon + 180) % 360) - 180


def _normalise_coords(coords):
    """Normalise longitudes in nested GeoJSON coordinate arrays."""
    if coords and isinstance(coords[0], (int, float)):
        return [_normalise_lon(coords[0]), *coords[1:]]
    return [_normalise_coords(c) for c in coords]


def _date(value):
    """ISO date (YYYY-MM-DD) from an ISO date-time string, or None."""
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except ValueError:
        return None


def _epoch_date(value):
    """ISO date (YYYY-MM-DD, UTC) from epoch seconds (number or string), or None."""
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


class GEOMARMaps(ContentProvider):
    """Content provider for GEOMAR expedition tracks (maps.geomar.de)."""

    @classmethod
    def provider_info(cls):
        return {
            "name": "GEOMAR Maps",
            "description": (
                "The GEOMAR Helmholtz Centre for Ocean Research Kiel publishes "
                "the ship tracks, research areas and dates of its research "
                "expeditions (cruise legs) through its maps service. This "
                "provider extracts the spatial extent from the ship track and "
                "the temporal extent from the expedition dates."
            ),
            "website": "https://maps.geomar.de/maps_docu/",
            "supported_identifiers": [
                "https://maps.geomar.de/mapgen_ds/expeditions/{leg}",
                "https://maps.geomar.de/mapgen_ds/expeditions/trackPostGis/{leg}",
            ],
            "examples": [
                "https://maps.geomar.de/mapgen_ds/expeditions/SO255",
                "https://maps.geomar.de/mapgen_ds/expeditions/AL328%252F1/researchArea",
            ],
            "notes": (
                "Metadata-only provider. Leg labels are the expedition names "
                "used by GEOMAR (e.g. SO255, AL328/1). Tracks crossing the "
                "antimeridian give an extent spanning all longitudes."
            ),
        }

    @property
    def supports_metadata_extraction(self):
        return True

    def __init__(self):
        super().__init__()
        self.name = "GEOMAR Maps"
        self.reference = None
        self.leg = None
        self.session = create_session()

    # --- identifiers -------------------------------------------------------

    @staticmethod
    def _leg_from_url(reference):
        parsed = urlparse(reference)
        if parsed.scheme not in ("http", "https") or parsed.hostname != _HOST:
            return None
        m = _PATH_RE.match(parsed.path)
        if not m:
            return None
        leg = _full_unquote(m.group("track_leg") or m.group("leg")).strip()
        return leg or None

    def validate_provider(self, reference):
        """Accept maps.geomar.de expedition URLs (no network request)."""
        if not isinstance(reference, str):
            return False
        reference = reference.strip()

        leg = self._leg_from_url(reference)
        if leg is None:
            return False

        self.reference = reference
        self.leg = leg
        return True

    # --- API ---------------------------------------------------------------

    def _get_json(self, url):
        """JSON from ``url``, or None for HTTP errors or non-JSON answers.

        An outage gives None as well, since one endpoint can answer while
        another does not; without any extent the extraction reports it. A host
        that does not answer at all is not asked again: every request would
        wait for its timeouts.
        """
        if self.outage is not None and self.outage.status_code is None:
            return None
        try:
            response = self._get(url, timeout=60)
        except ServiceUnavailableError as e:
            logger.warning("%s", e)
            return None
        if not response.ok:
            logger.debug("HTTP %s for %s", response.status_code, url)
            return None
        try:
            return response.json()
        except ValueError:  # the track endpoint answers unknown legs with HTML
            logger.debug("No JSON from %s", url)
            return None

    def _fetch_track(self):
        data = self._get_json(
            f"{_API_BASE}/expeditions/trackPostGis/{_encode_label(self.leg)}"
        )
        geometry = data.get("geometry") if isinstance(data, dict) else None
        if geometry and geometry.get("coordinates"):
            return geometry
        return None

    def _fetch_research_area(self):
        data = self._get_json(
            f"{_API_BASE}/expeditions/{_encode_label(self.leg)}/researchArea"
        )
        return data if isinstance(data, dict) else None

    def _fetch_webinfo(self):
        data = self._get_json(
            f"{_API_BASE}/expeditions/{_encode_label(self.leg)}/webinfo"
        )
        return data if isinstance(data, dict) else None

    # --- extraction --------------------------------------------------------

    @staticmethod
    def _temporal(research_area, webinfo):
        """(start, end) dates: researchArea dates first, then webinfo departure/arrival."""
        if research_area:
            props = research_area.get("properties") or {}
            start, end = _date(props.get("start_date")), _date(props.get("end_date"))
            if start or end:
                return (start or end, end or start)
        if webinfo:
            start = _epoch_date(webinfo.get("departure"))
            end = _epoch_date(webinfo.get("arrival"))
            if start or end:
                return (start or end, end or start)
        return None

    def _build_feature(self, track, research_area, webinfo):
        geometry = track
        source = "track"
        if geometry is None and research_area:
            geometry = research_area.get("geometry")
            source = "researchArea"
        if geometry is not None:
            geometry = {
                "type": geometry["type"],
                "coordinates": _normalise_coords(geometry["coordinates"]),
            }

        temporal = self._temporal(research_area, webinfo)
        if geometry is None and temporal is None:
            return None

        properties = {
            "source": "GEOMAR Maps",
            "leg_label": self.leg,
            "geometry_source": source if geometry is not None else None,
        }
        if webinfo:
            for key in ("platform_name", "chief_scientist", "expedition_type"):
                if webinfo.get(key):
                    properties[key] = webinfo[key]
        if temporal:
            properties["start_time"], properties["end_time"] = temporal

        return {"type": "Feature", "geometry": geometry, "properties": properties}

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
        """Write the expedition's track and dates as a GeoJSON file.

        The service offers no data files, so this provider always works in
        metadata-only mode, whatever ``download_data`` says.
        """
        logger.info("Extracting metadata from GEOMAR Maps leg %s", self.leg)

        safe_name = re.sub(r"[^\w-]", "_", self.leg)
        download_dir = os.path.join(folder, f"geomar_maps_{safe_name}")
        os.makedirs(download_dir, exist_ok=True)

        track = self._fetch_track()
        research_area = self._fetch_research_area()
        webinfo = self._fetch_webinfo()

        feature = self._build_feature(track, research_area, webinfo)
        if feature is None:
            logger.warning(
                "GEOMAR Maps leg %s has no track, research area or dates", self.leg
            )
            return download_dir

        filepath = os.path.join(download_dir, f"geomar_maps_{safe_name}.geojson")
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(
                {"type": "FeatureCollection", "features": [feature]},
                f,
                indent=2,
                ensure_ascii=False,
            )
        logger.debug("Created GeoJSON file: %s", filepath)
        return download_dir
