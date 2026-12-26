import io
import threading
import unittest
import zipfile
from unittest import mock

import pypdf

from openwebui_pdf_ocr import extractors as extractors_module
from openwebui_pdf_ocr import office as office_module
from openwebui_pdf_ocr.config import Settings
from openwebui_pdf_ocr.extractors import DocumentExtractor
from tests.pdf_factory import make_pdf


def make_zip(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def make_extractor(**overrides):
    settings = Settings(**overrides)
    vision = mock.Mock()
    return DocumentExtractor(settings, vision), vision


class ExtractorTests(unittest.TestCase):
    def test_text_pdf_skips_vision_ocr(self):
        extractor, vision = make_extractor()
        data = make_pdf(["This text page contains code PELICAN-123 for extraction."])
        result = extractor.extract(data, "application/pdf", "text.pdf")
        vision.ocr.assert_not_called()
        self.assertEqual(len(result), 1)
        self.assertIn("PELICAN-123", result[0]["page_content"])
        self.assertEqual(result[0]["metadata"], {"page": 0})

    def test_mixed_pdf_ocrs_only_scanned_pages_and_keeps_order(self):
        extractor, vision = make_extractor(concurrency=1)
        vision.ocr.return_value = "SCANNED-TEXT"
        data = make_pdf(
            [
                "First text page with enough characters for embedded extraction.",
                "",
                "Third text page with enough characters for embedded extraction.",
                "",
            ]
        )
        result = extractor.extract(data, "application/pdf", "mixed.pdf")
        self.assertEqual(vision.ocr.call_count, 2)
        self.assertEqual(
            [item["metadata"] for item in result],
            [{"page": 0}, {"page": 1}, {"page": 2}, {"page": 3}],
        )
        self.assertIn("First text page", result[0]["page_content"])
        self.assertEqual(result[1]["page_content"], "SCANNED-TEXT")
        self.assertIn("Third text page", result[2]["page_content"])
        self.assertEqual(result[3]["page_content"], "SCANNED-TEXT")
        for call in vision.ocr.call_args_list:
            self.assertTrue(call.args[0].startswith(b"\x89PNG"))
            self.assertEqual(call.args[1], "image/png")
            self.assertTrue(call.args[2].startswith("pdf-ocr-"))

    def test_pdf_truncates_after_max_pages(self):
        extractor, vision = make_extractor(max_pages=2)
        data = make_pdf(
            [
                "Page one has enough text to be used directly.",
                "Page two has enough text to be used directly.",
                "Page three has enough text to be used directly.",
            ]
        )
        result = extractor.extract(data, "application/pdf", "long.pdf")
        vision.ocr.assert_not_called()
        self.assertEqual(len(result), 3)
        self.assertEqual(result[2]["metadata"], {"page": 2})
        self.assertIn("truncated after 2 of 3 pages", result[2]["page_content"])

    def test_blank_ocr_falls_back_to_short_embedded_text(self):
        extractor, vision = make_extractor()
        vision.ocr.return_value = ""
        data = make_pdf(["SHORT"])
        result = extractor.extract(data, "application/pdf", "short.pdf")
        self.assertEqual(result, [{"page_content": "SHORT", "metadata": {"page": 0}}])

    def test_image_uses_vision_ocr(self):
        extractor, vision = make_extractor()
        vision.ocr.return_value = "IMAGE-CODE-999"
        result = extractor.extract(b"image-bytes", "image/png", "photo.png")
        vision.ocr.assert_called_once()
        self.assertEqual(vision.ocr.call_args.args[0], b"image-bytes")
        self.assertEqual(vision.ocr.call_args.args[1], "image/png")
        self.assertTrue(vision.ocr.call_args.args[2].startswith("img-ocr-"))
        self.assertEqual(result, {"page_content": "IMAGE-CODE-999", "metadata": {"page": 0}})

    def test_unsupported_image_type_raises_value_error(self):
        extractor, _vision = make_extractor()
        with self.assertRaisesRegex(ValueError, "Unsupported image type"):
            extractor.extract(b"<svg/>", "image/svg+xml", "diagram.svg")

    def test_text_and_html_extraction(self):
        extractor, _vision = make_extractor()
        text = extractor.extract(b"plain text code OTTER-321", "text/plain", "notes.txt")
        self.assertEqual(text, {"page_content": "plain text code OTTER-321", "metadata": {}})
        html = extractor.extract(
            b"<html><body><h1>Title</h1><p>Hello <b>world</b></p>"
            b"<script>ignored()</script></body></html>",
            "text/html",
            "page.html",
        )
        self.assertEqual(html["page_content"], "Title\n\nHello world")
        self.assertEqual(html["metadata"], {})

    def test_docx_extraction(self):
        extractor, _vision = make_extractor()
        document = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body>"
            "<w:p><w:r><w:t>Hello </w:t></w:r><w:r><w:t>World</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Second paragraph</w:t></w:r></w:p>"
            "</w:body></w:document>"
        )
        data = make_zip({"word/document.xml": document})
        result = extractor.extract(data, "", "doc.docx")
        self.assertEqual(result, {"page_content": "Hello World\nSecond paragraph", "metadata": {}})

    def test_xlsx_extraction(self):
        extractor, _vision = make_extractor()
        shared = (
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>Name</t></si><si><t>Value</t></si></sst>"
        )
        sheet = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData>"
            '<row r="1"><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row>'
            '<row r="2"><c t="inlineStr"><is><t>Answer</t></is></c><c><v>42</v></c></row>'
            "</sheetData></worksheet>"
        )
        data = make_zip({"xl/sharedStrings.xml": shared, "xl/worksheets/sheet1.xml": sheet})
        result = extractor.extract(
            data,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "sheet.xlsx",
        )
        self.assertEqual(result["page_content"], "Name\tValue\nAnswer\t42")

    def test_pptx_extraction_orders_slides(self):
        extractor, _vision = make_extractor()
        slide = (
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<a:t>{}</a:t></p:sld>"
        )
        data = make_zip(
            {
                "ppt/slides/slide2.xml": slide.format("Second"),
                "ppt/slides/slide1.xml": slide.format("First"),
            }
        )
        result = extractor.extract(
            data,
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "deck.pptx",
        )
        self.assertEqual(result["page_content"], "First\n\nSecond")

    def test_odt_and_epub_extraction(self):
        extractor, _vision = make_extractor()
        odt = make_zip(
            {
                "content.xml": (
                    '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
                    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
                    "<office:body><office:text><text:p>ODT paragraph</text:p></office:text></office:body>"
                    "</office:document-content>"
                )
            }
        )
        self.assertEqual(
            extractor.extract(odt, "application/vnd.oasis.opendocument.text", "doc.odt")[
                "page_content"
            ],
            "ODT paragraph",
        )
        epub = make_zip(
            {
                "OEBPS/chapter.xhtml": "<html><body><p>EPUB chapter</p></body></html>",
                "__MACOSX/._chapter.xhtml": "ignored",
            }
        )
        self.assertEqual(
            extractor.extract(epub, "application/epub+zip", "book.epub")["page_content"],
            "EPUB chapter",
        )

    def test_unsupported_binary_raises_value_error(self):
        extractor, _vision = make_extractor()
        with self.assertRaisesRegex(ValueError, "Unsupported binary file type"):
            extractor.extract(b"\x00\x01binary", "application/octet-stream", "blob.bin")

    def test_docx_mime_with_non_office_extension(self):
        extractor, _vision = make_extractor()
        document = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>MIME DOCX</w:t></w:r></w:p></w:body></w:document>"
        )
        data = make_zip({"word/document.xml": document})
        result = extractor.extract(
            data,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "report.bin",
        )
        self.assertEqual(result["page_content"], "MIME DOCX")

    def test_xlsx_sheets_sorted_numerically(self):
        extractor, _vision = make_extractor()

        def sheet(text):
            return (
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData><row r="1"><c t="inlineStr"><is>'
                f"<t>{text}</t></is></c></row></sheetData></worksheet>"
            )

        data = make_zip(
            {
                "xl/worksheets/sheet10.xml": sheet("TENTH"),
                "xl/worksheets/sheet2.xml": sheet("SECOND"),
            }
        )
        result = extractor.extract(
            data,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "sheets.xlsx",
        )
        self.assertEqual(result["page_content"], "SECOND\n\nTENTH")

    def test_corrupt_pdf_and_office_raise_value_error(self):
        extractor, _vision = make_extractor()
        with self.assertRaisesRegex(ValueError, "Invalid or corrupt PDF"):
            extractor.extract(b"this is not a pdf", "application/pdf", "broken.pdf")
        with self.assertRaisesRegex(ValueError, "Invalid or corrupt Office document"):
            extractor.extract(
                b"this is not a zip",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "broken.docx",
            )

    def test_password_protected_pdf_is_rejected_as_invalid(self):
        for algorithm in ("AES-128", "AES-256"):
            with self.subTest(algorithm=algorithm):
                extractor, _vision = make_extractor()
                writer = pypdf.PdfWriter(
                    clone_from=io.BytesIO(make_pdf(["Protected PDF text with enough characters."]))
                )
                writer.encrypt(
                    user_password="secret", owner_password="owner-secret", algorithm=algorithm
                )
                buffer = io.BytesIO()
                writer.write(buffer)
                with self.assertRaisesRegex(ValueError, "Invalid or corrupt PDF"):
                    extractor.extract(buffer.getvalue(), "application/pdf", "locked.pdf")

    def test_empty_password_encrypted_pdf_extracts_text_and_renders(self):
        text_data = make_pdf(
            ["Protected AES text page with enough characters for direct extraction."]
        )
        for algorithm in ("AES-128", "AES-256"):
            with self.subTest(algorithm=algorithm):
                extractor, vision = make_extractor()
                writer = pypdf.PdfWriter(clone_from=io.BytesIO(text_data))
                writer.encrypt(user_password="", owner_password="owner-secret", algorithm=algorithm)
                buffer = io.BytesIO()
                writer.write(buffer)
                result = extractor.extract(buffer.getvalue(), "application/pdf", "aes-text.pdf")
                vision.ocr.assert_not_called()
                self.assertIn("Protected AES text page", result[0]["page_content"])
                self.assertEqual(result[0]["metadata"], {"page": 0})

                extractor, vision = make_extractor()
                vision.ocr.return_value = "ENCRYPTED-SCAN"
                writer = pypdf.PdfWriter()
                writer.add_blank_page(width=300, height=180)
                writer.encrypt(user_password="", owner_password="owner-secret", algorithm=algorithm)
                buffer = io.BytesIO()
                writer.write(buffer)
                result = extractor.extract(buffer.getvalue(), "application/pdf", "aes-scan.pdf")
                vision.ocr.assert_called_once()
                self.assertEqual(
                    result, [{"page_content": "ENCRYPTED-SCAN", "metadata": {"page": 0}}]
                )

    def test_office_entry_size_limit_rejects_expanding_zip(self):
        extractor, _vision = make_extractor()
        document = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{'A' * 100}</w:t></w:r></w:p></w:body></w:document>"
        )
        data = make_zip({"word/document.xml": document})
        with mock.patch.object(office_module, "MAX_OFFICE_ENTRY_BYTES", 32):
            with self.assertRaisesRegex(ValueError, "Office entry too large"):
                extractor.extract(
                    data,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "bomb.docx",
                )
        with (
            mock.patch.object(office_module, "MAX_OFFICE_ENTRY_BYTES", 1000),
            mock.patch.object(office_module, "MAX_OFFICE_TOTAL_BYTES", 32),
        ):
            with self.assertRaisesRegex(ValueError, "Office entry too large"):
                extractor.extract(
                    data,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "bomb.docx",
                )

    def test_pdf_rasterization_is_serialized_across_threads(self):
        extractor, _vision = make_extractor()
        tracked_lock = TrackedLock()
        first_entered = threading.Event()
        release_first = threading.Event()
        active = 0
        peak = 0
        count_lock = threading.Lock()

        def fake_rasterize(data, max_pages, dpi, min_text_chars):
            nonlocal active, peak
            with count_lock:
                active += 1
                peak = max(peak, active)
            first_entered.set()
            release_first.wait(5)
            try:
                return 1, [(0, "Extracted page text with enough characters.", None)]
            finally:
                with count_lock:
                    active -= 1

        results = []
        errors = []

        def worker():
            try:
                results.append(extractor.extract(b"pdf", "application/pdf", "sample.pdf"))
            except Exception as exc:
                errors.append(exc)

        with (
            mock.patch.object(extractors_module, "PDF_LOCK", tracked_lock),
            mock.patch.object(extractors_module, "_rasterize_pdf", side_effect=fake_rasterize),
        ):
            threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
            threads[0].start()
            self.assertTrue(first_entered.wait(5))
            threads[1].start()
            self.assertTrue(tracked_lock.second_entered.wait(5))
            release_first.set()
            for thread in threads:
                thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(peak, 1)


class TrackedLock:
    def __init__(self):
        self._lock = threading.Lock()
        self._entries_lock = threading.Lock()
        self._entries = 0
        self.second_entered = threading.Event()

    def __enter__(self):
        with self._entries_lock:
            self._entries += 1
            if self._entries == 2:
                self.second_entered.set()
        self._lock.acquire()
        return self

    def __exit__(self, *args):
        self._lock.release()
        return False


if __name__ == "__main__":
    unittest.main()
