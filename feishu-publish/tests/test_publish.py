import html
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import publish
from frontmatter import read_document
from state import State


class FakeLark:
    def __init__(self):
        self.history = {}
        self.revision = 0
        self.calls = []
        self.threads = []
        self.write_result = "success"
        self.fail_history = False
        self.after_write = None

    def edit(self, text, title="Test"):
        self.revision += 1
        self.history[self.revision] = (title, text)

    def __call__(self, domain, action, *args, content=None):
        def flag(name):
            return args[args.index(name) + 1]

        self.calls.append(action)
        if action == "+list-comments":
            return {"items": self.threads, "has_more": False}
        if action == "+fetch":
            revision = int(flag("--revision-id")) if "--revision-id" in args else self.revision
            if self.fail_history and revision != self.revision:
                raise publish.feishu.LarkError("No history")
            title, body = self.history[revision]
            if flag("--doc-format") == "xml":
                body = f"<title>{html.escape(title)}</title><p>{html.escape(body)}</p>"
            return {"document": {"document_id": "id", "revision_id": revision, "content": body}}
        if action == "+create":
            self.edit(content, flag("--title"))
        elif action == "+update":
            assert flag("--command") == "overwrite"
            assert int(flag("--revision-id")) == self.revision
            title, body = content.split("\n", 1)
            self.edit(body, html.unescape(title[7:-8]))
        else:
            raise AssertionError(action)
        result = {
            "result": self.write_result,
            "document": {
                "document_id": "id",
                "url": "https://example.feishu.cn/docx/id",
                "revision_id": self.revision,
            },
        }
        if self.after_write:
            self.after_write()
        return result


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "Test.md"
        self.path.write_text("# Test\n\nHello\n")
        self.call = FakeLark()
        env = patch.dict(
            os.environ,
            XDG_CACHE_HOME=str(self.root / "cache"),
            XDG_DATA_HOME=str(self.root / "data"),
        )
        env.start()
        self.addCleanup(env.stop)
        self.state = State(self.path)

    def run_cli(self, *args, code=0, path=None):
        log = io.StringIO()
        with redirect_stdout(log), redirect_stderr(log):
            actual = publish.main([str(path or self.path), *args], call=self.call)
        self.assertEqual(actual, code, log.getvalue())
        return log.getvalue()

    def test_create_skip_update_rename(self):
        self.run_cli()
        doc = read_document(self.path)
        self.assertEqual(doc.revision, 1)
        self.assertEqual(doc.body, "# Test\n\nHello\n")
        self.assertIn("skip", self.run_cli())
        self.assertEqual(self.call.calls, ["+create", "+fetch", "+fetch"])
        self.path.write_text(self.path.read_text().replace("Test", "A & B"))
        self.run_cli()
        self.assertEqual(self.call.history[2][0], "A & B")
        self.assertEqual(read_document(self.path).revision, 2)
        self.assertFalse(self.state.pending.exists())

    def test_dry_run_is_read_only(self):
        before = self.path.read_bytes()
        self.assertIn("create", self.run_cli("--dry-run"))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertFalse(self.call.calls)
        self.run_cli()
        self.path.write_text(self.path.read_text() + "Update")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertIn("overwrite", self.run_cli("--dry-run"))
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        self.assertEqual(self.call.revision, 1)

    def test_remote_conflict_even_if_local_unchanged(self):
        self.run_cli()
        self.call.edit("Someone else")
        log = self.run_cli(code=2)
        self.assertIn("+Someone else", log)
        self.assertEqual(self.call.revision, 2)
        self.call.fail_history = True
        self.assertIn("History unavailable", self.run_cli(code=2))
        self.run_cli("--force")
        self.assertEqual(read_document(self.path).revision, 3)
        self.assertIn("+list-comments", self.call.calls)

    def test_existing_url_requires_approval(self):
        self.path.write_text("---\nfeishu:\n  url: https://example.feishu.cn/wiki/test\n---\nHi")
        self.call.edit("Before")
        self.assertIn("adopt", self.run_cli(code=2))
        self.run_cli("--force")
        self.assertEqual(read_document(self.path).revision, 2)

    def test_copy_or_move(self):
        self.run_cli()
        copy = self.root / "Other.md"
        copy.write_bytes(self.path.read_bytes())
        self.assertIn("copy", self.run_cli(path=copy, code=2))
        self.path.unlink()
        self.assertIn("skip", self.run_cli(path=copy))
        self.path.write_bytes(copy.read_bytes())
        self.assertIn("copy", self.run_cli(code=2))
        self.run_cli("--new", path=copy)
        self.assertEqual(self.call.calls.count("+create"), 2)

    def test_invalid_comment_listing_cannot_overwrite(self):
        self.run_cli()
        self.call.threads = [{"comment_id": "one", "has_more": True}]
        self.path.write_text(self.path.read_text() + "Change")
        with patch.object(publish, "list_comments", side_effect=RuntimeError("truncated")):
            self.run_cli("--force", code=1)
        self.assertNotIn("+update", self.call.calls)

    def test_missing_known_comment_blocks_overwrite(self):
        self.run_cli()
        self.path.write_text(self.path.read_text() + "More")

        def missing_comment(*args, **kwargs):
            result = self.call(*args, **kwargs)
            if args[1] == "+fetch":
                result["document"]["reference_map"] = {
                    "comments": {"a": {"data": '<comment comment-id="123">Text</comment>'}}
                }
            return result

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(publish.main([str(self.path)], call=missing_comment), 1)
        self.assertNotIn("+update", self.call.calls)

    def test_unknown_create_outcome_blocks_repeat(self):
        def lost_response():
            raise publish.feishu.LarkError("Lost connection")

        self.call.after_write = lost_response
        self.run_cli(code=1)
        self.assertIn("unknown", self.run_cli(code=1))
        self.assertEqual(self.call.calls.count("+create"), 1)

    def test_archive_precedes_overwrite(self):
        self.run_cli()
        self.call.threads = [
            {
                "comment_id": "one",
                "is_solved": True,
                "has_more": False,
                "is_whole": False,
                "quote": "Hello",
                "reply_list": {
                    "replies": [
                        {
                            "reply_id": "a",
                            "create_time": "1700000000",
                            "user_id": "author",
                            "content": {"elements": [{"type": "text", "text_run": {"text": "Hi"}}]},
                        }
                    ]
                },
            }
        ]
        self.path.write_text(self.path.read_text() + "Changed")

        def check_archive():
            (archive,) = self.state.data.rglob("comments.json")
            self.assertIn("author", archive.read_text())
            self.assertIn("Hi", archive.with_suffix(".md").read_text())

        self.call.after_write = check_archive
        self.run_cli()
        self.assertEqual(self.call.revision, 2)

    def test_recover_after_writeback_failure(self):
        with patch(
            "frontmatter.MarkdownDocument.write_back", side_effect=PermissionError("read only")
        ):
            self.run_cli(code=1)
        self.assertTrue(self.state.pending.exists())
        self.assertIn("recover", self.run_cli("--dry-run"))
        self.assertTrue(self.state.pending.exists())
        self.assertIn("Recovered", self.run_cli())
        self.assertEqual(self.call.calls.count("+create"), 1)
        self.assertEqual(read_document(self.path).revision, 1)

    def test_partial_success_does_not_bind(self):
        self.call.write_result = "partial_success"
        self.run_cli(code=1)
        self.assertIsNone(read_document(self.path).url)
        self.run_cli(code=1)
        self.assertEqual(self.call.calls.count("+create"), 1)

    def test_concurrent_remote_edit_during_verify(self):
        self.call.after_write = lambda: self.call.edit("Another user")
        self.run_cli(code=1)
        self.assertTrue(self.state.pending.exists())
        self.assertIsNone(read_document(self.path).url)
        self.run_cli(code=1)
        self.assertEqual(self.call.calls.count("+create"), 1)

    def test_wrong_readback_content(self):
        self.call.after_write = lambda: self.call.history.update({1: ("Test", "Oops")})
        self.assertIn("missing expected text", self.run_cli(code=1))
        self.assertTrue(self.state.pending.exists())

    def test_source_changed_during_publish(self):
        self.call.after_write = lambda: self.path.write_text("Newer")
        self.run_cli(code=1)
        self.assertEqual(self.path.read_text(), "Newer")
        self.run_cli(code=1)
        self.assertEqual(self.call.calls.count("+create"), 1)

    def test_empty_and_read_only(self):
        self.path.write_text("# Only title\n")
        self.run_cli(code=1)
        self.path.write_text("Text")
        self.path.chmod(0o444)
        self.run_cli(code=1)
        self.assertFalse(self.call.calls)

    def test_cli_process_protocol(self):
        stub = self.root / "stub"
        stub.write_text(
            "#!/bin/sh\nprintf '%s\\n' \"$@\" > args\ncat > stdin\n"
            'echo \'{"ok":true,"identity":"user","data":{"result":"success"}}\'\n'
        )
        stub.chmod(0o700)
        with patch.dict(os.environ, LARK_CLI_BIN=str(stub)):
            result = publish.feishu.Lark(self.root)("docs", "+create", content="Hello")
        self.assertEqual(result, {"result": "success"})
        self.assertEqual((self.root / "stdin").read_text(), "Hello")
        self.assertEqual((self.root / "args").read_text().splitlines()[-2:], ["--as", "user"])
