import io

import pytest
from pypdf import PdfReader, PdfWriter

from app.ai import QuizGenerationError, ingest
from .conftest import SENTENCES, make_pdf


def test_pdf_page_location(write):
    pages = ["\n".join(SENTENCES[0:3]), "\n".join(SENTENCES[3:6]), "\n".join(SENTENCES[6:10])]
    doc = ingest.load(write("a.pdf", make_pdf(pages)), "pdf")
    quote, loc = doc.locate(SENTENCES[4])
    assert loc == {"type": "page", "page": 2}
    assert quote == SENTENCES[4]
    # whitespace differences don't matter; a quote spanning pages starts on its first page
    assert doc.locate("  The plasma   membrane\ncontrols which")[1] == {"type": "page", "page": 2}
    assert doc.locate(SENTENCES[5] + " " + SENTENCES[6])[1] == {"type": "page", "page": 2}
    assert doc.locate("This sentence is not in the document at all.") is None


def test_txt_line_location(write):
    text = "Title\n\n" + "\n".join(SENTENCES) + "\n"
    doc = ingest.load(write("a.txt", text), "txt")
    assert doc.locate(SENTENCES[0])[1] == {"type": "lines", "start": 3, "end": 3}
    assert doc.locate(SENTENCES[2] + "\n" + SENTENCES[3])[1] == {"type": "lines", "start": 5, "end": 6}
    # curly quotes / dashes in the quote still match straight ones in the doc
    doc2 = ingest.load(write("b.txt", "x\nHe said \"it's fine\" - twice.\n"), "txt")
    assert doc2.locate("He said “it’s fine” – twice.")[1] == {"type": "lines", "start": 2, "end": 2}


def test_txt_fallback_encoding(write):
    doc = ingest.load(write("c.txt", "Caf\xe9 au lait is a coffee drink.".encode("cp1252")), "txt")
    assert "Café" in doc.text


@pytest.mark.parametrize("data,code", [
    (b"", "empty"),
    (b"   \n\t\n", "empty"),
    (b"\x81\x8d\x8f\x90\x9d" * 10, "corrupt"),  # invalid UTF-8 and undefined in cp1252
])
def test_txt_rejections(write, data, code):
    with pytest.raises(QuizGenerationError) as e:
        ingest.load(write("bad.txt", data), "txt")
    assert e.value.failure_code == code and e.value.reason


def _encrypted_pdf() -> bytes:
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf(["Secret text here."]))))
    w.encrypt(user_password="pw", owner_password="owner", algorithm="RC4-128")
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def _blank_pdf() -> bytes:
    w = PdfWriter()
    w.add_blank_page(612, 792)
    w.add_blank_page(612, 792)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


@pytest.mark.parametrize("make,code", [
    (_blank_pdf, "scanned"),
    (_encrypted_pdf, "encrypted"),
    (lambda: b"%PDF-1.4\nthis is not really a pdf\n%%EOF", "corrupt"),
    (lambda: make_pdf(["one", "two", "three"]), "too_many_pages"),
])
def test_pdf_rejections(write, monkeypatch, make, code):
    monkeypatch.setenv("MAX_PDF_PAGES", "2")
    with pytest.raises(QuizGenerationError) as e:
        ingest.load(write("bad.pdf", make()), "pdf")
    assert e.value.failure_code == code and e.value.reason


def test_sampling_is_bounded_and_spread(write):
    lines = [f"Line {i} talks about topic number {i} in some detail here." for i in range(20000)]
    doc = ingest.load(write("big.txt", "\n".join(lines)), "txt")
    s = ingest.sample_text(doc, budget=20000)
    assert len(s) <= 20000 + 200
    assert "Line 0 " in s and "Line 19999 " in s  # start and end both sampled
    assert "Line 10000 " in s or any(f"Line {i} " in s for i in range(9500, 10500))  # middle too


def _encrypt(user_pw: str, alg: str) -> bytes:
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf(["\n".join(SENTENCES)]))))
    w.encrypt(user_password=user_pw, owner_password="owner", algorithm=alg)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


@pytest.mark.parametrize("alg", ["AES-256", "AES-128", "RC4-128"])
def test_encrypted_pdfs(write, alg):
    # owner-password-only PDFs open (empty user password); user-password ones are 'encrypted'
    assert SENTENCES[0] in ingest.load(write("o.pdf", _encrypt("", alg)), "pdf").text
    with pytest.raises(QuizGenerationError) as e:
        ingest.load(write("u.pdf", _encrypt("s3cret", alg)), "pdf")
    assert e.value.failure_code == "encrypted"


@pytest.mark.parametrize("hidden", [
    "BT /F1 10 Tf 3 Tr 40 300 Td (SECRETWORD invisible render mode.) Tj ET",
    "BT /F1 1 Tf 40 300 Td (SECRETWORD tiny font.) Tj ET",
    "BT /F1 10 Tf 40 300 Td 0.2 0 0 0.05 0 0 Tm (SECRETWORD scaled tiny.) Tj ET",
    "1 1 1 rg BT /F1 10 Tf 40 300 Td (SECRETWORD white text.) Tj ET",
    "q 1 g BT /F1 10 Tf 40 300 Td (SECRETWORD white gray.) Tj ET Q",
])
def test_pdf_hidden_text_dropped(write, hidden):
    doc = ingest.load(write("h.pdf", make_pdf(["\n".join(SENTENCES[:3])], extra=hidden)), "pdf")
    assert "SECRETWORD" not in doc.text
    assert SENTENCES[0] in doc.text and SENTENCES[2] in doc.text


def test_pdf_visible_after_restore_kept(write):
    extra = "q 1 g Q BT /F1 10 Tf 40 300 Td (VISIBLEWORD after restore.) Tj ET"
    assert "VISIBLEWORD" in ingest.load(write("v.pdf", make_pdf(["x"], extra=extra)), "pdf").text


def test_spot_colour_at_full_ink_is_not_white():
    from app.ai.ingest import _white
    assert not _white(b"scn", [1.0], "/CS0")            # a named (spot/ICC) colour: 1 = full ink
    assert _white(b"scn", [1.0], "/DeviceGray")          # Device gray 1 = white
    assert _white(b"g", [1.0]) and _white(b"rg", [1, 1, 1]) and _white(b"k", [0, 0, 0, 0])
    assert not _white(b"rg", [0, 0, 0])
