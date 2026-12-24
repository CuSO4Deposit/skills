from __future__ import annotations

import io
import os
import re
import stat
import tempfile
from codecs import BOM_UTF8
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from urllib.parse import urlsplit

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import YAMLError


class FrontmatterError(ValueError):
    """The Markdown frontmatter or its metadata is invalid."""


class StaleWriteError(RuntimeError):
    """The Markdown file changed after it was read."""


class BindingState(str, Enum):
    CREATE = "create"
    ADOPT = "adopt"
    SYNC = "sync"


@dataclass(frozen=True)
class MarkdownDocument:
    path: Path
    title: str | None
    body: str
    url: str | None
    revision: int | None
    _source_bytes: bytes = field(repr=False, compare=False)

    @property
    def binding_state(self) -> BindingState:
        if self.url is None:
            return BindingState.CREATE
        if self.revision is None:
            return BindingState.ADOPT
        return BindingState.SYNC

    def write_back(self, url: str, revision: int) -> MarkdownDocument:
        url = _validate_url(url)
        revision = _validate_revision(revision)
        text = self._source_bytes.decode("utf-8-sig")
        updated = _update_feishu_metadata(text, url, revision).encode("utf-8")
        if self._source_bytes.startswith(BOM_UTF8):
            updated = BOM_UTF8 + updated
        document = _parse_document(self.path, updated)
        if document.body != self.body or (document.url, document.revision) != (url, revision):
            raise FrontmatterError("could not safely update the Feishu binding")
        _atomic_write(self.path, updated, self._source_bytes)
        return document


@dataclass(frozen=True)
class _FrontmatterParts:
    opening: str
    yaml: str
    closing: str
    body: str


_NEWLINE_RE = re.compile(r"\r\n|\n|\r")
_DOCUMENT_PATH_RE = re.compile(r"^/(?:docx|wiki)/[A-Za-z0-9_-]+/?$")


def read_document(path: str | os.PathLike[str]) -> MarkdownDocument:
    path = Path(path).resolve(strict=True)
    return _parse_document(path, path.read_bytes())


def _parse_document(path: Path, source: bytes) -> MarkdownDocument:
    try:
        text = source.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FrontmatterError(f"{path} is not valid UTF-8") from exc

    parts = _split_frontmatter(text)
    if parts is None:
        data = None
        body = text
    else:
        data = _load_yaml(parts.yaml)
        body = parts.body

    title, url, revision = _extract_metadata(data)
    return MarkdownDocument(path, title, body, url, revision, source)


_DELIMITER = re.compile(r"(?<![^\r\n])---[ \t]*(?:\r\n|\n|\r|\Z)")


def _split_frontmatter(text: str) -> _FrontmatterParts | None:
    opening = _DELIMITER.match(text)
    if not opening:
        return None
    closing = _DELIMITER.search(text, opening.end())
    if not closing:
        raise FrontmatterError("unterminated YAML frontmatter")
    return _FrontmatterParts(
        opening.group(),
        text[opening.end() : closing.start()],
        closing.group(),
        text[closing.end() :],
    )


def _new_yaml() -> YAML:
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.width = 1_000_000
    return yaml


def _load_yaml(yaml_text: str) -> CommentedMap | None:
    try:
        data = _new_yaml().load(_NEWLINE_RE.sub("\n", yaml_text))
    except YAMLError as exc:
        raise FrontmatterError("invalid YAML frontmatter") from exc
    if data is None and all(
        not line.strip() or line.lstrip().startswith("#") for line in yaml_text.splitlines()
    ):
        return None
    if not isinstance(data, CommentedMap):
        raise FrontmatterError("YAML frontmatter must be a mapping")
    return data


def _validate_url(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise FrontmatterError("feishu.url must be a non-empty string")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise FrontmatterError("feishu.url must not contain whitespace or control characters")
    if any(char in value for char in '<>"\\'):
        raise FrontmatterError("Invalid document URL")
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
    except ValueError as exc:
        raise FrontmatterError("feishu.url is not a valid URL") from exc
    if parts.scheme.lower() != "https" or not parts.netloc or not hostname:
        raise FrontmatterError("feishu.url must be an https URL")
    if parts.username is not None or parts.password is not None:
        raise FrontmatterError("feishu.url must not include credentials")
    if not _DOCUMENT_PATH_RE.match(parts.path):
        raise FrontmatterError("feishu.url must be a /docx/ or /wiki/ document URL")
    return value


def _validate_revision(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise FrontmatterError("feishu.revision must be a positive integer")
    return int(value)


def _extract_metadata(data: CommentedMap | None) -> tuple[str | None, str | None, int | None]:
    if data is None:
        return None, None, None

    title = None
    if "title" in data:
        raw_title = data["title"]
        if not isinstance(raw_title, str) or not raw_title.strip():
            raise FrontmatterError("title must be a non-empty string")
        title = raw_title

    url = None
    revision = None
    if "feishu" in data:
        feishu = data["feishu"]
        if not isinstance(feishu, CommentedMap):
            raise FrontmatterError("feishu must be a mapping")
        if feishu.anchor.value or data.merge or feishu.merge:
            raise FrontmatterError("feishu binding must be an independent mapping")
        if "url" in feishu:
            url = _validate_url(feishu["url"])
        if "revision" in feishu:
            revision = _validate_revision(feishu["revision"])

    if revision is not None and url is None:
        raise FrontmatterError("feishu.revision requires feishu.url")
    return title, url, revision


def _update_feishu_metadata(text: str, url: str, revision: int) -> str:
    match = _NEWLINE_RE.search(text)
    newline = match.group() if match else "\n"
    delimiter = "---" + newline
    parts = _split_frontmatter(text) or _FrontmatterParts(delimiter, "", delimiter, text)
    data = _load_yaml(parts.yaml)
    prefix = ""
    if data is None:
        prefix = parts.yaml
        data = CommentedMap()

    binding = data.setdefault("feishu", CommentedMap())
    binding["url"] = url
    binding["revision"] = revision
    stream = io.StringIO()
    try:
        _new_yaml().dump(data, stream)
    except YAMLError as exc:
        raise FrontmatterError("could not serialize YAML frontmatter") from exc
    header = stream.getvalue().replace("\n", newline)
    return parts.opening + prefix + header + parts.closing + parts.body


def _atomic_write(path: Path, content: bytes, expected: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
            try:
                mode = stat.S_IMODE(path.stat().st_mode)
                current = path.read_bytes()
            except OSError as exc:
                raise StaleWriteError(f"{path} could not be re-read before writeback") from exc
            if current != expected or path.is_symlink():
                raise StaleWriteError(f"{path} changed since it was read")
            if not mode & 0o222 or not os.access(path, os.W_OK):
                raise PermissionError(f"{path} is read-only")
            os.fchmod(handle.fileno(), mode)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
