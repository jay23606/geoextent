"""Canonical spatio-temporal extent representation used across the codebase.

``GeospatialExtent`` replaces the four ad-hoc bbox shapes that used to flow
through the internal API (4-tuple list, list-of-pairs convex hull ring,
GeoJSON Polygon dict, 4-tuple bbox + parallel ``convex_hull_coords`` field)
**and** the previously-detached temporal extent (``tbox``). One type carries
both the spatial and the temporal extent of a dataset; ``tbox`` is optional
because many extracts have only one of the two.

Conventions:

* Coordinates are EPSG:4326 in **traditional GIS order (lon, lat)**
  throughout the *internal* pipeline. The output boundary
  (``_swap_coordinate_order`` in ``extent.py``) flips to native EPSG:4326
  axis order (lat, lon) unless ``--legacy`` is set.
* ``envelope`` is always present (when there is a spatial extent at all)
  and always ``[minx, miny, maxx, maxy]``.
* ``geometry`` is always a valid GeoJSON Polygon: a 4-vertex rectangle
  derived from the envelope for plain bounding-box extracts, or the
  computed convex hull (``convex_hull`` is ``True``).
* ``tbox`` is a 2-element list of ISO date / signed-year strings,
  ``[start, end]`` (see ``CLAUDE.md`` for the signed-year format used by
  deep-time inputs). Same format ``tbox_merge`` already emits.
* ``crs`` is an **internal-only** field used during the
  handler-to-``compute_bbox_wgs84`` boundary so handlers that read data
  in non-WGS84 coordinate systems can communicate the source CRS.
  ``compute_bbox_wgs84`` strips it after the transformation step.
  The public output omits ``crs`` entirely — geoextent always emits
  EPSG:4326 (RFC 7946 mandates this for GeoJSON).

Convex hull marker: ``convex_hull=True`` means ``geometry`` was computed
from actual data points (not just the bbox rectangle). Consumers that care
about the distinction can branch on it; consumers that just want the
geometry can ignore it.
"""

from __future__ import annotations

from typing import TypedDict

#: Offset (in degrees) used to inflate a degenerate point or collinear-pair
#: hull into a tiny rectangle so OGR's union / convex-hull operations succeed
#: on it. The rectangle is invisible (~1e-10 deg ≈ 1e-5 mm at the equator)
#: in the eventual merged hull when combined with non-degenerate peers.
DEGENERATE_HULL_EPSILON = 1e-10


class GeospatialExtent(TypedDict, total=False):
    """Canonical spatio-temporal extent shape.

    Both the spatial fields and the temporal field are optional —
    ``total=False`` allows constructing extents that are spatial-only,
    temporal-only, or both. A fully-spatial extent has ``envelope`` +
    ``geometry`` + ``convex_hull``; a fully-temporal extent has ``tbox``;
    a complete extract has all four.
    """

    envelope: list[float]
    """``[minx, miny, maxx, maxy]`` in EPSG:4326 lon/lat."""

    geometry: dict
    """GeoJSON Polygon. A 4-vertex rectangle when ``convex_hull`` is False."""

    convex_hull: bool
    """``True`` iff ``geometry`` was computed as a convex hull (not just
    derived from the envelope rectangle)."""

    tbox: list[str | None]
    """Temporal extent as a 2-element ``[start, end]`` list of ISO date
    strings (or signed-year strings for deep-time inputs — see
    ``CLAUDE.md``). The end may be ``None`` for open-ended ranges
    (``end_time: null`` in STAC/GeoJSON — issue #157). Same format
    ``tbox_merge`` produces and the public output exposes."""

    crs: str
    """**Internal-only.** EPSG code as a string, or ``"4326"``.

    Present on handler return values so ``compute_bbox_wgs84`` knows what
    to transform from; stripped before the GeospatialExtent reaches the
    public output. Pipeline code downstream of ``compute_bbox_wgs84``
    treats the absence of ``crs`` as "already EPSG:4326".
    """

    crs_wkt: str
    """**Internal-only.** WKT spatial-reference string when EPSG resolution
    failed (e.g. a PRJ sidecar with an unknown projection). Same lifecycle
    as ``crs``: present on handler return, stripped after transformation.
    """


def envelope_to_polygon(envelope: list[float]) -> dict:
    """Build a GeoJSON Polygon (closed rectangle) from a 4-tuple envelope.

    Coordinates use traditional GIS order (lon, lat) — the same order the
    envelope is stored in. Output-boundary code is responsible for axis
    swapping if the user wants native EPSG:4326 order.
    """
    minx, miny, maxx, maxy = envelope
    return {
        "type": "Polygon",
        "coordinates": [
            [
                [minx, miny],
                [maxx, miny],
                [maxx, maxy],
                [minx, maxy],
                [minx, miny],
            ]
        ],
    }


def envelope_from_ring(ring: list[list[float]]) -> list[float]:
    """Compute the axis-aligned envelope of a polygon ring.

    ``ring`` is a list of ``[lon, lat]`` pairs (may or may not be closed).
    """
    xs = [pt[0] for pt in ring]
    ys = [pt[1] for pt in ring]
    return [min(xs), min(ys), max(xs), max(ys)]


def make_extent(
    envelope: list[float] | None = None,
    geometry: dict | None = None,
    convex_hull: bool = False,
    tbox: list[str] | None = None,
    crs: str | None = None,
    crs_wkt: str | None = None,
) -> GeospatialExtent:
    """Construct a fully-populated GeospatialExtent.

    Caller supplies envelope, geometry, ``tbox``, or any combination — at
    least one of the three must be supplied (a wholly-empty extent is not
    meaningful). When envelope is given without geometry, ``geometry`` is
    derived as a rectangle and ``convex_hull`` defaults to ``False``.
    When geometry is given without envelope, the envelope is derived from
    the polygon ring.

    ``crs`` / ``crs_wkt`` are for the handler-to-pipeline boundary only;
    leave both ``None`` once the extent is in EPSG:4326.
    """
    if envelope is None and geometry is None and tbox is None:
        raise ValueError(
            "make_extent requires at least one of envelope, geometry, or tbox"
        )

    extent = GeospatialExtent()

    if envelope is not None or geometry is not None:
        if geometry is None:
            geometry = envelope_to_polygon(envelope)
        elif envelope is None:
            ring = geometry["coordinates"][0]
            envelope = envelope_from_ring(ring)
        extent["envelope"] = envelope
        extent["geometry"] = geometry
        extent["convex_hull"] = convex_hull

    if tbox is not None:
        extent["tbox"] = list(tbox)
    if crs is not None:
        extent["crs"] = crs
    if crs_wkt is not None:
        extent["crs_wkt"] = crs_wkt
    return extent


def to_canonical(extent: dict | None) -> GeospatialExtent | None:
    """Normalise an input dict into a fully-populated ``GeospatialExtent``.

    After the migration all producers emit canonical directly; this helper
    only enforces invariants — fills in ``geometry`` from ``envelope`` (or
    vice versa) and drops empty payloads. It does NOT translate the legacy
    ``bbox``/``crs`` shapes any more; pass legacy data through
    :func:`make_extent` instead.
    """
    if not isinstance(extent, dict):
        return None
    envelope = extent.get("envelope")
    geometry = extent.get("geometry")
    tbox = extent.get("tbox")
    if envelope is None and geometry is None and tbox is None:
        return None
    return make_extent(
        envelope=envelope,
        geometry=geometry,
        convex_hull=bool(extent.get("convex_hull", False)),
        tbox=tbox,
        crs=extent.get("crs"),
        crs_wkt=extent.get("crs_wkt"),
    )


def _close_ring(ring: list[list[float]]) -> list[list[float]]:
    """Return ``ring`` with its first point repeated at the end if not already."""
    if not ring:
        return ring
    if ring[0] != ring[-1]:
        return ring + [ring[0]]
    return ring
