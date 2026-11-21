"""Document ingestion: PDF pages / TXT lines, quote location, evenly spread sampling."""
import os
import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, field

import math

from pypdf import PdfReader
from pypdf.errors import DependencyError, FileNotDecryptedError
from pypdf.generic import ContentStream

from .models import QuizGenerationError

# Typographic variants a model (or a PDF) may swap; mapped before comparing quotes.
_TRANS = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
    "­": None,  # soft hyphen
    # zero-width and invisible characters: they can hide words from filters and break quote matching
    "\u200b": None, "\u200c": None, "\u200d": None, "\u2060": None, "\ufeff": None, "\u180e": None,
})


def norm(s: str) -> str:
    """NFKC, unify quotes/dashes, collapse all whitespace to single spaces."""
    return " ".join(unicodedata.normalize("NFKC", s).translate(_TRANS).split())


@dataclass
class Doc:
    source_type: str              # "pdf" | "txt"
    units: list[tuple[int, str]]  # (page number | line number, raw text)
    text: str = field(init=False)  # normalized full text
    _starts: list[int] = field(init=False, repr=False)
    _nums: list[int] = field(init=False, repr=False)
    parts: list[str] = field(init=False, repr=False)  # normalized non-empty units, parallel to _nums

    def __post_init__(self):
        parts, self._starts, self._nums, pos = [], [], [], 0
        for num, raw in self.units:
            p = norm(raw)
            if not p:
                continue
            parts.append(p)
            self._starts.append(pos)
            self._nums.append(num)
            pos += len(p) + 1
        self.text = " ".join(parts)
        self.parts = parts

    def locate(self, quote: str) -> tuple[str, dict] | None:
        """Find quote (whitespace-normalized) in the document. Returns (document's own text, location)."""
        q = norm(quote)
        if not q:
            return None
        i = self.text.find(q)
        if i < 0:
            return None
        a = self._nums[bisect_right(self._starts, i) - 1]
        b = self._nums[bisect_right(self._starts, i + len(q) - 1) - 1]
        if self.source_type == "pdf":
            return q, {"type": "page", "page": a}
        return q, {"type": "lines", "start": a, "end": b}


def require_enough_text(doc: Doc) -> None:
    """Refuse a document too thin for a quiz before paying for an AI call: fewer than MIN_DOC_CHARS
    characters, or fewer than MIN_DOC_WORDS different words (catches one line pasted many times)."""
    min_chars = int(os.environ.get("MIN_DOC_CHARS", "300"))
    min_words = int(os.environ.get("MIN_DOC_WORDS", "50"))
    if len(doc.text) < min_chars or len(set(re.findall(r"\w+", doc.text.lower()))) < min_words:
        raise QuizGenerationError("too_short", "This document has too little text for a quiz.")


def load(file_path: str, source_type: str) -> Doc:
    if source_type == "pdf":
        return _load_pdf(file_path)
    if source_type == "txt":
        return _load_txt(file_path)
    raise QuizGenerationError("corrupt", f"Unsupported file type: {source_type}.")


def _load_pdf(path: str) -> Doc:
    max_pages = int(os.environ.get("MAX_PDF_PAGES", "2000"))
    try:
        reader = PdfReader(path)
        if reader.is_encrypted:
            # Owner-password-only PDFs open with an empty user password; anything else is locked.
            try:
                ok = reader.decrypt("")
            except (DependencyError, FileNotDecryptedError, NotImplementedError):
                ok = 0
            if not ok:
                raise QuizGenerationError("encrypted", "This PDF is password-protected. Upload an unlocked copy.")
        n = len(reader.pages)
        if n == 0:
            raise QuizGenerationError("empty", "This PDF has no pages.")
        if n > max_pages:
            raise QuizGenerationError("too_many_pages", f"This PDF has {n} pages; the limit is {max_pages}.")
        units = [(i + 1, _page_text(page)) for i, page in enumerate(reader.pages)]
    except QuizGenerationError:
        raise
    except (DependencyError, FileNotDecryptedError):
        raise QuizGenerationError("encrypted", "This PDF is password-protected. Upload an unlocked copy.")
    except Exception:
        raise QuizGenerationError("corrupt", "This PDF could not be read. It may be damaged.")
    doc = Doc("pdf", units)
    if not doc.text:
        raise QuizGenerationError("scanned", "This PDF has no text layer (it looks scanned). Upload a PDF with selectable text.")
    return doc


_SHOW = {b"Tj", b"TJ", b"'", b'"'}
_MIN_PT = 2.0


def _mult(m, n):
    return [m[0] * n[0] + m[1] * n[2], m[0] * n[1] + m[1] * n[3],
            m[2] * n[0] + m[3] * n[2], m[2] * n[1] + m[3] * n[3],
            m[4] * n[0] + m[5] * n[2] + n[4], m[4] * n[1] + m[5] * n[3] + n[5]]


_DEVICE = {"/DeviceGray": 1, "/DeviceRGB": 3, "/DeviceCMYK": 4}


def _white(op: bytes, vals: list, space: str = "/DeviceGray") -> bool:
    """White fill. sc/scn values only mean a colour in a Device colour space: in a named space (a spot colour,
    ICC profile, pattern) "1" is usually full ink, not white, so those never count as hidden."""
    if op in (b"sc", b"scn"):
        n = _DEVICE.get(space)
        if n is None or len(vals) != n:
            return False
        op = {1: b"g", 3: b"rg", 4: b"k"}[n]
    if op == b"g" and len(vals) == 1:
        return vals[0] >= 0.99
    if op == b"rg" and len(vals) == 3:
        return min(vals) >= 0.99
    if op == b"k" and len(vals) == 4:
        return max(vals) <= 0.01
    return False


def _page_text(page) -> str:
    """extract_text(), but without invisible text (render mode 3/7, < ~2pt, white fill), which
    documents use to smuggle content the reader never sees. Pages with no hidden text use the
    plain extraction unchanged. Known limits: "white" means a white fill, not "the same colour as the
    background", and text inside form XObjects is not filtered."""
    contents = page.get_contents()
    if contents is None:
        return page.extract_text() or ""
    cs = ContentStream(contents, page.pdf)
    ops, dropped = [], False
    gs = {"tr": 0, "white": False, "cm": [1, 0, 0, 1, 0, 0], "cs": "/DeviceGray"}
    stack, tf, tm = [], 12.0, [1, 0, 0, 1, 0, 0]
    for operands, op in cs.operations:
        try:
            nums = [float(x) for x in operands if isinstance(x, (int, float))]
        except (TypeError, ValueError):
            nums = []
        if op == b"q":
            stack.append(dict(gs))
        elif op == b"Q" and stack:
            gs = stack.pop()
        elif op == b"cm" and len(nums) == 6:
            gs["cm"] = _mult(nums, gs["cm"])
        elif op == b"Tr" and nums:
            gs["tr"] = int(nums[0])
        elif op == b"cs" and operands:
            gs["cs"] = str(operands[0])  # fill colour space for later sc/scn
        elif op in (b"g", b"rg", b"k", b"sc", b"scn") and (nums or op in (b"sc", b"scn")):
            gs["white"] = _white(op, nums, gs["cs"])
        elif op == b"Tf" and len(operands) >= 2:
            try:
                tf = float(operands[1])
            except (TypeError, ValueError):
                pass
        elif op == b"BT":
            tm = [1, 0, 0, 1, 0, 0]
        elif op == b"Tm" and len(nums) == 6:
            tm = nums
        elif op in _SHOW:
            m = _mult(tm, gs["cm"])
            size = abs(tf) * math.hypot(m[2], m[3])
            if gs["tr"] in (3, 7) or gs["white"] or size < _MIN_PT:
                dropped = True
                continue
        ops.append((operands, op))
    if not dropped:
        return page.extract_text() or ""
    cs.operations = ops
    page.replace_contents(cs)
    return page.extract_text() or ""


def _load_txt(path: str) -> Doc:
    with open(path, "rb") as f:
        data = f.read()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode(os.environ.get("TEXT_FALLBACK_ENCODING", "cp1252"))
        except (UnicodeDecodeError, LookupError):
            raise QuizGenerationError("corrupt", "This text file is not valid UTF-8 or the fallback encoding.")
    if "\x00" in text:
        raise QuizGenerationError("corrupt", "This file looks binary, not text.")
    doc = Doc("txt", [(i + 1, line) for i, line in enumerate(text.splitlines())])
    if not doc.text:
        raise QuizGenerationError("empty", "This file has no text.")
    return doc


def sample_text(doc: Doc, budget: int | None = None, chunk: int = 2500) -> str:
    """Raw document text to send to the model, bounded by `budget` chars no matter the length.
    Units are grouped into ~chunk-sized blocks; if they don't all fit, blocks are picked evenly
    from start to end of the document."""
    budget = budget or int(os.environ.get("AI_MAX_DOC_CHARS", "40000"))
    blocks, cur, size = [], [], 0
    for _, raw in doc.units:
        raw = raw.strip()[:chunk]
        if not raw:
            continue
        if cur and size + len(raw) > chunk:
            blocks.append("\n".join(cur))
            cur, size = [], 0
        cur.append(raw)
        size += len(raw) + 1
    if cur:
        blocks.append("\n".join(cur))
    if sum(len(b) + 2 for b in blocks) <= budget:
        return "\n\n".join(blocks)
    n = max(1, budget // (chunk + 10))
    if n == 1:
        picks = [len(blocks) // 2]
    else:
        picks = sorted({round(i * (len(blocks) - 1) / (n - 1)) for i in range(n)})
    return "\n\n[...]\n\n".join(blocks[i] for i in picks)
