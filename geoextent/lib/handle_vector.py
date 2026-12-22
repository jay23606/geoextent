import datetime
import logging
import osgeo
from osgeo import ogr
from osgeo import gdal
from . import helpfunctions as hf
import re

null_island = [0] * 4
search = {
    "time": [
        "(.)*timestamp(.)*",
        "(.)*datetime(.)*",
        "(.)*time(.)*",
        "date$",
        "^date",
        "^begin",
    ]
}
logger = logging.getLogger("geoextent")


def get_handler_name():
    return "handle_vector"


def get_handler_display_name():
    """Return human-readable name for this handler"""
    return "Vector data"


def _is_end_field(field_name):
    """Check whether a time-matching field name denotes a range end.

    Splits the (lower-cased) name on non-alphanumeric characters and looks
    for an ``end`` token, so ``end_time``, ``end_datetime``, ``end_date``
    and ``end`` match while ``datetime``, ``timestamp`` or ``friend_date``
    do not. Used to recognise open-ended temporal ranges (issue #157): a
    null value in such a field means "no end", not "missing value".
    """
    return "end" in re.split(r"[^a-zA-Z0-9]+", field_name.lower())


def _extract_crs_from_layer(layer, layer_name, operation="extraction"):
    """Extract CRS information from a layer, with fallback to WKT if EPSG unavailable.

    Args:
        layer: OGR layer object
        layer_name: Name of the layer (for logging)
        operation: Description of the operation (for logging, e.g., "extraction", "convex hull transformation")

    Returns:
        tuple: (crs, crs_wkt) where:
            - crs: EPSG code as string, or None if not available
            - crs_wkt: WKT definition as string, or None if not available
    """
    crs = None
    crs_wkt = None

    try:
        spatial_ref = layer.GetSpatialRef()
        if spatial_ref:
            # Try to auto-identify EPSG code
            try:
                spatial_ref.AutoIdentifyEPSG()
                crs = spatial_ref.GetAuthorityCode(None)
            except Exception as epsg_error:
                logger.debug(
                    "Could not auto-identify EPSG for layer {}: {}".format(
                        layer_name, epsg_error
                    )
                )
                crs = None

            # If no EPSG code, try to use WKT definition
            if crs is None:
                try:
                    crs_wkt = spatial_ref.ExportToWkt()
                    if crs_wkt:
                        logger.debug(
                            "Layer {} has no EPSG code, using WKT definition for {}".format(
                                layer_name, operation
                            )
                        )
                except Exception as wkt_error:
                    logger.debug(
                        "Could not export WKT for layer {}: {}".format(
                            layer_name, wkt_error
                        )
                    )
                    crs_wkt = None
    except Exception as e:
        logger.debug("Error extracting CRS from layer {}: \n {}".format(layer_name, e))
        crs = None
        crs_wkt = None

    return crs, crs_wkt


def check_file_supported(filepath, **_kwargs):
    """Checks whether it is valid vector file or not. \n
    input "path": type string, path to file which shall be extracted \n
    """

    logger.debug(filepath)
    try:
        # Suppress GDAL diagnostic messages during format detection (issue #154).
        # GDAL's PDF driver emits 'Headers Error' for non-geospatial PDFs in archives.
        # Use PushErrorHandler/PopErrorHandler for GDAL <3.7 compatibility.
        gdal.PushErrorHandler()
        try:
            file = gdal.OpenEx(filepath)
            driver = file.GetDriver().ShortName
        finally:
            gdal.PopErrorHandler()
    except:
        logger.debug(
            "File {} is NOT supported by handle_vector module".format(filepath)
        )
        return False
    logger.debug("Layer count: {} ".format(file.GetLayerCount()))
    if file.GetLayerCount() > 0:
        if driver != "CSV":
            logger.debug(
                "File {} is supported by handle_vector module".format(filepath)
            )
            file = None
            return True
    logger.debug("File {} is NOT supported by handle_vector module".format(filepath))
    file = None
    return False


def get_temporal_extent(
    filepath, time_format=None, open_ended_handling=None, **_kwargs
):
    """extracts temporal extent of the vector file \n
    input "path": type string, file path to vector file

    Open-ended ranges (issue #157): a null value in an end-named time field
    (``end_time``, ``end_datetime``, ``end_date``, ``end`` — see
    :func:`_is_end_field`) marks the range as open-ended, following the STAC
    convention of ``end_time: null``. ``open_ended_handling`` decides the
    representation: ``"none"`` (default) keeps ``None`` as the tbox end,
    ``"current"`` closes the range at the current date, ``"omit"`` returns
    no temporal extent at all.
    """
    open_ended_handling = hf.resolve_open_ended_handling(open_ended_handling)

    datasource = ogr.Open(filepath)
    layer_count = datasource.GetLayerCount()
    logger.debug("{} contains {} layers".format(filepath, layer_count))
    datetime_list = []

    for layer in datasource:
        logger.debug(
            "{} : Extracting temporal extent from layer {} ".format(filepath, layer)
        )
        layerDefinition = layer.GetLayerDefn()
        field_names = []

        for i in range(layerDefinition.GetFieldCount()):
            field_names.append(layerDefinition.GetFieldDefn(i).GetName())

        logger.debug(
            "Found {} fields : {}".format(
                layerDefinition.GetFieldCount(), str(field_names)
            )
        )

        match_list = []
        for x in search["time"]:
            term = re.compile(x, re.IGNORECASE)
            for j in field_names:
                match = term.search(j)
                if match is not None:
                    match_list.append(j)

        logger.debug("Features name match: {}".format(match_list))

        if len(match_list) == 0:
            logger.debug(
                "File:{} /Layer: {}: No matched fields for temporal extent".format(
                    filepath, layer
                )
            )
            pass
        else:
            datetime_list = []
            end_datetime_list = []  # Valid end dates from end-named fields
            has_null_in_end_field = False

            for time_feature in match_list:
                time_list = []
                null_count = 0
                for feat in layer:
                    time = feat.GetField(time_feature)
                    if time is not None:
                        time_list.append(time)
                        # Track valid end dates separately
                        if _is_end_field(time_feature):
                            end_datetime_list.append(time)
                    else:
                        null_count += 1
                        # Note nulls in end-named fields
                        if _is_end_field(time_feature):
                            has_null_in_end_field = True
                layer.ResetReading()

                if len(time_list) != 0:
                    parsed_time = hf.date_parser(time_list)
                    if parsed_time is not None:
                        datetime_list.extend(parsed_time)
                    else:
                        logger.debug(
                            "File {} / Layer {}  \n"
                            "  {} feature do not have recognizable time format".format(
                                filepath, layer, time_feature
                            )
                        )
                        pass
                else:
                    logger.debug(
                        "File {} / Layer {} \n No values found in {} field".format(
                            filepath, layer, time_feature
                        )
                    )
                    pass

    datasource = None

    if len(datetime_list) == 0:
        logger.debug(
            "File {} do not have recognizable temporal extent".format(filepath)
        )
        return None
    else:
        out_fmt = hf.resolve_time_format(time_format)
        start = min(datetime_list).strftime(out_fmt)

        # H1 fix: If ANY end-named field has at least one valid (non-null) value,
        # use the maximum of all datetime values as the end date. Only treat as
        # open-ended if ALL values in ALL end-named fields are null.
        # This preserves known end dates while documenting that some records had nulls.
        if end_datetime_list:
            # We have at least one valid end date from an end-named field
            logger.debug(
                "File {} / Layer {}: end-named field has {} valid value(s) "
                "(some records may have null end dates)".format(
                    filepath, layer, len(end_datetime_list)
                )
            )
            return [start, max(datetime_list).strftime(out_fmt)]

        # No valid end dates from end-named fields - check if this is open-ended
        if has_null_in_end_field:
            # All end-named field values were null - this is truly open-ended
            if open_ended_handling == "omit":
                logger.debug(
                    "File {} has an open-ended temporal extent; "
                    "open_ended_handling='omit' drops it".format(filepath)
                )
                return None
            if open_ended_handling == "current":
                return [start, datetime.date.today().strftime(out_fmt)]
            # "none" (default): keep the open end as None in the tbox.
            return [start, None]

        # No end-named fields or no nulls - just use max of all dates
        return [start, max(datetime_list).strftime(out_fmt)]


def get_bounding_box(filepath, **_kwargs):
    """Extract the bounding box of a vector file.

    Builds a canonical ``GeospatialExtent`` per layer (envelope + source CRS)
    and merges via :func:`bbox_merge`, which reprojects to WGS84.
    """
    from .geospatial_extent import make_extent

    datasource = ogr.Open(filepath)
    geo_dict = {}

    for layer in datasource:
        layer_name = layer.GetDescription()
        ext = layer.GetExtent()
        envelope = [ext[0], ext[2], ext[1], ext[3]]

        crs, crs_wkt = _extract_crs_from_layer(layer, layer_name, "transformation")

        if envelope == null_island:
            logger.warning(
                "Skipping layer '{}' in {}: degenerate extent [0,0,0,0] (possibly malformed geometry)".format(
                    layer_name, filepath
                )
            )
            continue

        if crs is None and crs_wkt is None:
            logger.debug(
                "Layer {} does not have identifiable CRS. Extent may be unreliable.".format(
                    layer_name
                )
            )

        geo_dict[layer_name] = make_extent(envelope=envelope, crs=crs, crs_wkt=crs_wkt)

    datasource = None

    return hf.bbox_merge(geo_dict, filepath)


def get_convex_hull(filepath, **_kwargs):
    """Extract the convex hull of a vector file.

    Builds a canonical ``GeospatialExtent`` per layer (envelope + hull
    geometry + source CRS) and merges via :func:`convex_hull_merge`, which
    handles per-layer reprojection to WGS84 and the all-layers union.
    """
    from .geospatial_extent import _close_ring, make_extent

    datasource = ogr.Open(filepath)
    geo_dict = {}

    for layer in datasource:
        layer_name = layer.GetDescription()

        geometries = []
        for feature in layer:
            geom = feature.GetGeometryRef()
            if geom is not None:
                geometries.append(geom.Clone())

        if not geometries:
            logger.debug(
                "Layer {} does not contain any geometries for convex hull calculation".format(
                    layer_name
                )
            )
            continue

        try:
            geom_collection = ogr.Geometry(ogr.wkbGeometryCollection)
            for geom in geometries:
                geom_collection.AddGeometry(geom)

            min_x, max_x, min_y, max_y = geom_collection.GetEnvelope()
            envelope = [min_x, min_y, max_x, max_y]

            if min_x == max_x and min_y == max_y:
                logger.debug(
                    "Layer {} contains only a single point, using point as convex hull".format(
                        layer_name
                    )
                )
                hull_coords = [[min_x, min_y]]
            else:
                hull = geom_collection.ConvexHull()
                hull_coords = []
                if (
                    hull is not None
                    and ogr.GT_Flatten(hull.GetGeometryType()) == ogr.wkbPolygon
                ):
                    ring = hull.GetGeometryRef(0)
                    if ring is not None:
                        for i in range(ring.GetPointCount()):
                            x, y, _z = ring.GetPoint(i)
                            hull_coords.append([x, y])
                    env = hull.GetEnvelope()
                    envelope = [env[0], env[2], env[1], env[3]]
                if not hull_coords:
                    logger.debug(
                        "Could not calculate convex hull for layer {}, falling back to bounding box rectangle".format(
                            layer_name
                        )
                    )
                    hull_coords = [
                        [min_x, min_y],
                        [max_x, min_y],
                        [max_x, max_y],
                        [min_x, max_y],
                        [min_x, min_y],
                    ]

            crs, crs_wkt = _extract_crs_from_layer(
                layer, layer_name, "convex hull transformation"
            )
            if envelope == null_island or (crs is None and crs_wkt is None):
                logger.debug(
                    "Layer {} convex hull does not have identifiable geographic extent. CRS may be missing.".format(
                        layer_name
                    )
                )

            geo_dict[layer_name] = make_extent(
                envelope=envelope,
                geometry={
                    "type": "Polygon",
                    "coordinates": [_close_ring(hull_coords)],
                },
                convex_hull=True,
                crs=crs,
                crs_wkt=crs_wkt,
            )
        except Exception as e:
            logger.debug(
                "Error calculating convex hull for layer {}: {}".format(layer_name, e)
            )
            continue

    datasource = None

    if not geo_dict:
        return None
    return hf.convex_hull_merge(geo_dict, filepath)
