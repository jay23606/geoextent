"""Spatial and temporal extent from DataCite metadata (``geoLocations``, ``dates``).

The functions take the attributes of a DataCite REST API answer
(``https://api.datacite.org/dois/{doi}``) and make no requests, so any provider
can use them. Only GFZ does: DataCite is no general fallback (#153).
Coordinates are longitude, latitude.
"""

import calendar
import logging
import re
from datetime import date

from .geospatial_extent import _close_ring, envelope_to_polygon

logger = logging.getLogger("geoextent")

# Date types that describe the data; the first type with a usable date is used.
# The others are about the publication (Issued, Created, Updated, ...) or, like
# Valid, not reliably about the data.
DATE_TYPES = ("Coverage", "Collected")

# A box with west > east crosses the antimeridian. Real records also have boxes
# with swapped west and east, which then seem to span nearly all longitudes:
# wider ones than this (degrees) are taken as swapped and skipped.
MAX_CROSSING_WIDTH = 180

_DATE_RE = re.compile(r"(\d{4})(?:-(\d{2})(?:-(\d{2})(?:[T ].*)?)?)?")


def geometries(geo_locations):
    """GeoJSON geometries of all boxes, points and polygons in ``geoLocations``.

    Entries with impossible coordinates are skipped with a warning; entries
    with only a place name have no geometry.
    """
    result = []
    for location in geo_locations or []:
        for key, parse in (
            ("geoLocationBox", _box),
            ("geoLocationPoint", _point),
            ("geoLocationPolygon", _polygon),
        ):
            value = location.get(key)
            if not value:
                continue
            geometry = parse(value)
            if geometry:
                result.append(geometry)
            else:
                logger.warning(
                    "Skipping %s with impossible coordinates in the DataCite "
                    "metadata: %.200s",
                    key,
                    value,
                )
    return result


def _position(longitude, latitude):
    """[lon, lat] as numbers, or None if this is no position on Earth."""
    try:
        lon, lat = float(longitude), float(latitude)
    except (TypeError, ValueError):
        return None
    return [lon, lat] if abs(lon) <= 180 and abs(lat) <= 90 else None


def _box(box):
    southwest = _position(box.get("westBoundLongitude"), box.get("southBoundLatitude"))
    northeast = _position(box.get("eastBoundLongitude"), box.get("northBoundLatitude"))
    if southwest is None or northeast is None:
        return None
    (west, south), (east, north) = southwest, northeast
    if south > north:
        return None
    if west <= east:
        return envelope_to_polygon([west, south, east, north])
    if east + 360 - west > MAX_CROSSING_WIDTH:
        return None
    logger.warning(
        "The box from longitude %s to %s in the DataCite metadata crosses the "
        "antimeridian; the extent spans all longitudes",
        west,
        east,
    )
    return envelope_to_polygon([-180.0, south, 180.0, north])


def _point(point):
    position = _position(point.get("pointLongitude"), point.get("pointLatitude"))
    return {"type": "Point", "coordinates": position} if position else None


def _polygon(corners):
    ring = []
    for corner in corners:
        if isinstance(corner, dict) and "inPolygonPoint" in corner:
            continue  # tells which side is the inside; not a corner
        point = corner.get("polygonPoint") if isinstance(corner, dict) else None
        position = point and _position(
            point.get("pointLongitude"), point.get("pointLatitude")
        )
        if not position:
            return None
        ring.append(position)
    if len(ring) < 3:
        return None
    return {"type": "Polygon", "coordinates": [_close_ring(ring)]}


def time_range(dates):
    """(start, end) of the data as ISO dates, or None if ``dates`` has none.

    The end is None if a range is open (``2018-06-01/``). Several ranges are
    merged; years and months count from their first to their last day.
    """
    for date_type in DATE_TYPES:
        ranges = []
        for entry in dates or []:
            if entry.get("dateType") != date_type:
                continue
            parsed = _parse_range(entry.get("date") or "")
            if parsed is None:
                logger.warning(
                    "Skipping unusable %s date in the DataCite metadata: %.200s",
                    date_type,
                    entry.get("date"),
                )
            else:
                ranges.append(parsed)
        if ranges:
            ends = [end for _, end in ranges]
            return (
                min(start for start, _ in ranges),
                None if None in ends else max(ends),
            )
    return None


def _parse_range(text):
    first, separator, last = text.partition("/")
    start = _day(first)
    if start is None:
        return None
    if separator and last.strip() in ("", ".."):
        return (start, None)
    end = _day(last if separator else first, last_day=True)
    return (start, end) if end is not None and start <= end else None


def _day(text, last_day=False):
    """ISO date of a year, month, day or date-time; None if it is none."""
    match = _DATE_RE.fullmatch(text.strip())
    if not match:
        return None
    year, month, day = (int(part) if part else None for part in match.groups())
    try:
        month = month or (12 if last_day else 1)
        day = day or (calendar.monthrange(year, month)[1] if last_day else 1)
        return date(year, month, day).isoformat()
    except ValueError:
        return None
