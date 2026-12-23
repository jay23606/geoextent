import filesizelib
import functools
import logging
import os
import patoolib
import random
import requests
import threading
import time
import tempfile
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeoutError
from .content_providers import Dryad
from .content_providers import Figshare
from .content_providers import Zenodo
from .content_providers import InvenioRDM
from .content_providers import Pangaea
from .content_providers import OSF
from .content_providers import Dataverse
from .content_providers import GFZ
from .content_providers.journals import OJS as _journals_OJS
from .content_providers.journals import Janeway as _journals_Janeway
from .content_providers.journals import Pensoft as _journals_Pensoft
from .content_providers import Opara
from .content_providers import Senckenberg
from .content_providers import BGR
from .content_providers import MendeleyData
from .content_providers import Wikidata
from .content_providers import FourTU
from .content_providers import RADAR
from .content_providers import ArcticDataCenter
from .content_providers import DataOne
from .content_providers import DEIMSSDR
from .content_providers import ELTERDAR
from .content_providers import BAW
from .content_providers import MDIDE
from .content_providers import GDIDE
from .content_providers import HALODB
from .content_providers import GEOMARMaps
from .content_providers import OSIS
from .content_providers import ERDDAP
from .content_providers import GBIF
from .content_providers import SEANOE
from .content_providers import GeoScienceWorld
from .content_providers import UKCEH
from .content_providers import CKAN
from .content_providers import NFDI4Earth
from .content_providers import STAC
from .content_providers import GitHub
from .content_providers import GitLab
from .content_providers import Forgejo
from .content_providers import SoftwareHeritage
from .content_providers import RemoteRaster
from . import handle_csv
from . import handle_raster
from . import handle_vector
from . import handle_pointcloud
from . import handle_text
from . import helpfunctions as hf
from . import external_metadata
from .text_extraction import pdf as pdf_text
from .text_extraction.mime import is_pdf
from .content_providers.providers import as_service_unavailable
from .exceptions import (
    AccessRefusedError,
    CloudflareBlockedError,
    DownloadSizeExceeded,
    NoDownloadsError,
    ServiceUnavailableError,
)

logger = logging.getLogger("geoextent")
handle_modules = {
    "CSV": handle_csv,
    "pointcloud": handle_pointcloud,
    "raster": handle_raster,
    "vector": handle_vector,
    "text": handle_text,  # last: opt-in via text_method kwarg
}


def _get_content_providers():
    """Return the ordered list of content provider classes."""
    return [
        Wikidata.Wikidata,  # Wikidata first: Q-numbers won't match DOI providers
        Dryad.Dryad,
        FourTU.FourTU,  # Before Figshare: 4TU uses Djehuty with Figshare-compatible API
        Figshare.Figshare,
        Zenodo.Zenodo,
        InvenioRDM.InvenioRDM,  # After Zenodo: catches other InvenioRDM instances
        Pangaea.Pangaea,
        OSF.OSF,
        Dataverse.Dataverse,
        GFZ.GFZ,
        RADAR.RADAR,
        ArcticDataCenter.ArcticDataCenter,
        DataOne.DataOne,  # After Arctic Data Center: generic DataONE CN covers KNB, PISCO, etc.
        GBIF.GBIF,  # Before Pensoft: both may match 10.3897/ but GBIF excludes it
        _journals_Pensoft,
        BGR.BGR,  # BGR before Opara because both accept UUIDs
        BAW.BAW,  # BAW after BGR: similar CSW-based provider
        MDIDE.MDIDE,  # MDI-DE after BAW: similar CSW-based, no DOIs
        GDIDE.GDIDE,  # GDI-DE after MDI-DE: similar CSW-based, no DOIs
        Opara.Opara,
        Senckenberg.Senckenberg,
        DEIMSSDR.DEIMSSDR,  # Before CKAN: deims.org/dataset/... looks like a CKAN URL
        ELTERDAR.ELTERDAR,  # dar.elter-ri.eu URLs and 10.71900 DOIs, no network in validation
        HALODB.HALODB,  # Before CKAN: halo-db.pa.op.dlr.de/dataset/... looks like a CKAN URL
        CKAN.CKAN,  # Generic CKAN catch-all (after specific CKAN providers)
        MendeleyData.MendeleyData,
        NFDI4Earth.NFDI4Earth,  # After DEIMS-SDR: URL-based, no DOIs, no collision risk
        GEOMARMaps.GEOMARMaps,  # maps.geomar.de expedition URLs only, no network in validation
        OSIS.OSIS,  # osis.geomar.de expedition URLs only, no network in validation
        ERDDAP.ERDDAP,  # Before the journal providers and STAC: they request unknown URLs
        SEANOE.SEANOE,
        GeoScienceWorld.GeoScienceWorld,  # After SEANOE: no DOI prefix, validates via URL
        # journals umbrella: HTML-sniffing journal-platform providers, after
        # all DOI-prefix-shortcut providers so a publisher that owns a DOI
        # prefix wins first. OJS goes before Janeway: its generator meta-tag
        # fingerprint is unambiguous; Janeway's fingerprint is broader.
        _journals_OJS,
        _journals_Janeway,
        UKCEH.UKCEH,
        STAC.STAC,  # Late: broad /collections/ URL pattern could false-match
        GitHub.GitHub,  # Very late: github.com URLs are unambiguous, no DOI collision
        GitLab.GitLab,  # After GitHub: broad hostname matching, API probe fallback
        Forgejo.Forgejo,  # After GitLab: Gitea/Forgejo instances, API probe fallback
        SoftwareHeritage.SoftwareHeritage,  # Late: SWHIDs and archive.softwareheritage.org URLs
        RemoteRaster.RemoteRaster,  # Last: catch-all for direct .tif/.tiff URLs
    ]


def _attach_extracted_doi(metadata, repository):
    """If ``repository`` lifted a DOI out of the landing-page head, stash it
    on the per-resource metadata dict so the external-metadata enrichment
    pass can find it. No-op when the metadata is None or the provider did
    not extract one.
    """
    if not isinstance(metadata, dict):
        return
    doi = getattr(repository, "extracted_doi", None)
    if doi:
        metadata["_extracted_doi"] = doi


def _identifier_for_enrichment(identifier, details_entry):
    """Pick the right identifier to pass to CrossRef / DataCite.

    Returns the user-supplied ``identifier`` when it already looks like a
    DOI; otherwise falls back to a DOI the provider lifted out of the
    landing page (``details_entry["_extracted_doi"]``), so a user can pass
    a journal article URL with ``--external-metadata`` and still get an
    enrichment record. Returns ``identifier`` unchanged when nothing
    better is available — the existing call sites handle "no metadata
    found" gracefully.
    """
    if not isinstance(identifier, str):
        return identifier
    if hf.doi_regexp.match(identifier):
        return identifier
    if isinstance(details_entry, dict):
        extracted = details_entry.get("_extracted_doi")
        if isinstance(extracted, str) and hf.doi_regexp.match(extracted):
            return extracted
    return identifier


def _swap_coordinate_order(metadata):
    """Swap coordinate order from internal [lon, lat] to EPSG:4326 native [lat, lon].

    Transforms the canonical fields of a ``GeospatialExtent``:
    ``envelope`` ``[minlon, minlat, maxlon, maxlat]`` → ``[minlat, minlon, maxlat, maxlon]``
    and every coordinate pair inside ``geometry.coordinates`` rings.

    Recursively processes ``details`` dicts for directory/remote results.
    """
    if not isinstance(metadata, dict):
        return metadata

    result = dict(metadata)

    if (
        "envelope" in result
        and isinstance(result["envelope"], list)
        and len(result["envelope"]) == 4
    ):
        env = result["envelope"]
        result["envelope"] = [env[1], env[0], env[3], env[2]]

    if "geometry" in result and isinstance(result["geometry"], dict):
        geom = result["geometry"]
        if geom.get("type") == "Polygon":
            new_coords = [
                [[coord[1], coord[0]] for coord in ring]
                for ring in geom.get("coordinates", [])
            ]
            result["geometry"] = {"type": "Polygon", "coordinates": new_coords}

    if "details" in result and isinstance(result["details"], dict):
        result["details"] = {
            k: _swap_coordinate_order(v) for k, v in result["details"].items()
        }

    return result


def _side_channel_fields(origin):
    """Return the fields a handler attached besides the extent itself.

    These are the NER provenance (``place_names``, ``date_entities``,
    ``source_text``, etc.), which exists also when no place was located.
    """
    if not isinstance(origin, dict):
        return {}
    extent_fields = {"envelope", "geometry", "convex_hull", "crs", "crs_wkt"}
    return {k: v for k, v in origin.items() if k not in extent_fields}


def compute_bbox_wgs84(module, path, assume_wgs84=False, handler_kwargs=None):
    """Extract and transform a bounding box to WGS84.

    Accepts either a canonical ``GeospatialExtent`` (with optional internal
    ``crs`` / ``crs_wkt`` for the source CRS) or any of the legacy shapes
    via ``to_canonical``. Returns a canonical ``GeospatialExtent`` in
    EPSG:4326 with no ``crs`` / ``crs_wkt`` (those are stripped after
    transformation).

    Trusts GDAL/OGR coordinate order from transformations. For data already
    in WGS84, uses coordinates as provided by the handler without
    modification.

    Args:
        module: Handler module (handle_csv, handle_vector, handle_raster, handle_text)
        path: File path
        assume_wgs84: If True, assume WGS84 for ungeoreferenced rasters (default False)
        handler_kwargs: Optional dict of extra kwargs passed to the handler functions
            (used by handle_text to receive NER/gazetteer configuration).
    """
    from .geospatial_extent import make_extent, to_canonical

    logger.debug("compute_bbox_wgs84: {}".format(path))
    handler_kwargs = handler_kwargs or {}
    if module.get_handler_name() == "handle_raster":
        origin = module.get_bounding_box(
            path, assume_wgs84=assume_wgs84, **handler_kwargs
        )
    else:
        origin = module.get_bounding_box(path, **handler_kwargs)

    if origin is None:
        return None

    canonical = to_canonical(origin)
    if canonical is None or "envelope" not in canonical:
        return _side_channel_fields(origin) or None
    envelope = canonical["envelope"]
    wgs84 = str(hf.WGS84_EPSG_ID)

    try:
        if "crs_wkt" in canonical:
            logger.debug("Transforming bbox from WKT CRS to WGS84 for {}".format(path))
            new_envelope = hf.transform_array_to_wgs84_from_wkt(
                canonical["crs_wkt"], envelope
            )
        elif canonical.get("crs", wgs84) == wgs84:
            if any(abs(c) > 360 for c in envelope):
                logger.warning(
                    "{}: Reported CRS is WGS84 but coordinates {} are clearly outside "
                    "geographic range (values > 360). This typically indicates a file "
                    "with projected coordinates but no CRS declaration. Skipping.".format(
                        path, envelope
                    )
                )
                return None
            new_envelope = envelope
        else:
            logger.debug(
                "Transforming bbox from EPSG:{} to WGS84".format(canonical["crs"])
            )
            new_envelope = hf.transform_array_to_wgs84(canonical["crs"], envelope)
    except Exception as e:
        raise Exception(
            "The bounding box could not be transformed to the target CRS epsg:{} \n error {}".format(
                wgs84, e
            )
        )

    logger.debug("Transformation complete, bbox in WGS84: {}".format(new_envelope))
    result = make_extent(envelope=list(new_envelope))
    return {**_side_channel_fields(origin), **result}


def compute_convex_hull_wgs84(module, path, assume_wgs84=False, handler_kwargs=None):
    """Extract and transform a convex hull to WGS84.

    Like :func:`compute_bbox_wgs84` but for the convex-hull handler path.
    Accepts canonical or legacy input via ``to_canonical``; returns a
    canonical ``GeospatialExtent`` with ``convex_hull=True`` in EPSG:4326.

    Falls back to ``compute_bbox_wgs84`` when the handler does not provide
    a ``get_convex_hull``.
    """
    from .geospatial_extent import _close_ring, make_extent, to_canonical

    logger.debug("compute_convex_hull_wgs84: {}".format(path))

    handler_kwargs = handler_kwargs or {}

    if not hasattr(module, "get_convex_hull"):
        logger.debug(
            "Module {} does not support convex hull calculation, falling back to bounding box".format(
                module.get_handler_name()
            )
        )
        return compute_bbox_wgs84(
            module, path, assume_wgs84=assume_wgs84, handler_kwargs=handler_kwargs
        )

    origin = module.get_convex_hull(path, **handler_kwargs)

    if origin is None:
        return None

    canonical = to_canonical(origin)
    if canonical is None or "envelope" not in canonical:
        return _side_channel_fields(origin) or None

    envelope = canonical["envelope"]
    ring = canonical["geometry"]["coordinates"][0]
    wgs84 = str(hf.WGS84_EPSG_ID)

    try:
        if "crs_wkt" in canonical:
            logger.debug(
                "Transforming convex hull from WKT CRS to WGS84 for {}".format(path)
            )
            crs_wkt = canonical["crs_wkt"]
            new_envelope = hf.transform_array_to_wgs84_from_wkt(crs_wkt, envelope)
            new_ring = [
                hf.transform_array_to_wgs84_from_wkt(crs_wkt, [c[0], c[1], c[0], c[1]])[
                    :2
                ]
                for c in ring
            ]
        elif canonical.get("crs", wgs84) == wgs84:
            all_coords = [c for p in ring for c in p]
            if any(abs(c) > 360 for c in all_coords):
                logger.warning(
                    "{}: Reported CRS is WGS84 but coordinates are clearly outside "
                    "geographic range (values > 360). This typically indicates a file "
                    "with projected coordinates but no CRS declaration. Skipping.".format(
                        path
                    )
                )
                return None
            new_envelope = envelope
            new_ring = ring
        else:
            logger.debug(
                "Transforming convex hull from EPSG:{} to WGS84".format(
                    canonical["crs"]
                )
            )
            crs = canonical["crs"]
            new_envelope = hf.transform_array_to_wgs84(crs, envelope)
            new_ring = [
                hf.transform_array_to_wgs84(crs, [c[0], c[1], c[0], c[1]])[:2]
                for c in ring
            ]
    except Exception as e:
        raise Exception(
            "The convex hull could not be transformed to the target CRS epsg:{} \n error {}".format(
                wgs84, e
            )
        )

    new_ring = _close_ring([list(p) for p in new_ring])
    logger.debug(
        "Transformation complete, convex hull bbox in WGS84: {}".format(new_envelope)
    )
    result = make_extent(
        envelope=list(new_envelope),
        geometry={"type": "Polygon", "coordinates": [new_ring]},
        convex_hull=True,
    )
    return {**_side_channel_fields(origin), **result}


# Set of auxiliary file extensions to skip (defined at module level for efficiency)
_AUXILIARY_EXTENSIONS = {
    ".ovr",  # Overview/pyramid files (reduced resolution versions)
    ".aux.xml",  # GDAL auxiliary metadata
    ".tif.xml",  # Metadata for TIFF files
    ".tiff.xml",  # Metadata for TIFF files (alternative extension)
    ".msk",  # Mask files
}


def _apply_placename(extent_dict, service_name, escape_unicode, context):
    """Look up a placename for ``extent_dict``'s canonical spatial extent.

    Reads ``envelope`` (4-tuple lon/lat) and, when ``convex_hull`` is True,
    the outer ring of ``geometry``. Routes the right kwargs to
    ``get_placename_for_geometry``: convex-hull coords for hulls, envelope
    otherwise.

    ``context`` is a short human-readable phrase used in the "no placename
    found" warning (e.g. ``"extracted geometry"`` or ``"merged remote extent"``).
    """
    from .gazetteer import get_placename_for_geometry

    envelope = extent_dict.get("envelope")
    geometry = extent_dict.get("geometry")
    if not envelope and not geometry:
        return

    bbox_for_gazetteer = None
    convex_hull_coords = None
    if extent_dict.get("convex_hull") and geometry:
        convex_hull_coords = geometry["coordinates"][0]
    elif envelope and len(envelope) == 4:
        bbox_for_gazetteer = list(envelope)

    if not bbox_for_gazetteer and not convex_hull_coords:
        logger.warning(
            "Could not derive a usable geometry for placename lookup from %s",
            context,
        )
        return

    try:
        placename_result = get_placename_for_geometry(
            bbox=bbox_for_gazetteer,
            convex_hull_coords=convex_hull_coords,
            service_name=service_name,
            escape_unicode=escape_unicode,
        )
    except Exception as e:
        logger.warning(
            "Failed to extract placename via %s reverse-geocoding: %s",
            service_name,
            e,
        )
        return

    if placename_result:
        extent_dict["placename"] = placename_result
        logger.info(f"Found placename: {placename_result}")
    else:
        logger.warning("No placename found via %s for the %s", service_name, context)


def _is_auxiliary_file(filename: str) -> bool:
    """Check if a file is a GDAL/geospatial auxiliary file that should be skipped.

    GDAL and other geospatial tools create auxiliary files alongside the main data files.
    These files should not be processed independently as they lack proper georeferencing
    or are already represented in the main file.

    Uses hash-based set lookup for O(1) performance.

    Args:
        filename: The filename to check

    Returns:
        True if the file is an auxiliary file and should be skipped, False otherwise
    """
    filename_lower = filename.lower()

    # Check if filename ends with any auxiliary extension (O(n) where n is number of extensions)
    for ext in _AUXILIARY_EXTENSIONS:
        if filename_lower.endswith(ext):
            return True

    return False


def _skip_large_files(filenames, folder, max_file_size, details):
    """Leave out the files of ``folder`` that are larger than ``max_file_size``.

    Adds an entry with the reason to ``details`` for each file left out.
    Subfolders are kept, unless they are a dataset (File Geodatabase, Zarr), and
    so are auxiliary files, which are not processed anyway.
    """
    if max_file_size is None:
        return filenames

    files_info = []
    for filename in filenames:
        path = os.path.join(folder, filename)
        is_subfolder = os.path.isdir(path) and not hf.is_directory_dataset(path)
        unlimited = is_subfolder or _is_auxiliary_file(filename)
        size = None if unlimited else hf.path_size(path)
        files_info.append({"name": filename, "size": size})

    kept, skipped = hf.skip_large_files(files_info, max_file_size)
    for filename, reason in skipped.items():
        file_format = os.path.splitext(filename)[1][1:]
        details[filename] = {"format": file_format, "skipped": reason}
    return [f["name"] for f in kept]


def _extract_file_worker(args_tuple):
    """Worker for parallel file extraction."""
    filepath, kwargs = args_tuple
    filename = os.path.basename(filepath)
    try:
        result = from_file(filepath, **kwargs)
        return (filename, result)
    except Exception as e:
        logger.warning("Error extracting from %s: %s", filepath, e)
        return (filename, None)


def from_directory(
    path: str,
    bbox: bool = False,
    tbox: bool = False,
    convex_hull: bool = False,
    details: bool = False,
    timeout: None | int | float = None,
    level: int = 0,
    show_progress: bool = True,
    recursive: bool = True,
    include_geojsonio: bool = False,
    placename: str | None = None,
    placename_escape: bool = False,
    legacy: bool = False,
    assume_wgs84: bool = False,
    time_format: str | None = None,
    open_ended_handling: str | None = None,
    workers: int = 1,
    progress_callback=None,
    text_method: str | None = None,
    ner_model: str | None = None,
    ner_labels=None,
    ner_score_threshold: float | None = None,
    ner_gazetteer: str | None = None,
    ner_ambiguity: str | None = None,
    ner_auto_download: bool = True,
    gazetteer_cache=None,
    period_gazetteer: str | None = None,
    period_ambiguity: str | None = None,
    period_resolution: bool = True,
    period_cache=None,
    include_source_text: bool = True,
    place_geometry: str = "auto",
    max_file_size: str | None = None,
    pdf: str | None = "none",
    grobid_url: str | None = None,
    _internal: bool = False,
):
    """Extracts geoextent from a directory/archive
    Keyword arguments:
    path -- directory/archive path
    bbox -- True if bounding box is requested (default False)
    tbox -- True if time box is requested (default False)
    convex_hull -- True if convex hull should be calculated instead of bounding box (default False)
    timeout -- maximal allowed run time in seconds (default None)
    recursive -- True to process subdirectories recursively (default True)
    include_geojsonio -- True if geojson.io URL should be included in output (default False)
    placename -- gazetteer to use for placename lookup (geonames, nominatim, photon) (default None)
    assume_wgs84 -- True to assume WGS84 for ungeoreferenced rasters (default False)
    workers -- number of parallel workers for file extraction (default 1 = sequential, 0 = auto-detect)
    open_ended_handling -- see :func:`from_file` (issue #157)
    max_file_size -- skip files larger than this, e.g. '500MB' (default None = no limit).
        Skipped files are logged and listed in the details with the reason in ``skipped``.
        An archive counts with its own size, its members are not limited. A File Geodatabase,
        Zarr store or Shapefile counts with the total size of its files.
    pdf, grobid_url -- see :func:`from_file` (issue #111)
    """

    from .progress import ProgressEvent, ProgressPhase, TqdmProgressCallback

    open_ended_handling = hf.resolve_open_ended_handling(open_ended_handling)
    max_file_size_bytes = hf.parse_size_limit(max_file_size, "File size")
    pdf = pdf_text.prepare(pdf, grobid_url, check=not _internal)

    # Resolve progress callback for directory processing
    _cb = progress_callback
    if _cb is None and show_progress and level == 0:
        _cb = TqdmProgressCallback(leave=False)
        _auto_tqdm_dir = True
    else:
        _auto_tqdm_dir = False

    logger.info(
        "Extracting bbox={} tbox={} convex_hull={} from Directory {}".format(
            bbox, tbox, convex_hull, path
        )
    )

    if not bbox and not tbox:
        logger.error(
            "Require at least one of extraction options, but bbox is {} and tbox is {}".format(
                bbox, tbox
            )
        )
        raise Exception("No extraction options enabled!")
    metadata = {}
    # initialization of later output dict
    metadata_directory = {}

    timeout_flag = False
    start_time = time.time()

    # TODO: eventually delete all extracted content

    is_archive = patoolib.is_archive(path)

    if is_archive:
        logger.info("Inspecting archive {}".format(path))
        extract_folder = hf.extract_archive(path)
        logger.info("Extract_folder archive {}".format(extract_folder))
        path = extract_folder

    # The caller chose to process this archive or dataset as a whole
    if is_archive or hf.is_directory_dataset(path):
        max_file_size = max_file_size_bytes = None

    files = os.listdir(path)
    if timeout:
        random.seed(0)
        random.shuffle(files)

    # Resolve workers=0 → auto-detect CPU count
    if workers == 0:
        workers = os.cpu_count() or 1

    # Phase 1: Categorize items
    regular_files = []  # (filename, absolute_path)
    other_items = []  # (filename, absolute_path, item_type)

    for filename in _skip_large_files(
        files, path, max_file_size_bytes, metadata_directory
    ):
        if _is_auxiliary_file(filename):
            logger.debug(f"Skipping auxiliary file: {filename}")
            continue

        absolute_path = os.path.join(path, filename)

        if patoolib.is_archive(absolute_path):
            other_items.append((filename, absolute_path, "archive"))
        elif os.path.isdir(absolute_path):
            if absolute_path.rstrip(os.sep).endswith(".gdb"):
                other_items.append((filename, absolute_path, "gdb"))
            elif absolute_path.rstrip(os.sep).endswith(".zarr"):
                other_items.append((filename, absolute_path, "zarr"))
            else:
                other_items.append((filename, absolute_path, "directory"))
        else:
            regular_files.append((filename, absolute_path))

    total_items = len(regular_files) + len(other_items)

    # Directory-level progress: emit events via callback
    dir_name = os.path.basename(path) or "root"
    _dir_progress_counter = 0

    def _emit_dir_progress(filename):
        nonlocal _dir_progress_counter
        _dir_progress_counter += 1
        if _cb:
            _cb(
                ProgressEvent(
                    phase=ProgressPhase.PROCESS_DIR,
                    message=f"Processing directory: {dir_name}",
                    current=_dir_progress_counter,
                    total=total_items,
                    detail=f"Processing {filename}",
                )
            )

    # Phase 2: Process regular files (parallel or sequential)
    parallel_mode = workers > 1 and len(regular_files) > 1
    # When we have a callback, suppress show_progress for child from_file calls
    # to avoid nested tqdm bars; the callback handles progress instead.
    _child_show_progress = False if (_cb or parallel_mode) else show_progress
    # Share a gazetteer cache across all files in the directory so duplicate
    # place mentions only hit the gazetteer once per run.
    if gazetteer_cache is None:
        gazetteer_cache = {}
    if period_cache is None:
        period_cache = {}

    file_kwargs = dict(
        bbox=bbox,
        tbox=tbox,
        convex_hull=convex_hull,
        show_progress=_child_show_progress,
        include_geojsonio=include_geojsonio,
        placename=placename,
        placename_escape=placename_escape,
        assume_wgs84=assume_wgs84,
        time_format=time_format,
        open_ended_handling=open_ended_handling,
        text_method=text_method,
        ner_model=ner_model,
        ner_labels=ner_labels,
        ner_score_threshold=ner_score_threshold,
        ner_gazetteer=ner_gazetteer,
        ner_ambiguity=ner_ambiguity,
        ner_auto_download=ner_auto_download,
        gazetteer_cache=gazetteer_cache,
        period_gazetteer=period_gazetteer,
        period_ambiguity=period_ambiguity,
        period_resolution=period_resolution,
        period_cache=period_cache,
        include_source_text=include_source_text,
        place_geometry=place_geometry,
        pdf=pdf,
        grobid_url=grobid_url,
        _internal=True,
    )

    if parallel_mode:
        remaining_time = timeout - (time.time() - start_time) if timeout else None
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_to_filename = {
                pool.submit(_extract_file_worker, (abs_path, file_kwargs)): fname
                for fname, abs_path in regular_files
            }
            try:
                for future in as_completed(future_to_filename, timeout=remaining_time):
                    fname = future_to_filename[future]
                    try:
                        result_name, result = future.result()
                        metadata_directory[str(result_name)] = result
                    except Exception as e:
                        logger.warning("Error extracting from %s: %s", fname, e)
                    _emit_dir_progress(fname)
            except FuturesTimeoutError:
                if level == 0:
                    logger.warning(
                        f"Timeout reached after {timeout} seconds, returning partial results."
                    )
                timeout_flag = True
    else:
        for filename, absolute_path in regular_files:
            if timeout:
                elapsed_time = time.time() - start_time
                if elapsed_time > timeout:
                    if level == 0:
                        logger.warning(
                            f"Timeout reached after {timeout} seconds, returning partial results."
                        )
                    timeout_flag = True
                    break

            logger.info("Processing file: {}".format(filename))
            metadata_file = from_file(absolute_path, **file_kwargs)
            metadata_directory[str(filename)] = metadata_file

            _emit_dir_progress(filename)

    # Phase 3: Process subdirectories and archives (always sequential, pass workers through)
    for filename, absolute_path, item_type in other_items:
        if timeout_flag:
            break
        if timeout:
            elapsed_time = time.time() - start_time
            if elapsed_time > timeout:
                if level == 0:
                    logger.warning(
                        f"Timeout reached after {timeout} seconds, returning partial results."
                    )
                timeout_flag = True
                break

        remaining_time = timeout - (time.time() - start_time) if timeout else None

        if item_type == "archive":
            logger.info("**Inspecting archive {}**".format(filename))
            if recursive:
                metadata_directory[filename] = from_directory(
                    absolute_path,
                    bbox,
                    tbox,
                    convex_hull,
                    details=True,
                    timeout=remaining_time,
                    level=level + 1,
                    show_progress=_child_show_progress,
                    recursive=recursive,
                    include_geojsonio=include_geojsonio,
                    placename=placename,
                    placename_escape=placename_escape,
                    time_format=time_format,
                    open_ended_handling=open_ended_handling,
                    workers=workers,
                    progress_callback=_cb if not _auto_tqdm_dir else None,
                    text_method=text_method,
                    ner_model=ner_model,
                    ner_labels=ner_labels,
                    ner_score_threshold=ner_score_threshold,
                    ner_gazetteer=ner_gazetteer,
                    ner_ambiguity=ner_ambiguity,
                    ner_auto_download=ner_auto_download,
                    gazetteer_cache=gazetteer_cache,
                    period_gazetteer=period_gazetteer,
                    period_ambiguity=period_ambiguity,
                    period_resolution=period_resolution,
                    period_cache=period_cache,
                    include_source_text=include_source_text,
                    place_geometry=place_geometry,
                    pdf=pdf,
                    grobid_url=grobid_url,
                    _internal=True,
                )
            else:
                logger.info("Skipping archive {} (recursive=False)".format(filename))
        elif item_type == "gdb":
            logger.info("Processing File Geodatabase: {}".format(filename))
            metadata_file = from_file(
                absolute_path,
                bbox,
                tbox,
                convex_hull,
                show_progress=_child_show_progress,
                include_geojsonio=include_geojsonio,
                placename=placename,
                placename_escape=placename_escape,
                assume_wgs84=assume_wgs84,
                time_format=time_format,
                open_ended_handling=open_ended_handling,
                _internal=True,
            )
            metadata_directory[str(filename)] = metadata_file
        elif item_type == "zarr":
            logger.info("Processing Zarr store: {}".format(filename))
            metadata_file = from_file(
                absolute_path,
                bbox,
                tbox,
                convex_hull,
                show_progress=_child_show_progress,
                include_geojsonio=include_geojsonio,
                placename=placename,
                placename_escape=placename_escape,
                assume_wgs84=assume_wgs84,
                time_format=time_format,
                open_ended_handling=open_ended_handling,
                _internal=True,
            )
            metadata_directory[str(filename)] = metadata_file
        elif item_type == "directory":
            logger.info("Processing subdirectory: {}".format(filename))
            if recursive:
                metadata_directory[filename] = from_directory(
                    absolute_path,
                    bbox,
                    tbox,
                    convex_hull,
                    details=True,
                    timeout=remaining_time,
                    level=level + 1,
                    show_progress=_child_show_progress,
                    recursive=recursive,
                    include_geojsonio=include_geojsonio,
                    placename=placename,
                    placename_escape=placename_escape,
                    assume_wgs84=assume_wgs84,
                    time_format=time_format,
                    open_ended_handling=open_ended_handling,
                    max_file_size=max_file_size,
                    workers=workers,
                    progress_callback=_cb if not _auto_tqdm_dir else None,
                    text_method=text_method,
                    ner_model=ner_model,
                    ner_labels=ner_labels,
                    ner_score_threshold=ner_score_threshold,
                    ner_gazetteer=ner_gazetteer,
                    ner_ambiguity=ner_ambiguity,
                    ner_auto_download=ner_auto_download,
                    gazetteer_cache=gazetteer_cache,
                    period_gazetteer=period_gazetteer,
                    period_ambiguity=period_ambiguity,
                    period_resolution=period_resolution,
                    period_cache=period_cache,
                    include_source_text=include_source_text,
                    place_geometry=place_geometry,
                    pdf=pdf,
                    grobid_url=grobid_url,
                    _internal=True,
                )
            else:
                logger.info(
                    "Skipping subdirectory {} (recursive=False)".format(filename)
                )

        _emit_dir_progress(filename)

    # Emit MERGE event
    if _cb:
        _cb(
            ProgressEvent(
                phase=ProgressPhase.MERGE,
                message="Merging results",
                detail=dir_name,
            )
        )

    # Close auto-created tqdm bars
    if _auto_tqdm_dir:
        _cb.close()

    file_format = "archive" if is_archive else "folder"
    metadata["format"] = file_format

    if bbox:
        if convex_hull:
            bbox_ext = hf.convex_hull_merge(metadata_directory, path)
            if bbox_ext is None:
                logger.warning(
                    "Convex hull calculation failed for {} {} - insufficient data points or geometric constraints. Falling back to bounding box.".format(
                        file_format, path
                    )
                )
                # Reuse the same metadata_directory for fallback — bbox_merge
                # reads ``envelope`` (canonical) or ``bbox`` (legacy) and is
                # agnostic to per-file ``convex_hull`` flags. The historical
                # "rebuild file_metadata to strip convex_hull_coords" dance
                # is no longer needed since canonical entries always carry
                # their envelope alongside the (now optional) geometry.
                bbox_ext = hf.bbox_merge(metadata_directory, path)
                if bbox_ext is not None:
                    logger.info(
                        "Successfully generated bounding box as fallback for {} {}".format(
                            file_format, path
                        )
                    )
        else:
            bbox_ext = hf.bbox_merge(metadata_directory, path)

        if bbox_ext is not None:
            metadata["envelope"] = bbox_ext["envelope"]
            metadata["geometry"] = bbox_ext["geometry"]
            metadata["convex_hull"] = bbox_ext.get("convex_hull", False)
        else:
            hull_type = "convex hull" if convex_hull else "bbox"
            logger.warning(
                "The {} {} has no identifiable {} - Coordinate reference system (CRS) may be missing".format(
                    file_format, path, hull_type
                )
            )

    if tbox:
        tbox_ext = hf.tbox_merge(metadata_directory, path, time_format=time_format)
        if tbox_ext is not None:
            metadata["tbox"] = tbox_ext
        else:
            logger.debug(
                "The {} {} has no identifiable time extent".format(file_format, path)
            )

    if details:
        metadata["details"] = metadata_directory

    if timeout and timeout_flag:
        metadata["timeout"] = timeout

    # Add placename if requested and spatial extent is available.
    # Skip when this is a child call (_internal=True): per-file/per-subdir
    # placenames would be redundant and often wrong — the top-level caller
    # runs placename once on the merged bbox/convex hull.
    if placename and metadata.get("envelope") and not _internal:
        _apply_placename(metadata, placename, placename_escape, "extracted geometry")

    # Calculate total size for directory (sum of all processed files in details)
    if details and "details" in metadata:
        total_size = 0
        for file_path, file_metadata in metadata["details"].items():
            if isinstance(file_metadata, dict) and "file_size_bytes" in file_metadata:
                total_size += file_metadata["file_size_bytes"]
        if total_size > 0:
            metadata["file_size_bytes"] = total_size

    # Add geojson.io URL if requested and spatial extent is available
    if include_geojsonio and metadata.get("envelope"):
        geojsonio_url = hf.generate_geojsonio_url(metadata)
        if geojsonio_url:
            metadata["geojsonio_url"] = geojsonio_url

    # Apply EPSG:4326 native axis order (lat, lon) unless legacy mode or internal call
    if not legacy and not _internal:
        metadata = _swap_coordinate_order(metadata)

    return metadata


def from_file(
    filepath,
    bbox=True,
    tbox=True,
    convex_hull=False,
    num_sample=None,
    show_progress=True,
    include_geojsonio=False,
    placename=None,
    placename_escape=False,
    legacy=False,
    assume_wgs84=False,
    time_format=None,
    open_ended_handling=None,
    progress_callback=None,
    text_method=None,
    ner_model=None,
    ner_labels=None,
    ner_score_threshold=None,
    ner_gazetteer=None,
    ner_ambiguity=None,
    ner_auto_download=True,
    gazetteer_cache=None,
    period_gazetteer=None,
    period_ambiguity=None,
    period_resolution=True,
    period_cache=None,
    include_source_text=True,
    place_geometry="auto",
    pdf="none",
    grobid_url=None,
    _internal=False,
):
    """Extracts geoextent from a file
    Keyword arguments:
    path -- filepath
    bbox -- True if bounding box is requested (default False)
    tbox -- True if time box is requested (default False)
    convex_hull -- True if convex hull should be calculated instead of bounding box (default False)
    num_sample -- sample size to determine time format (Only required for csv files)
    include_geojsonio -- True if geojson.io URL should be included in output (default False)
    placename -- gazetteer to use for placename lookup (geonames, nominatim, photon) (default None)
    assume_wgs84 -- True to assume WGS84 for ungeoreferenced rasters (default False)
    open_ended_handling -- how to represent open-ended temporal ranges
        (``end_time: null``, e.g. STAC Collections; issue #157): ``"none"``
        (default, also when ``None``) keeps the open end as ``None`` in the
        tbox, ``"current"`` closes the range at the current date, ``"omit"``
        drops the temporal extent entirely. Raises ``ValueError`` for any
        other value.
    pdf -- how to read PDFs without georeference (issue #111): ``"none"``
        (default) does not read them, ``"full"`` extracts places and dates
        from the whole text (needs the extra ``pdf``), ``"body"`` from title,
        abstract and main text of an article, as recognised by a GROBID
        server, to which the PDF is sent.
    grobid_url -- address of the GROBID server (default: environment variable
        ``GROBID_URL``, else ``http://localhost:8070``)
    """
    from .progress import ProgressEvent, ProgressPhase, TqdmProgressCallback

    open_ended_handling = hf.resolve_open_ended_handling(open_ended_handling)
    pdf = pdf_text.prepare(pdf, grobid_url, check=not _internal)

    # Resolve progress callback: if none provided but show_progress is True,
    # auto-create TqdmProgressCallback for backward compatibility.
    _cb = progress_callback
    if _cb is None and show_progress:
        _cb = TqdmProgressCallback(leave=False)
        _auto_tqdm = True
    else:
        _auto_tqdm = False

    logger.info(
        "Extracting bbox={} tbox={} convex_hull={} from file {}".format(
            bbox, tbox, convex_hull, filepath
        )
    )

    if not bbox and not tbox:
        logger.error(
            "Require at least one of extraction options, but bbox is {} and tbox is {}".format(
                bbox, tbox
            )
        )
        raise Exception("No extraction options enabled!")

    if os.path.isdir(filepath) and not hf.is_directory_dataset(filepath):
        logger.info("{} is a directory, not a file".format(filepath))
        return None

    file_format = os.path.splitext(filepath)[1][1:]

    used_module = None

    # initialization of later output dict
    metadata = {}

    # Build per-handler kwargs (currently only handle_text consumes these,
    # other handlers ignore via **_kwargs).
    text_handler_kwargs = {
        "text_method": text_method,
        "ner_model": ner_model,
        "ner_labels": ner_labels,
        "ner_score_threshold": ner_score_threshold,
        "ner_gazetteer": ner_gazetteer,
        "ner_ambiguity": ner_ambiguity,
        "ner_auto_download": ner_auto_download,
        "gazetteer_cache": gazetteer_cache,
        "period_gazetteer": period_gazetteer,
        "period_ambiguity": period_ambiguity,
        "period_resolution": period_resolution,
        "period_cache": period_cache,
        "include_source_text": include_source_text,
        "place_geometry": place_geometry,
        "pdf": pdf,
        "grobid_url": grobid_url,
    }

    # get the module that will be called (depending on the format of the file)

    for i in handle_modules:
        valid = handle_modules[i].check_file_supported(filepath, **text_handler_kwargs)
        if valid:
            used_module = handle_modules[i]
            logger.info(
                "{} is being used to inspect {} file".format(
                    used_module.get_handler_name(), filepath
                )
            )
            break

    # If file format is not supported
    if not used_module:
        logger.info(
            "Did not find a compatible module for file format {} of file {}".format(
                file_format, filepath
            )
        )
        return None

    if used_module is handle_text and pdf and is_pdf(filepath):
        # Read it here, once: each of the two threads below needs the text
        text_handler_kwargs["text"] = pdf_text.read_text(filepath, pdf, grobid_url)
        text_handler_kwargs["text_method"] = text_method or "ner"

    # get Bbox, Temporal Extent, Vector representation and crs parallel with threads
    class thread(threading.Thread):
        def __init__(self, task):
            threading.Thread.__init__(self)
            self.task = task
            self.warning_msg = None

        def run(self):

            metadata["format"] = file_format
            metadata["geoextent_handler"] = used_module.get_handler_name()

            # with lock:

            logger.debug("Starting  thread {} on file {}".format(self.task, filepath))
            if self.task == "bbox":
                try:
                    if bbox:
                        if convex_hull:
                            spatial_extent = compute_convex_hull_wgs84(
                                used_module,
                                filepath,
                                assume_wgs84=assume_wgs84,
                                handler_kwargs=text_handler_kwargs,
                            )
                        else:
                            spatial_extent = compute_bbox_wgs84(
                                used_module,
                                filepath,
                                assume_wgs84=assume_wgs84,
                                handler_kwargs=text_handler_kwargs,
                            )

                        if spatial_extent is not None:
                            # spatial_extent is a canonical GeospatialExtent
                            # in EPSG:4326 (compute_*_wgs84 already transformed
                            # and stripped the source CRS). Store the canonical
                            # fields directly; merges and downstream consumers
                            # read envelope / geometry / convex_hull.
                            if "envelope" in spatial_extent:
                                metadata["envelope"] = spatial_extent["envelope"]
                                metadata["geometry"] = spatial_extent["geometry"]
                                metadata["convex_hull"] = spatial_extent.get(
                                    "convex_hull", False
                                )

                            # Forward NER provenance if the handler emitted it.
                            for key in (
                                "place_names",
                                "date_entities",
                                "ner_model",
                                "ner_gazetteer",
                                "extraction_method",
                                "source_text",
                                "source_offset_unit",
                                "source_normalisation",
                            ):
                                if key in spatial_extent:
                                    metadata[key] = spatial_extent[key]
                except Exception as e:
                    self.warning_msg = "Error for {} extracting bbox:\n{}".format(
                        filepath, str(e)
                    )
            elif self.task == "tbox":
                try:
                    if tbox:
                        if used_module.get_handler_name() == "handle_csv":
                            extract_tbox = used_module.get_temporal_extent(
                                filepath,
                                num_sample,
                                time_format=time_format,
                                open_ended_handling=open_ended_handling,
                            )
                        else:
                            if num_sample is not None:
                                logger.warning(
                                    "num_sample parameter is ignored, only applies to CSV files"
                                )
                            extract_tbox = used_module.get_temporal_extent(
                                filepath,
                                time_format=time_format,
                                open_ended_handling=open_ended_handling,
                                **text_handler_kwargs,
                            )
                        if extract_tbox is not None:
                            metadata["tbox"] = extract_tbox
                except Exception as e:
                    self.warning_msg = (
                        "Error extracting tbox, time format not found \n {}:".format(
                            str(e)
                        )
                    )
            else:
                raise Exception("Unsupported thread task {}".format(self.task))
            logger.debug("Completed thread {} on file {}".format(self.task, filepath))

    thread_bbox_except = thread("bbox")
    thread_temp_except = thread("tbox")

    logger.debug("Starting 2 threads for extraction.")

    # Calculate total tasks for progress bar
    total_tasks = (1 if bbox else 0) + (1 if tbox else 0)
    filename = os.path.basename(filepath)

    # Emit PROCESS_FILE start event
    if _cb:
        _cb(
            ProgressEvent(
                phase=ProgressPhase.PROCESS_FILE,
                message=f"Processing {filename}",
                total=total_tasks,
                detail=filepath,
            )
        )

    thread_bbox_except.start()
    thread_temp_except.start()

    task_counter = 0
    if bbox:
        thread_bbox_except.join()
        task_counter += 1
        if _cb:
            _cb(
                ProgressEvent(
                    phase=ProgressPhase.SPATIAL,
                    message=f"Processing {filename}",
                    current=task_counter,
                    total=total_tasks,
                    detail="Spatial extent extracted",
                )
            )

    if tbox:
        thread_temp_except.join()
        task_counter += 1
        if _cb:
            _cb(
                ProgressEvent(
                    phase=ProgressPhase.TEMPORAL,
                    message=f"Processing {filename}",
                    current=task_counter,
                    total=total_tasks,
                    detail="Temporal extent extracted",
                )
            )

    # Close auto-created tqdm bars
    if _auto_tqdm:
        _cb.close()

    # Emit deferred warnings after progress bar is closed
    for t in [thread_bbox_except, thread_temp_except]:
        if t.warning_msg:
            logger.warning(t.warning_msg)

    logger.debug("Extraction finished: {}".format(str(metadata)))

    # Add file size to metadata
    try:
        if os.path.isfile(filepath):
            metadata["file_size_bytes"] = os.path.getsize(filepath)
    except (OSError, FileNotFoundError):
        pass

    # Add placename if requested and spatial extent is available.
    # Skip when this is a child call (_internal=True): the parent
    # from_directory runs placename once on the merged extent.
    if placename and metadata.get("envelope") and not _internal:
        _apply_placename(metadata, placename, placename_escape, "extracted geometry")

    # Add geojson.io URL if requested and spatial extent is available
    if include_geojsonio and metadata.get("envelope"):
        geojsonio_url = hf.generate_geojsonio_url(metadata)
        if geojsonio_url:
            metadata["geojsonio_url"] = geojsonio_url

    # Apply EPSG:4326 native axis order (lat, lon) unless legacy mode or internal call
    if not legacy and not _internal:
        metadata = _swap_coordinate_order(metadata)

    return metadata


def from_text(
    text: str,
    bbox: bool = True,
    tbox: bool = False,
    convex_hull: bool = False,
    text_method: str = "ner",
    ner_model: str | None = None,
    ner_labels=None,
    ner_score_threshold: float | None = None,
    ner_gazetteer: str = "nominatim",
    ner_ambiguity: str = "drop",
    ner_auto_download: bool = True,
    gazetteer_cache=None,
    period_gazetteer: str = "bundled",
    period_ambiguity: str = "drop",
    period_resolution: bool = True,
    period_cache=None,
    include_source_text: bool = True,
    place_geometry: str = "auto",
    legacy: bool = False,
    time_format: str | None = None,
):
    """Extract geoextent from a free-text input string.

    Returns a metadata dict shaped like ``from_file`` results, with an
    additional ``place_names`` provenance list. Coordinate order follows
    the same EPSG:4326 native (lat, lon) convention as the rest of the API
    unless ``legacy=True``.
    """
    if not text or not text.strip():
        return None

    res = handle_text.extract_from_text(
        text,
        text_method=text_method,
        ner_model=ner_model,
        ner_labels=ner_labels,
        ner_score_threshold=ner_score_threshold,
        ner_gazetteer=ner_gazetteer,
        ner_ambiguity=ner_ambiguity,
        ner_auto_download=ner_auto_download,
        gazetteer_cache=gazetteer_cache,
        period_gazetteer=period_gazetteer,
        period_ambiguity=period_ambiguity,
        period_resolution=period_resolution,
        period_cache=period_cache,
        include_source_text=include_source_text,
        place_geometry=place_geometry,
    )

    metadata = {
        "format": "text",
        "geoextent_handler": handle_text.get_handler_name(),
        "extraction_method": res.get("extraction_method"),
        "ner_model": res.get("ner_model"),
        "ner_gazetteer": res.get("ner_gazetteer"),
        "period_gazetteer": res.get("period_gazetteer"),
        "place_names": res.get("place_names", []),
        "date_entities": res.get("date_entities", []),
    }
    for key in ("source_text", "source_offset_unit", "source_normalisation"):
        if key in res:
            metadata[key] = res[key]

    if bbox:
        ext = handle_text._extent_from_extraction(
            res, convex_hull=convex_hull, place_geometry=place_geometry
        )
        if ext is not None and "envelope" in ext:
            metadata["envelope"] = ext["envelope"]
            metadata["geometry"] = ext["geometry"]
            metadata["convex_hull"] = ext.get("convex_hull", False)
            # ``_extent_from_extraction`` strips ``boundary`` from
            # ``place_names`` records when the hull consumed them; mirror
            # that mutation onto the metadata's place_names list, which is
            # a separate reference but holds the same dict objects.
            metadata["place_names"] = ext["place_names"]

    if tbox and "tbox" in res:
        metadata["tbox"] = res["tbox"]

    if not legacy:
        metadata = _swap_coordinate_order(metadata)

    return metadata


def from_remote(
    remote_identifier: str | list[str],
    bbox: bool = False,
    tbox: bool = False,
    convex_hull: bool = False,
    details: bool = False,
    throttle: bool = False,
    timeout: None | int | float = None,
    download_data: bool = True,
    show_progress: bool = True,
    recursive: bool = True,
    include_geojsonio: bool = False,
    max_download_size: str | None = None,
    max_download_method: str = "ordered",
    max_download_method_seed: int = hf.DEFAULT_DOWNLOAD_SAMPLE_SEED,
    placename: str | None = None,
    placename_escape: bool = False,
    download_skip_nogeo: bool = False,
    download_skip_nogeo_exts: set = None,
    max_download_workers: int = 4,
    ext_metadata: bool = False,
    ext_metadata_method: str = "auto",
    keep_files: bool = False,
    legacy: bool = False,
    assume_wgs84: bool = False,
    metadata_first: bool = False,
    metadata_fallback: bool = True,
    time_format: str | None = None,
    open_ended_handling: str | None = None,
    follow: bool = True,
    download_size_soft_limit: bool = False,
    workers: int = 1,
    progress_callback=None,
    max_file_size: str | None = None,
    pdf: str | None = "none",
    grobid_url: str | None = None,
    ner_model: str | None = None,
    ner_labels=None,
    ner_score_threshold: float | None = None,
    ner_gazetteer: str | None = None,
    ner_ambiguity: str | None = None,
    ner_auto_download: bool = True,
    period_gazetteer: str | None = None,
    period_ambiguity: str | None = None,
    period_resolution: bool = True,
    include_source_text: bool = True,
    place_geometry: str = "auto",
):
    """
    Extract geospatial and temporal extent from one or more remote resources.

    This function processes remote identifiers (DOIs, URLs) and returns extracted
    extents. It accepts either a single identifier (string) or multiple identifiers (list).

    Parameters
    ----------
    remote_identifier : str or list of str
        Single identifier (str) or list of identifiers (DOIs, URLs, or repository-specific identifiers)
    bbox : bool, optional
        Extract bounding box (default: False)
    tbox : bool, optional
        Extract temporal extent (default: False)
    convex_hull : bool, optional
        Extract convex hull instead of bounding box (default: False)
    details : bool, optional
        Include detailed extraction information (default: False)
    throttle : bool, optional
        Enable API rate limiting (default: False)
    timeout : int or float, optional
        Timeout in seconds for operations (default: None)
    download_data : bool, optional
        Download actual data files (default: True)
    show_progress : bool, optional
        Show progress bars (default: True)
    recursive : bool, optional
        Process archives recursively (default: True)
    include_geojsonio : bool, optional
        Include geojson.io URL (default: False)
    max_download_size : str, optional
        Maximum download size (e.g., '100MB') (default: None)
    max_download_method : str, optional
        File selection method when size limited (default: 'ordered')
    max_download_method_seed : int, optional
        Random seed for reproducible sampling (default: DEFAULT_DOWNLOAD_SAMPLE_SEED)
    placename : str, optional
        Gazetteer service for placename lookup (default: None)
    placename_escape : bool, optional
        Escape placenames for use in URLs (default: False)
    download_skip_nogeo : bool, optional
        Skip non-geospatial files (default: False)
    download_skip_nogeo_exts : set, optional
        Additional file extensions to consider geospatial (default: None)
    max_download_workers : int, optional
        Number of parallel download workers (default: 4)
    ext_metadata : bool, optional
        Retrieve external metadata from CrossRef/DataCite for DOIs (default: False)
    ext_metadata_method : str, optional
        Method for retrieving metadata: "auto", "all", "crossref", "datacite" (default: "auto")
    keep_files : bool, optional
        Keep downloaded and extracted files instead of cleaning them up (default: False)
    metadata_first : bool, optional
        Try metadata-only extraction first, fall back to data download if metadata
        yields no results. Mutually exclusive with download_data=False. (default: False)
    metadata_fallback : bool, optional
        Automatically fall back to metadata-only extraction when data download yields
        no files and the provider supports metadata extraction. Disable with
        ``metadata_fallback=False`` or ``--no-metadata-fallback``. (default: True)
    follow : bool, optional
        Follow external DOIs/URLs to other providers (e.g., NFDI4Earth datasets
        with a landing page on Zenodo). Disable with ``follow=False`` or ``--no-follow``.
        (default: True)
    download_size_soft_limit : bool, optional
        When True, raise DownloadSizeExceeded instead of silently truncating
        files that exceed max_download_size. The CLI sets this to True so it
        can prompt the user for confirmation. (default: False)
    open_ended_handling : str, optional
        Handling of open-ended temporal ranges (``end_time: null``, e.g. in
        STAC Collections; issue #157): ``"none"`` (default, also when
        ``None``) keeps the open end as ``None`` in the tbox, ``"current"``
        closes the range at the current date, ``"omit"`` drops the temporal
        extent entirely for open-ended ranges.
    max_file_size : str, optional
        Do not download files larger than this (e.g., '500MB'), judged by the
        size in the repository's file list; files of unknown size are
        downloaded. Applied before ``max_download_size`` selects files for the
        total. (default: None)
    pdf, grobid_url : str, optional
        Read downloaded PDFs as text, see :func:`from_file` (default: "none")
    ner_model, ner_labels, ner_score_threshold, ner_gazetteer, ner_ambiguity, \
    ner_auto_download, period_gazetteer, period_ambiguity, period_resolution, \
    include_source_text, place_geometry : optional
        Options for the text of PDFs, see :func:`from_directory`; without
        effect if ``pdf`` is "none", other text files are not processed

    Returns
    -------
    dict
        For single identifier (str input): Metadata dict with format='remote'
        For multiple identifiers (list input): Metadata dict with format='remote_bulk' and details for each

    Raises
    ------
    ValueError
        If remote_identifier is an empty list
    Exception
        If errors occur during extraction

    Examples
    --------
    >>> from geoextent.lib import extent
    >>> # Single resource
    >>> result = extent.from_remote('10.5281/zenodo.4593540', bbox=True)
    >>> print(result['bbox'])
    >>>
    >>> # Multiple resources
    >>> identifiers = ['10.5281/zenodo.4593540', 'https://doi.org/10.25532/OPARA-581']
    >>> result = extent.from_remote(identifiers, bbox=True, tbox=True)
    >>> print(result['bbox'])  # Combined bounding box
    >>> print(result['extraction_metadata'])  # Processing statistics
    """

    # Normalize input to list
    is_single_resource = isinstance(remote_identifier, str)
    remote_identifiers = (
        [remote_identifier] if is_single_resource else remote_identifier
    )

    open_ended_handling = hf.resolve_open_ended_handling(open_ended_handling)
    max_file_size_bytes = hf.parse_size_limit(max_file_size, "File size")
    pdf = pdf_text.prepare(pdf, grobid_url)

    # Validate input
    if not isinstance(remote_identifiers, list):
        raise ValueError(
            f"remote_identifier must be a string or list, got {type(remote_identifier).__name__}"
        )

    if len(remote_identifiers) == 0:
        raise ValueError("remote_identifier list cannot be empty")

    # Validate mutual exclusion: metadata_first implies download_data=True
    if metadata_first and not download_data:
        raise ValueError(
            "--metadata-first and --no-download-data are mutually exclusive. "
            "metadata-first tries metadata first, then falls back to data download."
        )

    logger.info(
        f"Processing extraction from {len(remote_identifiers)} remote resource(s)"
    )

    # Initialize output structure
    output = {
        "format": "remote_bulk" if not is_single_resource else "remote",
        "details": {},
        "extraction_metadata": {
            "total_resources": len(remote_identifiers),
            "successful": 0,
            "failed": 0,
        },
    }

    # Without ``text_method``: only PDFs are read as text, not other text files
    text_options = dict(
        pdf=pdf,
        grobid_url=grobid_url,
        ner_model=ner_model,
        ner_labels=ner_labels,
        ner_score_threshold=ner_score_threshold,
        ner_gazetteer=ner_gazetteer,
        ner_ambiguity=ner_ambiguity,
        ner_auto_download=ner_auto_download,
        gazetteer_cache={},
        period_gazetteer=period_gazetteer,
        period_ambiguity=period_ambiguity,
        period_resolution=period_resolution,
        period_cache={},
        include_source_text=include_source_text,
        place_geometry=place_geometry,
    )
    if pdf:
        # --download-skip-nogeo keeps PDFs, as they can give an extent now
        download_skip_nogeo_exts = {*(download_skip_nogeo_exts or ()), ".pdf"}

    # Process each remote identifier
    for identifier in remote_identifiers:
        logger.debug(f"Processing remote resource: {identifier}")
        try:
            # Call the actual extraction method directly
            resource_output = _extract_from_remote(
                identifier,
                bbox=bbox,
                tbox=tbox,
                convex_hull=convex_hull,
                details=details,
                throttle=throttle,
                timeout=timeout,
                download_data=download_data,
                show_progress=show_progress,
                recursive=recursive,
                include_geojsonio=include_geojsonio,
                max_download_size=max_download_size,
                max_file_size_bytes=max_file_size_bytes,
                max_download_method=max_download_method,
                max_download_method_seed=max_download_method_seed,
                placename=placename,
                placename_escape=placename_escape,
                download_skip_nogeo=download_skip_nogeo,
                download_skip_nogeo_exts=download_skip_nogeo_exts,
                max_download_workers=max_download_workers,
                keep_files=keep_files,
                assume_wgs84=assume_wgs84,
                metadata_first=metadata_first,
                metadata_fallback=metadata_fallback,
                time_format=time_format,
                open_ended_handling=open_ended_handling,
                follow=follow,
                download_size_soft_limit=download_size_soft_limit,
                workers=workers,
                progress_callback=progress_callback,
                text_options=text_options,
            )
            if resource_output is not None:
                resource_output["format"] = "remote"
                output["details"][identifier] = resource_output
                output["extraction_metadata"]["successful"] += 1
        except Exception as e:
            # Let DownloadSizeExceeded propagate so callers can prompt
            from .exceptions import DownloadSizeExceeded

            if isinstance(e, DownloadSizeExceeded):
                raise
            logger.warning(f"Error processing {identifier}: {str(e)}")
            # Stash the original exception under an internal key so the
            # single-resource path can re-raise it with its true type
            # (requests.HTTPError, ConnectionError, ...) — tests catch on
            # those types via NETWORK_SKIP_EXCEPTIONS. Stripped before any
            # multi-resource return so it never reaches JSON serialization.
            output["details"][identifier] = {"error": str(e), "_exception": e}
            output["extraction_metadata"]["failed"] += 1
            continue

    # Merge spatial extents if bbox is requested
    if bbox:
        if convex_hull:
            merged_extent = hf.convex_hull_merge(output["details"], "remote")
        else:
            merged_extent = hf.bbox_merge(output["details"], "remote")

        if merged_extent:
            output["envelope"] = merged_extent["envelope"]
            output["geometry"] = merged_extent["geometry"]
            output["convex_hull"] = merged_extent.get("convex_hull", False)

    # Merge temporal extents if tbox is requested
    if tbox:
        merged_tbox = hf.tbox_merge(
            output["details"], "remote", time_format=time_format
        )
        if merged_tbox:
            output["tbox"] = merged_tbox

    # Run placename lookup on the merged spatial extent. The per-resource
    # extractions are invoked with _internal=True (via from_directory /
    # from_file inside _process_remote_download), which suppresses the
    # gazetteer call — from_remote is the real top-level caller and must
    # run it here so the result reaches the single-resource return and the
    # geojson.io URL builder (which reads output["placename"]).
    if placename and output.get("envelope"):
        _apply_placename(output, placename, placename_escape, "merged remote extent")

    # Add geojson.io URL if requested
    if include_geojsonio and bbox:
        geojsonio_url = hf.generate_geojsonio_url(output)
        if geojsonio_url:
            output["geojsonio_url"] = geojsonio_url

    # Retrieve external metadata for all resources if requested
    if ext_metadata:
        for identifier in remote_identifiers:
            if (
                identifier in output["details"]
                and "error" not in output["details"][identifier]
            ):
                details_entry = output["details"][identifier]
                lookup_id = _identifier_for_enrichment(identifier, details_entry)
                metadata = external_metadata.get_external_metadata(
                    lookup_id, method=ext_metadata_method
                )
                # Always include external_metadata as an array (even if empty)
                details_entry["external_metadata"] = metadata

    logger.info(
        f"Extraction complete: {output['extraction_metadata']['successful']} successful, "
        f"{output['extraction_metadata']['failed']} failed"
    )

    # For single resource, return simplified structure for backward compatibility
    if is_single_resource:
        identifier = remote_identifiers[0]
        if identifier in output["details"]:
            result = output["details"][identifier]

            # If there was an error, re-raise the original exception (with
            # its true type) so test skip guards on requests.HTTPError /
            # ConnectionError / TimeoutError / OSError match. Falls back to
            # a plain Exception only if the original wasn't preserved.
            if "error" in result:
                original = result.get("_exception")
                if original is not None:
                    raise original
                raise Exception(result["error"])

            # Add merged extents (canonical fields)
            for key in (
                "envelope",
                "geometry",
                "convex_hull",
                "tbox",
                "placename",
                "geojsonio_url",
            ):
                if key in output:
                    result[key] = output[key]

            # Retrieve external metadata if requested
            if ext_metadata:
                lookup_id = _identifier_for_enrichment(identifier, result)
                metadata = external_metadata.get_external_metadata(
                    lookup_id, method=ext_metadata_method
                )
                # Always include external_metadata as an array (even if empty)
                result["external_metadata"] = metadata

            # Apply EPSG:4326 native axis order (lat, lon) unless legacy mode
            if not legacy:
                result = _swap_coordinate_order(result)

            return result
        else:
            raise Exception(f"Failed to extract from {identifier}")

    # Drop internal-only keys so the multi-resource return value is JSON
    # serializable (the single-resource path already returned above).
    for entry in output["details"].values():
        if isinstance(entry, dict):
            entry.pop("_exception", None)

    # Apply EPSG:4326 native axis order (lat, lon) unless legacy mode
    if not legacy:
        output = _swap_coordinate_order(output)

    # For multiple resources, return full structure
    return output


def _report_outage(process):
    """Raise ServiceUnavailableError where an outage kept us from an extent.

    Providers log many request errors and go on, or raise them reworded. An
    extraction that failed or found nothing because a service is down must
    not look like a missing or empty dataset.
    """

    @functools.wraps(process)
    def wrapper(*, repository, **kwargs):
        try:
            metadata = process(repository=repository, **kwargs)
        except (AccessRefusedError, CloudflareBlockedError, DownloadSizeExceeded):
            raise  # a definite answer, also when a fallback after an outage got it
        except Exception as e:
            cause = e
            while cause is not None:
                outage = as_service_unavailable(cause, "", repository.name)
                if outage is e:
                    raise
                if outage is not None:
                    raise outage from e
                cause = cause.__cause__ or cause.__context__
            raise
        outage = repository.outage
        if outage and not (metadata.get("envelope") or metadata.get("tbox")):
            raise outage
        return metadata

    return wrapper


@_report_outage
def _process_remote_download(
    repository,
    tmp,
    throttle,
    download_data,
    show_progress,
    max_download_size,
    max_file_size_bytes,
    max_download_method,
    max_download_method_seed,
    download_skip_nogeo,
    download_skip_nogeo_exts,
    max_download_workers,
    bbox,
    tbox,
    convex_hull,
    details,
    timeout,
    recursive,
    include_geojsonio,
    placename,
    placename_escape,
    assume_wgs84=False,
    metadata_fallback=True,
    time_format=None,
    open_ended_handling=None,
    follow=True,
    download_size_soft_limit=False,
    workers=1,
    progress_callback=None,
    text_options=None,
):
    """
    Shared logic for processing remote downloads and extracting metadata.

    This function handles:
    - Parsing and validating download size limits
    - Downloading files from the repository
    - Automatic metadata fallback when download yields no files
    - Extracting metadata from downloaded files

    Args:
        repository: Content provider instance
        tmp: Temporary directory path for downloads
        metadata_fallback: If True and download_data is True, automatically fall back
            to metadata-only extraction when download yields no files and the provider
            supports metadata extraction. (default True)
        (other parameters as documented in _extract_from_remote)

    Returns:
        dict: Extracted metadata

    Raises:
        ValueError: If download size format is invalid
    """
    max_size_bytes = hf.parse_size_limit(max_download_size, "Download size")

    _used_metadata_fallback = False

    # Only pass follow to providers that support it (duck typing)
    _follow_kwargs = {}
    if hasattr(repository, "_try_follow_reference"):
        _follow_kwargs["follow"] = follow

    # Set soft limit flag on provider so it can raise DownloadSizeExceeded
    repository._download_size_soft_limit = download_size_soft_limit
    repository._max_file_size = max_file_size_bytes

    # Count the bytes actually downloaded against the limit, which also covers
    # files whose size the repository does not report
    from .content_providers.providers import DownloadBudget

    repository._download_budget = (
        DownloadBudget(max_size_bytes, repository.name)
        if max_size_bytes is not None
        else None
    )

    # Warn when size limit is set but provider is metadata-only (no data download)
    if (
        max_size_bytes is not None
        and not download_data
        and getattr(repository, "supports_metadata_extraction", False)
    ):
        logger.warning(
            "%s: --max-download-size has no effect when not downloading data "
            "(metadata-only extraction).",
            repository.name,
        )

    # Suppress show_progress for children when callback handles progress
    _child_show_progress = show_progress if progress_callback is None else False

    # Download files from repository
    try:
        repository.download(
            tmp,
            throttle,
            download_data,
            _child_show_progress,
            max_size_bytes=max_size_bytes,
            max_download_method=max_download_method,
            max_download_method_seed=max_download_method_seed,
            download_skip_nogeo=download_skip_nogeo,
            download_skip_nogeo_exts=download_skip_nogeo_exts,
            max_download_workers=max_download_workers,
            progress_callback=progress_callback,
            **_follow_kwargs,
        )
    except NoDownloadsError as e:
        if not (metadata_fallback and repository.supports_metadata_extraction):
            raise
        logger.warning("%s", e)

    # Automatic metadata fallback: if data download yielded no files and the
    # provider supports metadata extraction, re-download with metadata only.
    if (
        download_data
        and metadata_fallback
        and repository.supports_metadata_extraction
        and not os.listdir(tmp)
    ):
        logger.warning(
            "No data files found after download from %s. "
            "Falling back to metadata-only extraction. "
            "Use --no-metadata-fallback to disable this behavior.",
            repository.name,
        )
        # Metadata fallback: follow=False since download_data=False
        _fallback_follow_kwargs = {}
        if hasattr(repository, "_try_follow_reference"):
            _fallback_follow_kwargs["follow"] = False

        repository.download(
            tmp,
            throttle,
            False,  # download_data=False
            _child_show_progress,
            max_size_bytes=max_size_bytes,
            max_download_method=max_download_method,
            max_download_method_seed=max_download_method_seed,
            download_skip_nogeo=download_skip_nogeo,
            download_skip_nogeo_exts=download_skip_nogeo_exts,
            max_download_workers=max_download_workers,
            progress_callback=progress_callback,
            **_fallback_follow_kwargs,
        )
        _used_metadata_fallback = True

    # Extract metadata from downloaded files
    metadata = from_directory(
        tmp,
        bbox,
        tbox,
        convex_hull,
        details,
        timeout,
        show_progress=_child_show_progress,
        recursive=recursive,
        include_geojsonio=include_geojsonio,
        placename=placename,
        placename_escape=placename_escape,
        assume_wgs84=assume_wgs84,
        time_format=time_format,
        open_ended_handling=open_ended_handling,
        workers=workers,
        progress_callback=progress_callback,
        **(text_options or {}),
        _internal=True,
    )

    # Second metadata fallback: the files lack the bounding box or the time
    # range that was asked for. This happens when data files exist but lack
    # geospatial or temporal content (e.g., plain CSVs without coordinate
    # columns from a CKAN dataset that has rich spatial metadata in its
    # catalogue record). Only the missing part is taken from the metadata; what
    # the files gave is kept.
    _missing_bbox = bool(bbox) and not metadata.get("envelope")
    _missing_tbox = bool(tbox) and not metadata.get("tbox")
    if (
        not _used_metadata_fallback
        and download_data
        and metadata_fallback
        and repository.supports_metadata_extraction
        and (_missing_bbox or _missing_tbox)
    ):
        _nothing_from_data = not metadata.get("envelope") and not metadata.get("tbox")
        logger.warning(
            "Downloaded data files from %s contain no %s. "
            "Falling back to metadata-only extraction from the catalogue record. "
            "Use --no-metadata-fallback to disable this behavior.",
            repository.name,
            (
                "geospatial extent"
                if _nothing_from_data
                else "bounding box" if _missing_bbox else "temporal extent"
            ),
        )
        _data_follow_info = getattr(repository, "_follow_info", None)

        _fallback_follow_kwargs = {}
        if hasattr(repository, "_try_follow_reference"):
            _fallback_follow_kwargs["follow"] = False

        # The metadata goes into its own folder: the result of the files stays
        with tempfile.TemporaryDirectory() as meta_tmp:
            try:
                repository.download(
                    meta_tmp,
                    throttle,
                    False,  # download_data=False
                    _child_show_progress,
                    max_size_bytes=max_size_bytes,
                    max_download_method=max_download_method,
                    max_download_method_seed=max_download_method_seed,
                    download_skip_nogeo=download_skip_nogeo,
                    download_skip_nogeo_exts=download_skip_nogeo_exts,
                    max_download_workers=max_download_workers,
                    progress_callback=progress_callback,
                    **_fallback_follow_kwargs,
                )
            except requests.RequestException as e:
                if _nothing_from_data:
                    raise
                logger.warning(
                    "Metadata fallback for %s failed, using the extent of the "
                    "files only: %s",
                    repository.name,
                    e,
                )
            meta_result = from_directory(
                meta_tmp,
                bbox,
                tbox,
                convex_hull,
                details,
                timeout,
                show_progress=_child_show_progress,
                recursive=recursive,
                include_geojsonio=include_geojsonio,
                placename=placename,
                placename_escape=placename_escape,
                assume_wgs84=assume_wgs84,
                time_format=time_format,
                open_ended_handling=open_ended_handling,
                workers=workers,
                progress_callback=progress_callback,
                _internal=True,
            )

        if _nothing_from_data:
            metadata = meta_result
            _used_metadata_fallback = True
        else:
            _filled = False
            if _missing_bbox and meta_result.get("envelope"):
                for key in (
                    "envelope",
                    "geometry",
                    "convex_hull",
                    "place_names",
                    "geojsonio_url",
                ):
                    if key in meta_result:
                        metadata[key] = meta_result[key]
                _filled = True
            if _missing_tbox and meta_result.get("tbox"):
                metadata["tbox"] = meta_result["tbox"]
                _filled = True
            if _filled:
                metadata["extraction_method"] = "download_with_metadata_fallback"
                logger.warning(
                    "Metadata fallback for %s filled the missing part of the "
                    "extent from catalogue metadata; the rest is based on file "
                    "contents.",
                    repository.name,
                )
            # Keep the follow info of the data unless only the metadata has one
            if not _filled or _data_follow_info:
                repository._follow_info = _data_follow_info

    if _used_metadata_fallback:
        metadata["extraction_method"] = "metadata_fallback"
        if metadata.get("envelope") or metadata.get("tbox"):
            logger.warning(
                "Metadata fallback succeeded for %s. "
                "The reported extent is based on catalogue metadata, not file contents.",
                repository.name,
            )
        else:
            logger.warning(
                "Metadata fallback for %s also yielded no extent.",
                repository.name,
            )

    # Surface follow info from providers that support it
    if hasattr(repository, "_follow_info") and repository._follow_info:
        metadata["followed"] = repository._follow_info

    return metadata


def _metadata_first_extract(
    repository,
    bbox,
    tbox,
    convex_hull,
    details,
    throttle,
    timeout,
    download_data,
    show_progress,
    recursive,
    include_geojsonio,
    max_download_size,
    max_file_size_bytes,
    max_download_method,
    max_download_method_seed,
    placename,
    placename_escape,
    download_skip_nogeo,
    download_skip_nogeo_exts,
    max_download_workers,
    keep_files,
    assume_wgs84,
    time_format=None,
    open_ended_handling=None,
    follow=True,
    download_size_soft_limit=False,
    workers=1,
    progress_callback=None,
    text_options=None,
):
    """Try metadata-only extraction first, fall back to data download if needed.

    Phase 1: If the provider supports metadata extraction, try with download_data=False.
    Phase 2: If metadata didn't yield the requested extents, fall back to download_data=True.
    What the files lack is then taken from the metadata, if phase 1 found a part of
    the extent there, or could not tell because the service was down.

    Returns:
        dict: Extracted metadata with 'extraction_method' field ('metadata' or 'download').
    """
    import shutil

    _common_kwargs = dict(
        repository=repository,
        throttle=throttle,
        show_progress=show_progress,
        max_download_size=max_download_size,
        max_file_size_bytes=max_file_size_bytes,
        max_download_method=max_download_method,
        max_download_method_seed=max_download_method_seed,
        download_skip_nogeo=download_skip_nogeo,
        download_skip_nogeo_exts=download_skip_nogeo_exts,
        max_download_workers=max_download_workers,
        bbox=bbox,
        tbox=tbox,
        convex_hull=convex_hull,
        details=details,
        timeout=timeout,
        recursive=recursive,
        include_geojsonio=include_geojsonio,
        placename=placename,
        placename_escape=placename_escape,
        assume_wgs84=assume_wgs84,
        time_format=time_format,
        open_ended_handling=open_ended_handling,
        follow=follow,
        download_size_soft_limit=download_size_soft_limit,
        workers=workers,
        progress_callback=progress_callback,
        text_options=text_options,
    )

    # Whether phase 2 should look at the metadata again
    metadata_fallback = False

    # Phase 1: Try metadata-only extraction if the provider supports it
    if repository.supports_metadata_extraction:
        logger.info(
            f"Metadata-first: trying metadata-only extraction from {repository.name}"
        )
        try:
            with tempfile.TemporaryDirectory() as tmp:
                metadata = _process_remote_download(
                    tmp=tmp,
                    download_data=False,
                    metadata_fallback=False,
                    **_common_kwargs,
                )

                # Check whether metadata extraction yielded the requested extents
                has_bbox = metadata and metadata.get("envelope") is not None
                has_tbox = metadata and metadata.get("tbox") is not None
                has_requested = (has_bbox if bbox else True) and (
                    has_tbox if tbox else True
                )

                if has_requested:
                    logger.info(
                        f"Metadata-first: extraction succeeded for {repository.name}"
                    )
                    metadata["extraction_method"] = "metadata"
                    return metadata
                else:
                    metadata_fallback = bool(has_bbox or has_tbox)
                    logger.warning(
                        f"Metadata-first: incomplete results from {repository.name}. "
                        f"Falling back to data download for full extent extraction."
                    )
        except Exception as e:
            metadata_fallback = isinstance(e, ServiceUnavailableError)
            logger.warning(
                f"Metadata-first: metadata extraction failed for {repository.name}: {e}, "
                f"falling back to data download"
            )
    else:
        logger.debug(
            f"{repository.name} does not support metadata extraction, "
            f"proceeding directly with data download"
        )

    # Phase 2: Fall back to data download
    if not keep_files:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                logger.debug(f"Created temporary directory: {tmp}")
                metadata = _process_remote_download(
                    tmp=tmp,
                    download_data=True,
                    metadata_fallback=metadata_fallback,
                    **_common_kwargs,
                )
                metadata.setdefault("extraction_method", "download")

                logger.debug(f"Cleaning up temporary directory: {tmp}")
                try:
                    shutil.rmtree(tmp)
                except Exception as cleanup_error:
                    logger.warning(
                        f"Failed to explicitly clean up {tmp}: {cleanup_error}. "
                        f"TemporaryDirectory context manager will attempt cleanup."
                    )
            return metadata
        except ValueError as e:
            raise Exception(e)
    else:
        tmp = tempfile.mkdtemp(prefix="geoextent_keep_")
        logger.info(f"Created persistent directory (will NOT be cleaned up): {tmp}")
        try:
            metadata = _process_remote_download(
                tmp=tmp,
                download_data=True,
                metadata_fallback=metadata_fallback,
                **_common_kwargs,
            )
            metadata.setdefault("extraction_method", "download")
            logger.info(f"Files kept in: {tmp}")
            return metadata
        except Exception as e:
            logger.debug(f"Error occurred, cleaning up directory: {tmp}")
            try:
                shutil.rmtree(tmp)
            except Exception as cleanup_error:
                logger.warning(f"Failed to clean up directory {tmp}: {cleanup_error}")
            raise


def _extract_from_remote(
    remote_identifier,
    bbox=False,
    tbox=False,
    convex_hull=False,
    details=False,
    throttle=False,
    timeout=None,
    download_data=True,
    show_progress=True,
    recursive=True,
    include_geojsonio=False,
    max_download_size=None,
    max_file_size_bytes=None,
    max_download_method="ordered",
    max_download_method_seed=hf.DEFAULT_DOWNLOAD_SAMPLE_SEED,
    placename=None,
    placename_escape=False,
    download_skip_nogeo=False,
    download_skip_nogeo_exts=None,
    max_download_workers=4,
    keep_files=False,
    assume_wgs84=False,
    metadata_first=False,
    metadata_fallback=True,
    time_format=None,
    open_ended_handling=None,
    follow=True,
    download_size_soft_limit=False,
    workers=1,
    progress_callback=None,
    text_options=None,
):
    """
    Internal method to extract extent from a single remote identifier.

    This method handles the download, extraction, and cleanup logic.
    """
    import shutil
    from pathlib import Path

    if bbox + tbox == 0:
        logger.error(
            "Require at least one of extraction options, but bbox is {} and tbox is {}".format(
                bbox, tbox
            )
        )
        raise Exception("No extraction options enabled!")

    from .content_providers.providers import find_provider

    repository = find_provider(remote_identifier, _get_content_providers())
    supported_by_geoextent = repository is not None

    if supported_by_geoextent:
        from .progress import ProgressEvent, ProgressPhase

        logger.debug(
            "Using {} to extract {}".format(repository.name, remote_identifier)
        )

        # Emit RESOLVE event
        if progress_callback:
            progress_callback(
                ProgressEvent(
                    phase=ProgressPhase.RESOLVE,
                    message=f"Resolved provider: {repository.name}",
                    detail=remote_identifier,
                )
            )

        # Metadata-first strategy: try metadata-only extraction, then fall back
        if metadata_first:
            metadata = _metadata_first_extract(
                repository=repository,
                bbox=bbox,
                tbox=tbox,
                convex_hull=convex_hull,
                details=details,
                throttle=throttle,
                timeout=timeout,
                download_data=download_data,
                show_progress=show_progress,
                recursive=recursive,
                include_geojsonio=include_geojsonio,
                max_download_size=max_download_size,
                max_file_size_bytes=max_file_size_bytes,
                max_download_method=max_download_method,
                max_download_method_seed=max_download_method_seed,
                placename=placename,
                placename_escape=placename_escape,
                download_skip_nogeo=download_skip_nogeo,
                download_skip_nogeo_exts=download_skip_nogeo_exts,
                max_download_workers=max_download_workers,
                keep_files=keep_files,
                assume_wgs84=assume_wgs84,
                time_format=time_format,
                open_ended_handling=open_ended_handling,
                follow=follow,
                download_size_soft_limit=download_size_soft_limit,
                workers=workers,
                progress_callback=progress_callback,
                text_options=text_options,
            )
            return metadata

        # Determine directory strategy based on keep_files setting
        if not keep_files:
            # Use context manager for automatic cleanup
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    logger.debug(f"Created temporary directory: {tmp}")

                    # Process the download and extraction (shared logic)
                    metadata = _process_remote_download(
                        repository=repository,
                        tmp=tmp,
                        throttle=throttle,
                        download_data=download_data,
                        show_progress=show_progress,
                        max_download_size=max_download_size,
                        max_file_size_bytes=max_file_size_bytes,
                        max_download_method=max_download_method,
                        max_download_method_seed=max_download_method_seed,
                        download_skip_nogeo=download_skip_nogeo,
                        download_skip_nogeo_exts=download_skip_nogeo_exts,
                        max_download_workers=max_download_workers,
                        bbox=bbox,
                        tbox=tbox,
                        convex_hull=convex_hull,
                        details=details,
                        timeout=timeout,
                        recursive=recursive,
                        include_geojsonio=include_geojsonio,
                        placename=placename,
                        placename_escape=placename_escape,
                        assume_wgs84=assume_wgs84,
                        metadata_fallback=metadata_fallback,
                        time_format=time_format,
                        open_ended_handling=open_ended_handling,
                        follow=follow,
                        download_size_soft_limit=download_size_soft_limit,
                        workers=workers,
                        progress_callback=progress_callback,
                        text_options=text_options,
                    )

                    # Explicitly clean up temporary directory
                    logger.debug(f"Cleaning up temporary directory: {tmp}")
                    try:
                        shutil.rmtree(tmp)
                        logger.debug(f"Successfully removed temporary directory: {tmp}")
                    except Exception as cleanup_error:
                        logger.warning(
                            f"Failed to explicitly clean up {tmp}: {cleanup_error}. "
                            f"TemporaryDirectory context manager will attempt cleanup."
                        )
                _attach_extracted_doi(metadata, repository)
                return metadata
            except ValueError as e:
                raise Exception(e)
        else:
            # Create persistent directory for keep_files mode
            tmp = tempfile.mkdtemp(prefix="geoextent_keep_")
            logger.info(f"Created persistent directory (will NOT be cleaned up): {tmp}")

            try:
                # Process the download and extraction (shared logic)
                metadata = _process_remote_download(
                    repository=repository,
                    tmp=tmp,
                    throttle=throttle,
                    download_data=download_data,
                    show_progress=show_progress,
                    max_download_size=max_download_size,
                    max_file_size_bytes=max_file_size_bytes,
                    max_download_method=max_download_method,
                    max_download_method_seed=max_download_method_seed,
                    download_skip_nogeo=download_skip_nogeo,
                    download_skip_nogeo_exts=download_skip_nogeo_exts,
                    max_download_workers=max_download_workers,
                    bbox=bbox,
                    tbox=tbox,
                    convex_hull=convex_hull,
                    details=details,
                    timeout=timeout,
                    recursive=recursive,
                    include_geojsonio=include_geojsonio,
                    placename=placename,
                    placename_escape=placename_escape,
                    metadata_fallback=metadata_fallback,
                    time_format=time_format,
                    open_ended_handling=open_ended_handling,
                    follow=follow,
                    download_size_soft_limit=download_size_soft_limit,
                    workers=workers,
                    progress_callback=progress_callback,
                    text_options=text_options,
                )

                logger.info(f"Files kept in: {tmp}")
                _attach_extracted_doi(metadata, repository)
                return metadata
            except Exception as e:
                # Even with keep_files, clean up on error
                logger.debug(f"Error occurred, cleaning up directory: {tmp}")
                try:
                    shutil.rmtree(tmp)
                    logger.debug(
                        f"Successfully cleaned up directory after error: {tmp}"
                    )
                except Exception as cleanup_error:
                    logger.warning(
                        f"Failed to clean up directory {tmp}: {cleanup_error}"
                    )
                raise
    else:
        logger.error(
            "Geoextent can not handle this repository identifier {}"
            "\n Check for typos or if the repository exists. ".format(remote_identifier)
        )


# ---------------------------------------------------------------------------
# Deprecated camelCase aliases — will be removed in version 1.0
# ---------------------------------------------------------------------------
