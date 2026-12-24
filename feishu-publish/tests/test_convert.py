import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from convert import ConversionError, convert
from frontmatter import MarkdownDocument, read_document

DOCUMENT_URL = "https://example.feishu.cn/docx/doc123"


class ConvertTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.source_dir = self.root / "docs"
        self.source_dir.mkdir()
        self.path = self.source_dir / "document.md"

    def write(self, relative: str, content: str | bytes) -> Path:
        path = self.source_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8") if isinstance(content, str) else content
        path.write_bytes(data)
        return path

    def document(self, text: str) -> MarkdownDocument:
        return read_document(self.write("document.md", text))


class TitleTests(ConvertTestCase):
    def test_frontmatter_title_wins_and_repeated_opening_h1_is_removed(self):
        result = convert(self.document("---\ntitle: Design\n---\n\n# Design\n\nBody\n"))

        self.assertEqual(result.title, "Design")
        self.assertEqual(result.markdown, "Body\n")
        self.assertEqual(result.warnings, [])
        self.assertEqual(result.images, [])
        self.assertEqual(result.links, 0)
        self.assertEqual(result.mermaids, 0)

    def test_opening_h1_becomes_title_and_is_removed(self):
        result = convert(self.document("# Heading\n\nParagraph.\n\n## Later\n"))

        self.assertEqual(result.title, "Heading")
        self.assertEqual(result.markdown, "Paragraph.\n\n## Later\n")

    def test_different_opening_h1_is_preserved(self):
        result = convert(self.document("---\ntitle: Front\n---\n# Other\n\nBody\n"))

        self.assertEqual(result.title, "Front")
        self.assertEqual(result.markdown, "# Other\n\nBody\n")

    def test_file_stem_is_fallback_title(self):
        result = convert(self.document("Body without heading.\n"))

        self.assertEqual(result.title, "document")
        self.assertEqual(result.markdown, "Body without heading.\n")

    def test_later_h1_is_not_the_opening_h1(self):
        result = convert(self.document("Intro\n\n# Later\n"))

        self.assertEqual(result.title, "document")
        self.assertEqual(result.markdown, "Intro\n\n# Later\n")


class ImageTests(ConvertTestCase):
    def test_local_image_is_converted_and_returned_as_absolute_path(self):
        image = self.write("assets/photo.png", b"png")
        result = convert(self.document("![Photo](./assets/photo.png)\n"))

        self.assertEqual(result.markdown, "![Photo](@./assets/photo.png)\n")
        self.assertEqual(result.images, [image.resolve()])

    def test_local_image_with_space_uses_pointy_destination(self):
        image = self.write("images/my photo.png", b"png")
        result = convert(self.document("![Photo](<images/my photo.png>)\n"))

        self.assertEqual(result.markdown, "![Photo](<@./images/my photo.png>)\n")
        self.assertEqual(result.images, [image.resolve()])

    def test_percent_encoded_space_is_decoded(self):
        image = self.write("images/my photo.png", b"png")
        result = convert(self.document("![Photo](images/my%20photo.png)\n"))

        self.assertEqual(result.markdown, "![Photo](<@./images/my photo.png>)\n")
        self.assertEqual(result.images, [image.resolve()])

    def test_remote_images_are_unchanged(self):
        text = "![A](https://example.com/a.png)\n![B](http://example.com/b.png)\n"
        result = convert(self.document(text))

        self.assertEqual(result.markdown, text)
        self.assertEqual(result.images, [])

    def test_missing_image_fails_without_modifying_source(self):
        path = self.write("document.md", "![Missing](missing.png)\n")
        original = path.read_bytes()

        with self.assertRaisesRegex(ConversionError, "image not found"):
            convert(read_document(path))
        self.assertEqual(path.read_bytes(), original)

    def test_image_outside_document_directory_is_rejected(self):
        self.write("../outside.png", b"png")

        with self.assertRaisesRegex(ConversionError, "outside the document directory"):
            convert(self.document("![Outside](../outside.png)\n"))

    def test_raw_attachment_and_embedded_images_are_rejected(self):
        cases = [
            "![Attachment](@./photo.png)\n",
            "![Embedded](data:image/png;base64,AAAA)\n",
            "![Local](file:///etc/passwd)\n",
            "![Empty]()\n",
        ]
        for text in cases:
            with self.subTest(text=text), self.assertRaises(ConversionError):
                convert(self.document(text))


class LinkTests(ConvertTestCase):
    def test_relative_markdown_link_with_url_is_converted_without_recursion(self):
        self.write(
            "target.md",
            f"---\nfeishu:\n  url: {DOCUMENT_URL}\n---\n# Target\n\n![Missing](missing.png)\n",
        )
        self.write("plain.md", "# Plain\n")
        result = convert(
            self.document(
                "See [Target](target.md#section), [Plain](plain.md), "
                "[Missing](missing.md), and [Remote](https://example.com/page).\n"
            )
        )

        self.assertIn(f"[Target]({DOCUMENT_URL}#section)", result.markdown)
        self.assertIn("[Plain](plain.md)", result.markdown)
        self.assertIn("[Missing](missing.md)", result.markdown)
        self.assertIn("[Remote](https://example.com/page)", result.markdown)
        self.assertEqual(result.links, 1)
        self.assertEqual(result.images, [])
        self.assertEqual(len(result.warnings), 2)
        self.assertTrue(any("plain.md" in warning for warning in result.warnings))
        self.assertTrue(any("missing.md" in warning for warning in result.warnings))

    def test_link_across_document_directories(self):
        self.write("../other.md", f"---\nfeishu:\n  url: {DOCUMENT_URL}\n---\nBody")
        self.assertEqual(convert(self.document("[Other](../other.md)")).links, 1)

    def test_local_links_are_preserved_without_uploading_attachments(self):
        original = "[File](file.pdf)"
        result = convert(self.document(original))
        self.assertEqual(result.markdown, original)
        self.assertTrue(result.warnings)
        with self.assertRaises(ConversionError):
            convert(self.document("[Attachment](@./file.pdf)"))

    def test_reference_definitions(self):
        self.write("target.md", f"---\nfeishu:\n  url: {DOCUMENT_URL}\n---\nBody")
        self.write("pic.png", b"png")
        doc = self.document("![Alt][photo] [Doc][ref]\n\n[photo]: pic.png\n[ref]: target.md\n")
        result = convert(doc)
        self.assertIn("[photo]: @./pic.png", result.markdown)
        self.assertIn("[ref]: " + DOCUMENT_URL, result.markdown)

    def test_link_containing_image(self):
        self.write("pic.png", b"png")
        result = convert(self.document("[![Alt](pic.png)](https://example.com)"))
        self.assertIn("@./pic.png", result.markdown)


class MermaidTests(ConvertTestCase):
    def test_mermaid_fence_becomes_escaped_whiteboard(self):
        result = convert(self.document("```mermaid\ngraph TD\n  A --> B & C\n  X < Y\n```\n"))

        self.assertEqual(
            result.markdown,
            '<whiteboard type="mermaid">\n'
            "graph TD\n"
            "  A --&gt; B &amp; C\n"
            "  X &lt; Y\n"
            "</whiteboard>\n",
        )
        self.assertEqual(result.mermaids, 1)

    def test_mermaid_source_cannot_close_whiteboard(self):
        result = convert(self.document("```mermaid\n</whiteboard><script>bad</script>\n```\n"))

        self.assertIn("&lt;/whiteboard&gt;&lt;script&gt;bad&lt;/script&gt;", result.markdown)
        self.assertEqual(result.markdown.count("</whiteboard>"), 1)
        self.assertEqual(result.mermaids, 1)

    def test_render_mermaid_false_preserves_fence_and_warns(self):
        text = "```mermaid\ngraph TD\n  A --> B\n```\n"
        result = convert(self.document(text), render_mermaid=False)

        self.assertEqual(result.markdown, text)
        self.assertEqual(result.mermaids, 0)
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("mermaid", result.warnings[0])


class PreserveAndEscapeTests(ConvertTestCase):
    def test_code_spans_and_blocks_are_not_transformed(self):
        text = (
            "Inline `![Image](missing.png) <tag>` stays.\n\n"
            "```html\n"
            "<script>run()</script>\n"
            "![Image](missing.png)\n"
            "```\n\n"
            "```python\n"
            "print('<tag>')\n"
            "```\n"
        )
        result = convert(self.document(text))

        self.assertEqual(result.markdown, text)
        self.assertEqual(result.images, [])
        self.assertEqual(result.mermaids, 0)

    def test_raw_xml_tags_are_escaped_but_autolinks_are_preserved(self):
        result = convert(
            self.document(
                '<div onclick="run()">hello</div>\n\n'
                '<whiteboard type="mermaid">bad</whiteboard>\n\n'
                "<https://example.com/page>\n"
            )
        )

        self.assertIn('&lt;div onclick="run()"&gt;hello&lt;/div&gt;', result.markdown)
        self.assertIn(
            '&lt;whiteboard type="mermaid"&gt;bad&lt;/whiteboard&gt;',
            result.markdown,
        )
        self.assertIn("<https://example.com/page>", result.markdown)

    def test_table_content_is_converted_and_preserved(self):
        self.write("pic.png", b"png")
        result = convert(
            self.document("| Column |\n| --- |\n| `![No](missing.png)` |\n| ![Yes](pic.png) |\n")
        )

        self.assertIn("| `![No](missing.png)` |", result.markdown)
        self.assertIn("| ![Yes](@./pic.png) |", result.markdown)
        self.assertEqual(result.images, [(self.source_dir / "pic.png").resolve()])


if __name__ == "__main__":
    unittest.main()
