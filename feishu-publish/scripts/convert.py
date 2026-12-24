from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from frontmatter import FrontmatterError, MarkdownDocument, read_document
from markdown_it import MarkdownIt
from markdown_it.helpers import parseLinkDestination, parseLinkLabel, parseLinkTitle
from markdown_it.rules_inline import StateInline


class ConversionError(ValueError):
    """The Markdown document cannot be converted safely."""


@dataclass(frozen=True)
class ConversionResult:
    title: str
    markdown: str
    warnings: list[str] = field(default_factory=list)
    images: list[Path] = field(default_factory=list)
    links: int = 0
    mermaids: int = 0


@dataclass
class _State:
    source_dir: Path
    warnings: list[str]
    images: list[Path]
    links: int = 0
    mermaids: int = 0


_MARKDOWN = MarkdownIt("commonmark").enable("table")
_NEWLINE_RE = re.compile(r"\r\n|\n|\r")
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_URI_AUTOLINK_RE = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*>")
_EMAIL_AUTOLINK_RE = re.compile(
    r"<[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*>"
)
_XML_TAG_START_RE = re.compile(r"</?[A-Za-z_:][A-Za-z0-9:._-]*(?=\s|>|/>)")
_BLANK_LINE_RE = re.compile(r"(?:\r\n|\r|\n)[ \t]*(?:\r\n|\r|\n)")


def convert(document: MarkdownDocument, *, render_mermaid: bool = True) -> ConversionResult:
    title, working = _resolve_title_and_body(document)
    state = _State(source_dir=Path(document.path).resolve().parent, warnings=[], images=[])
    markdown = _convert_blocks(working, state, render_mermaid=render_mermaid)
    return ConversionResult(
        title=title,
        markdown=markdown,
        warnings=state.warnings,
        images=state.images,
        links=state.links,
        mermaids=state.mermaids,
    )


def _line_starts(text: str) -> list[int]:
    return [0] + [match.end() for match in _NEWLINE_RE.finditer(text)]


def _line_slice(text: str, starts: list[int], index: int) -> str:
    if index >= len(starts):
        return ""
    start = starts[index]
    end = starts[index + 1] if index + 1 < len(starts) else len(text)
    return text[start:end]


def _map_offsets(token_map: list[int], starts: list[int], text_length: int) -> tuple[int, int]:
    start_line, end_line = token_map
    start = starts[start_line] if start_line < len(starts) else text_length
    end = starts[end_line] if end_line < len(starts) else text_length
    return start, end


def _inline_text(token) -> str:
    if token is None:
        return ""
    if token.children:
        parts: list[str] = []
        for child in token.children:
            if child.type in ("text", "code_inline"):
                parts.append(child.content)
            elif child.type in ("softbreak", "hardbreak"):
                parts.append(" ")
            elif child.type == "image":
                parts.append(child.content or (child.attrGet("alt") or ""))
            elif child.children:
                parts.append(_inline_text(child))
        return "".join(parts)
    return token.content or ""


def _resolve_title_and_body(document: MarkdownDocument) -> tuple[str, str]:
    body = document.body
    tokens = _MARKDOWN.parse(body)
    h1_map: list[int] | None = None
    h1_text = ""
    if tokens and tokens[0].type == "heading_open" and tokens[0].tag == "h1" and tokens[0].map:
        h1_map = tokens[0].map
        inline = next((token for token in tokens[1:] if token.type == "inline"), None)
        if inline and not any(
            child.type in ("image", "html_inline") for child in inline.children or []
        ):
            h1_text = _inline_text(inline).strip()

    front_title = document.title
    if front_title is not None:
        title = front_title
    elif h1_text:
        title = h1_text
    else:
        title = Path(document.path).stem

    remove_h1 = (
        h1_map is not None
        and bool(h1_text)
        and (front_title is None or h1_text == front_title.strip())
    )
    if not remove_h1:
        return title, body

    starts = _line_starts(body)
    heading_start, heading_end = h1_map
    remove_end_line = heading_end
    while remove_end_line < len(starts) and not _line_slice(body, starts, remove_end_line).strip():
        remove_end_line += 1
    end = starts[remove_end_line] if remove_end_line < len(starts) else len(body)
    start = (
        0
        if all(not _line_slice(body, starts, index).strip() for index in range(heading_start))
        else starts[heading_start]
    )
    return title, body[:start] + body[end:]


def _newline(text: str) -> str:
    if "\r\n" in text:
        return "\r\n"
    if "\r" in text:
        return "\r"
    return "\n"


def _is_mermaid(token) -> bool:
    info = (token.info or "").strip()
    return bool(info) and info.split()[0].lower() == "mermaid"


def _render_mermaid(block_text: str, content: str, newline: str) -> str:
    indent_match = re.match(r"[ \t]*", block_text)
    indent = indent_match.group(0) if indent_match else ""
    source = content.replace("\r\n", "\n").replace("\r", "\n")
    escaped = html.escape(source, quote=False).replace("\n", newline)
    if escaped and not escaped.endswith(newline):
        escaped += newline
    if not escaped:
        escaped = newline
    trailing = newline if block_text.endswith(("\n", "\r")) else ""
    return f'{indent}<whiteboard type="mermaid">{newline}{escaped}{indent}</whiteboard>{trailing}'


def _convert_blocks(text: str, state: _State, *, render_mermaid: bool) -> str:
    env = {}
    tokens = _MARKDOWN.parse(text, env)
    starts = _line_starts(text)
    blocks: list[tuple[int, int, str | None]] = []
    image_sources = {
        child.attrGet("src")
        for token in tokens
        for child in token.children or []
        if child.type == "image"
    }
    for ref in env.get("references", {}).values():
        start, end = _map_offsets(ref["map"], starts, len(text))
        original = text[start:end]
        href = ref["href"]
        if not href or _scheme_of(href) or href.startswith(("//", "#")):
            continue
        colon = original.find("]:")
        if colon < 0:
            raise ConversionError("Cannot safely convert a reference definition")
        offset = colon + 2
        while offset < len(original) and original[offset].isspace():
            offset += 1
        target = parseLinkDestination(original, offset, len(original))
        if not target.ok:
            raise ConversionError("Invalid link reference")
        transform = _convert_image if href in image_sources else _convert_link
        replacement = transform("", "", target.str, "", state)
        if replacement:
            destination = replacement.split("](", 1)[1][:-1]
            blocks.append((start + offset, start + target.pos, destination))
    for token in tokens:
        if token.type not in ("fence", "code_block") or not token.map:
            continue
        start, end = _map_offsets(token.map, starts, len(text))
        if token.type == "fence" and _is_mermaid(token):
            if render_mermaid and token.level == 0 and token.content.strip():
                replacement = _render_mermaid(text[start:end], token.content, _newline(text))
                blocks.append((start, end, replacement))
                state.mermaids += 1
            else:
                state.warnings.append(
                    "mermaid rendering unavailable or disabled, preserving mermaid fence"
                )
                blocks.append((start, end, None))
        else:
            blocks.append((start, end, None))

    blocks.sort(key=lambda block: block[0])
    pieces: list[str] = []
    cursor = 0
    for start, end, replacement in blocks:
        if start < cursor:
            continue
        pieces.append(_convert_inline(text[cursor:start], state))
        pieces.append(text[start:end] if replacement is None else replacement)
        cursor = end
    pieces.append(_convert_inline(text[cursor:], state))
    return "".join(pieces)


def _convert_inline(text: str, state: _State) -> str:
    output: list[str] = []
    inline = StateInline(text, _MARKDOWN, {}, [])
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "`":
            run_end = index
            while run_end < length and text[run_end] == "`":
                run_end += 1
            close_end = _find_code_span_end(text, index, run_end - index)
            if close_end is None:
                output.append(text[index:run_end])
                index = run_end
            else:
                output.append(text[index:close_end])
                index = close_end
            continue
        if char == "\\" and index + 1 < length:
            output.append(text[index : index + 2])
            index += 2
            continue
        if char == "!" and index + 1 < length and text[index + 1] == "[":
            parsed = _parse_bracketed_inline(inline, index + 1)
            if parsed is not None:
                label, destination, tail, end = parsed
                if _XML_TAG_START_RE.search(label):
                    raise ConversionError("XML markup in an image caption is unsupported")
                output.append(_convert_image(text[index:end], label, destination, tail, state))
                index = end
                continue
            output.append("!")
            index += 1
            continue
        if char == "[":
            parsed = _parse_bracketed_inline(inline, index)
            if parsed is not None:
                label, destination, tail, end = parsed
                safe_label = (
                    _convert_inline(label, state) if "[" in label or "<" in label else label
                )
                original = "[" + safe_label + text[index + 1 + len(label) : end]
                output.append(_convert_link(original, safe_label, destination, tail, state))
                index = end
                continue
            output.append("[")
            index += 1
            continue
        if char == "<":
            autolink_end = _autolink_end(text, index)
            if autolink_end is not None:
                output.append(text[index:autolink_end])
                index = autolink_end
                continue
            markup_end = _raw_markup_end(text, index)
            if markup_end is not None:
                output.append(html.escape(text[index:markup_end], quote=False))
                index = markup_end
                continue
            output.append("<")
            index += 1
            continue
        output.append(char)
        index += 1
    return "".join(output)


def _find_code_span_end(text: str, start: int, run_length: int) -> int | None:
    index = start + run_length
    length = len(text)
    while index < length:
        if text[index] == "`":
            end = index
            while end < length and text[end] == "`":
                end += 1
            if end - index == run_length:
                if _BLANK_LINE_RE.search(text, start, end):
                    return None
                return end
            index = end
        else:
            index += 1
    return None


def _parse_bracketed_inline(inline, bracket_index):
    text = inline.src
    close = parseLinkLabel(inline, bracket_index)
    if close < 0 or not text.startswith("(", close + 1):
        return None
    label = text[bracket_index + 1 : close]
    start = close + 2
    while start < len(text) and text[start].isspace():
        start += 1
    if text.startswith(")", start):
        return label, "", "", start + 1
    target = parseLinkDestination(text, start, len(text))
    if not target.ok:
        return None
    cursor = target.pos
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    if cursor > target.pos and not text.startswith(")", cursor):
        title = parseLinkTitle(text, cursor, len(text))
        if not title.ok:
            return None
        cursor = title.pos
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
    if not text.startswith(")", cursor):
        return None
    tail = text[target.pos : cursor]
    if _XML_TAG_START_RE.search(tail):
        raise ConversionError("XML markup in a link title is unsupported")
    return label, target.str, tail, cursor + 1


def _scheme_of(destination: str) -> str | None:
    match = _SCHEME_RE.match(destination)
    return match.group(1) if match else None


def _format_destination(destination: str) -> str:
    if not any(char.isspace() or char in "()<>" for char in destination):
        return destination
    escaped = (
        destination.replace("<", "%3C")
        .replace(">", "%3E")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
    )
    return f"<{escaped}>"


def _decode_local_path(value: str) -> str:
    try:
        return unquote(value, errors="strict")
    except UnicodeDecodeError as exc:
        raise ConversionError(f"invalid percent-encoding in local path: {value}") from exc


def _resolve_local(source_dir: Path, destination: str, kind: str) -> Path:
    if destination.startswith("@"):
        raise ConversionError(f"raw local attachment reference is not allowed: {destination}")
    decoded = _decode_local_path(destination)
    if not decoded:
        raise ConversionError(f"empty {kind} path")
    candidate = Path(decoded)
    if candidate.is_absolute():
        raise ConversionError(f"expected a relative {kind} path: {destination}")
    candidate = source_dir / candidate
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConversionError(f"invalid {kind} path: {destination}") from exc
    if kind == "image" and not resolved.is_relative_to(source_dir):
        raise ConversionError(f"{kind} path is outside the document directory: {destination}")
    return resolved


def _split_suffix(destination: str) -> tuple[str, str]:
    end = len(destination)
    for marker in ("?", "#"):
        found = destination.find(marker)
        if found != -1 and found < end:
            end = found
    return destination[:end], destination[end:]


def _convert_image(original: str, label: str, destination: str, tail: str, state: _State) -> str:
    if destination == "":
        raise ConversionError("empty image destination is not supported")
    if destination.startswith("@"):
        raise ConversionError(f"raw local attachment reference is not allowed: {destination}")
    scheme = _scheme_of(destination)
    if scheme is not None:
        if scheme.lower() in ("http", "https"):
            return original
        raise ConversionError(f"unsupported embedded image: {destination}")
    if destination.startswith("//"):
        return original.replace("(//", "(https://", 1)
    if destination.startswith("#"):
        raise ConversionError(f"unsupported embedded image: {destination}")
    resolved = _resolve_local(state.source_dir, destination, "image")
    if not resolved.is_file():
        raise ConversionError(f"image not found: {destination}")
    if resolved.suffix.lower() not in (
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".bmp",
        ".svg",
        ".avif",
        ".heic",
        ".tif",
        ".tiff",
    ):
        raise ConversionError(f"expected a local image: {destination}")
    relative = resolved.relative_to(state.source_dir).as_posix()
    state.images.append(resolved)
    converted = _format_destination("@./" + relative)
    return f"![{label}]({converted}{tail})"


def _convert_link(original: str, label: str, destination: str, tail: str, state: _State) -> str:
    if destination == "" or destination.startswith(("#", "?")):
        return original
    if destination.startswith("@"):
        raise ConversionError(f"raw local attachment reference is not allowed: {destination}")
    if destination.startswith("//"):
        return original
    scheme = _scheme_of(destination)
    if scheme is not None:
        if scheme.lower() == "file":
            raise ConversionError(f"raw local attachment reference is not allowed: {destination}")
        return original
    local_part, suffix = _split_suffix(destination)
    if local_part == "":
        return original
    if not local_part.lower().endswith((".md", ".markdown")):
        state.warnings.append(f"preserving local link to {destination}: no Feishu target")
        return original
    resolved = _resolve_local(state.source_dir, local_part, "link")
    if not resolved.is_file():
        state.warnings.append(f"preserving link to {destination}: target does not exist")
        return original
    try:
        target_document = read_document(resolved)
    except (FrontmatterError, OSError):
        state.warnings.append(f"preserving link to {destination}: cannot read target metadata")
        return original
    if target_document.url is None:
        state.warnings.append(f"preserving link to {destination}: target has no feishu.url")
        return original
    state.links += 1
    base, _, anchor = target_document.url.partition("#")
    query, fragment, new_anchor = suffix.partition("#")
    if query:
        base += ("&" if "?" in base else "?") + query[1:]
    anchor = new_anchor if fragment else anchor
    converted = _format_destination(base + ("#" + anchor if anchor else ""))
    return f"[{label}]({converted}{tail})"


def _autolink_end(text: str, start: int) -> int | None:
    for pattern in (_URI_AUTOLINK_RE, _EMAIL_AUTOLINK_RE):
        match = pattern.match(text, start)
        if match:
            return match.end()
    return None


def _find_tag_end(text: str, start: int) -> int | None:
    quote: str | None = None
    index = start + 1
    length = len(text)
    while index < length:
        char = text[index]
        if quote is not None:
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == ">":
            return index + 1
        index += 1
    return None


def _raw_markup_end(text: str, start: int) -> int | None:
    if text.startswith("<!--", start):
        end = text.find("-->", start + 4)
        return len(text) if end == -1 else end + 3
    if text.startswith("<![CDATA[", start):
        end = text.find("]]>", start + 9)
        return len(text) if end == -1 else end + 3
    if text.startswith("<?", start):
        end = text.find("?>", start + 2)
        return len(text) if end == -1 else end + 2
    if text.startswith("<!", start):
        return _find_tag_end(text, start)
    if _XML_TAG_START_RE.match(text, start) is None:
        return None
    return _find_tag_end(text, start)
