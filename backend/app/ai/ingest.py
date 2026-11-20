"""Document ingestion: PDF pages / TXT lines, quote location, evenly spread sampling."""
import os
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, field

from pypdf import PdfReader

from .models import QuizGenerationError

# Typographic variants a model (or a PDF) may swap; mapped before comparing quotes.
_TRANS = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
    "­": None,  # soft hyphen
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


def load(file_path: str, source_type: str) -> Doc:
    if source_type == "pdf":
        return _load_pdf(file_path)
    if source_type == "txt":
        return _load_txt(file_path)
    raise QuizGenerationError("corrupt", f"Unsupported file type: {source_type}.")


def _load_pdf(path: str) -> Doc:
    max_pages = int(os.environ.get("MAX_PDF_PAGES", "300"))
    try:
        reader = PdfReader(path)
        if reader.is_encrypted:
            # Owner-password-only PDFs open with an empty user password; anything else is locked.
            try:
                ok = reader.decrypt("")
            except Exception:
                ok = 0
            if not ok:
                raise QuizGenerationError("encrypted", "This PDF is password-protected. Upload an unlocked copy.")
        n = len(reader.pages)
        if n == 0:
            raise QuizGenerationError("empty", "This PDF has no pages.")
        if n > max_pages:
            raise QuizGenerationError("too_many_pages", f"This PDF has {n} pages; the limit is {max_pages}.")
        units = [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    except QuizGenerationError:
        raise
    except Exception:
        raise QuizGenerationError("corrupt", "This PDF could not be read. It may be damaged.")
    doc = Doc("pdf", units)
    if not doc.text:
        raise QuizGenerationError("scanned", "This PDF has no text layer (it looks scanned). Upload a PDF with selectable text.")
    return doc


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
