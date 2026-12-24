import json
import stat
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from comments import archive_comments, list_comments

URL = "https://example.feishu.cn/docx/doc123"


def make_reply(reply_id="r1", user_id="ou_alice", text="Hello"):
    return {
        "reply_id": reply_id,
        "user_id": user_id,
        "create_time": "1704067200000",
        "update_time": "1704067260000",
        "content": {"elements": [{"type": "text_run", "text_run": {"text": text}}]},
    }


def make_comment(comment_id="c1", replies=None, has_more=False, **extra):
    item = {
        "comment_id": comment_id,
        "is_solved": False,
        "quote": "quoted text",
        "relation": {"block_id": "b1"},
        "has_more": has_more,
        "reply_list": {
            "replies": [make_reply()] if replies is None else replies,
            "has_more": has_more,
        },
    }
    item.update(extra)
    return item


class FakeCall:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if not self.responses:
            raise AssertionError(f"unexpected call: {args}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def page(items, has_more=False, page_token=""):
    return {"items": items, "has_more": has_more, "page_token": page_token, "count": len(items)}


class ListCommentsTests(unittest.TestCase):
    def test_lists_all_comments_and_preserves_raw_fields(self):
        comment = make_comment(is_solved=True)
        fake = FakeCall([page([comment])])

        result = list_comments(fake, URL)

        self.assertEqual(result, [comment])
        self.assertEqual(
            fake.calls,
            [
                (
                    "drive",
                    "+list-comments",
                    "--url",
                    URL,
                    "--solved-status",
                    "all",
                    "--need-relation",
                    "--page-size",
                    "100",
                )
            ],
        )

    def test_paginates_comments(self):
        first = make_comment("c1")
        second = make_comment("c2")
        fake = FakeCall(
            [
                page([first], has_more=True, page_token="next"),
                page([second]),
            ]
        )

        result = list_comments(fake, URL)

        self.assertEqual([c["comment_id"] for c in result], ["c1", "c2"])
        self.assertEqual(fake.calls[1][-2:], ("--page-token", "next"))

    def test_fetches_all_replies_when_item_has_more(self):
        reply_one = make_reply("r1")
        reply_two = make_reply("r2", "ou_bob", "Second")
        reply_three = make_reply("r3", "ou_carol", "Third")
        comment = make_comment("c1", replies=[reply_one], has_more=True)
        fake = FakeCall(
            [
                page([comment]),
                page([reply_one, reply_two], has_more=True, page_token="rnext"),
                page([reply_three]),
            ]
        )

        result = list_comments(fake, URL)

        self.assertEqual(
            result[0]["reply_list"]["replies"],
            [reply_one, reply_two, reply_three],
        )
        self.assertFalse(result[0]["has_more"])
        self.assertFalse(result[0]["reply_list"]["has_more"])
        self.assertEqual(result[0]["quote"], "quoted text")
        self.assertEqual(result[0]["relation"], {"block_id": "b1"})
        self.assertEqual(
            fake.calls[1][:7],
            (
                "drive",
                "+list-replies",
                "--url",
                URL,
                "--comment-id",
                "c1",
                "--page-size",
            ),
        )
        self.assertEqual(fake.calls[2][-2:], ("--page-token", "rnext"))

    def test_rejects_incomplete_threads(self):
        for comment in [
            make_comment(replies=[]),
            make_comment(replies=[{}]),
            make_comment(replies=[make_reply(), make_reply()]),
        ]:
            with self.subTest(comment=comment), self.assertRaises(RuntimeError):
                list_comments(FakeCall([page([comment])]), URL)
        initial = make_comment(replies=[make_reply("missing")], has_more=True)
        with self.assertRaises(RuntimeError):
            list_comments(FakeCall([page([initial]), page([make_reply("different")])]), URL)

    def test_fails_on_warning(self):
        fake = FakeCall([{**page([]), "warnings": ["truncated"]}])
        with self.assertRaises(RuntimeError):
            list_comments(fake, URL)

    def test_fails_on_incomplete_pagination(self):
        fake = FakeCall([page([make_comment()], has_more=True, page_token="")])
        with self.assertRaises(RuntimeError):
            list_comments(fake, URL)

    def test_fails_on_repeated_page_token(self):
        fake = FakeCall(
            [
                page([], has_more=True, page_token="same"),
                page([], has_more=True, page_token="same"),
            ]
        )
        with self.assertRaises(RuntimeError):
            list_comments(fake, URL)

    def test_fails_on_missing_reply_list(self):
        comment = make_comment()
        del comment["reply_list"]
        fake = FakeCall([page([comment])])
        with self.assertRaises(RuntimeError):
            list_comments(fake, URL)

    def test_fails_when_replies_disappear(self):
        comment = make_comment("c1", replies=[make_reply()], has_more=True)
        fake = FakeCall([page([comment]), page([])])
        with self.assertRaises(RuntimeError):
            list_comments(fake, URL)


class ArchiveCommentsTests(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name) / "comments"

    def test_empty_comments_returns_none_without_creating_directory(self):
        self.assertIsNone(archive_comments([], self.root))
        self.assertFalse(self.root.exists())

    def test_writes_private_json_and_markdown(self):
        comments = [make_comment()]
        directory = archive_comments(comments, self.root)

        self.assertIsNotNone(directory)
        self.assertEqual(directory.parent, self.root)
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)

        json_path = directory / "comments.json"
        markdown_path = directory / "comments.md"
        self.assertEqual(stat.S_IMODE(json_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(markdown_path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(json_path.read_text(encoding="utf-8")), comments)

        markdown = markdown_path.read_text(encoding="utf-8")
        self.assertIn("Solved: no", markdown)
        self.assertIn("ou_alice", markdown)
        self.assertIn("quoted text", markdown)
        self.assertIn("Hello", markdown)
        self.assertIn("2024-01-01 00:00:00 UTC", markdown)


if __name__ == "__main__":
    unittest.main()
