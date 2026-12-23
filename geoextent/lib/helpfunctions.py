import csv
import datetime
import itertools
import json
import logging
import os
import patoolib
import random
import re
import tarfile
import uuid
import warnings
import pandas as pd
from osgeo import ogr
from osgeo import osr
from pathlib import Path

import geojsonio
import humanfriendly
import filesizelib

# Default seed for reproducible random sampling
DEFAULT_DOWNLOAD_SAMPLE_SEED = 42

# to suppress warning "FutureWarning: Neither gdal.UseExceptions() nor gdal.DontUseExceptions() has been explicitly called. In GDAL 4.0, exceptions will be enabled by default."
ogr.UseExceptions()
osr.UseExceptions()


#: Default strftime format for temporal extent output.
#:
#: Used when no ``time_format`` parameter is provided (i.e. ``time_format=None``).
#: Produces date-only strings like ``"2019-03-21"``.
#:
#: Users can override this per-call via the ``time_format`` parameter on
#: ``fromFile()``, ``fromDirectory()``, ``fromRemote()``, or the ``--time-format``
#: CLI flag.  Accepted values: a preset name (``"date"``, ``"iso8601"``), or any
#: Python strftime format string containing ``%`` (e.g. ``"%Y-%m-%dT%H:%M:%SZ"``).
#:
#: See also: :data:`TIME_FORMAT_PRESETS`, :func:`resolve_time_format`.
DEFAULT_TIME_FORMAT = "%Y-%m-%d"

# Backward-compatible alias — older internal code references ``output_time_format``.
output_time_format = DEFAULT_TIME_FORMAT

#: Named presets recognised by :func:`resolve_time_format` and the ``--time-format``
#: CLI flag.  Keys are short human-friendly names; values are strftime format strings.
TIME_FORMAT_PRESETS = {
    "date": "%Y-%m-%d",
    "iso8601": "%Y-%m-%dT%H:%M:%SZ",
}

#: Valid values for ``open_ended_handling`` (API) / ``--open-ended`` (CLI),
#: i.e. how an open-ended temporal range (``end_time: null``, e.g. in STAC
#: Collections — issue #157) is represented:
#:
#: * ``"none"`` (default): keep the open end as ``None`` in the tbox,
#:   e.g. ``["2017-01-01", None]``.
#: * ``"current"``: close the range at the current date.
#: * ``"omit"``: drop the temporal extent entirely for open-ended ranges.
OPEN_ENDED_HANDLING_MODES = ("none", "current", "omit")

#: Default ``open_ended_handling`` mode.
DEFAULT_OPEN_ENDED_HANDLING = "none"


def resolve_open_ended_handling(mode):
    """Validate an ``open_ended_handling`` mode; ``None`` means the default.

    Raises:
        ValueError: If *mode* is not one of :data:`OPEN_ENDED_HANDLING_MODES`.
    """
    if mode is None:
        return DEFAULT_OPEN_ENDED_HANDLING
    if mode not in OPEN_ENDED_HANDLING_MODES:
        raise ValueError(
            "open_ended_handling must be one of {}, got {!r}".format(
                list(OPEN_ENDED_HANDLING_MODES), mode
            )
        )
    return mode


# ---------------------------------------------------------------------------
# Signed ISO 8601 date helpers (for deep-time / pre-CE temporal extraction)
# ---------------------------------------------------------------------------
#
# Python's stdlib ``datetime`` cannot represent year 0 or negative years, so
# the text/NER pipeline (issue #112) emits geological and pre-CE dates as
# signed ISO 8601 extended date strings: ``-YYYY-MM-DD`` for years before
# 1 BCE and ``YYYY-MM-DD`` for years from 1 CE onward. Year width is at least
# four digits; longer years (e.g. ``-540998050-01-01`` for the base of the
# Cambrian) are rendered unpadded. Lexicographic compare is NOT a substitute
# for numeric compare on these strings — use ``signed_iso_min``/``max`` or
# parse via :func:`parse_signed_iso`.

_SIGNED_ISO_RE = re.compile(
    r"^(?P<sign>-?)(?P<year>\d+)-(?P<month>\d{2})-(?P<day>\d{2})"
    r"(?:T\d{2}:\d{2}:\d{2}Z?)?$"
)


def signed_iso_format(year: int, month: int = 1, day: int = 1) -> str:
    """Format a signed integer year as an ISO 8601 extended date string.

    Negative years are prefixed with ``-`` and zero-padded to at least four
    digits (e.g. ``-0042-01-01``); CE years follow the standard
    ``YYYY-MM-DD`` convention. Years with five or more digits are rendered
    without further padding.
    """
    yr = int(year)
    if yr < 0:
        return f"-{abs(yr):04d}-{month:02d}-{day:02d}"
    return f"{yr:04d}-{month:02d}-{day:02d}"


def parse_signed_iso(value: str):
    """Parse a signed ISO date string into ``(year, month, day)``.

    Accepts ``YYYY-MM-DD``, ``-YYYY-MM-DD`` (with arbitrary year length), and
    optional ``THH:MM:SSZ`` suffix. Returns ``None`` on parse failure.
    """
    if not isinstance(value, str):
        return None
    m = _SIGNED_ISO_RE.match(value)
    if not m:
        return None
    year = int(m.group("year"))
    if m.group("sign") == "-":
        year = -year
    return year, int(m.group("month")), int(m.group("day"))


def signed_iso_min(values):
    """Return the chronologically earliest signed ISO date string."""
    parsed = [(parse_signed_iso(v), v) for v in values if v is not None]
    parsed = [p for p in parsed if p[0] is not None]
    if not parsed:
        return None
    return min(parsed, key=lambda p: p[0])[1]


def signed_iso_max(values):
    """Return the chronologically latest signed ISO date string."""
    parsed = [(parse_signed_iso(v), v) for v in values if v is not None]
    parsed = [p for p in parsed if p[0] is not None]
    if not parsed:
        return None
    return max(parsed, key=lambda p: p[0])[1]


def resolve_time_format(time_format):
    """Resolve a time format specification to a strftime format string.

    Args:
        time_format: None (use default), a preset name ("date", "iso8601"),
                     or a strftime format string containing '%'.

    Returns:
        A valid strftime format string.

    Raises:
        ValueError: If time_format is not a recognized preset or valid strftime string.
    """
    if time_format is None:
        return DEFAULT_TIME_FORMAT

    if time_format in TIME_FORMAT_PRESETS:
        return TIME_FORMAT_PRESETS[time_format]

    if "%" in time_format:
        # Validate by attempting to format a test date
        try:
            datetime.datetime(2000, 1, 1).strftime(time_format)
        except (ValueError, TypeError) as e:
            raise ValueError("Invalid strftime format '{}': {}".format(time_format, e))
        return time_format

    raise ValueError(
        "Unknown time format '{}'. Use a preset ({}) or a strftime string containing '%'.".format(
            time_format, ", ".join(sorted(TIME_FORMAT_PRESETS.keys()))
        )
    )


PREFERRED_SAMPLE_SIZE = 30
WGS84_EPSG_ID = 4326
logger = logging.getLogger("geoextent")

https_regexp = re.compile("https?://(.*)")  # Match both HTTP and HTTPS

# doi_regexp, is_doi, and normalize_doi are from idutils (https://github.com/inveniosoftware/idutils)
# Copyright (C) 2015-2018 CERN.
# Copyright (C) 2018 Alan Rubin.
# Licensed under BSD-3-Clause license
doi_regexp = re.compile(
    r"(doi:\s*|(?:https?://)?(?:dx\.)?doi\.org/)?(10\.\d+(.\d+)*/.+)$", flags=re.I
)


def get_all_row_elements(row_name, elements, exp_data=None):
    """
    Function purpose: help-function to get all row elements for a specific string \n
    Input: row name, elements, exp_format \n
    Output: array values
    """
    values = []
    for idx, val in enumerate(elements[0]):
        if row_name in val:
            indexOf = idx
            for x in elements:
                try:
                    if x[indexOf] != row_name:
                        if exp_data == "time":
                            # keep inner spaces: "2024-08-16 02:54:00" must stay parseable
                            values.append(x[indexOf].strip())
                        else:
                            values.append(x[indexOf].replace(" ", ""))
                except IndexError as e:
                    logger.info(
                        "Row skipped,file might be corrupted. Error {}".format(e)
                    )
                    pass

    if exp_data == "time":
        if get_time_format(values, 30) is not None:
            return values

    elif exp_data == "numeric":
        try:
            values_num = list(map(float_convert, values))
            values_num_none = [i for i in values_num if i]
            if len(values_num_none) == 0:
                return None
            else:
                return values_num_none
        except Exception as e:
            logger.debug(e)
            return None
    else:
        return values


def float_convert(val):
    try:
        return float(val)
    except ValueError:
        pass


def search_for_parameters(elements, param_array, exp_data=None):
    """
    Function purpose: return all attributes of a elements in the first row of a file \n
    Function purpose: return all attributes of a elements in the first row of a file \n
    Input: paramArray, elements \n
    Output: get_all_row_elements(x,elements)
    """
    matching_elements = []
    for x in param_array:
        for row in elements[0]:
            p = re.compile(x, re.IGNORECASE)
            if p.search(row) is not None:
                row_to_extract = get_all_row_elements(row, elements, exp_data)
                if row_to_extract is not None:
                    matching_elements.append(row_to_extract)

    matching_elements = sum(matching_elements, [])
    if len(matching_elements) == 0:
        return None

    return matching_elements


def transform_to_wgs84(crs, coordinate):
    """
    Transform coordinates from any CRS to WGS84 (EPSG:4326).

    Uses traditional GIS axis order (longitude/easting, latitude/northing) for both
    source and target CRS, regardless of GDAL version, to ensure consistent [lon, lat]
    order per GeoJSON spec.

    Args:
        crs: Source EPSG code as string or int
        coordinate: [x, y] coordinate pair in source CRS (always in traditional GIS order: X/lon/easting first)

    Returns:
        [longitude, latitude] in WGS84 (EPSG:4326)
    """
    # TODO: check whether current src is 4326
    source = osr.SpatialReference()
    source.ImportFromEPSG(int(crs))
    # Set traditional GIS axis order for source CRS (x/lon/easting, y/lat/northing)
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    target = osr.SpatialReference()
    target.ImportFromEPSG(WGS84_EPSG_ID)
    # GDAL 3+ honors official EPSG axis order (lat, lon for EPSG:4326)
    # Set to traditional GIS order (lon, lat) for consistency
    target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    transform = osr.CoordinateTransformation(source, target)

    point = ogr.Geometry(ogr.wkbPoint)
    point.AddPoint(float(coordinate[0]), float(coordinate[1]))
    point = point.ExportToWkt()
    point = ogr.CreateGeometryFromWkt(point)

    point.Transform(transform)

    return [point.GetX(), point.GetY()]


def transform_array_to_wgs84(crs, point_array):
    """
    Function purpose: transforming SRS into WGS84 (EPSG 4326) from an array
    Input: crs, point_array \n
    Output: array array
    """
    # print("----<>", point_array)#
    array = []
    # vector_rep
    if type(point_array[0]) == list:
        for x in point_array:
            array.append(transform_to_wgs84(crs, x))
        return array
    # bbox
    elif len(point_array) == 4:
        bbox = [[point_array[0], point_array[1]], [point_array[2], point_array[3]]]
        transf_bbox = transform_array_to_wgs84(crs, bbox)
        return [
            transf_bbox[0][0],
            transf_bbox[0][1],
            transf_bbox[1][0],
            transf_bbox[1][1],
        ]


def transform_to_wgs84_from_wkt(crs_wkt, coordinate):
    """
    Transform coordinates from a WKT-defined CRS to WGS84 (EPSG:4326).

    Used when AutoIdentifyEPSG() fails but a WKT definition is available
    (e.g. from a PRJ sidecar file).

    Args:
        crs_wkt: Source CRS as OGC WKT string
        coordinate: [x, y] coordinate pair in source CRS

    Returns:
        [longitude, latitude] in WGS84 (EPSG:4326)
    """
    source = osr.SpatialReference()
    source.ImportFromWkt(crs_wkt)
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    target = osr.SpatialReference()
    target.ImportFromEPSG(WGS84_EPSG_ID)
    target.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    transform = osr.CoordinateTransformation(source, target)

    point = ogr.Geometry(ogr.wkbPoint)
    point.AddPoint(float(coordinate[0]), float(coordinate[1]))
    point = point.ExportToWkt()
    point = ogr.CreateGeometryFromWkt(point)

    point.Transform(transform)

    return [point.GetX(), point.GetY()]


def transform_array_to_wgs84_from_wkt(crs_wkt, point_array):
    """
    Transform an array of coordinates from a WKT-defined CRS to WGS84 (EPSG:4326).

    Args:
        crs_wkt: Source CRS as OGC WKT string
        point_array: Array of coordinate pairs or bbox [minx, miny, maxx, maxy]

    Returns:
        Transformed array in WGS84
    """
    array = []
    # vector_rep
    if type(point_array[0]) == list:
        for x in point_array:
            array.append(transform_to_wgs84_from_wkt(crs_wkt, x))
        return array
    # bbox
    elif len(point_array) == 4:
        bbox = [[point_array[0], point_array[1]], [point_array[2], point_array[3]]]
        transf_bbox = transform_array_to_wgs84_from_wkt(crs_wkt, bbox)
        return [
            transf_bbox[0][0],
            transf_bbox[0][1],
            transf_bbox[1][0],
            transf_bbox[1][1],
        ]


def validate_bbox_wgs84(bbox):
    """
    Function purpose: Validate if bbox is correct for WGS84
    bbox: bounding box (list)
    Output: True if bbox is correct for WGS84
    """
    valid = True
    lon_values = bbox[0:3:2]
    lat_values = bbox[1:4:2]

    if (
        sum(list(map(lambda x: x < -90 or x > 90, lat_values)))
        + sum(list(map(lambda x: x < -180 or x > 180, lon_values)))
        > 0
    ):
        valid = False

    return valid


def validate(date_text):
    try:
        if datetime.datetime.strptime(date_text, output_time_format):
            return True
    except:
        return False


def get_delimiter(csv_file):
    dialect = csv.Sniffer().sniff(csv_file.readline(1024))
    # To reset back position to beginning of the file
    csv_file.seek(0)
    return dialect.delimiter


def get_time_format(time_list, num_sample):
    """
    Function purpose: 'Guess' time format of a list of 'strings' by taking a representative sample
    time_list:  list of strings \n
    num_sample: size of the sample to determine time format \n
    Output: time format in string format (e.g '%Y.%M.d')
    """

    date_time_format = None

    if num_sample is None:
        num_sample = PREFERRED_SAMPLE_SIZE
        logger.info(
            "num_sample not provided, num_sample modified to SAMPLE_SIZE {}".format(
                PREFERRED_SAMPLE_SIZE
            )
        )
    elif type(num_sample) is not int:
        raise Exception("num_sample parameter  must be an integer")
    elif num_sample <= 0:
        raise Exception(
            "num_sample parameter: {} must be greater than 0".format(num_sample)
        )

    if len(time_list) < num_sample:
        time_sample = time_list
        logger.info(
            "num_sample is greater than the length of the list. num_sample modified to length of list {}".format(
                len(time_list)
            )
        )
    else:
        # Selects first and last element
        time_sample = [
            [time_list[1], time_list[-1]],
            random.sample(time_list[1:-1], num_sample - 2),
        ]
        # Selects num_sample-2 elements
        time_sample = sum(time_sample, [])

    # Primary method: pandas format detection (fallback approach without numpy)
    format_list = []
    for i in range(0, len(time_sample)):
        try:
            # Try to use pandas to infer format directly instead of _guess_datetime_format_for_array
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                sample_series = pd.to_datetime([time_sample[i]])
            if not sample_series.isna().all():
                # If pandas can parse it, we'll use 'flexible' as indicator
                format_list.append("flexible")
            else:
                format_list.append(None)
        except Exception:
            format_list.append(None)
    unique_formats = list(set([f for f in format_list if f is not None]))

    logger.info("UNIQUE_FORMATS {}".format(unique_formats))
    if unique_formats is not None:
        for tf in unique_formats:
            try:
                pd.to_datetime(time_sample, format=tf)
                date_time_format = tf
                break
            except:
                pass

    # Fallback 1: Try pandas flexible parsing without explicit format
    if date_time_format is None:
        logger.debug("Primary format detection failed, trying flexible parsing")
        try:
            # Test if pandas can parse the sample without explicit format
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                parsed_sample = pd.to_datetime(time_sample, errors="coerce")
            if not parsed_sample.isna().all():
                # If parsing succeeds, return a special indicator for flexible parsing
                date_time_format = "flexible"
                logger.debug("Flexible parsing successful")
        except Exception:
            pass

    # Fallback 2: Try common datetime format patterns
    if date_time_format is None:
        logger.debug("Flexible parsing failed, trying common format patterns")
        common_formats = [
            "%Y/%m/%d %H:%M:%S",  # 2023/03/23 23:23:23
            "%Y-%m-%d %H:%M:%S",  # 2023-03-23 23:23:23
            "%Y/%m/%d",  # 2023/03/23
            "%Y-%m-%d",  # 2023-03-23
            "%d/%m/%Y",  # 23/03/2023
            "%d-%m-%Y",  # 23-03-2023
            "%m/%d/%Y",  # 03/23/2023
            "%m-%d-%Y",  # 03-23-2023
            "%Y%m%d",  # 20230323
            "%d.%m.%Y",  # 23.03.2023
            "%Y.%m.%d",  # 2023.03.23
            "%Y-%m-%dT%H:%M:%S",  # 2023-03-23T23:23:23 (ISO 8601)
            "%Y-%m-%dT%H:%M:%S.%f",  # 2023-03-23T23:23:23.123456 (ISO with fractional)
            "%Y-%m-%dT%H:%M:%S%z",  # 2023-03-23T23:23:23+0200 (ISO with timezone offset)
            "%Y-%m-%d %H:%M:%S.%f",  # 2023-03-23 23:23:23.123456 (space sep with fractional)
            "%d %B %Y",  # 23 March 2023 (verbose month)
            "%d %b %Y",  # 23 Mar 2023 (abbrev month)
            "%a, %d %b %Y %H:%M:%S %z",  # Thu, 23 Mar 2023 23:23:23 +0200 (RFC 2822/email)
            "%H:%M:%S",  # 23:23:23 (time only)
            "%H:%M:%S.%f",  # 23:23:23.123 (time with fractional seconds)
            "%Y-%m",  # 2023-03 (year-month)
            "%Y",  # 2023 (year only)
            "%Y-%j",  # 2023-082 (ordinal day of year)
            "%d/%m/%y",  # 23/03/23 (two-digit year)
            "%m/%d/%y",  # 03/23/23 (US two-digit year)
            "%Y.%m.%d %H:%M:%S",  # 2023.03.23 23:23:23 (dotted date with time)
        ]

        for fmt in common_formats:
            try:
                pd.to_datetime(time_sample, format=fmt, errors="raise")
                date_time_format = fmt
                logger.debug("Found matching format: {}".format(fmt))
                break
            except Exception:
                continue

    return date_time_format


def date_parser(datetime_list, num_sample=None):
    """
    Function purpose: transform list of strings into date-time format
    datetime_list: list of date-times (strings) \n
    Output: list of DatetimeIndex
    """

    datetime_format = get_time_format(datetime_list, num_sample)

    if datetime_format is not None:
        if datetime_format == "flexible":
            # Use pandas flexible parsing without explicit format
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                parse_time_input_format = pd.to_datetime(datetime_list, errors="coerce")
        else:
            # Use explicit format
            parse_time_input_format = pd.to_datetime(
                datetime_list, format=datetime_format, errors="coerce"
            )

        parse_time = pd.to_datetime(
            parse_time_input_format, format=output_time_format, errors="coerce"
        )
    else:
        parse_time = None

    return parse_time


def _skip_unsafe_member(member, path):
    """tarfile filter: leave out members that must not be extracted."""
    try:
        return tarfile.data_filter(member, path)
    except tarfile.FilterError as e:
        logger.warning("Skipping archive member: %s", e)
        return None


def extract_archive(filepath) -> Path:
    """
    Function purpose: extract archive (always inside a new folder)
    filepath: filepath to archive
    """

    filepath = Path(filepath)

    while True:
        folder_to_extract = Path.joinpath(
            filepath.parent, f"{filepath.name}_{uuid.uuid4()}"
        )
        if not folder_to_extract.exists():
            break

    try:
        # TODO: file the patool issue and link it here. On Windows patool runs
        # the GNU tar of Git, which cannot open the output folder ("C:\\...:
        # Cannot open"), so Python unpacks tar archives instead.
        # data_filter needs Python >= 3.10.12.
        if hasattr(tarfile, "data_filter") and tarfile.is_tarfile(filepath):
            with tarfile.open(filepath) as tar:
                tar.extractall(folder_to_extract, filter=_skip_unsafe_member)
        else:
            patoolib.extract_archive(
                archive=filepath, outdir=folder_to_extract, verbosity=-1
            )
    except patoolib.util.PatoolError:
        pass
    except TypeError:
        # exception to prevent this error:
        # TypeError: Path.replace() takes 2 positional arguments but 3 were given
        pass
    except Exception:
        pass
    finally:
        folder_to_extract.mkdir(parents=True, exist_ok=True)
        # to prevent this error:
        # [Errno 2] No such file or directory:

    return folder_to_extract


def _source_srs(entry):
    """Build the source ``osr.SpatialReference`` from a canonical entry.

    Returns ``None`` when the entry is already in EPSG:4326 (the absence
    of both ``crs`` and ``crs_wkt`` means "already WGS84"). The returned
    SRS is set to traditional GIS axis order so transforms produce
    ``(lon, lat)`` output.
    """
    crs = entry.get("crs")
    crs_wkt = entry.get("crs_wkt")
    if crs is None and crs_wkt is None:
        return None
    if crs is not None and str(crs) == str(WGS84_EPSG_ID):
        return None
    source = osr.SpatialReference()
    if crs is not None:
        source.ImportFromEPSG(int(crs))
    else:
        source.ImportFromWkt(crs_wkt)
    source.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return source


def bbox_merge(metadata, origin):
    """Merge per-file envelopes into a single WGS84 envelope.

    Args:
        metadata: ``{name: GeospatialExtent}`` from one or more
            files/resources. Each entry's ``envelope`` is read in the
            entry's source CRS (``crs`` / ``crs_wkt`` field) and
            transformed to EPSG:4326 lon/lat before union.
        origin: folder path or filepath (str), for logging.

    Returns:
        Canonical ``GeospatialExtent`` (``envelope`` + ``geometry`` +
        ``convex_hull=False``) in EPSG:4326 lon/lat, or ``None`` when no
        entry has an identifiable spatial extent.
    """
    from .geospatial_extent import make_extent

    logger.debug("metadata {}".format(metadata))
    des_crs = osr.SpatialReference()
    des_crs.ImportFromEPSG(WGS84_EPSG_ID)
    des_crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    multipolygon = ogr.Geometry(ogr.wkbMultiPolygon)
    multipolygon.AssignSpatialReference(des_crs)

    num_files = len(metadata.items())
    num_merged = 0
    for name, entry in metadata.items():
        if not isinstance(entry, dict) or "envelope" not in entry:
            logger.debug("{} has no spatial extent to merge".format(name))
            continue
        try:
            minx, miny, maxx, maxy = entry["envelope"]
            ring = ogr.Geometry(ogr.wkbLinearRing)
            ring.AddPoint(minx, miny)
            ring.AddPoint(maxx, miny)
            ring.AddPoint(maxx, maxy)
            ring.AddPoint(minx, maxy)
            ring.AddPoint(minx, miny)
            source = _source_srs(entry)
            if source is not None:
                ring.Transform(osr.CoordinateTransformation(source, des_crs))
            polygon = ogr.Geometry(ogr.wkbPolygon)
            polygon.AddGeometry(ring)
            multipolygon.AddGeometry(polygon)
            num_merged += 1
        except Exception as e:
            logger.debug("{} could not be merged into envelope: {}".format(name, e))

    if num_merged == 0:
        logger.debug(
            " ** {} does not have geometries with identifiable geographical extent".format(
                origin
            )
        )
        return None

    logger.debug(
        "{} contains {} geometries out of {} with identifiable geographic extent".format(
            origin, num_merged, num_files
        )
    )
    env = multipolygon.GetEnvelope()
    return make_extent(
        envelope=[env[0], env[2], env[1], env[3]],
        convex_hull=False,
    )


def _ring_polygon(coords):
    """Build an ``ogr.Geometry`` Polygon from a list of ``[x, y]`` vertices.

    Degenerate inputs (1 point, or 2 colinear points) are inflated by
    :data:`~geoextent.lib.geospatial_extent.DEGENERATE_HULL_EPSILON` into a
    tiny rectangle so OGR's union and convex-hull operations succeed; the
    rectangle is invisible in the merged hull when combined with
    non-degenerate peers.
    """
    from .geospatial_extent import DEGENERATE_HULL_EPSILON

    epsilon = DEGENERATE_HULL_EPSILON
    ring = ogr.Geometry(ogr.wkbLinearRing)

    if len(coords) == 1:
        x, y = coords[0]
        ring.AddPoint(x - epsilon, y - epsilon)
        ring.AddPoint(x + epsilon, y - epsilon)
        ring.AddPoint(x + epsilon, y + epsilon)
        ring.AddPoint(x - epsilon, y + epsilon)
        ring.AddPoint(x - epsilon, y - epsilon)
    elif len(coords) == 2:
        (x1, y1), (x2, y2) = coords
        if x1 == x2 and y1 == y2:
            ring.AddPoint(x1 - epsilon, y1 - epsilon)
            ring.AddPoint(x1 + epsilon, y1 - epsilon)
            ring.AddPoint(x1 + epsilon, y1 + epsilon)
            ring.AddPoint(x1 - epsilon, y1 + epsilon)
            ring.AddPoint(x1 - epsilon, y1 - epsilon)
        else:
            dx, dy = x2 - x1, y2 - y1
            length = (dx * dx + dy * dy) ** 0.5 or 1.0
            nx, ny = -dy / length * epsilon, dx / length * epsilon
            ring.AddPoint(x1 + nx, y1 + ny)
            ring.AddPoint(x2 + nx, y2 + ny)
            ring.AddPoint(x2 - nx, y2 - ny)
            ring.AddPoint(x1 - nx, y1 - ny)
            ring.AddPoint(x1 + nx, y1 + ny)
    else:
        for coord in coords:
            ring.AddPoint(coord[0], coord[1])
        if coords[0] != coords[-1]:
            ring.AddPoint(coords[0][0], coords[0][1])

    polygon = ogr.Geometry(ogr.wkbPolygon)
    polygon.AddGeometry(ring)
    return polygon


def convex_hull_merge(metadata, origin):
    """Merge per-file geometries into a single WGS84 convex hull.

    Args:
        metadata: ``{name: GeospatialExtent}`` from one or more files.
            Each entry's ``geometry`` (when ``convex_hull=True``) or
            envelope-derived rectangle (otherwise) is transformed to
            EPSG:4326 lon/lat and then unioned. The convex hull of the
            union is the merged result.
        origin: folder path or filepath (str), for logging.

    Returns:
        Canonical ``GeospatialExtent`` (``geometry`` Polygon +
        ``convex_hull=True``) in EPSG:4326 lon/lat. Falls back to
        ``bbox_merge`` (returning ``convex_hull=False``) when the hull
        cannot be calculated. ``None`` when no entry has an identifiable
        spatial extent.
    """
    from .geospatial_extent import _close_ring, make_extent

    logger.debug("convex hull metadata {}".format(metadata))
    des_crs = osr.SpatialReference()
    des_crs.ImportFromEPSG(WGS84_EPSG_ID)
    des_crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    geometries = []
    for name, entry in metadata.items():
        if not isinstance(entry, dict) or (
            "envelope" not in entry and "geometry" not in entry
        ):
            continue
        try:
            if entry.get("convex_hull") and "geometry" in entry:
                ring_coords = entry["geometry"]["coordinates"][0]
            else:
                minx, miny, maxx, maxy = entry["envelope"]
                ring_coords = [
                    [minx, miny],
                    [maxx, miny],
                    [maxx, maxy],
                    [minx, maxy],
                    [minx, miny],
                ]
            polygon = _ring_polygon(ring_coords)
            source = _source_srs(entry)
            if source is not None:
                polygon.Transform(osr.CoordinateTransformation(source, des_crs))
            geometries.append(polygon)
        except Exception as e:
            logger.debug(
                "{} could not be added to convex-hull merge: {}".format(name, e)
            )

    if not geometries:
        logger.debug(
            " ** {} does not have geometries with identifiable geographical extent for convex hull".format(
                origin
            )
        )
        return None

    try:
        geom_collection = ogr.Geometry(ogr.wkbGeometryCollection)
        for geom in geometries:
            geom_collection.AddGeometry(geom)
        convex_hull = geom_collection.ConvexHull()
        if convex_hull is None:
            logger.warning(
                "Could not calculate convex hull for merged geometries from {} - "
                "insufficient data points or collinear coordinates. Falling back to bounding box.".format(
                    origin
                )
            )
            return bbox_merge(metadata, origin)

        base_type = ogr.GT_Flatten(convex_hull.GetGeometryType())
        if base_type != ogr.wkbPolygon:
            logger.debug(
                "Merged convex hull from {} is not a polygon (type {}); falling back".format(
                    origin, base_type
                )
            )
            return bbox_merge(metadata, origin)

        ring = convex_hull.GetGeometryRef(0)
        convex_hull_coords = []
        if ring is not None:
            for i in range(ring.GetPointCount()):
                x, y, _z = ring.GetPoint(i)
                convex_hull_coords.append([x, y])

        logger.debug(
            "{} contains {} geometries with convex hull merged".format(
                origin, len(geometries)
            )
        )
        return make_extent(
            geometry={
                "type": "Polygon",
                "coordinates": [_close_ring(convex_hull_coords)],
            },
            convex_hull=True,
        )
    except Exception as e:
        logger.warning(
            "Error calculating merged convex hull for {}: {}. Falling back to bounding box.".format(
                origin, e
            )
        )
        return bbox_merge(metadata, origin)


def tbox_merge(metadata, path, time_format=None):
    """
    Function purpose: Merge time boxes
    metadata: metadata with geoextent extraction from multiple files (dict)
    path: path of directory being merged
    time_format: output time format (None for default, preset name, or strftime string)
    Output: Merged tbox

    Open-ended ranges (issue #157): an entry whose tbox end is ``None``
    marks the merged range as open-ended — the open end dominates the
    union, so the merged tbox is ``[min_start, None]``.
    """
    boxes = []
    open_ended = False
    num_files = len(metadata.items())
    for x, y in metadata.items():
        if isinstance(y, dict):
            try:
                tbox = y["tbox"]
                if tbox[0] is None:
                    # No usable start; an open end without a start is not
                    # a mergeable range.
                    continue
                boxes.append(tbox[0])
                if tbox[1] is None:
                    open_ended = True
                else:
                    boxes.append(tbox[1])
            except (KeyError, IndexError, TypeError):
                pass

    num_time_files = len(boxes)
    if num_time_files == 0:
        logger.debug(
            " ** Directory {} does not have files with identifiable temporal extent".format(
                path
            )
        )
        return None

    else:
        # Parse date strings flexibly (they may be in different formats)
        # Two paths:
        # 1) Standard stdlib parses (CE-only, supports time-of-day formats).
        # 2) Signed ISO fallback for negative years / deep-time mentions
        #    emitted by the text/NER pipeline (issue #112), which Python's
        #    datetime cannot represent.
        _parse_formats = [
            "%Y-%m-%dT%H:%M:%SZ",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d",
        ]
        parsed_boxes = []  # CE-range mentions, parsed to datetime
        signed_boxes = []  # signed-ISO strings (year tuple, original string)
        for date_str in boxes:
            parsed = None
            for fmt in _parse_formats:
                try:
                    parsed = datetime.datetime.strptime(date_str, fmt)
                    break
                except ValueError:
                    continue
            if parsed is not None:
                parsed_boxes.append(parsed)
                continue
            signed = parse_signed_iso(date_str)
            if signed is not None:
                signed_boxes.append((signed, date_str))
                continue
            logger.warning(
                "Cannot parse date '{}' in tbox_merge, skipping".format(date_str)
            )

        if not parsed_boxes and not signed_boxes:
            return None

        # If only CE dates are present, preserve the original behaviour
        # (honour --time-format, including iso8601 with time-of-day).
        if not signed_boxes:
            out_fmt = resolve_time_format(time_format)
            min_date = min(parsed_boxes).strftime(out_fmt)
            if open_ended:
                time_ext = [min_date, None]
            else:
                max_date = max(parsed_boxes).strftime(out_fmt)
                time_ext = [min_date, max_date]
        else:
            # Mixed (or deep-time) — fall back to signed ISO compare. Lift
            # CE datetimes into signed-ISO tuples to compare uniformly.
            tuples = list(signed_boxes)
            for dt in parsed_boxes:
                key = (dt.year, dt.month, dt.day)
                tuples.append((key, signed_iso_format(dt.year, dt.month, dt.day)))
            tuples.sort(key=lambda t: t[0])
            if open_ended:
                time_ext = [tuples[0][1], None]
            else:
                time_ext = [tuples[0][1], tuples[-1][1]]
            if time_format is not None:
                logger.debug(
                    "tbox_merge: --time-format is not applied when deep-time "
                    "(pre-CE) mentions are present; signed ISO year format is used."
                )

        logger.debug(
            "Folder {} contains {} files out of {} with identifiable temporal extent".format(
                path, int(num_time_files), num_files
            )
        )

    return time_ext


def transform_bbox(x):
    """
    Function purpose: Transform bounding box (str) into geometry
    x: bounding box (str)
    """

    try:
        ring = ogr.Geometry(ogr.wkbLinearRing)
        ring.AddPoint(x[0], x[1])
        ring.AddPoint(x[2], x[1])
        ring.AddPoint(x[2], x[3])
        ring.AddPoint(x[0], x[3])
        ring.CloseRings()
        # Create polygon
        poly = ogr.Geometry(ogr.wkbPolygon)
        poly.AddGeometry(ring)
        poly.FlattenTo2D()
        bbox = poly.ExportToWkt()

    except:
        bbox = None

    return bbox


def transform_tbox(x):
    """
    Function purpose: Transform time box (list) into int
    x: time box (list)

    An open-ended range (``[start, None]``, issue #157) renders with an
    empty end after the slash, e.g. ``"2017-01-01/"``.
    """

    if x is None:
        return None
    elif isinstance(x, list):
        end = x[1] if len(x) > 1 else None
        return str(x[0]) + "/" + (str(end) if end is not None else "")


def extract_details(details):
    """
    Function purpose: Extracts details from geoextent extraction
    details: dictionary with geoextent extraction
    Output: dataframe organized by filename, file format, handler, bbox, tbox and crs by file.
    """

    filename = []
    file_format = []
    handler = []
    bbox = []
    tbox = []
    crs = []

    for i in details:
        file = details[i]

        if file is None:
            filename.append([i])
            file_format_v = os.path.splitext(i)[1][1:]
            if file_format_v == "":
                file_format_v = "undetected"
            file_format.append([file_format_v])
            handler.append([None])
            bbox.append([None])
            tbox.append([None])
            crs.append([None])
        else:
            filename.append([i])
            file_format.append([file.get("format")])
            handler_v = file.get("geoextent_handler")
            bbox_v = file.get("bbox")
            tbox_v = file.get("tbox")
            crs_v = file.get("crs")
            handler.append([handler_v])
            bbox.append([bbox_v])
            tbox.append([tbox_v])
            crs.append([crs_v])

            if file.get("format") == "folder":
                details_folder = extract_details(file["details"])
                filename.append(details_folder["filename"])
                file_format.append(details_folder["format"])
                handler.append(details_folder["handler"])
                bbox.append(details_folder["bbox"])
                tbox.append(details_folder["tbox"])
                crs.append(details_folder["crs"])

    if any(isinstance(i, list) for i in filename):
        filename = list(itertools.chain.from_iterable(filename))
        file_format = list(itertools.chain.from_iterable(file_format))
        handler = list(itertools.chain.from_iterable(handler))
        bbox = list(itertools.chain.from_iterable(bbox))
        tbox = list(itertools.chain.from_iterable(tbox))
        crs = list(itertools.chain.from_iterable(crs))

    d = {
        "filename": filename,
        "format": file_format,
        "handler": handler,
        "bbox": bbox,
        "tbox": tbox,
        "crs": crs,
    }
    files = pd.DataFrame(d)
    return files


def extract_output(result, files, current_version):
    """
    Function purpose: Extracts final output from geoextent including all files and containing folder
    result: geoextent output from extraction
    files: user input for initial extraction (e.g name of the main folder)
    current_version: Current geoextent version
    Output: Dataframe with geoextent of all files AND final output (merge) of user request
    """
    filename = files
    file_format = result.get("format")
    handler = "geoextent:" + current_version
    bbox = result.get("bbox")
    tbox = result.get("tbox")
    crs = result.get("crs")

    new_row = {
        "filename": filename,
        "format": file_format,
        "handler": handler,
        "bbox": bbox,
        "tbox": tbox,
        "crs": crs,
    }

    df = extract_details(result["details"])
    df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
    df["bbox"] = df["bbox"].apply(transform_bbox)
    df["tbox"] = df["tbox"].apply(transform_tbox)
    return df


def is_doi(val):
    """
    Function purpose: Returns None if val doesn't match pattern of a DOI.
    http://en.wikipedia.org/wiki/Digital_object_identifier.
    """
    return doi_regexp.match(val)


def normalize_doi(val):
    """
    Function purpose: Return just the DOI (e.g. 10.1234/jshd123)
    from a val that could include a url or doi
    (e.g. https://doi.org/10.1234/jshd123)
    val: DOI or URL (str)
    """
    m = doi_regexp.match(val)
    return m.group(2)


def create_geopackage(df, filename):
    """
    Function purpose: Creates a geopackage file
    df: dataframe from extract_output result
    filename: Name for the Geopackage file
    """
    sr4326 = osr.SpatialReference()
    sr4326.ImportFromEPSG(WGS84_EPSG_ID)

    if os.path.exists(filename):
        os.remove(filename)
        logger.warning("Overwriting {} ".format(filename))

    ds = ogr.GetDriverByName("GPKG").CreateDataSource(filename)
    lyr = ds.CreateLayer("files", geom_type=ogr.wkbPolygon, srs=sr4326)
    lyr.CreateField(ogr.FieldDefn("filename", ogr.OFTString))
    lyr.CreateField(ogr.FieldDefn("handler", ogr.OFTString))
    lyr.CreateField(ogr.FieldDefn("format", ogr.OFTString))
    lyr.CreateField(ogr.FieldDefn("tbox", ogr.OFTString))
    lyr.CreateField(ogr.FieldDefn("crs", ogr.OFTString))

    for i in range(len(df)):
        feat = ogr.Feature(lyr.GetLayerDefn())
        feat["filename"] = df.loc[i, "filename"]
        feat["format"] = df.loc[i, "format"]
        feat["tbox"] = df.loc[i, "tbox"]
        feat["handler"] = df.loc[i, "handler"]
        feat["crs"] = df.loc[i, "crs"]
        if df.loc[i, "bbox"] is not None:
            feat.SetGeometry(ogr.CreateGeometryFromWkt(df.loc[i, "bbox"]))
        lyr.CreateFeature(feat)

    ds = None


def path_output(path):

    if os.path.isdir(path):
        logger.error("Output must be a file, not a directory ")
        raise ValueError("Output must be a file, not a directory: {}".format(path))

    folder_path = os.path.split(path)[0]
    user_path = Path(folder_path)
    if user_path.exists():
        absolute_file_path = user_path.as_posix() + "/" + os.path.split(path)[1]
    else:
        logger.error("Output target directory does not exist: {}".format(path))
        raise ValueError("Output target directory does not exist: {}".format(path))
    return absolute_file_path


def _swap_to_geojson_order(geom):
    """Swap a canonical geometry from EPSG:4326 native ``[lat, lon]`` back to
    GeoJSON ``[lon, lat]`` (RFC 7946).

    Accepts a GeoJSON Polygon dict (the only shape internal callers pass).
    Other inputs are returned unchanged so the helper composes safely with
    optional fields.
    """
    if isinstance(geom, dict) and geom.get("type") == "Polygon":
        new_coords = []
        for ring in geom.get("coordinates", []):
            new_coords.append([[coord[1], coord[0]] for coord in ring])
        return {"type": "Polygon", "coordinates": new_coords}
    return geom


def is_geometry_a_point(geom, tolerance=1e-6):
    """Detect a degenerate point extent.

    Accepts canonical inputs only:
      - GeoJSON Polygon dict (`{"type": "Polygon", "coordinates": [[...]]}`)
      - 4-tuple envelope (`[minx, miny, maxx, maxy]`)

    Returns ``(is_point, [x, y] | None)``. A polygon collapses to a point when
    every ring vertex agrees within ``tolerance``; an envelope collapses when
    min and max agree on both axes.
    """
    if isinstance(geom, dict) and geom.get("type") == "Polygon":
        try:
            coords = geom["coordinates"][0]
        except (KeyError, IndexError, TypeError):
            return False, None
        if len(coords) < 2:
            return False, None
        first = coords[0]
        for c in coords[1:]:
            if abs(c[0] - first[0]) > tolerance or abs(c[1] - first[1]) > tolerance:
                return False, None
        return True, list(first[:2])

    if isinstance(geom, list) and len(geom) == 4:
        minx, miny, maxx, maxy = geom
        if abs(minx - maxx) <= tolerance and abs(miny - maxy) <= tolerance:
            return True, [minx, miny]
        return False, None

    return False, None


def _processed_entries(details):
    """The entries of ``details`` without the files skipped because of their size."""
    return [
        entry
        for entry in details.values()
        if not (isinstance(entry, dict) and "skipped" in entry)
    ]


def create_extraction_metadata(inputs, version, output_data=None):
    """
    Create extraction metadata for geoextent output

    Args:
        inputs: List of input paths/URLs/identifiers
        version: Geoextent version string
        output_data: Optional dict containing extraction statistics

    Returns:
        Dict containing extraction metadata
    """
    metadata = {
        "version": version,
        "inputs": inputs if isinstance(inputs, list) else [inputs],
    }

    # Add statistics if output data is provided
    if output_data:
        stats = {}
        total_size_bytes = 0

        # Count files processed from details
        if "details" in output_data and isinstance(output_data["details"], dict):
            # Count all files in details (could be nested from directories)
            details_dict = output_data["details"]
            total_files = 0
            files_with_extent = 0

            for detail in _processed_entries(details_dict):
                if isinstance(detail, dict):
                    # Check if this is a nested structure (from directory processing)
                    if "details" in detail and isinstance(detail["details"], dict):
                        # This is a directory result with nested files
                        total_files += len(_processed_entries(detail["details"]))
                        files_with_extent += sum(
                            1
                            for subdetail in detail["details"].values()
                            if isinstance(subdetail, dict)
                            and (
                                subdetail.get("envelope") is not None
                                or subdetail.get("geometry") is not None
                            )
                        )
                        # Use tracked file_size_bytes from nested files
                        for subdetail in detail["details"].values():
                            if (
                                isinstance(subdetail, dict)
                                and "file_size_bytes" in subdetail
                            ):
                                total_size_bytes += subdetail["file_size_bytes"]
                    else:
                        # This is a single file result
                        total_files += 1
                        if (
                            detail.get("envelope") is not None
                            or detail.get("geometry") is not None
                        ):
                            files_with_extent += 1
                        # Use tracked file_size_bytes
                        if "file_size_bytes" in detail:
                            total_size_bytes += detail["file_size_bytes"]

            stats["files_processed"] = total_files
            stats["files_with_extent"] = files_with_extent
        else:
            # Single file case
            stats["files_processed"] = 1
            stats["files_with_extent"] = (
                1
                if (
                    output_data.get("envelope") is not None
                    or output_data.get("geometry") is not None
                )
                else 0
            )
            # Use tracked file_size_bytes from output_data
            if "file_size_bytes" in output_data:
                total_size_bytes = output_data["file_size_bytes"]

        # Convert bytes to human-readable format using humanfriendly
        stats["total_size"] = humanfriendly.format_size(total_size_bytes, binary=True)

        metadata["statistics"] = stats

    # Surface follow chain info if present
    if output_data and isinstance(output_data, dict) and "followed" in output_data:
        metadata["followed"] = output_data["followed"]

    return metadata


def create_geojson_feature_collection(
    extent_output, extraction_metadata=None, native_order=False
):
    """
    Convert geoextent output to a valid GeoJSON FeatureCollection

    GeoJSON coordinates always use [longitude, latitude] order per RFC 7946,
    regardless of the --legacy flag or axis order setting.

    Args:
        extent_output: Dict containing the geoextent output
        extraction_metadata: Optional dict with extraction metadata (inputs, version, statistics)
        native_order: If True, input bbox is in EPSG:4326 native [lat, lon] order and
                      coordinates will be swapped back to [lon, lat] for RFC 7946 compliance

    Returns:
        Dict containing a GeoJSON FeatureCollection with a single Feature
    """
    if not extent_output:
        return extent_output
    geometry = extent_output.get("geometry")
    envelope = extent_output.get("envelope")
    if geometry is None and envelope is None:
        return extent_output

    is_convex_hull = extent_output.get("convex_hull", False)

    # Build a working geometry (Polygon) in internal lon/lat order; swap at end if requested.
    if geometry is not None:
        geom = geometry
    else:
        geom = {
            "type": "Polygon",
            "coordinates": [
                [
                    [envelope[0], envelope[1]],
                    [envelope[2], envelope[1]],
                    [envelope[2], envelope[3]],
                    [envelope[0], envelope[3]],
                    [envelope[0], envelope[1]],
                ]
            ],
        }

    if native_order:
        # Geometry is in EPSG:4326 native [lat, lon] order (post _swap_coordinate_order);
        # GeoJSON requires [lon, lat] so swap back.
        geom = _swap_to_geojson_order(geom)

    # Detect degenerate point geometry (collapsed envelope / single-point ring).
    # Uses a tolerance so the epsilon-inflated rectangles ``convex_hull_merge``
    # emits for point inputs (1e-10 degrees per side) still classify as points.
    is_point, point_coords = is_geometry_a_point(geom, tolerance=1e-6)
    if is_point:
        point = list(point_coords)
        kind = "convex hull" if is_convex_hull else "bounding box"
        logger.warning(
            f"Geometry at {point} is a single point, creating Point geometry instead of {kind}"
        )
        geom = {"type": "Point", "coordinates": point}

    # Properties that should go to geoextent_extraction instead of feature properties
    extraction_props = [
        "format",
        "geoextent_handler",
        "convex_hull",
        "file_size_bytes",
    ]

    # Create minimal feature properties (only keep placename and custom properties)
    properties = {}

    # Add placename if available
    if "placename" in extent_output:
        properties["placename"] = extent_output["placename"]

    # Add any other properties that are not extraction metadata or canonical extent fields
    _excluded = {"envelope", "geometry", "details", "placename"} | set(extraction_props)
    for key, value in extent_output.items():
        if key not in _excluded:
            properties[key] = value

    feature = {"type": "Feature", "geometry": geom, "properties": properties}
    feature_collection = {"type": "FeatureCollection", "features": [feature]}

    if "details" in extent_output:
        feature_collection["details"] = extent_output["details"]

    if extraction_metadata is not None:
        if "format" in extent_output:
            extraction_metadata["format"] = extent_output["format"]
        if "geoextent_handler" in extent_output:
            extraction_metadata["geoextent_handler"] = extent_output[
                "geoextent_handler"
            ]
        # No crs field in canonical public output — geoextent always emits EPSG:4326.

        if is_point:
            extraction_metadata["extent_type"] = "point"
        else:
            extraction_metadata["extent_type"] = (
                "convex_hull" if is_convex_hull else "bounding_box"
            )

        feature_collection["geoextent_extraction"] = extraction_metadata

    return feature_collection


def format_extent_output(
    extent_output, output_format="geojson", extraction_metadata=None, native_order=False
):
    """
    Convert geoextent output to different formats

    For GeoJSON format, coordinates always use [lon, lat] per RFC 7946.
    For WKT/WKB formats, coordinate order follows the axis order setting.

    Args:
        extent_output: Dict containing the geoextent output
        output_format: String specifying the output format ("geojson", "wkt", "wkb")
        extraction_metadata: Optional dict with extraction metadata (inputs, version, statistics)
        native_order: If True, input is in EPSG:4326 native [lat, lon] order (passed to GeoJSON construction)

    Returns:
        Dict with formatted output - for GeoJSON format, returns a FeatureCollection
    """
    if not extent_output:
        return extent_output

    has_spatial = (
        extent_output.get("geometry") is not None
        or extent_output.get("envelope") is not None
    )

    # For GeoJSON format, create a proper FeatureCollection
    if output_format.lower() == "geojson" and has_spatial:
        return create_geojson_feature_collection(
            extent_output, extraction_metadata, native_order=native_order
        )

    # For other formats or when no spatial extent present, use the original logic
    if not has_spatial:
        return extent_output

    # Work with a copy to avoid modifying the original
    formatted_output = extent_output.copy()
    is_convex_hull = extent_output.get("convex_hull", False)
    geometry = extent_output.get("geometry")
    envelope = extent_output.get("envelope")

    if output_format.lower() in ("wkt", "wkb"):
        if is_convex_hull and geometry is not None:
            coords = geometry["coordinates"][0]
            if output_format.lower() == "wkt":
                formatted_output["geometry"] = convex_hull_coords_to_wkt(coords)
            else:
                formatted_output["geometry"] = convex_hull_coords_to_wkb(coords)
        elif envelope is not None and len(envelope) == 4:
            if output_format.lower() == "wkt":
                formatted_output["geometry"] = bbox_to_wkt(envelope)
            else:
                formatted_output["geometry"] = bbox_to_wkb(envelope)

    # Handle details if present (for directories/multiple files)
    if "details" in formatted_output and isinstance(formatted_output["details"], dict):
        for key, detail in formatted_output["details"].items():
            if isinstance(detail, dict):
                formatted_output["details"][key] = format_extent_output(
                    detail, output_format
                )

    return formatted_output


def bbox_to_wkt(bbox):
    """
    Convert bounding box coordinates to WKT POLYGON format

    Coordinate order follows the axis order setting:
    - Default (native EPSG:4326): [minlat, minlon, maxlat, maxlon]
    - Legacy mode: [minlon, minlat, maxlon, maxlat]

    Args:
        bbox: List of 4 coordinates in the current axis order

    Returns:
        String containing WKT polygon representation
    """
    if not bbox or len(bbox) != 4:
        return None

    minx, miny, maxx, maxy = bbox
    wkt = f"POLYGON(({minx} {miny},{maxx} {miny},{maxx} {maxy},{minx} {maxy},{minx} {miny}))"
    return wkt


def bbox_to_wkb(bbox):
    """
    Convert bounding box coordinates to WKB (Well-Known Binary) format

    Coordinate order follows the axis order setting:
    - Default (native EPSG:4326): [minlat, minlon, maxlat, maxlon]
    - Legacy mode: [minlon, minlat, maxlon, maxlat]

    Args:
        bbox: List of 4 coordinates in the current axis order

    Returns:
        String containing hexadecimal WKB representation
    """
    if not bbox or len(bbox) != 4:
        return None

    # Create WKT first, then convert to WKB using OGR
    wkt = bbox_to_wkt(bbox)
    if wkt:
        geom = ogr.CreateGeometryFromWkt(wkt)
        if geom:
            return geom.ExportToWkb(ogr.wkbNDR).hex().upper()
    return None


def geojson_to_bbox(geojson_geom):
    """
    Extract bounding box from GeoJSON geometry

    Args:
        geojson_geom: GeoJSON geometry object

    Returns:
        List of [minx, miny, maxx, maxy] or None
    """
    if not geojson_geom or "coordinates" not in geojson_geom:
        return None

    coords = geojson_geom["coordinates"]

    # Flatten all coordinates to find bounds
    all_coords = []

    def flatten_coords(coord_array):
        if isinstance(coord_array, list):
            if len(coord_array) == 2 and isinstance(coord_array[0], (int, float)):
                # This is a coordinate pair [x, y]
                all_coords.append(coord_array)
            else:
                # This is a nested array, recurse
                for item in coord_array:
                    flatten_coords(item)

    flatten_coords(coords)

    if not all_coords:
        return None

    # Extract x and y coordinates
    x_coords = [coord[0] for coord in all_coords]
    y_coords = [coord[1] for coord in all_coords]

    return [min(x_coords), min(y_coords), max(x_coords), max(y_coords)]


def create_spatial_extent(geometry, crs="4326", extent_type="bounding_box"):
    """
    Create a standardized spatial extent structure

    Args:
        geometry: GeoJSON geometry object
        crs: Coordinate reference system (default "4326")
        extent_type: Type of extent ("bounding_box" or "convex_hull")

    Returns:
        Standardized spatial extent dictionary
    """
    bbox = geojson_to_bbox(geometry)

    return {"geometry": geometry, "bbox": bbox, "crs": crs, "extent_type": extent_type}


def coords_to_geojson_polygon(coords):
    """
    Convert coordinate array to GeoJSON Polygon

    Args:
        coords: Array of [x, y] coordinate pairs

    Returns:
        GeoJSON Polygon geometry
    """
    if not coords or len(coords) < 3:
        return None

    # Ensure the polygon is closed
    if coords[0] != coords[-1]:
        coords = coords + [coords[0]]

    return {"type": "Polygon", "coordinates": [coords]}


def convex_hull_coords_to_wkt(coords):
    """
    Convert convex hull coordinates to WKT POLYGON format

    Args:
        coords: List of [x,y] coordinate pairs representing convex hull vertices

    Returns:
        String containing WKT polygon representation
    """
    if not coords or len(coords) < 3:
        return None

    # Ensure the polygon is closed (first and last points should be the same)
    if coords[0] != coords[-1]:
        coords = coords + [coords[0]]

    # Format coordinates as "x y" pairs
    coord_strs = [f"{x} {y}" for x, y in coords]
    wkt = f"POLYGON(({','.join(coord_strs)}))"
    return wkt


def convex_hull_coords_to_wkb(coords):
    """
    Convert convex hull coordinates to WKB (Well-Known Binary) format

    Coordinate order follows the axis order setting:
    - Default (native EPSG:4326): [lat, lon] pairs
    - Legacy mode: [lon, lat] pairs

    Args:
        coords: List of coordinate pairs representing convex hull vertices

    Returns:
        String containing hexadecimal WKB representation
    """
    if not coords or len(coords) < 3:
        return None

    try:
        # Create a geometry from the convex hull coordinates
        ring = ogr.Geometry(ogr.wkbLinearRing)

        # Ensure the polygon is closed
        if coords[0] != coords[-1]:
            coords = coords + [coords[0]]

        for x, y in coords:
            ring.AddPoint(x, y)

        # Create polygon
        polygon = ogr.Geometry(ogr.wkbPolygon)
        polygon.AddGeometry(ring)

        # Convert to WKB (little-endian) and then to hex string
        wkb_bytes = polygon.ExportToWkb(ogr.wkbNDR)
        return wkb_bytes.hex().upper()

    except Exception as e:
        logger.debug(f"Error converting convex hull coords to WKB: {e}")
        return None


def parse_download_size(size_string):
    """
    Parse a download size string using filesizelib

    Args:
        size_string: Size string like '100MB', '2GB', etc.

    Returns:
        int: Size in bytes, or None if parsing fails
    """
    if size_string is None:
        return None

    try:
        storage = filesizelib.Storage.parse(size_string)
        bytes_value = int(storage.convert_to_bytes())
        human_size = humanfriendly.format_size(bytes_value, binary=True)
        logger.debug(f"Successfully parsed '{size_string}' as {human_size}")
        return bytes_value
    except (ValueError, AttributeError) as e:
        logger.warning(
            f"Invalid size format '{size_string}': {e}. Expected format like '100MB', '2.5GB', etc."
        )
        return None
    except Exception as e:
        logger.warning(f"Unexpected error parsing download size '{size_string}': {e}")
        return None


def parse_size_limit(size_string, label):
    """
    Parse and validate a size limit given by the user

    Args:
        size_string: Size string like '100MB', or None / '' for no limit
        label: What is limited, for the error messages (e.g. 'Download size')

    Returns:
        int: Limit in bytes, or None for no limit

    Raises:
        ValueError: If the limit is blank, has an invalid format or is not positive
    """
    if not size_string:
        return None

    size_bytes = parse_download_size(size_string.strip())
    if size_bytes is None:
        error_msg = (
            f"Invalid {label.lower()} format: '{size_string}'. "
            f"Please use format like '100MB', '2GB', '500KB', '1.5TB', etc. "
            f"Supported units: B, KB, MB, GB, TB, PB."
        )
    elif size_bytes <= 0:
        error_msg = f"{label} must be positive, got: {size_string}"
    else:
        return size_bytes

    logger.error(error_msg)
    raise ValueError(error_msg)


def is_directory_dataset(path):
    """True for the path of a dataset that is a folder (File Geodatabase, Zarr)."""
    return os.fspath(path).rstrip("/" + os.sep).endswith((".gdb", ".zarr"))


def path_size(path):
    """Size in bytes of a file, or of all files in a folder; 0 if unreadable."""
    if os.path.isdir(path):
        paths = [os.path.join(folder, n) for folder, _, ns in os.walk(path) for n in ns]
    else:
        paths = [path]
    size = 0
    for file_path in paths:
        try:
            size += os.path.getsize(file_path)
        except OSError:
            logger.debug("Could not read the size of %s", file_path)
    return size


def directory_dataset_of(name):
    """The File Geodatabase or Zarr store that ``name`` is in, or None."""
    folders = name.split("/")[:-1]
    for i, folder in enumerate(folders, 1):
        if is_directory_dataset(folder):
            return "/".join(folders[:i])
    return None


def skip_large_files(files_info, max_file_size):
    """
    Leave out the files that are larger than ``max_file_size``

    The files of one Shapefile, File Geodatabase or Zarr store are compared by
    their total size: they are of no use without each other, and GDAL reads the
    whole Shapefile when given only its .dbf or .shx.

    Args:
        files_info: List of dicts with 'name' and 'size' keys (size in bytes;
            None or 0 if unknown, such files are kept)
        max_file_size: Largest size to keep in bytes, or None for no limit

    Returns:
        tuple: (kept_files, skipped) where skipped maps the name of each file
            left out to the reason
    """
    if max_file_size is None:
        return files_info, {}

    shapefiles, other_files = _group_shapefile_components(files_info)
    datasets = {}
    for file_info in other_files:
        folder = directory_dataset_of(file_info.get("name") or "")
        datasets.setdefault(folder or id(file_info), []).append(file_info)

    skipped = {}
    skipped_ids = set()
    for dataset in [*shapefiles, *datasets.values()]:
        size = sum(f.get("size") or 0 for f in dataset)
        if size <= max_file_size:
            continue
        reason = (
            f"{size:,} bytes exceeds the file size limit of {max_file_size:,} bytes"
        )
        if len(dataset) > 1:
            reason += f" (dataset of {len(dataset)} files)"
        skipped.update((f.get("name"), reason) for f in dataset)
        skipped_ids.update(id(f) for f in dataset)
        # A Zarr store can have very many files
        names = ", ".join(str(f.get("name")) for f in dataset[:10])
        more = f" and {len(dataset) - 10} more files" if len(dataset) > 10 else ""
        logger.warning("Skipping %s%s: %s", names, more, reason)

    return [f for f in files_info if id(f) not in skipped_ids], skipped


def _group_shapefile_components(files_info):
    """
    Group shapefile components together so they stay together during selection.

    Args:
        files_info: List of file dicts with 'name' and 'size' keys

    Returns:
        tuple: (shapefile_groups, standalone_files)
            - shapefile_groups: List of lists, each inner list contains related shapefile components
            - standalone_files: List of individual files that are not part of shapefiles
    """
    import os

    # Common shapefile extensions
    shapefile_extensions = {
        ".shp",
        ".shx",
        ".dbf",
        ".prj",
        ".sbn",
        ".sbx",
        ".cpg",
        ".shp.xml",
    }

    # Group files by base name (without extension)
    groups = {}
    standalone_files = []

    for file_info in files_info:
        filename = file_info.get("name", "")

        # Handle .shp.xml extension specially
        if filename.endswith(".shp.xml"):
            base_name = filename[:-8]  # Remove .shp.xml
            extension = ".shp.xml"
        else:
            base_name, extension = os.path.splitext(filename)

        if extension.lower() in shapefile_extensions:
            # This is a shapefile component
            if base_name not in groups:
                groups[base_name] = []
            groups[base_name].append(file_info)
        else:
            # Standalone file
            standalone_files.append(file_info)

    # Convert groups to list of lists, only include groups with multiple components
    shapefile_groups = []
    for base_name, components in groups.items():
        if len(components) > 1:
            # Sort components by extension to have consistent ordering
            components.sort(key=lambda f: f.get("name", ""))
            shapefile_groups.append(components)
        else:
            # Single component, treat as standalone
            standalone_files.extend(components)

    return shapefile_groups, standalone_files


def filter_files_by_size(
    files_info: list,
    max_download_size: int,
    method: str = "ordered",
    seed: int = DEFAULT_DOWNLOAD_SAMPLE_SEED,
    provider_name: str = None,
):
    """
    Filter files based on cumulative download size limit and selection method.

    The max_download_size applies to the total of all files combined, not individual files.
    Files are selected until the cumulative total would exceed the limit.

    Args:
        files_info: List of dicts with 'name' and 'size' keys (size in bytes)
        max_download_size: Maximum cumulative download size in bytes for all files combined
        method: Selection method - 'ordered' (as returned by provider), 'random', 'smallest' (smallest files first), or 'largest' (largest files first)
        seed: Random seed for reproducible random selection
        provider_name: If set, raise DownloadSizeExceeded instead of silently
            truncating when files are skipped. When None (default), behavior is
            unchanged (silent truncation for backward compatibility).

    Returns:
        tuple: (selected_files, total_size, skipped_files)

    Raises:
        DownloadSizeExceeded: When provider_name is set and files would be skipped
    """
    if not files_info or max_download_size is None:
        return files_info, sum(f.get("size", 0) for f in files_info), []

    # Filter out files without size information
    files_with_size = [
        f for f in files_info if f.get("size") is not None and f.get("size") > 0
    ]
    files_without_size = [
        f for f in files_info if f.get("size") is None or f.get("size") <= 0
    ]

    # Group shapefile components together to ensure they stay together
    shapefile_groups, standalone_files = _group_shapefile_components(files_with_size)

    # Apply selection method to groups and standalone files
    all_items = shapefile_groups + standalone_files

    def get_item_size(item):
        """Get total size of an item (file or shapefile group)"""
        if isinstance(item, list):
            # Shapefile group - sum all components
            return sum(f.get("size", 0) for f in item)
        else:
            # Individual file
            return item.get("size", 0)

    if method == "random":
        # Set seed for reproducible results
        random.seed(seed)
        random.shuffle(all_items)
    elif method == "smallest":
        # Sort by size - smallest first
        all_items.sort(key=get_item_size)
    elif method == "largest":
        # Sort by size - largest first
        all_items.sort(key=get_item_size, reverse=True)
    # For "ordered" method, items are processed in original order (as returned by provider)

    selected_files = []
    total_size = 0
    skipped_items = []

    # Select items that fit within the cumulative size limit
    # Stop as soon as adding the next item would exceed the limit
    for item in all_items:
        if isinstance(item, list):
            # Shapefile group - all components stay together
            group_size = sum(f.get("size", 0) for f in item)
            if total_size + group_size <= max_download_size:
                selected_files.extend(item)
                total_size += group_size
                group_names = [f.get("name", "unknown") for f in item]
                logger.debug(
                    f"Selected shapefile group ({', '.join(group_names)}): {group_size:,} bytes"
                )
            else:
                # This group would exceed the cumulative limit, skip it and all remaining items
                skipped_items.extend(item)
                for remaining_item in all_items[all_items.index(item) + 1 :]:
                    if isinstance(remaining_item, list):
                        skipped_items.extend(remaining_item)
                    else:
                        skipped_items.append(remaining_item)
                logger.debug(
                    f"Cumulative limit reached. Skipping shapefile group and remaining files."
                )
                break
        else:
            # Individual file
            file_size = item.get("size", 0)
            if total_size + file_size <= max_download_size:
                selected_files.append(item)
                total_size += file_size
                logger.debug(
                    f"Selected file {item.get('name', 'unknown')}: {file_size:,} bytes"
                )
            else:
                # This file would exceed the cumulative limit, skip it and all remaining items
                skipped_items.append(item)
                for remaining_item in all_items[all_items.index(item) + 1 :]:
                    if isinstance(remaining_item, list):
                        skipped_items.extend(remaining_item)
                    else:
                        skipped_items.append(remaining_item)
                logger.debug(
                    f"Cumulative limit reached. Skipping file and remaining files."
                )
                break

    # Add files without size info (these will be handled by individual providers)
    # Note: These are added to selected files but not counted toward the size limit
    selected_files.extend(files_without_size)

    if skipped_items:
        logger.info(
            f"Cumulative download size limit reached ({humanfriendly.format_size(max_download_size, binary=True)})."
        )
        logger.info(
            f"Selected {len(selected_files)} files totaling {humanfriendly.format_size(total_size, binary=True)}"
        )
        logger.info(f"Skipped {len(skipped_items)} files due to cumulative size limit.")

        if provider_name is not None:
            from .exceptions import DownloadSizeExceeded

            total_available = sum(f.get("size", 0) for f in files_info)
            raise DownloadSizeExceeded(
                total_available, max_download_size, provider_name
            )

    return selected_files, total_size, skipped_items


class GeojsonioUrlError(Exception):
    """Raised by :func:`generate_geojsonio_url` when URL generation fails
    *and* the caller asked to surface the underlying reason via
    ``raise_on_error=True``. The default mode keeps the legacy return-None
    behaviour so existing internal callers don't need to change."""


# Threshold above which the ``geojsonio`` library switches from URL-fragment
# encoding to anonymous-gist upload. Mirrors ``geojsonio.MAX_URL_LEN`` (150e3
# bytes of GeoJSON content). geojson.io itself doesn't publish a maximum
# payload size — this is purely the wrapper library's choice. Read from the
# library at import time so the threshold stays in sync if it's ever bumped.
try:
    from geojsonio.geojsonio import MAX_URL_LEN as _GEOJSONIO_URL_FRAGMENT_LIMIT

    _GEOJSONIO_URL_FRAGMENT_LIMIT = int(_GEOJSONIO_URL_FRAGMENT_LIMIT)
except Exception:  # pragma: no cover - library API hasn't changed in years
    _GEOJSONIO_URL_FRAGMENT_LIMIT = 150_000


def generate_geojsonio_url(
    extent_output, native_order=False, inputs=None, raise_on_error=False
):
    """
    Generate a geojson.io URL for the spatial extent
    Always uses GeoJSON format with [lon, lat] coordinates per RFC 7946

    Args:
        extent_output: Dict containing the geoextent output with bbox data
        native_order: If True, input is in EPSG:4326 native [lat, lon] order
        inputs: Optional list of original input identifiers (files, URLs, DOIs)
        raise_on_error: If True, raise :class:`GeojsonioUrlError` when the
            ``geojsonio.make_url`` call fails (e.g. GitHub Gist API rejecting
            anonymous gist creation for large payloads). The "no bbox" case
            still returns ``None`` — only network/service errors raise.

    Returns:
        String containing the geojson.io URL, or None if no spatial extent
        available (or if the URL service call failed and
        ``raise_on_error=False``).
    """

    if not extent_output or (
        not extent_output.get("geometry") and not extent_output.get("envelope")
    ):
        return None

    # Force conversion to GeoJSON format for geojsonio URL generation
    # This ensures that regardless of the requested output format (WKT, WKB, etc.),
    # the geojsonio URL will always display proper GeoJSON geometry
    geojson_output = format_extent_output(
        extent_output, "geojson", native_order=native_order
    )

    # The format_extent_output function will return a FeatureCollection for GeoJSON format
    if geojson_output and geojson_output.get("type") == "FeatureCollection":
        payload_size = 0
        try:
            # Inject original input identifiers into Feature properties
            if inputs and geojson_output.get("features"):
                feature = geojson_output["features"][0]
                feature["properties"]["inputs"] = inputs

            # Generate URL using geojsonio. The library encodes payloads
            # below ~150 KB into the URL fragment (geojsonio's
            # ``MAX_URL_LEN = 150e3``); larger payloads are routed to an
            # anonymous GitHub Gist upload, which now returns 401 because
            # anonymous gist creation requires auth — the exception below
            # surfaces that to the caller. geojson.io itself does not
            # document a maximum payload size in its API docs
            # (https://github.com/mapbox/geojson.io/blob/main/API.md);
            # 150 KB is purely the library's choice.
            geojson_string = json.dumps(geojson_output)
            payload_size = len(geojson_string)
            url = geojsonio.make_url(geojson_string)
            return url
        except Exception as e:
            logger = logging.getLogger("geoextent")
            too_big = payload_size > _GEOJSONIO_URL_FRAGMENT_LIMIT
            endpoint = (
                "geojsonio.make_url → GitHub Gist API "
                "(anonymous gist fallback for GeoJSON > ~150 KB)"
                if too_big
                else "geojsonio.make_url"
            )
            hint = (
                " — try --convex-hull to reduce geometry complexity, or "
                "drop optional fields that bloat properties"
                if too_big
                else ""
            )
            logger.warning(
                "Error from %s: %s (payload size %d bytes)%s",
                endpoint,
                e,
                payload_size,
                hint,
            )
            if raise_on_error:
                raise GeojsonioUrlError(
                    f"{endpoint}: {e} (payload size {payload_size} bytes){hint}"
                ) from e
            return None

    # No FeatureCollection: extent has no spatial component. Nothing to render.
    return None
