"""PDF files as text source: ``--pdf`` / ``pdf=`` (issue #111).

GROBID and the gazetteer are mocked. The answer of GROBID is a real one,
shortened (see testdata/data-sources.md).
"""

import json
import logging
import os
import re
import shutil
import unicodedata
import zipfile

import pytest
import requests
from osgeo import gdal
from requests.adapters import HTTPAdapter

from _pdf_helpers import make_pdf
from _text_ner_helpers import assert_offsets, install_fake_gazetteer
from geoextent.lib import extent
from geoextent.lib.content_providers.providers import DoiProvider
from geoextent.lib.exceptions import ServiceUnavailableError
from geoextent.lib.text_extraction import mime
from geoextent.lib.text_extraction import pdf as pdf_text


def _missing_extra():
    try:
        import pdfminer
        import spacy

        spacy.load("en_core_web_sm")
    except (ImportError, OSError) as e:
        return str(e)
    return None


MISSING = _missing_extra()
needs_extra = pytest.mark.skipif(
    MISSING is not None,
    reason=f"extra 'pdf' or the spaCy model is not installed: {MISSING}",
)

REPORT = "tests/testdata/pdf/field_report.pdf"
TEI = "tests/testdata/pdf/grobid_soil-10-349-2024.tei.xml"
TIF = "tests/testdata/tif/tif_tifftag_empty.tif"
GEOJSON = "tests/testdata/geojson/muenster_ring_zeit.geojson"

OPTIONS = dict(bbox=True, tbox=True, show_progress=False, legacy=True)
BERLIN = (13.405, 52.52)
BRANDENBURG = (12.5316, 52.4125)
REPORT_BOX = [BRANDENBURG[0], BRANDENBURG[1], BERLIN[0], BERLIN[1]]


@pytest.fixture(autouse=True)
def fake_services(monkeypatch):
    install_fake_gazetteer(monkeypatch)
    monkeypatch.delenv("GROBID_URL", raising=False)
    monkeypatch.setattr(pdf_text, "GROBID_BUSY_WAITS", (0, 0))


@pytest.fixture
def grobid(monkeypatch):
    """Answer the requests to GROBID; ``answers`` can be changed by the test."""

    class Grobid:
        def __init__(self):
            self.requests = []
            self.alive = (200, "true")
            with open(TEI, encoding="utf-8") as f:
                self.answers = [(200, f.read())]

        def urls(self, path):
            return [r.url for r in self.requests if r.url.endswith(path)]

    server = Grobid()

    def send(self, request, **kwargs):
        server.requests.append(request)
        request.sent_with = kwargs
        if request.url.endswith("/api/isalive"):
            answer = server.alive
        elif len(server.answers) > 1:
            answer = server.answers.pop(0)
        else:
            answer = server.answers[0]
        if isinstance(answer, Exception):
            raise answer
        response = requests.Response()
        response.status_code, body = answer
        response._content = body.encode("utf-8")
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    return server


@pytest.fixture
def geopdf(tmp_path):
    path = str(tmp_path / "map.pdf")
    gdal.Translate(path, TIF, format="PDF")
    return path


def place_names(result):
    return {p["name"] for p in result.get("place_names", []) if p["matched"]}


def warnings_of(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


class TestCleanText:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("defores-\ntation in the north", "deforestation in the north"),
            ("defores- \ntation", "deforestation"),
            ("Nordrhein-\nWestfalen", "Nordrhein-Westfalen"),
            ("from 2010-\n2015", "from 2010-2015"),
            ("Bran\u00ad\ndenburg", "Brandenburg"),
            ("Bran\u00addenburg", "Brandenburg"),
            ("Ger\u2010\nmany", "Germany"),
            ("Rhine\u2010\nWestphalia", "Rhine\u2010Westphalia"),
            ("one line\nand the next", "one line and the next"),
            ("a paragraph\n\nanother one", "a paragraph\n\nanother one"),
            ("page one\n\n\fpage two\n\n\f", "page one\n\npage two"),
            ("\ufb01eld, \ufb02ow, a\ufb03x", "field, flow, affix"),
            ("Mu\u0308nchen", "München"),
            ("10 km² – 5 %", "10 km² – 5 %"),
            ("\f\f", ""),
        ],
    )
    def test_clean(self, raw, expected):
        assert pdf_text._clean(raw) == expected


class TestTei:
    @pytest.fixture
    def text(self):
        with open(TEI, "rb") as f:
            return pdf_text._tei_text(f.read())

    @pytest.mark.parametrize(
        "part",
        [
            "The limited effect of deforestation",  # title
            "Predicting the quantity of soil organic carbon",  # abstract
            "Study design and soil sampling",  # heading
            "The study area is located in southern Brazil",  # paragraph
            "Map showing the sampling locations",  # figure caption
            "Statistics of independent variables",  # table caption
        ],
    )
    def test_keeps_title_abstract_and_main_text(self, text, part):
        assert text.count(part) == 1

    @pytest.mark.parametrize(
        "part",
        [
            "Claude",  # author
            "Switzerland",  # affiliation
            "Britta Jahn-Humphrey",  # acknowledgement
            "Schweizerischer Nationalfonds",  # funding
            "jurisdictional claims",  # annex
            "Millennial model",  # references
            "SOIL, 10, 349-365",  # page footer
            "Intercept",  # table cell
            "TRB = Ca",  # formula
        ],
    )
    def test_leaves_out_the_rest(self, text, part):
        assert part not in text

    def test_blocks_are_paragraphs(self, text):
        blocks = text.split("\n\n")
        assert "Introduction" in blocks
        assert all(b == " ".join(b.split()) and b for b in blocks)

    @pytest.mark.parametrize(
        "entity", ['<!ENTITY x SYSTEM "file:///etc/hostname">', '<!ENTITY x "aaaa">']
    )
    def test_refuses_document_type_with_entities(self, entity):
        tei = (
            f"<!DOCTYPE TEI [{entity}]>"
            '<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body>'
            "<p>&x;</p></body></text></TEI>"
        )
        with pytest.raises(ValueError, match="document type"):
            pdf_text._tei_text(tei.encode())

    def test_leaves_out_parts_within_a_paragraph(self):
        tei = (
            '<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body><p>Site <ref>1</ref>'
            "<note>Bern, Switzerland</note> in <formula>x = 1</formula>Brazil.</p>"
            "</body></text></TEI>"
        )
        assert pdf_text._tei_text(tei.encode()) == "Site 1 in Brazil."

    def test_empty_answer(self):
        assert pdf_text._tei_text(b'<TEI xmlns="http://www.tei-c.org/ns/1.0"/>') == ""


class TestRequirements:
    @pytest.mark.parametrize("function", [extent.from_file, extent.from_directory])
    def test_unknown_mode(self, function):
        with pytest.raises(ValueError, match="none, full, body"):
            function("tests/testdata/pdf", bbox=True, pdf="abstract")

    def test_unknown_mode_remote(self):
        with pytest.raises(ValueError, match="none, full, body"):
            extent.from_remote("10.5281/zenodo.1", bbox=True, pdf="abstract")

    @pytest.fixture
    def installed(self, monkeypatch):
        packages = {"spacy", "pdfminer"}
        monkeypatch.setattr(pdf_text, "_is_installed", lambda name: name in packages)
        return packages

    @pytest.mark.parametrize(
        "mode,missing", [("full", "pdfminer"), ("full", "spacy"), ("body", "spacy")]
    )
    def test_missing_extra(self, installed, grobid, mode, missing):
        installed.remove(missing)
        with pytest.raises(ImportError, match=r"pip install 'geoextent\[pdf\]'"):
            extent.from_directory("tests/testdata/pdf", bbox=True, pdf=mode)
        with pytest.raises(ImportError, match=r"pip install 'geoextent\[pdf\]'"):
            extent.from_file(REPORT, pdf=mode)
        with pytest.raises(ImportError, match=r"pip install 'geoextent\[pdf\]'"):
            extent.from_remote("10.5281/zenodo.1", bbox=True, pdf=mode)

    def test_body_does_not_need_pdfminer(self, installed, grobid):
        installed.remove("pdfminer")
        assert pdf_text.prepare("body") == "body"

    def test_none_needs_nothing(self, installed, grobid):
        installed.clear()
        assert pdf_text.prepare("none") is None
        assert pdf_text.prepare(None) is None
        assert grobid.requests == []

    @pytest.mark.parametrize(
        "alive",
        [
            requests.ConnectionError("refused"),
            requests.Timeout("too slow"),
            (503, ""),
            (404, "another service"),
            (200, "<html>another service</html>"),
        ],
    )
    def test_no_grobid_server(self, installed, grobid, alive):
        grobid.alive = alive
        with pytest.raises(ServiceUnavailableError) as error:
            extent.from_directory("tests/testdata/pdf", bbox=True, pdf="body")
        message = str(error.value)
        assert "docker run" in message and "grobid/grobid:" in message
        assert "http://localhost:8070" in message
        assert "--grobid-url" in message and "GROBID_URL" in message
        assert not grobid.urls("processFulltextDocument")

    def test_unusable_address(self, installed):
        with pytest.raises(ServiceUnavailableError, match="--grobid-url"):
            pdf_text.prepare("body", "localhost:8070")

    def test_address(self, installed, grobid, monkeypatch):
        pdf_text.prepare("body")
        monkeypatch.setenv("GROBID_URL", "http://env.test:1/")
        pdf_text.prepare("body")
        pdf_text.prepare("body", "http://option.test:2/grobid/")
        assert [r.url for r in grobid.requests] == [
            "http://localhost:8070/api/isalive",
            "http://env.test:1/api/isalive",
            "http://option.test:2/grobid/api/isalive",
        ]


class TestOff:
    """Without the option, PDFs are handled as before."""

    @pytest.mark.parametrize("option", [{}, {"pdf": "none"}, {"pdf": None}])
    @pytest.mark.parametrize("text_method", [None, "ner"])
    def test_single_pdf(self, option, text_method):
        result = extent.from_file(REPORT, text_method=text_method, **option, **OPTIONS)
        assert result == {
            "format": "pdf",
            "geoextent_handler": "handle_raster",
            "file_size_bytes": os.path.getsize(REPORT),
        }

    def test_folder_gives_the_extent_of_the_data_files(self, tmp_path):
        shutil.copy(REPORT, tmp_path)
        shutil.copy(GEOJSON, tmp_path)
        result = extent.from_directory(str(tmp_path), text_method="ner", **OPTIONS)
        data = extent.from_file(GEOJSON, **OPTIONS)
        assert result["envelope"] == data["envelope"]
        assert result["tbox"] == data["tbox"]


@needs_extra
class TestFull:
    def test_single_pdf(self):
        result = extent.from_file(REPORT, pdf="full", **OPTIONS)
        assert result["format"] == "pdf"
        assert result["geoextent_handler"] == "handle_text"
        assert place_names(result) == {"Brandenburg", "Berlin"}
        assert result["envelope"] == pytest.approx(REPORT_BOX)
        assert result["tbox"] == ["2010-01-01", "2015-12-31"]

    def test_pdf_without_binary_parts(self, tmp_path):
        """The CSV handler would claim it."""
        path = make_pdf(tmp_path / "a.pdf", [["We went to Berlin."]], ascii_only=True)
        result = extent.from_file(path, pdf="full", **OPTIONS)
        assert place_names(result) == {"Berlin"}

    def test_offsets_index_into_source_text(self, tmp_path):
        """Also after the text was cleaned: split word, ligature, second page."""
        path = make_pdf(
            tmp_path / "cleaned.pdf",
            [
                ["The scienti\x01c cam-", "paign went to Ber-", "lin in May 2012."],
                ["A second one", "went to Paris in 2015."],
            ],
        )
        result = extent.from_file(path, pdf="full", ner_ambiguity="top", **OPTIONS)
        text = result["source_text"]
        assert text == (
            "The scientific campaign went to Berlin in May 2012.\n\n"
            "A second one went to Paris in 2015."
        )
        assert unicodedata.is_normalized("NFC", text)
        assert place_names(result) == {"Berlin", "Paris"}
        assert result["date_entities"]
        assert_offsets(result)

    def test_source_text_can_be_left_out(self):
        result = extent.from_file(
            REPORT, pdf="full", include_source_text=False, **OPTIONS
        )
        assert "source_text" not in result
        assert result["place_names"]

    def test_convex_hull(self, tmp_path):
        path = make_pdf(tmp_path / "a.pdf", [["From Berlin to London and Tokyo."]])
        result = extent.from_file(path, pdf="full", convex_hull=True, **OPTIONS)
        assert result["convex_hull"] is True

    def test_no_place_in_the_text(self, tmp_path):
        path = make_pdf(tmp_path / "a.pdf", [["Nothing to see here."]])
        result = extent.from_file(path, pdf="full", **OPTIONS)
        assert "envelope" not in result and "tbox" not in result

    @pytest.mark.parametrize("name", ["REPORT.PDF", "report"])
    def test_other_file_names(self, tmp_path, name):
        shutil.copy(REPORT, tmp_path / name)
        result = extent.from_file(str(tmp_path / name), pdf="full", **OPTIONS)
        assert result["envelope"] == pytest.approx(REPORT_BOX)

    @pytest.mark.parametrize("bbox,tbox", [(True, True), (True, False), (False, True)])
    def test_read_only_once(self, monkeypatch, bbox, tbox):
        reads = []
        read = pdf_text._pdfminer_text

        def counted(path):
            reads.append(path)
            return read(path)

        monkeypatch.setattr(pdf_text, "_pdfminer_text", counted)
        extent.from_file(REPORT, bbox=bbox, tbox=tbox, show_progress=False, pdf="full")
        assert reads == [REPORT]

    def test_text_method_none_only_concerns_text_files(self, tmp_path):
        shutil.copy(REPORT, tmp_path)
        (tmp_path / "notes.txt").write_text("A trip to Tokyo.")
        without_text = extent.from_directory(
            str(tmp_path), details=True, text_method=None, pdf="full", **OPTIONS
        )
        assert without_text["envelope"] == pytest.approx(REPORT_BOX)
        with_text = extent.from_directory(
            str(tmp_path), details=True, text_method="ner", pdf="full", **OPTIONS
        )
        assert with_text["envelope"][2] == pytest.approx(139.6503)

    @pytest.mark.parametrize("workers", [1, 2])
    def test_folder(self, tmp_path, workers):
        shutil.copy(REPORT, tmp_path)
        shutil.copy(GEOJSON, tmp_path)
        (tmp_path / "sub").mkdir()
        make_pdf(tmp_path / "sub" / "a.pdf", [["We went to Paris."]])
        with zipfile.ZipFile(tmp_path / "b.zip", "w") as archive:
            make_pdf(tmp_path / "b.pdf", [["We went to Denmark."]])
            archive.write(tmp_path / "b.pdf", "b.pdf")
        (tmp_path / "b.pdf").unlink()
        result = extent.from_directory(
            str(tmp_path), details=True, pdf="full", workers=workers, **OPTIONS
        )
        details = result["details"]
        assert place_names(details["field_report.pdf"]) == {"Brandenburg", "Berlin"}
        assert place_names(details["sub"]["details"]["a.pdf"]) == {"Paris"}
        assert place_names(details["b.zip"]["details"]["b.pdf"]) == {"Denmark"}
        assert result["envelope"] == pytest.approx([2.3522, 48.8566, 13.405, 56.2639])
        assert result["tbox"] == ["2010-01-01", "2018-11-14"]

    def test_max_file_size(self, tmp_path):
        shutil.copy(REPORT, tmp_path)
        options = dict(details=True, pdf="full", **OPTIONS)
        size = os.path.getsize(REPORT)
        at_limit = extent.from_directory(
            str(tmp_path), max_file_size=f"{size}B", **options
        )
        below = extent.from_directory(
            str(tmp_path), max_file_size=f"{size - 1}B", **options
        )
        assert "envelope" in at_limit
        assert "skipped" in below["details"]["field_report.pdf"]
        assert "envelope" not in below


@needs_extra
class TestUnreadable:
    @staticmethod
    def write(path, kind):
        if kind == "password":
            make_pdf(path, [["Berlin"]], password_needed=True)
        elif kind == "scan":
            make_pdf(path, [[], []])
        elif kind == "html":
            path.write_text("<html><body>Not found in Berlin</body></html>")
        elif kind == "empty":
            path.write_bytes(b"")
        else:
            with open(REPORT, "rb") as f:
                path.write_bytes(f.read()[:300])

    @pytest.mark.parametrize(
        "kind,reason",
        [
            ("password", "needs a password"),
            ("scan", "no text layer"),
            ("html", ""),
            ("empty", ""),
            ("cut", ""),
        ],
    )
    def test_warning_and_the_run_goes_on(self, tmp_path, caplog, kind, reason):
        self.write(tmp_path / "bad.pdf", kind)
        shutil.copy(REPORT, tmp_path)
        result = extent.from_directory(
            str(tmp_path), details=True, pdf="full", **OPTIONS
        )
        assert result["envelope"] == pytest.approx(REPORT_BOX)
        bad = result["details"]["bad.pdf"]
        assert "envelope" not in bad and "tbox" not in bad
        messages = [m for m in warnings_of(caplog) if "bad.pdf" in m]
        assert len(messages) == 1
        assert re.search(rf"[Cc]ould not read.*: .*{reason}", messages[0])

    def test_too_long_for_spacy(self, monkeypatch, caplog):
        monkeypatch.setattr(pdf_text, "MAX_TEXT_LENGTH", 10)
        result = extent.from_file(REPORT, pdf="full", **OPTIONS)
        assert "envelope" not in result and "tbox" not in result
        (message,) = warnings_of(caplog)
        assert "more than the 10" in message

    def test_limit_is_the_one_of_spacy(self):
        import spacy

        assert pdf_text.MAX_TEXT_LENGTH == spacy.load("en_core_web_sm").max_length

    def test_file_that_cannot_be_opened(self, tmp_path, monkeypatch):
        """Other handlers skip it, looking for a PDF must not end the run."""
        shutil.copy(GEOJSON, tmp_path)
        (tmp_path / "data").write_text("x")

        def refuse(path, *args, **kwargs):
            if str(path).endswith("data"):
                raise PermissionError(path)
            return open(path, *args, **kwargs)

        monkeypatch.setattr(mime, "open", refuse, raising=False)
        result = extent.from_directory(str(tmp_path), pdf="full", **OPTIONS)
        assert "envelope" in result


@needs_extra
class TestGeoPdf:
    @pytest.mark.parametrize("mode", ["full", "body"])
    def test_georeferenced(self, geopdf, grobid, mode):
        before = extent.from_file(geopdf, **OPTIONS)
        assert before["envelope"] == pytest.approx([-43.0, -23.5, -42.0, -22.5])
        assert extent.from_file(geopdf, pdf=mode, **OPTIONS) == before

    @pytest.mark.parametrize("mode", ["full", "body"])
    def test_vector_layer(self, tmp_path, grobid, mode):
        path = str(tmp_path / "ring.pdf")
        gdal.VectorTranslate(path, GEOJSON, format="PDF")
        before = extent.from_file(path, **OPTIONS)
        assert "envelope" in before
        assert extent.from_file(path, pdf=mode, **OPTIONS) == before


@needs_extra
class TestBody:
    def test_places_of_the_main_text_only(self, grobid):
        result = extent.from_file(REPORT, pdf="body", **OPTIONS)
        assert "Brazil" in place_names(result)
        assert "Switzerland" not in place_names(result)
        assert result["envelope"] == pytest.approx([-53.2, -10.3333, -53.2, -10.3333])
        assert_offsets(result)

    def test_request(self, grobid):
        extent.from_file(REPORT, pdf="body", grobid_url="http://g.test/", **OPTIONS)
        check, request = grobid.requests
        assert check.url == "http://g.test/api/isalive"
        assert request.url == "http://g.test/api/processFulltextDocument"
        assert request.sent_with["timeout"]
        with open(REPORT, "rb") as f:
            assert f.read() in request.body
        assert b"field_report" not in request.body
        for name in (b"consolidateHeader", b"consolidateCitations"):
            # GROBID must not look the article up at a third party
            assert re.search(rb'name="' + name + rb'"\r\n\r\n0\r\n', request.body)

    def test_one_check_per_run_and_one_request_per_pdf(self, tmp_path, grobid):
        (tmp_path / "sub").mkdir()
        for name in ("a.pdf", "b.pdf", "sub/c.pdf"):
            shutil.copy(REPORT, tmp_path / name)
        extent.from_directory(str(tmp_path), pdf="body", **OPTIONS)
        assert len(grobid.urls("isalive")) == 1
        assert len(grobid.urls("processFulltextDocument")) == 3

    def test_waits_for_a_busy_server(self, grobid):
        grobid.answers = [(503, "busy"), (503, "busy"), *grobid.answers]
        result = extent.from_file(REPORT, pdf="body", **OPTIONS)
        assert "envelope" in result
        assert len(grobid.urls("processFulltextDocument")) == 3

    @pytest.mark.parametrize(
        "answer,reason",
        [
            ((500, "[NO_BLOCKS] PDF parsing resulted in empty content"), "text layer"),
            ((500, "[BAD_INPUT_DATA] PDF to XML conversion failed"), "BAD_INPUT_DATA"),
            ((503, "busy"), "503"),
            ((204, ""), "no text"),
            ((200, "not XML"), ""),
            (requests.ConnectionError("refused"), "connection failed"),
            (requests.Timeout("too slow"), "timed out"),
        ],
    )
    def test_unreadable(self, tmp_path, grobid, caplog, answer, reason):
        grobid.answers = [answer]
        shutil.copy(REPORT, tmp_path)
        shutil.copy(GEOJSON, tmp_path)
        result = extent.from_directory(
            str(tmp_path), details=True, pdf="body", **OPTIONS
        )
        assert result["envelope"] == extent.from_file(GEOJSON, **OPTIONS)["envelope"]
        assert "envelope" not in result["details"]["field_report.pdf"]
        messages = [m for m in warnings_of(caplog) if "field_report.pdf" in m]
        assert len(messages) == 1
        assert reason in messages[0]


@needs_extra
class TestRemote:
    REFERENCE = "fake://record/1"

    @pytest.fixture
    def downloads(self, monkeypatch):
        """A repository with a PDF, a text file and a data file."""
        files = {
            "report.pdf": REPORT,
            "data.geojson": GEOJSON,
            "notes.txt": "tests/testdata/text/cities.txt",
            "photo.jpg": GEOJSON,
        }
        downloaded = []

        class FakeProvider(DoiProvider):
            name = "Fake"

            def validate_provider(self, reference):
                return reference == TestRemote.REFERENCE

            def download(self, folder, *args, **kwargs):
                file_list = [{"name": n, "size": 1} for n in files]
                for info in self._filter_geospatial_files(
                    file_list,
                    skip_non_geospatial=kwargs["download_skip_nogeo"],
                    additional_extensions=kwargs["download_skip_nogeo_exts"],
                ):
                    downloaded.append(info["name"])
                    shutil.copy(files[info["name"]], os.path.join(folder, info["name"]))
                return folder

        monkeypatch.setattr(extent, "_get_content_providers", lambda: [FakeProvider])
        return downloaded

    @pytest.mark.parametrize("keep_files", [False, True])
    @pytest.mark.parametrize("metadata_first", [False, True])
    def test_pdf_is_merged(self, downloads, metadata_first, keep_files):
        result = extent.from_remote(
            self.REFERENCE,
            details=True,
            pdf="full",
            metadata_first=metadata_first,
            keep_files=keep_files,
            **OPTIONS,
        )
        assert place_names(result["details"]["report.pdf"]) == {"Brandenburg", "Berlin"}
        assert result["envelope"][2] == pytest.approx(13.405)
        # Text files stay unread, as without the option
        assert result["details"]["notes.txt"]["geoextent_handler"] == "handle_csv"

    def test_off(self, downloads):
        result = extent.from_remote(self.REFERENCE, details=True, **OPTIONS)
        data = extent.from_file(GEOJSON, **OPTIONS)
        assert result["envelope"] == pytest.approx(data["envelope"])

    @pytest.mark.parametrize("extensions", [None, {".xyz"}])
    def test_skip_nogeo_keeps_pdfs(self, downloads, extensions):
        options = dict(
            download_skip_nogeo=True, download_skip_nogeo_exts=extensions, **OPTIONS
        )
        extent.from_remote(self.REFERENCE, pdf="full", **options)
        assert set(downloads) == {"report.pdf", "data.geojson", "notes.txt"}
        assert extensions in (None, {".xyz"})  # the caller's set is not changed
        downloads.clear()
        extent.from_remote(self.REFERENCE, **options)
        assert set(downloads) == {"data.geojson", "notes.txt"}

    def test_text_options(self, downloads):
        result = extent.from_remote(
            self.REFERENCE,
            details=True,
            pdf="full",
            include_source_text=False,
            ner_gazetteer="photon",
            **OPTIONS,
        )
        entry = result["details"]["report.pdf"]
        assert entry["ner_gazetteer"] == "photon"
        assert "source_text" not in entry


@needs_extra
class TestCli:
    @staticmethod
    def features(result):
        assert result.success, result.stderr
        return json.loads(result.stdout)["features"]

    def run(self, script_runner, *args):
        return script_runner.run(
            ["geoextent", "-b", "--quiet", "--no-auto-download", "--legacy", *args]
        )

    def test_full(self, script_runner):
        features = self.features(self.run(script_runner, "--pdf", "full", REPORT))
        names = place_names(features[0]["properties"])
        assert names == {"Brandenburg", "Berlin"}

    def test_off_by_default(self, script_runner):
        assert "Brandenburg" not in self.run(script_runner, REPORT).stdout

    @pytest.mark.parametrize("more", [[], [GEOJSON]])
    def test_without_text_method(self, script_runner, more):
        result = self.run(
            script_runner,
            *["--details", "--text-method", "none", "--pdf", "full"],
            *["--ner-gazetteer", "photon", REPORT, *more],
        )
        assert result.success, result.stderr
        assert '"photon"' in result.stdout

    @pytest.mark.parametrize("more", [[], [GEOJSON]])
    def test_body(self, script_runner, grobid, more):
        result = self.run(
            script_runner,
            *["--details", "--pdf", "body", "--grobid-url", "http://g.test"],
            *[REPORT, *more],
        )
        assert result.success, result.stderr
        assert "Brazil" in result.stdout
        assert all(r.url.startswith("http://g.test/api/") for r in grobid.requests)

    @pytest.mark.parametrize("more", [[], [GEOJSON]])
    def test_no_server_is_an_error_for_the_run(self, script_runner, grobid, more):
        grobid.alive = requests.ConnectionError("refused")
        result = self.run(script_runner, "--pdf", "body", REPORT, *more)
        assert result.returncode == 2
        assert "docker run" in result.stderr
        assert result.stdout == ""

    def test_no_server_needed_without_files(self, script_runner, grobid):
        grobid.alive = requests.ConnectionError("refused")
        result = self.run(script_runner, "--pdf", "body", "--text", "In Berlin.")
        assert "Berlin" in json.dumps(self.features(result))

    def test_annotate(self, script_runner):
        result = self.run(
            script_runner,
            *["--text-method", "none", "--pdf", "full", "--annotate", "brackets"],
            REPORT,
        )
        assert "[[Berlin|place]]" in result.stdout

    def test_quiet_silences_pdfminer(self, script_runner):
        assert self.run(script_runner, "--pdf", "full", REPORT).success
        assert not logging.getLogger("pdfminer").isEnabledFor(logging.ERROR)

    @pytest.mark.parametrize("more", [[], [GEOJSON]])
    def test_reaches_from_remote(self, monkeypatch, more):
        from geoextent import __main__ as cli

        calls = []

        def fake_from_remote(**kwargs):
            calls.append(kwargs)
            return {"format": "remote", "envelope": [1, 2, 3, 4]}

        monkeypatch.setattr(cli.extent, "from_remote", fake_from_remote)
        argv = ["geoextent", "-b", "--pdf", "full", "--ner-ambiguity", "top"]
        url = "https://zenodo.org/records/4593540"
        monkeypatch.setattr("sys.argv", [*argv, url, *more])
        cli.main()
        assert calls[0]["pdf"] == "full"
        assert calls[0]["ner_ambiguity"] == "top"
        assert "text_method" not in calls[0]


def test_listed_in_features():
    from geoextent.lib.features import get_supported_features

    text = next(
        f
        for f in get_supported_features()["file_formats"]
        if f["handler"] == "handle_text"
    )
    assert "--pdf" in text["notes"]
    assert "geoextent[pdf]" in text["notes"] and "GROBID" in text["notes"]
