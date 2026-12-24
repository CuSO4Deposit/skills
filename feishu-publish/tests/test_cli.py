import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

LARK_STUB = r"""
import json
import sys
from pathlib import Path

args = sys.argv[1:]
assert args[-2:] == ["--as", "user"]
assert Path("image.png").is_file()
doc = Path("remote.json")
action = args[1]
if action == "+list-comments":
    assert "--need-relation" in args and args[args.index("--solved-status") + 1] == "all"
    data = {"items": [], "has_more": False}
elif action == "+fetch":
    assert "markdown" not in args
    data = {"document": json.loads(doc.read_text())}
else:
    assert args[args.index("--content") + 1] == "-"
    assert args[args.index("--doc-format") + 1] == "markdown"
    body = sys.stdin.read()
    assert "private" not in body
    assert "![Cat](@./image.png)" in body
    assert '<whiteboard type="mermaid">' in body
    assert "graph TD" in body
    if action == "+create":
        assert not doc.exists()
        assert args[args.index("--title") + 1] == "示例"
        version = 1
    else:
        assert action == "+update" and body.startswith("<title>示例</title>")
        assert args[args.index("--command") + 1] == "overwrite"
        version = json.loads(doc.read_text())["revision_id"] + 1
        assert args[args.index("--revision-id") + 1] == str(version - 1)
    remote = {"document_id": "abc", "revision_id": version,
              "url": "https://example.feishu.cn/docx/abc",
              "content": "<title>示例</title><p>Hello</p><img/><whiteboard/>"}
    doc.write_text(json.dumps(remote))
    data = {"document": remote, "result": "success"}
print(json.dumps({"identity": "user", "ok": True, "data": data}))
"""


class CommandTests(unittest.TestCase):
    def test_from_another_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "Documents & Notes"
            folder.mkdir()
            stub = root / "lark-cli"
            stub.write_text("#!" + sys.executable + "\n" + LARK_STUB)
            stub.chmod(0o700)
            source = folder / "示例.md"
            body = "# 示例\n\nHello\n\n![Cat](image.png)\n\n~~~mermaid\ngraph TD\n  A --> B\n~~~\n"
            source.write_text("---\nprivate: yes\n---\n" + body)
            image = folder / "image.png"
            image.write_bytes(b"one")
            env = dict(
                os.environ,
                LARK_CLI_BIN=str(stub),
                XDG_DATA_HOME=str(root / "data"),
                XDG_CACHE_HOME=str(root / "cache"),
            )
            script = Path(__file__).resolve().parents[1] / "scripts/publish.py"
            binary = os.getenv("PUBLISH_TO_FEISHU_BIN")
            command = [binary] if binary else [sys.executable, "-B", str(script)]

            def run(*args):
                proc = subprocess.run(
                    [*command, *args, str(source)],
                    cwd=root,
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                return proc.stdout

            self.assertIn("create", run("--dry-run"))
            self.assertFalse((folder / "remote.json").exists())
            self.assertIn("Verified", run())
            self.assertIn("skip", run())
            image.write_bytes(b"two")
            self.assertIn("overwrite", run())
            self.assertIn("revision: 2", source.read_text())
            self.assertTrue(source.read_text().endswith(body))
