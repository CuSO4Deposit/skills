from __future__ import annotations

import difflib
import html
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

from frontmatter import _validate_revision, _validate_url
from markdown_it import MarkdownIt


class LarkError(RuntimeError):
    pass


class Lark:
    def __init__(self, directory: Path):
        self.directory = directory
        command = os.environ.get("LARK_CLI_BIN") or "lark-cli"
        executable = shutil.which(command)
        if not executable:
            raise LarkError("lark-cli unavailable. Install it or set LARK_CLI_BIN.")
        self.executable = str(Path(executable).absolute())

    def __call__(self, *args: str, content: str | None = None) -> dict:
        operation = " ".join(args[:2])
        env = dict(
            os.environ, LARKSUITE_CLI_NO_UPDATE_NOTIFIER="1", LARKSUITE_CLI_NO_SKILLS_NOTIFIER="1"
        )
        try:
            result = subprocess.run(
                [self.executable, *args, "--as", "user"],
                cwd=self.directory,
                env=env,
                input=(content or "").encode(),
                capture_output=True,
                timeout=180,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise LarkError(f"{operation} timed out. Check Feishu before retrying.") from exc
        if result.returncode:
            raise LarkError(
                f"{operation} failed (exit {result.returncode}). Check permissions, "
                "user authentication and document revision. No automatic retry."
            )
        try:
            envelope = json.loads(result.stdout)
        except ValueError as exc:
            raise LarkError(f"Invalid JSON from {operation}") from exc
        if not isinstance(envelope, dict) or envelope.get("ok") is False:
            raise LarkError(f"{operation} failed")
        if envelope.get("identity", "user") != "user" or envelope.get("dry_run"):
            raise LarkError(f"Unexpected identity or simulated result from {operation}")
        data = envelope.get("data", envelope)
        if not isinstance(data, dict):
            raise LarkError(f"Invalid response from {operation}")
        if envelope.get("warnings"):
            data["warnings"] = envelope["warnings"]
        if content is None and (data.get("warnings") or data.get("result", "success") != "success"):
            raise LarkError(f"{operation} returned a warning or incomplete data")
        return data


@dataclass(frozen=True)
class Remote:
    document_id: str
    revision: int
    title: str
    content: str
    comment_ids: frozenset[str]


def document_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise LarkError("Missing or invalid document ID")
    return value


def fetch(call, url: str, revision: int | None = None, *, markdown=False) -> Remote:
    args = ["docs", "+fetch", "--doc", url, "--doc-format", "markdown" if markdown else "xml"]
    if revision is not None:
        args.extend(["--revision-id", str(revision)])
    doc = call(*args).get("document")
    if not isinstance(doc, dict) or not isinstance(doc.get("content"), str):
        raise LarkError("Missing document content")
    ident = document_id(doc.get("document_id"))
    path = urlsplit(url).path.rstrip("/")
    if path.startswith("/docx/") and path.split("/")[-1] != ident:
        raise LarkError("Returned document ID does not match URL")
    version = _validate_revision(doc.get("revision_id"))
    if revision is not None and version != revision:
        raise LarkError("Requested revision is unavailable")
    content = doc["content"]
    title = doc.get("title", "")
    if not markdown:
        root = parse_xml(content)
        if (node := root.find("title")) is not None:
            title = "".join(node.itertext())
    if not isinstance(title, str):
        raise LarkError("Invalid document title")
    comments = (doc.get("reference_map") or {}).get("comments") or {}
    visible = frozenset(
        ident
        for value in comments.values()
        if isinstance(value, dict)
        for ident in re.findall(r'comment-id="([^"]+)"', value.get("data", ""))
    )
    return Remote(ident, version, title, content, visible)


def parse_xml(content: str):
    try:
        return ElementTree.fromstring(f"<document>{content}</document>")
    except ElementTree.ParseError as exc:
        raise LarkError("Invalid DocxXML in document response") from exc


def conflict_diff(call, url, remote, base):
    try:
        earlier = fetch(call, url, base, markdown=True)
        latest = fetch(call, url, remote.revision, markdown=True)
        if earlier.document_id != remote.document_id or latest.document_id != remote.document_id:
            raise LarkError("History belongs to a different document")
        lines = difflib.unified_diff(
            earlier.content.splitlines(),
            latest.content.splitlines(),
            f"revision {base}",
            f"revision {remote.revision}",
            lineterm="",
        )
        return "\n".join(lines) or "No visible Markdown differences."
    except (ValueError, OSError, LarkError):
        return "History unavailable. Current remote document:\n" + remote.content


def write(call, url, remote, converted):
    if remote:
        args = [
            "+update",
            "--doc",
            url,
            "--command",
            "overwrite",
            "--revision-id",
            str(remote.revision),
        ]
        content = f"<title>{html.escape(converted.title)}</title>\n{converted.markdown}"
    else:
        args = ["+create", "--title", converted.title]
        content = converted.markdown
    return call("docs", *args, "--doc-format", "markdown", "--content", "-", content=content)


def receipt(data, url, remote):
    doc = data.get("document")
    if not isinstance(doc, dict):
        raise LarkError("Write returned no document")
    version = _validate_revision(doc.get("revision_id"))
    if remote:
        ident = document_id(doc.get("document_id", remote.document_id))
        if ident != remote.document_id or version <= remote.revision:
            raise LarkError("Write returned an unexpected document or revision")
    else:
        ident = document_id(doc.get("document_id"))
        url = _validate_url(doc.get("url"))
    return {"url": url, "revision": version, "id": ident}


def _compact(text):
    return "".join(text.split())


def verify(call, saved, converted):
    remote = fetch(call, saved["url"])
    if remote.document_id != saved["id"] or remote.revision != saved["revision"]:
        raise LarkError("Remote document or revision changed during verification")
    if remote.title.strip() != converted.title.strip():
        raise LarkError("Published title differs from the source")
    tree = parse_xml(remote.content)
    body = _compact("".join("".join(node.itertext()) for node in tree if node.tag != "title"))
    parser = MarkdownIt("commonmark").enable(["table", "strikethrough"])
    fragments = []
    images = 0
    expected = converted.markdown
    if converted.mermaids:
        expected = re.sub(
            r'<whiteboard type="mermaid">.*?</whiteboard>', "\n\n", expected, flags=re.DOTALL
        )
    for token in parser.parse(expected):
        if token.type in ("fence", "code_block"):
            fragments.append(token.content)
        if token.type == "inline":
            for child in token.children:
                if child.type in ("text", "code_inline"):
                    fragments.append(child.content)
                elif child.type == "image":
                    images += 1
    offset = 0
    for fragment in fragments:
        text = _compact(fragment)
        if not text:
            continue
        index = body.find(text, offset)
        if index < 0:
            raise LarkError("Readback is missing expected text or changed its order")
        offset = index + len(text)
    if len(tree.findall(".//img")) < images:
        raise LarkError("Readback is missing images")
    if len(tree.findall(".//whiteboard")) < converted.mermaids:
        raise LarkError(
            "Readback is missing diagrams. Review the pending record before retrying with --keep-mermaid."
        )
