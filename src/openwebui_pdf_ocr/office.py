"""Local extraction helpers for HTML, plain text and zip-based office files."""

from __future__ import annotations

import io
import re
import zipfile
import zlib
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

MAX_OFFICE_ENTRY_BYTES = 20 * 1024 * 1024
MAX_OFFICE_TOTAL_BYTES = 64 * 1024 * 1024


class _HTMLText(HTMLParser):
    BLOCK = {
        "p",
        "div",
        "br",
        "li",
        "tr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "table",
        "thead",
        "tbody",
        "section",
        "article",
        "blockquote",
        "pre",
    }

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        elif tag in self.BLOCK and not self.skip:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK and not self.skip:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)

    def text(self) -> str:
        value = "".join(self.parts)
        value = re.sub(r"[ \t]+\n", "\n", value)
        value = re.sub(r"\n{3,}", "\n\n", value)
        return value.strip()


def strip_html(text: str) -> str:
    parser = _HTMLText()
    parser.feed(text)
    parser.close()
    return parser.text()


def decode_text(data: bytes) -> str:
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            return data.decode(encoding)
        except Exception:
            pass
    return data.decode("utf-8", "replace")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _numeric_suffix(name: str) -> int:
    match = re.search(r"(\d+)\.xml$", name)
    return int(match.group(1)) if match else 0


class _ZipBudget:
    """Caps decompressed Office/EPUB data to bound memory and CPU use."""

    def __init__(self) -> None:
        self.remaining = MAX_OFFICE_TOTAL_BYTES

    def read(self, archive: zipfile.ZipFile, name: str) -> bytes:
        info = archive.getinfo(name)
        limit = min(MAX_OFFICE_ENTRY_BYTES, self.remaining)
        if info.file_size > limit:
            raise ValueError(f"Office entry too large: {name}")
        with archive.open(info) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError(f"Office entry too large: {name}")
        self.remaining -= len(data)
        return data


def extract_office_text(data: bytes, ext: str) -> str:
    try:
        return _extract_office_text(data, ext)
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        ET.ParseError,
        KeyError,
        RuntimeError,
        OSError,
        zlib.error,
        UnicodeError,
    ) as exc:
        raise ValueError(f"Invalid or corrupt Office document: {exc}") from exc


def _extract_office_text(data: bytes, ext: str) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        budget = _ZipBudget()

        if ext == "docx":
            parts = []
            for name in names:
                if name != "word/document.xml":
                    continue
                root = ET.fromstring(budget.read(archive, name))
                for para in root.iter():
                    if _local(para.tag) != "p":
                        continue
                    texts = [t.text or "" for t in para.iter() if _local(t.tag) == "t"]
                    if texts:
                        parts.append("".join(texts))
            return "\n".join(parts).strip()

        if ext == "pptx":
            slides = sorted(
                (n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                key=_numeric_suffix,
            )
            parts = []
            for name in slides:
                root = ET.fromstring(budget.read(archive, name))
                texts = [t.text or "" for t in root.iter() if _local(t.tag) == "t"]
                slide_text = "\n".join(x for x in texts if x.strip())
                if slide_text:
                    parts.append(slide_text)
            return "\n\n".join(parts).strip()

        if ext == "xlsx":
            shared = []
            if "xl/sharedStrings.xml" in names:
                root = ET.fromstring(budget.read(archive, "xl/sharedStrings.xml"))
                for si in root.iter():
                    if _local(si.tag) != "si":
                        continue
                    shared.append("".join(t.text or "" for t in si.iter() if _local(t.tag) == "t"))
            sheets = sorted(
                (n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                key=_numeric_suffix,
            )
            parts = []
            for name in sheets:
                root = ET.fromstring(budget.read(archive, name))
                rows_out = []
                for row in root.iter():
                    if _local(row.tag) != "row":
                        continue
                    values = []
                    for cell in row:
                        if _local(cell.tag) != "c":
                            continue
                        cell_type = cell.attrib.get("t", "")
                        text = ""
                        if cell_type == "inlineStr":
                            text = "".join(
                                t.text or "" for t in cell.iter() if _local(t.tag) == "t"
                            )
                        else:
                            value = next((x for x in cell if _local(x.tag) == "v"), None)
                            raw = value.text if value is not None else ""
                            if cell_type == "s":
                                try:
                                    text = shared[int(raw)]
                                except Exception:
                                    text = raw or ""
                            else:
                                text = raw or ""
                        if text:
                            values.append(text)
                    if values:
                        rows_out.append("\t".join(values))
                if rows_out:
                    parts.append("\n".join(rows_out))
            return "\n\n".join(parts).strip()

        if ext == "odt":
            if "content.xml" in names:
                root = ET.fromstring(budget.read(archive, "content.xml"))
                parts = []
                for element in root.iter():
                    if _local(element.tag) in ("p", "h"):
                        text = "".join(element.itertext()).strip()
                        if text:
                            parts.append(text)
                return "\n".join(parts).strip()
            return ""

        if ext == "epub":
            docs = sorted(
                n
                for n in names
                if n.lower().endswith((".xhtml", ".html", ".htm"))
                and not n.lower().startswith("__macosx")
            )
            parts = []
            for name in docs:
                try:
                    html = budget.read(archive, name).decode("utf-8", "replace")
                    text = strip_html(html)
                    if text:
                        parts.append(text)
                except ValueError:
                    raise
                except Exception:
                    continue
            return "\n\n".join(parts).strip()

    return ""
