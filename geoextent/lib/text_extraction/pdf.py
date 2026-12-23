"""Text of PDF files for the text handler (issue #111).

``--pdf full`` reads the whole text with pdfminer.six. ``--pdf body`` lets a
GROBID server recognise the parts of an article and keeps its title, abstract
and main text. By default (``none``) PDFs are not read as text.
"""

import importlib.util
import logging
import os
import re
import time
import unicodedata
import xml.etree.ElementTree as ET

import requests

from ..content_providers.providers import as_service_unavailable, create_session
from ..exceptions import ServiceUnavailableError

logger = logging.getLogger("geoextent")

PDF_MODES = ("none", "full", "body")

DEFAULT_GROBID_URL = "http://localhost:8070"

# Seconds to wait for the connection and for the answer of GROBID, which itself
# stops working on a PDF after two minutes by default
GROBID_TIMEOUT = (10, 180)

# Seconds to wait before asking again when all of GROBID's workers are busy
GROBID_BUSY_WAITS = (2, 5, 10, 20)

# spaCy refuses longer texts (``nlp.max_length``)
MAX_TEXT_LENGTH = 1_000_000

_NO_TEXT = "it has no text layer, probably it is a scan"

_LIGATURES = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\ufb05": "st",
        "\ufb06": "st",
    }
)

_TEI = "{http://www.tei-c.org/ns/1.0}"
# Headings, paragraphs, list items and captions
_TEI_BLOCKS = {_TEI + name for name in ("head", "p", "item", "figDesc")}
_TEI_SKIPPED = {_TEI + name for name in ("note", "table", "formula")}


def _is_installed(package):
    return importlib.util.find_spec(package) is not None


def _grobid_url(url):
    url = url or os.environ.get("GROBID_URL") or DEFAULT_GROBID_URL
    return url.rstrip("/")


def prepare(pdf, grobid_url=None, check=True):
    """Return the PDF mode, or None if PDFs are not read as text.

    Args:
        pdf: one of ``PDF_MODES`` or None
        grobid_url: address of the GROBID server
        check: also check that everything the mode needs is available; done
            once at the start of an extraction

    Raises:
        ValueError: If the mode is unknown
        ImportError: If the extra ``pdf`` is not installed
        ServiceUnavailableError: If the GROBID server does not answer
    """
    if pdf not in (None, *PDF_MODES):
        raise ValueError(
            f"Unsupported PDF mode: {pdf!r}, choose one of {', '.join(PDF_MODES)}"
        )
    if pdf in (None, "none"):
        return None
    if check:
        needed = ("spacy", "pdfminer") if pdf == "full" else ("spacy",)
        missing = [package for package in needed if not _is_installed(package)]
        if missing:
            raise ImportError(
                f"Reading PDFs as text (pdf {pdf!r}) needs packages that are not "
                f"installed: {', '.join(missing)}. "
                "Install them with: pip install 'geoextent[pdf]'"
            )
        if pdf == "body":
            _check_grobid(_grobid_url(grobid_url))
    return pdf


def _check_grobid(url):
    """Raise ServiceUnavailableError unless a GROBID server answers at ``url``."""
    error = None
    status = None
    try:
        response = create_session().get(f"{url}/api/isalive", timeout=GROBID_TIMEOUT)
        status = response.status_code
        if status == 200 and response.text.strip() == "true":
            return
        reason = f"unexpected answer, HTTP {status}"
    except requests.RequestException as e:
        error = e
        outage = as_service_unavailable(e, url, "GROBID")
        reason = outage.reason if outage else str(e)
    raise ServiceUnavailableError(
        url,
        "GROBID",
        reason,
        status,
        message=(
            f"Reading the main text of PDFs needs a GROBID server, but there is "
            f"none at {url} ({reason}). Start one with: docker run --rm --init "
            "-p 127.0.0.1:8070:8070 grobid/grobid:0.9.1-crf, or give the address "
            "of a running server with --grobid-url (API: grobid_url) or the "
            "environment variable GROBID_URL"
        ),
    ) from error


def read_text(filepath, pdf, grobid_url=None):
    """Return the text of a PDF, or "" with a warning if it cannot be read."""
    try:
        if pdf == "body":
            text = _grobid_text(filepath, _grobid_url(grobid_url))
        else:
            text = _pdfminer_text(filepath)
        if len(text) > MAX_TEXT_LENGTH:
            raise ValueError(
                f"its text has {len(text):,} characters, more than the "
                f"{MAX_TEXT_LENGTH:,} that can be searched for places and dates"
            )
    except Exception as e:  # pdfminer raises many types for broken files
        logger.warning(
            "Could not read the text of %s: %s", filepath, str(e) or type(e).__name__
        )
        return ""
    return text


def _pdfminer_text(filepath):
    """Return the whole text of a PDF."""
    from pdfminer.high_level import extract_text
    from pdfminer.pdfdocument import PDFPasswordIncorrect

    try:
        text = _clean(extract_text(filepath))
    except PDFPasswordIncorrect as e:
        raise ValueError("it needs a password") from e
    if not text:
        raise ValueError(_NO_TEXT)
    return text


def _clean(text):
    """Turn the lines of a PDF into paragraphs of running text."""
    text = unicodedata.normalize("NFC", text.translate(_LIGATURES))
    text = re.sub(r"[ \t]+\n", "\n", text.replace("\f", "\n\n"))
    text = re.sub("\u00ad\n?", "", text)  # soft hyphens
    # A split word loses its hyphen, "Nordrhein-Westfalen" and "2010-2015" do not
    text = re.sub(
        r"(?<=(\w))([-\u2010])\n(?=(\w))",
        lambda m: "" if m[1].isalpha() and m[3].islower() else m[2],
        text,
    )
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", text)
    return re.sub(r"\n{2,}", "\n\n", text).strip()


def _grobid_text(filepath, url):
    """Return title, abstract and main text of a PDF, recognised by GROBID."""
    with open(filepath, "rb") as f:
        # The name of the file is not the server's business
        files = {"input": ("document.pdf", f.read(), "application/pdf")}
    # No look-up of the article and its references at other services
    options = {"consolidateHeader": "0", "consolidateCitations": "0"}
    session = create_session()
    for wait in (*GROBID_BUSY_WAITS, None):
        try:
            response = session.post(
                f"{url}/api/processFulltextDocument",
                files=files,
                data=options,
                timeout=GROBID_TIMEOUT,
            )
        except requests.RequestException as e:
            raise as_service_unavailable(e, url, "GROBID") or e
        if response.status_code != 503 or wait is None:
            break
        logger.info("GROBID is busy, asking again in %s seconds", wait)
        time.sleep(wait)

    if "[NO_BLOCKS]" in response.text[:200]:
        raise ValueError(_NO_TEXT)
    if response.status_code not in (200, 204):
        raise ValueError(
            f"GROBID answered HTTP {response.status_code}: {response.text[:200]}"
        )
    text = _tei_text(response.content) if response.content else ""
    if not text:
        raise ValueError("GROBID found no text")
    return text


class _NoDoctypeBuilder(ET.TreeBuilder):
    """Refuses document types, and so all entities: GROBID does not send any."""

    def doctype(self, name, pubid, system):
        raise ValueError("the answer of GROBID has a document type")


def _tei_text(tei):
    """Return title, abstract and main text of a TEI document as paragraphs."""
    root = ET.fromstring(tei, parser=ET.XMLParser(target=_NoDoctypeBuilder()))
    header = f"{_TEI}teiHeader"
    elements = [
        *root.findall(f"{header}/{_TEI}fileDesc/{_TEI}titleStmt/{_TEI}title"),
        *_tei_blocks(root.find(f"{header}/{_TEI}profileDesc/{_TEI}abstract")),
        *_tei_blocks(root.find(f"{_TEI}text/{_TEI}body")),
    ]
    texts = (" ".join("".join(_tei_content(e)).split()) for e in elements)
    return unicodedata.normalize("NFC", "\n\n".join(t for t in texts if t))


def _tei_blocks(element):
    """Yield the headings, paragraphs and captions within ``element``."""
    for child in element if element is not None else ():
        if child.tag in _TEI_BLOCKS:
            yield child
        elif child.tag not in _TEI_SKIPPED:
            yield from _tei_blocks(child)


def _tei_content(element):
    """Yield the text of a block without the notes and formulas in it."""
    yield element.text or ""
    for child in element:
        if child.tag not in _TEI_SKIPPED:
            yield from _tei_content(child)
        yield child.tail or ""
