import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import frontmatter
from frontmatter import (
    BindingState,
    FrontmatterError,
    StaleWriteError,
    read_document,
)

DOCX_URL = "https://example.feishu.cn/docx/doc123"
WIKI_URL = "https://example.feishu.cn/wiki/wiki456"


class FrontmatterTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.path = self.root / "document.md"

    def write_file(self, content: str | bytes, mode: int | None = None) -> Path:
        data = content.encode("utf-8") if isinstance(content, str) else content
        self.path.write_bytes(data)
        if mode is not None:
            self.path.chmod(mode)
        return self.path


class ReadDocumentTests(FrontmatterTestCase):
    def test_no_frontmatter_exposes_body_and_create_state(self):
        text = "# Heading\n\nBody text.\n"
        self.write_file(text)

        document = read_document(self.path)

        self.assertIsNone(document.title)
        self.assertIsNone(document.url)
        self.assertIsNone(document.revision)
        self.assertEqual(document.body, text)
        self.assertEqual(document.binding_state, BindingState.CREATE)

    def test_reads_fields_and_strips_frontmatter_from_body(self):
        text = (
            "---\n"
            "title: Design\n"
            "feishu:\n"
            f"  url: {DOCX_URL}\n"
            "  revision: 42\n"
            "---\n"
            "# Heading\n\nBody.\n"
        )
        self.write_file(text)

        document = read_document(self.path)

        self.assertEqual(document.title, "Design")
        self.assertEqual(document.url, DOCX_URL)
        self.assertEqual(document.revision, 42)
        self.assertEqual(document.body, "# Heading\n\nBody.\n")
        self.assertEqual(document.binding_state, BindingState.SYNC)

    def test_url_only_is_adoption_possible(self):
        self.write_file(f"---\nfeishu:\n  url: {WIKI_URL}\n---\nBody\n")

        document = read_document(self.path)

        self.assertEqual(document.url, WIKI_URL)
        self.assertIsNone(document.revision)
        self.assertEqual(document.binding_state, BindingState.ADOPT)

    def test_accepts_wiki_url_with_query_and_fragment(self):
        url = f"{WIKI_URL}?from=share#section"
        self.write_file(f"---\nfeishu:\n  url: {url}\n---\nBody\n")

        document = read_document(self.path)

        self.assertEqual(document.url, url)

    def test_empty_frontmatter_and_empty_file(self):
        self.write_file("")
        document = read_document(self.path)
        self.assertEqual(document.body, "")
        self.assertEqual(document.binding_state, BindingState.CREATE)

        self.write_file("---\n---\nBody\n")
        document = read_document(self.path)
        self.assertEqual(document.body, "Body\n")
        self.assertEqual(document.binding_state, BindingState.CREATE)

    def test_revision_without_url_is_rejected(self):
        self.write_file("---\nfeishu:\n  revision: 42\n---\nBody\n")

        with self.assertRaisesRegex(FrontmatterError, "requires feishu.url"):
            read_document(self.path)

    def test_invalid_urls_are_rejected(self):
        invalid_urls = [
            "http://example.feishu.cn/docx/doc123",
            "https://example.feishu.cn/docs/doc123",
            "https://example.feishu.cn/docx/",
            "https://example.feishu.cn/docx/doc123/extra",
            "https://example.feishu.cn/wiki/doc123?x=hello world",
            "example.feishu.cn/docx/doc123",
            42,
            None,
        ]
        for index, url in enumerate(invalid_urls):
            with self.subTest(url=url):
                path = self.root / f"invalid-url-{index}.md"
                rendered = "null" if url is None else repr(url) if isinstance(url, str) else str(url)
                path.write_text(f"---\nfeishu:\n  url: {rendered}\n---\nBody\n", encoding="utf-8")
                with self.assertRaises(FrontmatterError):
                    read_document(path)

    def test_invalid_revisions_are_rejected(self):
        for index, value in enumerate([0, -1, "42", 42.0, True, None, [42]]):
            with self.subTest(revision=value):
                path = self.root / f"invalid-revision-{index}.md"
                if isinstance(value, str):
                    rendered = repr(value)
                elif value is None:
                    rendered = "null"
                elif isinstance(value, bool):
                    rendered = "true" if value else "false"
                else:
                    rendered = str(value)
                path.write_text(
                    f"---\nfeishu:\n  url: {DOCX_URL}\n  revision: {rendered}\n---\nBody\n",
                    encoding="utf-8",
                )
                with self.assertRaises(FrontmatterError):
                    read_document(path)

    def test_malformed_metadata_is_rejected(self):
        cases = {
            "unterminated": "---\ntitle: X\nBody\n",
            "invalid yaml": "---\ntitle: [unclosed\n---\nBody\n",
            "duplicate keys": "---\ntitle: One\ntitle: Two\n---\nBody\n",
            "explicit null": "---\nnull\n---\nBody\n",
            "shared binding": "---\nother: &shared {}\nfeishu: *shared\n---\nBody\n",
            "non-mapping": "---\n- item\n---\nBody\n",
            "empty title": "---\ntitle: ''\n---\nBody\n",
            "non-string title": "---\ntitle: 42\n---\nBody\n",
            "non-mapping feishu": "---\nfeishu: disabled\n---\nBody\n",
            "null feishu": "---\nfeishu: null\n---\nBody\n",
            "null url": "---\nfeishu:\n  url: null\n---\nBody\n",
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                path = self.root / f"{name.replace(' ', '-')}.md"
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(FrontmatterError):
                    read_document(path)

    def test_invalid_utf8_is_rejected(self):
        self.write_file(b"---\ntitle: \xff\n---\nBody\n")

        with self.assertRaises(FrontmatterError):
            read_document(self.path)

    def test_delimiter_later_in_body_is_not_frontmatter(self):
        text = "# Heading\n\n---\n\nAfter rule.\n"
        self.write_file(text)

        document = read_document(self.path)

        self.assertIsNone(document.title)
        self.assertEqual(document.body, text)


class WriteBackTests(FrontmatterTestCase):
    def test_utf8_bom_stays_before_frontmatter(self):
        for header in ("", f"---\nfeishu:\n  url: {DOCX_URL}\n---\n"):
            with self.subTest(header=header):
                self.write_file("\ufeff" + header + "正文")
                document = read_document(self.path)
                self.assertEqual(document.url, DOCX_URL if header else None)
                updated = document.write_back(DOCX_URL, 1)
                self.assertEqual(updated.body, "正文")
                self.assertTrue(self.path.read_bytes().startswith(b"\xef\xbb\xbf---\n"))

    def test_edit_during_temporary_write_is_preserved(self):
        self.write_file("original")
        document = read_document(self.path)
        with mock.patch.object(frontmatter.os, "fsync", side_effect=lambda fd: self.write_file("edited")):
            with self.assertRaises(StaleWriteError):
                document.write_back(DOCX_URL, 1)
        self.assertEqual(self.path.read_bytes(), b"edited")

    def test_writing_via_symlink_preserves_link(self):
        self.write_file("Body")
        link = self.root / "link.md"
        link.symlink_to(self.path)
        read_document(link).write_back(DOCX_URL, 1)
        self.assertTrue(link.is_symlink())
        self.assertEqual(read_document(self.path).url, DOCX_URL)

    def test_read_only_file_cannot_be_replaced(self):
        self.write_file("Body", mode=0o444)
        with self.assertRaises(PermissionError):
            read_document(self.path).write_back(DOCX_URL, 1)
        self.assertEqual(self.path.read_bytes(), b"Body")

    def test_updates_feishu_fields_preserving_comments_order_body_and_mode(self):
        original = (
            "---\n"
            'title: "Design" # title comment\n'
            "status: draft\n"
            "feishu:\n"
            "  # binding comment\n"
            "  url: https://example.feishu.cn/docx/old # old comment\n"
            "  revision: 7\n"
            "custom:\n"
            "  nested: true\n"
            "---\n"
            "Body line 1\n"
            "\n"
            "Body line 2\n"
        )
        self.write_file(original, mode=0o640)
        new_url = "https://example.feishu.cn/wiki/new456"

        document = read_document(self.path)
        updated = document.write_back(new_url, 99)

        self.assertEqual(updated.url, new_url)
        self.assertEqual(updated.revision, 99)
        self.assertEqual(updated.binding_state, BindingState.SYNC)
        result = self.path.read_text(encoding="utf-8")
        self.assertIn("# title comment", result)
        self.assertIn("# binding comment", result)
        self.assertIn("# old comment", result)
        self.assertIn('title: "Design"', result)
        self.assertLess(result.index("title:"), result.index("status:"))
        self.assertLess(result.index("status:"), result.index("feishu:"))
        self.assertLess(result.index("feishu:"), result.index("custom:"))
        self.assertIn(f"url: {new_url}", result)
        self.assertIn("revision: 99", result)
        self.assertIn("  nested: true", result)
        self.assertTrue(result.endswith("---\nBody line 1\n\nBody line 2\n"))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)

        reread = read_document(self.path)
        self.assertEqual(reread.body, "Body line 1\n\nBody line 2\n")
        self.assertEqual(reread.url, new_url)
        self.assertEqual(reread.revision, 99)

    def test_adds_feishu_mapping_when_frontmatter_has_other_fields(self):
        self.write_file(
            "---\n"
            "# top comment\n"
            "title: Hello\n"
            "tags:\n"
            "  - one\n"
            "  - two\n"
            "---\n"
            "Body\n"
        )

        document = read_document(self.path)
        document.write_back(DOCX_URL, 1)

        result = self.path.read_text(encoding="utf-8")
        self.assertIn("# top comment", result)
        self.assertLess(result.index("title:"), result.index("tags:"))
        self.assertLess(result.index("tags:"), result.index("feishu:"))
        self.assertIn(f"  url: {DOCX_URL}", result)
        self.assertIn("  revision: 1", result)
        self.assertEqual(read_document(self.path).body, "Body\n")

    def test_adds_revision_to_url_only_frontmatter(self):
        old_url = "https://example.feishu.cn/wiki/old456"
        self.write_file(f"---\nfeishu:\n  url: {old_url}\n---\nBody\n")

        document = read_document(self.path)
        self.assertEqual(document.binding_state, BindingState.ADOPT)
        document.write_back(old_url, 12)

        reread = read_document(self.path)
        self.assertEqual(reread.url, old_url)
        self.assertEqual(reread.revision, 12)
        self.assertEqual(reread.binding_state, BindingState.SYNC)

    def test_no_frontmatter_writeback_adds_frontmatter_and_preserves_body_and_crlf(self):
        original = b"# Heading\r\n\r\nBody\r\n"
        self.write_file(original, mode=0o600)

        document = read_document(self.path)
        document.write_back(DOCX_URL, 5)

        raw = self.path.read_bytes()
        self.assertTrue(raw.startswith(b"---\r\nfeishu:\r\n  url: "))
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertTrue(raw.endswith(b"---\r\n" + original))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

        reread = read_document(self.path)
        self.assertEqual(reread.body, original.decode("utf-8"))
        self.assertEqual(reread.url, DOCX_URL)
        self.assertEqual(reread.revision, 5)

    def test_empty_file_writeback_creates_valid_frontmatter(self):
        self.write_file("")

        document = read_document(self.path)
        document.write_back(DOCX_URL, 1)

        reread = read_document(self.path)
        self.assertEqual(reread.body, "")
        self.assertEqual(reread.url, DOCX_URL)
        self.assertEqual(reread.revision, 1)

    def test_crlf_frontmatter_and_body_are_preserved(self):
        original = (
            b"---\r\n"
            b"title: Doc\r\n"
            b"# keep this comment\r\n"
            b"feishu:\r\n"
            b"  url: https://example.feishu.cn/docx/old\r\n"
            b"  revision: 2\r\n"
            b"---\r\n"
            b"Line one\r\n"
            b"Line two\r\n"
        )
        self.write_file(original)
        body = b"Line one\r\nLine two\r\n"

        document = read_document(self.path)
        document.write_back(WIKI_URL, 3)

        raw = self.path.read_bytes()
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertIn(b"# keep this comment\r\n", raw)
        self.assertTrue(raw.endswith(b"---\r\n" + body))

    def test_comment_only_frontmatter_preserves_comment(self):
        self.write_file("---\n# keep me\n---\nBody\n")

        document = read_document(self.path)
        document.write_back(DOCX_URL, 8)

        result = self.path.read_text(encoding="utf-8")
        self.assertIn("# keep me", result)
        self.assertTrue(result.endswith("---\nBody\n"))
        self.assertEqual(read_document(self.path).revision, 8)

    def test_writeback_validates_binding_before_touching_file(self):
        original = b"---\ntitle: X\n---\nBody\n"
        self.write_file(original)
        document = read_document(self.path)

        with self.assertRaises(FrontmatterError):
            document.write_back("http://example.feishu.cn/docx/x", 1)
        with self.assertRaises(FrontmatterError):
            document.write_back(DOCX_URL, 0)
        with self.assertRaises(FrontmatterError):
            document.write_back(DOCX_URL, True)

        self.assertEqual(self.path.read_bytes(), original)

    def test_stale_writeback_is_refused(self):
        self.write_file("---\ntitle: X\n---\nBody\n")
        document = read_document(self.path)
        self.path.write_text("---\ntitle: X\n---\nChanged\n", encoding="utf-8")

        with self.assertRaises(StaleWriteError):
            document.write_back(DOCX_URL, 1)

        self.assertEqual(
            self.path.read_text(encoding="utf-8"),
            "---\ntitle: X\n---\nChanged\n",
        )
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [self.path.name])

    def test_stale_writeback_is_refused_when_file_is_deleted(self):
        self.write_file("Body\n")
        document = read_document(self.path)
        self.path.unlink()

        with self.assertRaises(StaleWriteError):
            document.write_back(DOCX_URL, 1)

        self.assertFalse(self.path.exists())

    def test_returned_document_can_write_again_but_old_handle_is_stale(self):
        self.write_file("Body\n")
        document = read_document(self.path)
        updated = document.write_back(DOCX_URL, 1)

        with self.assertRaises(StaleWriteError):
            document.write_back(WIKI_URL, 2)

        second = updated.write_back(WIKI_URL, 2)
        self.assertEqual(second.url, WIKI_URL)
        self.assertEqual(second.revision, 2)
        self.assertEqual(read_document(self.path).body, "Body\n")

    def test_failed_atomic_replace_keeps_original_and_removes_temp_file(self):
        original = b"---\ntitle: X\n---\nBody\n"
        self.write_file(original)
        document = read_document(self.path)

        with mock.patch.object(frontmatter.os, "replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                document.write_back(DOCX_URL, 1)

        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [self.path.name])


if __name__ == "__main__":
    unittest.main()
