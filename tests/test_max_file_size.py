"""Core tests for ``--max-file-size`` / ``max_file_size`` (#137).

The limit applies to each file on its own: files in local folders are not
processed, files in the file list of a repository are not downloaded.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from requests.structures import CaseInsensitiveDict

from geoextent.lib import extent
from geoextent.lib import helpfunctions as hf
from geoextent.lib.exceptions import DownloadSizeExceeded

TWO_FILES = "tests/testdata/folders/folder_two_files"
SMALL = "muenster_ring_zeit.geojson"
LARGE = "districtes.geojson"
LARGE_TIF = "tests/testdata/tif/wf_100m_klas.tif"
GDB = "tests/testdata/gdb/points_muenster.gdb"
ZARR = "tests/testdata/zarr/wgs84_v2.zarr"


def names(files):
    return [f["name"] for f in files]


def small_file_envelope():
    return extent.from_file(f"{TWO_FILES}/{SMALL}", bbox=True, tbox=False)["envelope"]


class TestSkipLargeFiles:
    """The rule shared by local folders and downloads."""

    def test_keeps_files_up_to_the_limit_in_order(self):
        files = [
            {"name": "over.tif", "size": 101},
            {"name": "exact.tif", "size": 100},
            {"name": "under.tif", "size": 1},
        ]
        kept, skipped = hf.skip_large_files(files, 100)
        assert names(kept) == ["exact.tif", "under.tif"]
        assert list(skipped) == ["over.tif"]
        assert "101 bytes" in skipped["over.tif"]
        assert "100 bytes" in skipped["over.tif"]

    def test_keeps_files_of_unknown_size(self):
        files = [{"name": "a", "size": None}, {"name": "b", "size": 0}, {"name": "c"}]
        kept, skipped = hf.skip_large_files(files, 1)
        assert names(kept) == ["a", "b", "c"]
        assert skipped == {}

    def test_no_limit_keeps_everything(self):
        files = [{"name": "a.tif", "size": 10**12}]
        assert hf.skip_large_files(files, None) == (files, {})

    def test_shapefile_is_one_dataset(self):
        """The parts of a Shapefile are useless, or read together, so they count as one."""
        files = [
            {"name": "big.shp", "size": 60},
            {"name": "big.dbf", "size": 60},
            {"name": "big.prj", "size": 1},
            {"name": "small.shp", "size": 50},
            {"name": "small.dbf", "size": 50},
        ]
        kept, skipped = hf.skip_large_files(files, 100)
        assert names(kept) == ["small.shp", "small.dbf"]
        assert sorted(skipped) == ["big.dbf", "big.prj", "big.shp"]
        assert "121 bytes" in skipped["big.prj"]

    def test_directory_dataset_in_a_file_list_is_one_dataset(self):
        files = [
            {"name": "data/a.zarr/.zattrs", "size": 1},
            {"name": "data/a.zarr/x/0", "size": 100},
            {"name": "data/b.gdb/a1.gdbtable", "size": 100},
            {"name": "data/readme.txt", "size": 1},
        ]
        kept, skipped = hf.skip_large_files(files, 100)
        assert names(kept) == ["data/b.gdb/a1.gdbtable", "data/readme.txt"]
        assert sorted(skipped) == ["data/a.zarr/.zattrs", "data/a.zarr/x/0"]

    def test_dataset_is_logged_once(self, caplog):
        files = [{"name": f"a.zarr/{i}", "size": 10} for i in range(50)]
        hf.skip_large_files(files, 100)
        assert len(caplog.records) == 1
        assert "a.zarr/0" in caplog.text
        assert "40 more files" in caplog.text


class TestSizeLimitParsing:
    def test_valid(self):
        assert hf.parse_size_limit(" 100KB ", "File size") == 100_000
        assert hf.parse_size_limit(None, "File size") is None

    @pytest.mark.parametrize("value", ["abc", "  ", "0MB"])
    def test_invalid_raises(self, value):
        with pytest.raises(ValueError, match="[Ff]ile size"):
            hf.parse_size_limit(value, "File size")

    def test_api_rejects_invalid_values(self):
        with pytest.raises(ValueError):
            extent.from_directory(TWO_FILES, bbox=True, max_file_size="abc")
        with pytest.raises(ValueError):
            extent.from_remote("10.5281/zenodo.1", bbox=True, max_file_size="abc")


class TestLocalFolder:
    @pytest.mark.parametrize("workers", [1, 2])
    def test_skips_large_file(self, workers):
        result = extent.from_directory(
            TWO_FILES,
            bbox=True,
            tbox=True,
            details=True,
            max_file_size="100KB",
            workers=workers,
        )
        assert result["envelope"] == pytest.approx(small_file_envelope())
        assert result["details"][LARGE]["format"] == "geojson"
        assert "exceeds the file size limit" in result["details"][LARGE]["skipped"]
        assert "envelope" in result["details"][SMALL]

    def test_without_limit_covers_both(self):
        result = extent.from_directory(TWO_FILES, bbox=True, details=True)
        assert result["envelope"] != pytest.approx(small_file_envelope())
        assert "envelope" in result["details"][LARGE]

    def test_convex_hull(self):
        result = extent.from_directory(
            TWO_FILES, bbox=True, convex_hull=True, max_file_size="100KB"
        )
        expected = extent.from_file(f"{TWO_FILES}/{SMALL}", convex_hull=True)
        assert result["envelope"] == pytest.approx(expected["envelope"])

    def test_skipped_file_is_logged(self, caplog):
        extent.from_directory(TWO_FILES, bbox=True, max_file_size="100KB")
        assert any(
            LARGE in r.getMessage() and r.levelname == "WARNING" for r in caplog.records
        )

    @pytest.mark.parametrize("limit", [None, "100KB"])
    def test_path_object(self, limit):
        result = extent.from_directory(Path(TWO_FILES), bbox=True, max_file_size=limit)
        assert result["envelope"]

    def test_auxiliary_file_is_not_reported(self, tmp_path):
        """Overviews are never processed, so the limit does not concern them."""
        shutil.copy(f"{TWO_FILES}/{SMALL}", tmp_path)
        (tmp_path / "dem.tif.ovr").write_bytes(b"x" * 200_000)
        result = extent.from_directory(
            str(tmp_path), bbox=True, details=True, max_file_size="100KB"
        )
        assert list(result["details"]) == [SMALL]

    def test_exact_size_is_processed(self):
        size = os.path.getsize(f"{TWO_FILES}/{LARGE}")
        at_limit = extent.from_directory(
            TWO_FILES, bbox=True, details=True, max_file_size=f"{size}B"
        )
        assert "skipped" not in at_limit["details"][LARGE]
        below = extent.from_directory(
            TWO_FILES, bbox=True, details=True, max_file_size=f"{size - 1}B"
        )
        assert "skipped" in below["details"][LARGE]

    def test_all_files_skipped(self):
        result = extent.from_directory(
            TWO_FILES, bbox=True, tbox=True, details=True, max_file_size="1B"
        )
        assert "envelope" not in result
        assert "tbox" not in result
        assert "file_size_bytes" not in result

    def test_applies_to_subfolders_but_not_to_their_total(self, tmp_path):
        shutil.copytree(TWO_FILES, tmp_path / "sub")
        result = extent.from_directory(
            str(tmp_path), bbox=True, details=True, max_file_size="100KB"
        )
        assert "skipped" in result["details"]["sub"]["details"][LARGE]
        assert result["envelope"] == pytest.approx(small_file_envelope())

    @pytest.mark.parametrize("dataset", [GDB, ZARR])
    def test_directory_dataset_counts_its_total_size(self, tmp_path, dataset):
        name = os.path.basename(dataset)
        shutil.copytree(dataset, tmp_path / name)
        total = sum(
            os.path.getsize(os.path.join(folder, f))
            for folder, _, files in os.walk(dataset)
            for f in files
        )
        at_limit = extent.from_directory(
            str(tmp_path), bbox=True, details=True, max_file_size=f"{total}B"
        )
        assert "envelope" in at_limit["details"][name]
        below = extent.from_directory(
            str(tmp_path), bbox=True, details=True, max_file_size=f"{total - 1}B"
        )
        assert "skipped" in below["details"][name]
        assert "envelope" not in below

    def test_shapefile_parts_do_not_bring_back_the_skipped_extent(self, tmp_path):
        """GDAL opens a Shapefile from its .dbf and .shx as well."""
        base = "tests/testdata/shapefile/gis_osm_buildings_a_free_1"
        for ext in ("shp", "shx", "dbf", "prj"):
            shutil.copy(f"{base}.{ext}", tmp_path)
        result = extent.from_directory(
            str(tmp_path), bbox=True, details=True, max_file_size="110KB"
        )
        assert "envelope" not in result
        assert all("skipped" in entry for entry in result["details"].values())

    @pytest.mark.parametrize("dataset", [GDB, ZARR])
    def test_directory_dataset_named_explicitly_is_not_limited(self, dataset):
        limited = extent.from_directory(
            dataset, bbox=True, details=True, max_file_size="1B"
        )
        unlimited = extent.from_directory(dataset, bbox=True, details=True)
        assert limited == unlimited


class TestArchives:
    """Only the size of the archive file counts, not that of its members."""

    @pytest.fixture
    def archive(self, tmp_path):
        folder = tmp_path / "data"
        folder.mkdir()
        path = folder / "both.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in (SMALL, LARGE):
                zf.write(f"{TWO_FILES}/{name}", name)
        assert path.stat().st_size < os.path.getsize(f"{TWO_FILES}/{LARGE}")
        return path

    def test_members_over_the_limit_are_read(self, archive):
        size = archive.stat().st_size
        result = extent.from_directory(
            str(archive.parent), bbox=True, details=True, max_file_size=f"{size}B"
        )
        assert "envelope" in result["details"]["both.zip"]["details"][LARGE]

    def test_archive_over_the_limit_is_skipped(self, archive):
        size = archive.stat().st_size
        result = extent.from_directory(
            str(archive.parent), bbox=True, details=True, max_file_size=f"{size - 1}B"
        )
        assert "skipped" in result["details"]["both.zip"]
        assert "envelope" not in result

    def test_archive_named_explicitly_is_not_limited(self, archive):
        result = extent.from_directory(
            str(archive), bbox=True, details=True, max_file_size="1B"
        )
        assert "envelope" in result["details"][LARGE]


class TestConsumersOfDetails:
    @pytest.fixture
    def result(self):
        return extent.from_directory(
            TWO_FILES, bbox=True, tbox=True, details=True, max_file_size="100KB"
        )

    def test_statistics_leave_out_skipped_files(self, result):
        small_size = os.path.getsize(f"{TWO_FILES}/{SMALL}")
        assert result["file_size_bytes"] == small_size
        for output in (result, {"details": {"folder": result}}):
            stats = hf.create_extraction_metadata(["x"], "1", output)["statistics"]
            assert stats["files_processed"] == 1
            assert stats["files_with_extent"] == 1
            assert stats["total_size"] == hf.humanfriendly.format_size(
                small_size, binary=True
            )

    def test_export_lists_skipped_file_without_geometry(self, result, tmp_path):
        from geoextent.lib.export import export_results

        target = tmp_path / "out.geojson"
        export_results(result, str(target), inputs=[TWO_FILES], version="1")
        features = {
            f["properties"]["filename"]: f
            for f in json.loads(target.read_text())["features"]
        }
        assert features[LARGE]["geometry"] is None
        assert features[SMALL]["geometry"] is not None


class TestCli:
    @staticmethod
    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "geoextent", "-b", "--no-progress", *args],
            capture_output=True,
            text=True,
        )

    def test_folder(self):
        limited = self.run("--details", "--max-file-size", "100KB", TWO_FILES)
        assert limited.returncode == 0, limited.stderr
        output = json.loads(limited.stdout)
        assert "skipped" in output["details"][LARGE]
        assert output["geoextent_extraction"]["statistics"]["files_processed"] == 1
        assert LARGE in limited.stderr

    @pytest.mark.parametrize("extra", [[], [f"{TWO_FILES}/{SMALL}"]])
    def test_explicit_file_is_always_read(self, extra):
        limited = self.run("--max-file-size", "100KB", LARGE_TIF, *extra)
        unlimited = self.run(LARGE_TIF, *extra)
        assert limited.returncode == 0, limited.stderr
        assert (
            json.loads(limited.stdout)["features"]
            == json.loads(unlimited.stdout)["features"]
        )

    def test_folder_among_several_inputs(self):
        result = self.run(
            "--details", "--max-file-size", "100KB", TWO_FILES, f"{TWO_FILES}/{LARGE}"
        )
        details = json.loads(result.stdout)["details"]
        assert "skipped" in details[TWO_FILES]["details"][LARGE]
        assert details[f"{TWO_FILES}/{LARGE}"]["file_size_bytes"] > 100_000

    @pytest.mark.parametrize("extra", [[], [LARGE_TIF]])
    def test_invalid_size_is_an_error(self, extra):
        result = self.run("--max-file-size", "abc", TWO_FILES, *extra)
        assert result.returncode == 2
        assert "file size" in result.stderr.lower()

    @pytest.mark.parametrize("extra", [[], [LARGE_TIF]])
    def test_reaches_from_remote(self, monkeypatch, extra, capsys):
        from geoextent import __main__ as cli

        calls = []

        def fake_from_remote(**kwargs):
            calls.append(kwargs)
            return {"format": "remote", "envelope": [1, 2, 3, 4]}

        monkeypatch.setattr(cli.extent, "from_remote", fake_from_remote)
        url = "https://zenodo.org/records/4593540"
        monkeypatch.setattr(
            sys, "argv", ["geoextent", "-b", "--max-file-size", "1MB", url, *extra]
        )
        cli.main()
        assert calls[0]["max_file_size"] == "1MB"


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------

LIMIT = 100
SIZES = {"large.csv": 101, "exact.csv": 100, "unknown.csv": 0}
EXPECTED = ["exact.csv", "unknown.csv"]


class FakeResponse:
    def __init__(self, text="", headers=None, content=b"x"):
        self.text = text
        self.headers = headers or {}
        self.content = content

    def iter_content(self, chunk_size=None):
        yield self.content

    def raise_for_status(self):
        pass

    def close(self):
        pass


def file_list(url_key="url", name_key="name"):
    return [
        {name_key: name, url_key: f"https://x/{name}", "size": size}
        for name, size in SIZES.items()
    ]


def head_with_size(url, **kwargs):
    """The answer to a HEAD request; the URL redirects to the actual file."""
    size = SIZES[url.rsplit("/", 1)[-1]] if kwargs.get("allow_redirects") else 1
    return FakeResponse(headers=CaseInsensitiveDict({"Content-Length": str(size)}))


def make_provider(module, class_name=None):
    import importlib

    module_path = f"geoextent.lib.content_providers.{module}"
    provider = getattr(importlib.import_module(module_path), class_name or module)()
    provider._max_file_size = LIMIT
    provider.reference = "test"
    return provider


def stub(monkeypatch, provider, **values):
    """Replace methods of ``provider`` by ones that return the given values."""
    for name, value in values.items():
        monkeypatch.setattr(provider, name, lambda *a, _value=value, **k: _value)


def record_calls(monkeypatch, provider, *methods):
    """Replace methods by ones that only record their calls; returns the lists."""
    recorded = []
    for name in methods:
        calls = []
        monkeypatch.setattr(
            provider, name, lambda *a, _calls=calls, **k: _calls.append(a)
        )
        recorded.append(calls)
    return recorded


# Provider -> (attributes, methods replaced by one that returns the value).
# These all hand their selection to ``_download_files_batch``.
BATCH_PROVIDERS = {
    "Zenodo": (
        {"record_id": "1"},
        {"_get_metadata": {}, "_get_files_info": file_list()},
    ),
    "Figshare": (
        {"record_id": "1"},
        {"_get_metadata": {"files": file_list("download_url")}},
    ),
    "FourTU": (
        {"record_id": "1"},
        {
            "_get_metadata": {"files": file_list("download_url")},
            "_write_metadata_geojson": None,
        },
    ),
    "MendeleyData": (
        {"record_id": "1", "version": "1"},
        {
            "_get_metadata": {
                "files": [
                    {
                        "filename": name,
                        "content_details": {
                            "download_url": f"https://x/{name}",
                            "size": size,
                        },
                    }
                    for name, size in SIZES.items()
                ]
            },
            "_resolve_download_url": "https://x/resolved",
        },
    ),
    "Dataverse": (
        {},
        {
            "_get_file_list": [
                {"dataFile": {"filename": name, "filesize": size}}
                for name, size in SIZES.items()
            ],
            "_get_file_download_url": "https://x/file",
        },
    ),
    "SEANOE": (
        {"record_id": "1"},
        {"_get_metadata": {}, "_get_file_list": file_list()},
    ),
    "CKAN": ({"dataset_id": "1"}, {"_get_file_information": file_list()}),
    "Senckenberg": ({"dataset_id": "1"}, {"_get_file_information": file_list()}),
    "Opara": ({"item_uuid": "1"}, {"_get_file_information": file_list()}),
    "ArcticDataCenter": ({"dataset_id": "1"}, {"_get_data_files": file_list()}),
    "OSF": ({"project_id": "abcde"}, {"_get_file_metadata_via_api": file_list()}),
    "UKCEH": (
        {"record_id": "1"},
        {
            "_get_metadata": {},
            "_get_download_urls": {
                "datastore_url": "https://x/",
                "data_package_url": None,
            },
            "_parse_datastore_listing": file_list(),
        },
    ),
    "BGR": (
        {"dataset_id": "1"},
        {
            "_get_record_by_id": None,
            "_extract_metadata_from_iso": {
                "distribution_urls": [f"https://x/{name}" for name in SIZES]
            },
        },
    ),
    "BAW": (
        {"record_uuid": "1"},
        {
            "_fetch_record": {
                "distribution_urls": [f"https://x/{name}" for name in SIZES]
            }
        },
    ),
}


@pytest.fixture(params=sorted(BATCH_PROVIDERS))
def batch_provider(request, monkeypatch):
    attributes, methods = BATCH_PROVIDERS[request.param]
    provider = make_provider(request.param)
    for name, value in attributes.items():
        monkeypatch.setattr(provider, name, value, raising=False)
    stub(monkeypatch, provider, **methods)
    monkeypatch.setattr(provider, "_head", head_with_size)
    downloaded = []

    def fake_batch(files, folder, **kwargs):
        downloaded.extend(names(files))
        return [
            {"task": (f["url"], os.path.join(folder, f["name"]), 0), "success": True}
            for f in files
        ]

    monkeypatch.setattr(provider, "_download_files_batch", fake_batch)
    return provider, downloaded


class TestProvidersWithBatchDownload:
    def test_large_file_is_not_downloaded(self, batch_provider, tmp_path):
        provider, downloaded = batch_provider
        provider.download(str(tmp_path), show_progress=False)
        assert sorted(downloaded) == EXPECTED

    def test_no_limit_downloads_everything(self, batch_provider, tmp_path):
        provider, downloaded = batch_provider
        provider._max_file_size = None
        provider.download(str(tmp_path), show_progress=False)
        assert sorted(downloaded) == sorted(SIZES)

    def test_applied_before_the_total_limit(self, batch_provider, tmp_path):
        """The skipped file does not use up, or exceed, the total limit."""
        provider, downloaded = batch_provider
        provider._download_size_soft_limit = True
        provider.download(str(tmp_path), show_progress=False, max_size_bytes=100)
        assert sorted(downloaded) == EXPECTED


class TestOtherProviders:
    """Providers that make their own requests or download one archive."""

    @staticmethod
    def downloaded(folder):
        return sorted(
            os.path.relpath(os.path.join(root, name), folder)
            for root, _, files in os.walk(folder)
            for name in files
        )

    def test_git_hosts(self, tmp_path, monkeypatch):
        provider = make_provider("GitHub")
        provider.reference = "https://github.com/o/r/tree/main/data"
        monkeypatch.setattr(
            provider,
            "_list_files",
            lambda *a: [{"path": f"data/{n}", "size": s} for n, s in SIZES.items()],
        )
        urls = []
        monkeypatch.setattr(
            provider, "_download_file_optimized", lambda url, path: urls.append(url)
        )
        provider.download(str(tmp_path), show_progress=False)
        assert sorted(u.rsplit("/", 1)[-1] for u in urls) == EXPECTED

    def test_file_url_of_a_git_host_is_an_explicit_file(self, tmp_path, monkeypatch):
        provider = make_provider("GitLab")
        provider.reference = "https://gitlab.com/g/p/-/blob/main/data/large.csv"
        monkeypatch.setattr(
            provider,
            "_list_files",
            lambda *a: [{"path": "data/large.csv", "size": 101}],
        )
        monkeypatch.setattr(provider, "_get_raw_url", lambda *a: "https://x/large.csv")
        urls = []
        monkeypatch.setattr(
            provider, "_download_file_optimized", lambda url, path: urls.append(url)
        )
        provider.download(str(tmp_path), show_progress=False)
        assert urls == ["https://x/large.csv"]

    @pytest.mark.parametrize("path", ["data.zarr", "data.zarr/x"])
    def test_url_of_a_directory_dataset_is_explicit(self, tmp_path, monkeypatch, path):
        provider = make_provider("GitHub")
        provider.reference = f"https://github.com/o/r/tree/main/{path}"
        files = [{"path": f"{path}/{i}", "size": 60} for i in range(2)]
        stub(monkeypatch, provider, _list_files=files)
        (downloads,) = record_calls(monkeypatch, provider, "_download_file_optimized")
        provider.download(str(tmp_path), show_progress=False)
        assert len(downloads) == 2

    def test_software_heritage_path_of_a_file_is_explicit(self, tmp_path, monkeypatch):
        provider = make_provider("SoftwareHeritage")
        provider._swhid_type = "dir"
        entry = {"type": "file", "name": "large.csv", "length": 101, "target": "s"}
        stub(
            monkeypatch,
            provider,
            _resolve_to_directory=("d", "data/large.csv"),
            _resolve_subpath=[entry],
            _request=FakeResponse(),
        )
        provider.download(str(tmp_path), show_progress=False)
        assert self.downloaded(tmp_path) == ["large.csv"]

    def test_software_heritage(self, tmp_path, monkeypatch):
        provider = make_provider("SoftwareHeritage")
        provider._swhid_type = "dir"
        monkeypatch.setattr(provider, "_resolve_to_directory", lambda: ("d", None))
        monkeypatch.setattr(
            provider,
            "_list_files_recursive",
            lambda *a: [
                {"path": n, "size": s, "sha1_git": n} for n, s in SIZES.items()
            ],
        )
        monkeypatch.setattr(provider, "_request", lambda *a, **k: FakeResponse())
        provider.download(str(tmp_path), show_progress=False)
        assert self.downloaded(tmp_path) == EXPECTED

    def test_dryad_uses_the_file_list_instead_of_the_bulk_zip(
        self, tmp_path, monkeypatch
    ):
        provider = make_provider("Dryad")
        provider.record_id = "doi:10.5061/dryad.test"
        provider.record_id_html = "x"
        files = [
            {
                "path": name,
                "size": size,
                "_links": {"stash:download": {"href": f"/{name}"}},
            }
            for name, size in SIZES.items()
        ]
        monkeypatch.setattr(
            provider, "_get_metadata", lambda: {"_embedded": {"stash:files": files}}
        )
        monkeypatch.setattr(provider, "_request", lambda *a, **k: FakeResponse())
        provider.download(str(tmp_path), show_progress=False)
        assert self.downloaded(tmp_path) == EXPECTED

    def test_dryad_groups_files_by_their_folder(self, tmp_path, monkeypatch):
        """Files with the same name in two folders are not one Shapefile."""
        provider = make_provider("Dryad")
        provider.record_id = provider.record_id_html = "x"
        sizes = {
            "north/roads.shp": 60,
            "south/roads.shp": 60,
            "a.gdb/1.gdbtable": 101,
            "a.gdb/2.gdbtable": 1,
        }
        files = [
            {"path": p, "size": s, "_links": {"stash:download": {"href": f"/{p}"}}}
            for p, s in sizes.items()
        ]
        stub(
            monkeypatch,
            provider,
            _get_metadata={"_embedded": {"stash:files": files}},
            _request=FakeResponse(),
        )
        provider.download(str(tmp_path), show_progress=False)
        assert self.downloaded(tmp_path) == ["north/roads.shp", "south/roads.shp"]

    def test_elter_dar(self, tmp_path, monkeypatch):
        provider = make_provider("ELTERDAR")
        provider.record_id = "1"
        monkeypatch.setattr(provider, "_list_files", file_list)
        monkeypatch.setattr(provider, "_request", lambda *a, **k: FakeResponse())
        provider._download_own_files(
            str(tmp_path), False, False, None, "ordered", None, False, None
        )
        assert self.downloaded(tmp_path) == EXPECTED

    @pytest.mark.parametrize("listing", [True, False])
    def test_gfz(self, tmp_path, monkeypatch, listing):
        provider = make_provider("GFZ")
        url = "https://dataservices.gfz.de/data/" + ("" if listing else "large.csv")
        page = "".join(f'<a href="{name}">{name}</a>' for name in SIZES)

        def fake_request(requested, **kwargs):
            if requested.endswith("/"):
                return FakeResponse(page, {"content-type": "text/html"})
            headers = {"content-type": "text/csv"}
            if not listing:
                headers["content-length"] = "101"
            return FakeResponse(headers=headers)

        monkeypatch.setattr(provider, "_request", fake_request)
        monkeypatch.setattr(provider, "_head", head_with_size)
        provider._download_files(url, str(tmp_path), show_progress=False)
        assert self.downloaded(tmp_path) == (EXPECTED if listing else [])

    def test_pangaea_files(self, tmp_path, monkeypatch):
        provider = make_provider("Pangaea")
        provider.dataset_id = "1"
        monkeypatch.setattr(
            provider,
            "_get_web_metadata",
            lambda: {"download_urls": [f"https://x/{name}" for name in SIZES]},
        )
        monkeypatch.setattr(provider, "_head", head_with_size)
        monkeypatch.setattr(provider, "_get", lambda *a, **k: FakeResponse())
        assert provider._download_files_fallback(str(tmp_path))
        assert self.downloaded(tmp_path) == EXPECTED

    @pytest.mark.parametrize("size,expected", [(101, 0), (100, 1), (None, 1)])
    def test_gbif_archive(self, tmp_path, monkeypatch, size, expected):
        provider = make_provider("GBIF")
        provider.dataset_key = "k"
        stub(
            monkeypatch,
            provider,
            _get_metadata=None,
            _extract_spatial_metadata={"envelope": [1, 2, 3, 4]},
            _extract_temporal_metadata=None,
            _get_dwca_endpoint="https://x/dwca.zip",
            _check_dwca_size=size,
        )
        fallbacks, downloads = record_calls(
            monkeypatch,
            provider,
            "_create_geojson_from_metadata",
            "_download_file_optimized",
        )
        # The archive is skipped before the total limit asks the user about it
        provider.download(str(tmp_path), show_progress=False, max_size_bytes=100)
        assert len(downloads) == expected
        assert len(fallbacks) == 1 - expected

    @pytest.mark.parametrize("size,expected", [(101, 0), (100, 1), (0, 1)])
    def test_ukceh_data_package(self, tmp_path, monkeypatch, size, expected):
        provider = make_provider("UKCEH")
        provider.record_id = "1"
        stub(
            monkeypatch,
            provider,
            _get_metadata={},
            _get_download_urls={
                "datastore_url": None,
                "data_package_url": "https://x/p.zip",
            },
            _head=FakeResponse(headers={"content-length": str(size)}),
        )
        fallbacks, downloads = record_calls(
            monkeypatch,
            provider,
            "_create_metadata_geojson",
            "_download_file_optimized",
        )
        provider.download(str(tmp_path), show_progress=False)
        assert len(downloads) == expected
        assert len(fallbacks) == 1 - expected

    @pytest.mark.parametrize("sizes,expected", [((60, 41), 0), ((60, 40), 1)])
    def test_radar_archive(self, tmp_path, monkeypatch, sizes, expected):
        """RADAR offers one tar archive per dataset, so its size counts."""
        provider = make_provider("RADAR")
        provider.record_id = "r"
        files = [{"name": f"{i}.csv", "size": s} for i, s in enumerate(sizes)]
        monkeypatch.setattr(provider, "_get_file_metadata", lambda: (files, "1"))
        downloads = []
        monkeypatch.setattr(
            provider, "_download_file_optimized", lambda *a, **k: downloads.append(a)
        )
        provider.download(str(tmp_path), show_progress=False)
        assert len(downloads) == expected

    def test_osfclient_fallback(self, tmp_path, monkeypatch):
        """The fallback lists the files again, including the skipped ones."""
        import osfclient
        from types import SimpleNamespace

        provider = make_provider("OSF")
        provider.project_id = "abcde"

        def failing_api():
            raise ValueError("no metadata")

        monkeypatch.setattr(provider, "_get_file_metadata_via_api", failing_api)
        files = [
            SimpleNamespace(
                name=n, path=f"/{n}", size=s, write_to=lambda fp: fp.write(b"x")
            )
            for n, s in SIZES.items()
        ]
        # Two folders of the project, so not the parts of one Shapefile
        files += [
            SimpleNamespace(
                name=f"roads{ext}",
                path=f"/{folder}/roads{ext}",
                size=60,
                write_to=lambda fp: fp.write(b"x"),
            )
            for folder, ext in (("north", ".shp"), ("south", ".dbf"))
        ]
        project = SimpleNamespace(storage=lambda name: SimpleNamespace(files=files))
        monkeypatch.setattr(
            osfclient, "OSF", lambda: SimpleNamespace(project=lambda pid: project)
        )
        provider.download(str(tmp_path), show_progress=False)
        assert self.downloaded(tmp_path) == [EXPECTED[0], "roads.dbf", "roads.shp"] + [
            EXPECTED[1]
        ]

    def test_every_downloading_provider_applies_the_limit(self):
        """A provider that forgets the filter would silently ignore the limit."""
        from geoextent.lib import content_providers

        folder = Path(content_providers.__file__).parent
        without_filter = set()
        for path in folder.rglob("*.py"):
            code = path.read_text(encoding="utf-8")
            if re.search(
                r"_write_stream\(|_download_file\w+\(", code
            ) and not re.search(r"self\.(_skip_large_files|_is_too_large)\(", code):
                without_filter.add(path.name)
        # MDI-DE: a WFS does not tell the size of an answer in advance
        assert without_filter == {"MDIDE.py"}

    def test_followed_provider_gets_the_same_limit(self):
        followed = make_provider("Zenodo")
        followed._max_file_size = None
        make_provider("NFDI4Earth")._share_download_limit(followed)
        assert followed._max_file_size == LIMIT


class TestFromRemote:
    URL = "https://zenodo.org/records/4593540"

    @pytest.fixture
    def zenodo(self, monkeypatch):
        """A Zenodo record with the two test files; returns what was downloaded."""
        from geoextent.lib.content_providers.Zenodo import Zenodo

        files = [
            {
                "name": name,
                "url": f"https://x/{name}",
                "size": os.path.getsize(f"{TWO_FILES}/{name}"),
            }
            for name in (LARGE, SMALL)
        ]
        downloaded = []

        def fake_download(self, url, filepath, *args, **kwargs):
            name = url.rsplit("/", 1)[-1]
            downloaded.append(name)
            shutil.copy(f"{TWO_FILES}/{name}", filepath)
            return os.path.getsize(filepath)

        monkeypatch.setattr(Zenodo, "_get_metadata", lambda self: {})
        monkeypatch.setattr(Zenodo, "_get_files_info", lambda self, record: files)
        monkeypatch.setattr(Zenodo, "_download_file_optimized", fake_download)
        return downloaded

    @pytest.mark.parametrize("keep_files", [False, True])
    def test_large_file_is_not_downloaded(self, zenodo, keep_files):
        result = extent.from_remote(
            self.URL,
            bbox=True,
            show_progress=False,
            max_file_size="100KB",
            keep_files=keep_files,
        )
        assert zenodo == [SMALL]
        assert result["envelope"] == pytest.approx(small_file_envelope())

    def test_metadata_first(self, zenodo, monkeypatch):
        from geoextent.lib.content_providers.Zenodo import Zenodo

        monkeypatch.setattr(Zenodo, "_download_metadata_only", lambda self, d: None)
        extent.from_remote(
            self.URL,
            bbox=True,
            show_progress=False,
            max_file_size="100KB",
            metadata_first=True,
        )
        assert zenodo == [SMALL]

    def test_total_limit_counts_only_the_remaining_files(self, zenodo):
        options = dict(
            bbox=True,
            show_progress=False,
            max_download_size="100KB",
            download_size_soft_limit=True,
        )
        with pytest.raises(DownloadSizeExceeded):
            extent.from_remote(self.URL, **options)
        extent.from_remote(self.URL, max_file_size="100KB", **options)
        assert zenodo == [SMALL]

    def test_downloaded_file_of_unknown_size_is_read(self, zenodo, monkeypatch):
        """A file that turns out to be larger than the limit was downloaded: use it."""
        from geoextent.lib.content_providers.Zenodo import Zenodo

        files = [{"name": LARGE, "url": f"https://x/{LARGE}", "size": 0}]
        monkeypatch.setattr(Zenodo, "_get_files_info", lambda self, record: files)
        result = extent.from_remote(
            self.URL, bbox=True, show_progress=False, max_file_size="100KB"
        )
        assert result["envelope"]

    def test_members_of_a_downloaded_archive_are_not_limited(
        self, zenodo, monkeypatch, tmp_path
    ):
        from geoextent.lib.content_providers.Zenodo import Zenodo

        archive = tmp_path / "large.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(f"{TWO_FILES}/{LARGE}", LARGE)
        size = archive.stat().st_size
        assert size < os.path.getsize(f"{TWO_FILES}/{LARGE}")
        files = [{"name": "large.zip", "url": "https://x/large.zip", "size": size}]
        monkeypatch.setattr(Zenodo, "_get_files_info", lambda self, record: files)
        monkeypatch.setattr(
            Zenodo,
            "_download_file_optimized",
            lambda self, url, path, *a, **k: shutil.copy(archive, path) and size,
        )
        result = extent.from_remote(
            self.URL, bbox=True, show_progress=False, max_file_size=f"{size}B"
        )
        assert result["envelope"]
