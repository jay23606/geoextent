# Content providers

<!-- Moved from the root CLAUDE.md, 2026-12-07 (Claude Code doctor cleanup) -->

## Supported providers

Providers are listed in registration / priority order (the order of
`_get_content_providers()` in `geoextent/lib/extent.py`). **Metadata extent**
reflects the `supports_metadata_extraction` property: `yes` = extent can be read
from repository metadata alone (no download needed for the extent), `no` = files
must be downloaded. Platform / API and notes summarise each provider.

<!-- Source: rebuilt from the previous list + code introspection, 2026-12-21 -->

| Provider | Metadata extent | Platform / API | Notes & gotchas |
|---|---|---|---|
| `Wikidata` | yes | Wikidata API | Geographic entities (Q-numbers); checked first so Q-numbers never hit a DOI provider. |
| `Dryad` | no | Dryad REST API | Data download; needs a Dryad API account (`DRYAD_CLIENT_ID`, `DRYAD_CLIENT_SECRET`), without it the API answers 401. |
| `FourTU` | yes | Djehuty (Figshare-compatible API) | 4TU.ResearchData; not Figshare itself; ordered before `Figshare`. |
| `Figshare` | yes | Figshare REST API | Data download. |
| `Zenodo` | yes | InvenioRDM | Thin subclass of `InvenioRDM`. |
| `InvenioRDM` | yes | InvenioRDM | Generic base; also backs CaltechDATA, TU Wien, Frei-Data, GEO Knowledge Hub, TU Graz, Materials Cloud Archive, FDAT, DataPLANT ARChive, KTH, Prism, NYU Ultraviolet, B2SHARE (EUDAT). |
| `Pangaea` | yes | PANGAEA API | Data download (pangaeapy). |
| `OSF` | no | OSF API (osfclient) | Data download (osfclient). |
| `Dataverse` | no | Dataverse REST API | Data download. |
| `GFZ` | yes | GFZ Data Services landing pages + DataCite REST API | dataservices.gfz.de; DOI prefix 10.5880 is shared with other sites (uni-koeln.de), so other forms than `10.5880/GFZ.n.n.n.n` are accepted by their landing page; many records offer no download (`NoDownloadsError`, then metadata fallback); metadata extent from DataCite via `geoextent/lib/datacite.py`, used by GFZ only (no general fallback); some boxes have swapped corners and are skipped; #153. |
| `RADAR` | no | RADAR (FIZ Karlsruhe) | File list read from the landing page + folder listing. |
| `ArcticDataCenter` | yes | arcticdata.io API | NSF Arctic Data Center. |
| `DataOne` | yes | DataONE CN Solr API | ~20 member nodes (KNB, PISCO, EDI/LTER); DOI 10.5063/, 10.6085/; defers Arctic Data Center/PANGAEA/Dryad to dedicated providers. |
| `GBIF` | yes | GBIF Registry API + IPT | Metadata-only by default; optional DwC-A data download from IPT endpoints. |
| `Pensoft` | yes | Journal landing pages (JSON-LD) | `journals/` umbrella; richer-geometry-first priority. |
| `BGR` | yes | CSW 2.0.2 (OWSLib) | Ordered before `Opara` (both accept UUIDs). |
| `BAW` | yes | CSW 2.0.2 (OWSLib) | BAW-Datenrepository (Bundesanstalt für Wasserbau). |
| `MDIDE` | yes | CSW 2.0.2 (OWSLib) | Marine Daten-Infrastruktur Deutschland; also supports WFS-based download. |
| `GDIDE` | yes | CSW 2.0.2 | GDI-DE national SDI catalogue, 771k+ records, metadata-only; geoportal.de URLs and bare UUIDs. |
| `Opara` | no | Opara API | Data download. |
| `Senckenberg` | yes | CKAN (`CKANProvider` base) | — |
| `DEIMSSDR` | yes | DEIMS-SDR API | Sites only, metadata-only; tbox from yearEstablished to yearClosed (or today); dataset records gone since 2026, dataset URLs fail with a clear error (#140). |
| `ELTERDAR` | yes | eLTER DAR (Invenio, own record types) | dar.elter-ri.eu; `datasets` (DOI 10.71900) + `external-datasets`; extent from geoLocations/temporalCoverages; follows alternateIdentifiers + externalSourceURI (`--no-follow`); #146. |
| `CKAN` | yes | CKAN | Generic, any instance via dataset URL; known hosts data.gov.uk, GovData.de, open.canada.ca, data.gov.au, catalog.data.gov; unknown hosts via API probe. |
| `MendeleyData` | no | Mendeley Data API | File URLs behind a Cloudflare challenge since 2026-12; resolve each redirect to S3 with curl_cffi impersonation (#142). |
| `NFDI4Earth` | yes | Cordra + SPARQL | Knowledge Hub; WKT geometry + temporal from SPARQL with Cordra REST fallback; OneStop4All landing pages; follows landingPage (`--no-follow`). |
| `HALODB` | yes | GeoJSON search API | DLR aircraft research database; metadata-only; flight track geometry. |
| `GEOMARMaps` | yes | maps.geomar.de | Expedition URLs only, metadata-only; ship track longitudes normalised to [-180, 180], researchArea polygon fallback; leg labels with `/` need `%252F`; bare labels rejected (collide with OSF ids). |
| `OSIS` | yes | osis.geomar.de | Expedition URLs only (numeric ids), metadata-only; MultiPoint of event positions from `/api/v1/expeditions/{id}/events`; `planned_area_geojson` empty in practice; list endpoint ignores filters. |
| `ERDDAP` | yes | ERDDAP `allDatasets` table | Generic, `/erddap/tabledap\|griddap/{id}` URLs; metadata-only; known hosts EMSO, Ifremer, CCMAR, others via `/erddap/version` probe (a host that is down is accepted, so the outage is reported); `tabledap` column may name another host, not used; longitudes normalised to [-180, 180]; fill values in ranges give no box; ordered before OJS/Janeway/STAC (they request unknown URLs); #147. |
| `SEANOE` | yes | SEANOE REST API | Ifremer/SISMER marine science; metadata extraction + open-access file download; DOI 10.17882. |
| `GeoScienceWorld` | yes | GSW / GeoRef | Metadata-only; GeoRef WKT coordinates; curl_cffi TLS impersonation for Cloudflare; refactor into `journals/` tracked in #115. |
| `OJS` | yes | OJS landing pages | `journals/` umbrella; unambiguous generator meta-tag fingerprint; ordered before Janeway. |
| `Janeway` | yes | Janeway landing pages | `journals/` umbrella; `janeway_geometadata` plugin; broader fingerprint. |
| `UKCEH` | yes | UKCEH EIDC catalogue JSON API | Metadata extraction + dual download (Apache datastore listing or data-package ZIP); DOI 10.5285. |
| `STAC` | yes | STAC Collection JSON | Metadata-only; `extent.spatial.bbox` + `extent.temporal.interval`; known hosts (Element84, DLR, Terradue, WorldPop, Lantmateriet), `/stac/` patterns, JSON fallback; open-ended temporal ranges; ordered late (broad `/collections/` match). |
| `GitHub` | no | GitHub Git Trees API | Data download; raw files; root/branch/subdirectory URLs; preserves directory structure; `GitHostProvider` base. |
| `GitLab` | no | GitLab Repository Tree API | Data download; gitlab.com + self-hosted; nested namespaces; `/-/tree/` URLs; three-stage instance detection; optional `GITLAB_TOKEN` (gitlab.com only; others `GEOEXTENT_GIT_TOKENS`). |
| `Forgejo` | no | Gitea REST API v1 | Data download; Forgejo/Gitea (Codeberg, Helmholtz DataHub, DataLad Hub); three-stage detection; optional `FORGEJO_TOKEN` (codeberg.org only; others `GEOEXTENT_GIT_TOKENS`). |
| `SoftwareHeritage` | no | SWH API | Data download; SWHIDs + browse URLs; resolves origin→visit→snapshot→revision→directory; optional `SWH_TOKEN` (1200 req/hr vs 120 anonymous). |
| `RemoteRaster` | yes | GDAL `/vsicurl/` | Metadata-only; reads GeoTIFF/COG headers via `/vsicurl/` without full download; matches `.tif`/`.tiff`; last in list (catch-all). |

Base / shared classes (not registered directly): `ContentProvider`
(`providers.py`, the abstract base), `InvenioRDM` (also backs Zenodo),
`CKANProvider` (backs Senckenberg and the generic CKAN provider),
`GitHostProvider` (backs GitHub / GitLab / Forgejo), and the `journals/`
`JournalProvider` umbrella (OJS, Janeway, Pensoft — shared meta-tag +
JSON-LD parsing for journal article landing pages, richer-geometry-first
priority, lifts the article DOI from the head for `--external-metadata`).

## Provider development workflow

Content providers are one of the largest workstreams. When adding or changing a
provider:

1. **Pick the base class.** Generic platform → subclass the closest base listed
   in the notes above (`InvenioRDM`, `CKANProvider`, `GitHostProvider`, …). An
   article landing page → subclass `journals.JournalProvider` and override
   `_is_my_platform` (and `validate_provider` for DOI-prefix shortcuts).
2. **Metadata-only vs download.** If the extent can be read from the
   repository's metadata without downloading files, override
   `supports_metadata_extraction` to return `True`; otherwise implement the
   download + extent extraction. The *Metadata extent* column of the table above
   records this.
3. **HTTP.** Use `create_session()`, respect `DownloadBudget`, and keep
   downloads inside the target directory (`_local_path_inside`) — see *HTTP
   requests* below.
4. **Register, test, document.** Follow the registration checklist in the root
   `CLAUDE.md` (*Adding New Content Providers or File Formats*); add a
   `provider_sample` network test, a changelog line under "Unreleased", and a
   row in the table above.

## HTTP requests

<!-- Own rule, 2026-12-08 -->

- Create sessions with ``create_session()`` from ``providers.py``, never with ``requests.Session()``: it adds the 5xx retries and the default timeouts (connect 10 s, read 120 s; the read timeout bounds silence between data, not the total download time).
- Make requests through ``self._get`` / ``self._head`` / ``self._request`` so HTTP 429 handling applies; pass an explicit ``timeout=`` only when an API is known to need longer.
- Download files with ``_download_file_optimized`` or ``_download_files_batch``: they count the bytes received against ``--max-download-size`` (``DownloadBudget``), which also covers files of unknown size. A provider that makes its own request (a throttle, custom headers) calls ``self._check_download_budget()`` before it and writes the response with ``self._write_stream(response, path)``, which counts each chunk and removes the partial file. When a library does the transfer, count what you can: wrap the output file (osfclient) or count the size of the response before keeping it (OWSLib, pangaeapy), and say in a comment that the transfer itself cannot be stopped.
- Call ``self._skip_large_files(files)`` on the file list (dicts with ``name`` and ``size``) before the selection for ``--max-download-size``: it leaves out the files over ``--max-file-size`` and keeps those of unknown size. A provider that downloads one archive asks ``self._is_too_large(name, size)`` instead.
- File names and paths from a repository (API answer, directory listing, ``Content-Disposition``) are untrusted: get the local path with ``self._local_path_inside(folder, name)`` and skip the file with a warning when it returns ``None``, never ``os.path.join(folder, name)``. Names built from your own IDs (``f"{provider}_{id}.geojson"``, sanitised with ``re.sub``) need no check.
- Pass ``DownloadLimitReached`` to ``self._download_limit_reached(e)`` (it raises again with the soft limit, otherwise the download stops and the complete files are used), and add ``except DownloadLimitReached: raise`` before every broad ``except Exception`` around a download: a broad handler would log it as an error, start a fallback download or, for a followed reference, report a failed follow. A provider that downloads through another provider calls ``self._share_download_limit(other)`` first.
