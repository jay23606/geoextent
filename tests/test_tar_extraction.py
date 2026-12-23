"""Tar archives are unpacked with Python's tarfile, not with patool.

On Windows, patool runs the GNU tar of Git, which cannot open the output folder.
"""

import io
import tarfile
from unittest import mock

import pytest

import geoextent.lib.extent as geoextent
from geoextent.lib import helpfunctions as hf

CSV = b"latitude,longitude\n52.0,7.0\n53.0,8.0\n"


def _tar(path, members, mode="w"):
    with tarfile.open(path, mode) as tar:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return path


@pytest.mark.parametrize(
    "name,mode", [("data.tar", "w"), ("data.tar.gz", "w:gz"), ("data.tgz", "w:gz")]
)
def test_tar_is_extracted_without_patool(tmp_path, name, mode):
    path = _tar(tmp_path / name, {"folder/points.csv": CSV}, mode)
    with mock.patch.object(hf.patoolib, "extract_archive") as patool:
        folder = hf.extract_archive(path)
    patool.assert_not_called()
    assert (folder / "folder" / "points.csv").read_bytes() == CSV


def test_extent_of_a_tar_archive(tmp_path):
    path = _tar(tmp_path / "data.tar", {"points.csv": CSV})
    result = geoextent.from_directory(str(path), bbox=True)
    assert result["envelope"] == pytest.approx([52.0, 7.0, 53.0, 8.0])


def test_members_outside_the_folder_are_skipped(tmp_path, caplog):
    path = _tar(tmp_path / "data.tar", {"../evil.csv": CSV, "points.csv": CSV})
    with caplog.at_level("WARNING", logger="geoextent"):
        folder = hf.extract_archive(path)
    assert (folder / "points.csv").exists()
    assert not (tmp_path / "evil.csv").exists()
    assert "../evil.csv" in caplog.text


def test_other_archives_still_use_patool(tmp_path):
    path = tmp_path / "data.zip"
    path.write_bytes(b"PK")
    with mock.patch.object(hf.patoolib, "extract_archive") as patool:
        hf.extract_archive(path)
    patool.assert_called_once()
