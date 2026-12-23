"""Small PDFs for the tests of the PDF text source (issue #111)."""

LINE_HEIGHT = 14


def make_pdf(path, pages, password_needed=False, ascii_only=False):
    """Write a PDF with one list of text lines per page.

    An empty string leaves a gap, which starts a new paragraph. The character
    ``\\x01`` is drawn as the ligature "fi". A page without lines has no text,
    like a scan. Most PDFs start with a comment of bytes that are no text;
    ``ascii_only`` leaves it out.
    """
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None]
    font = len(objects) + 1
    objects.append(
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding "
        "<< /Type /Encoding /BaseEncoding /WinAnsiEncoding "
        "/Differences [1 /fi] >> >>"
    )
    kids = []
    for lines in pages:
        text = "".join(f"({line}) Tj T*\n" if line else "T* T*\n" for line in lines)
        stream = f"BT /F1 11 Tf {LINE_HEIGHT} TL 72 720 Td\n{text}ET"
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font} 0 R >> >> "
            f"/Contents {len(objects)} 0 R >>"
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"

    trailer = "/Root 1 0 R"
    if password_needed:
        # Hashes that no password matches, so that every reader asks for one
        zeros = "00" * 32
        objects.append(
            f"<< /Filter /Standard /V 1 /R 2 /P -4 /O <{zeros}> /U <{zeros}> >>"
        )
        trailer += f" /Encrypt {len(objects)} 0 R /ID [<{zeros}> <{zeros}>]"

    out = "%PDF-1.4\n" + ("" if ascii_only else "%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} {trailer} >>\n"
    out += f"startxref\n{xref}\n%%EOF\n"
    with open(path, "wb") as f:
        f.write(out.encode("latin-1"))
    return str(path)
