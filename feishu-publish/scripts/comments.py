from __future__ import annotations

import copy
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_WARNING_KEYS = ("warnings", "warning", "_notice", "notice", "notices")


class CommentArchiveError(RuntimeError):
    pass


def _validate_page(data: Any, label: str) -> tuple[list[Any], bool, str]:
    if not isinstance(data, dict):
        raise CommentArchiveError(f"{label}: expected a data object")
    for key in _WARNING_KEYS:
        if key in data and data[key] not in (None, "", [], {}):
            raise CommentArchiveError(f"{label}: warning reported")
    items = data.get("items")
    if not isinstance(items, list):
        raise CommentArchiveError(f"{label}: incomplete data, missing items list")
    if data.get("count", len(items)) != len(items):
        raise CommentArchiveError(f"{label}: incomplete page")
    has_more = data.get("has_more")
    if not isinstance(has_more, bool):
        raise CommentArchiveError(f"{label}: incomplete pagination, missing has_more")
    page_token = data.get("page_token")
    if page_token is None:
        page_token = ""
    elif not isinstance(page_token, str):
        raise CommentArchiveError(f"{label}: invalid page_token")
    if has_more and not page_token:
        raise CommentArchiveError(f"{label}: incomplete pagination, has_more without page_token")
    return items, has_more, page_token


def _collect_pages(call, base_args: tuple[str, ...], label: str) -> list[dict]:
    collected: list[dict] = []
    token: str | None = None
    seen_tokens: set[str] = set()
    while True:
        args = list(base_args)
        if token is not None:
            args.extend(["--page-token", token])
        data = call(*args)
        items, has_more, next_token = _validate_page(data, label)
        for item in items:
            if not isinstance(item, dict):
                raise CommentArchiveError(f"{label}: incomplete data, item is not an object")
            collected.append(copy.deepcopy(item))
        if not has_more:
            field = "comment_id" if label == "list-comments" else "reply_id"
            ids = [item.get(field) for item in collected]
            if not all(isinstance(i, str) and i for i in ids) or len(ids) != len(set(ids)):
                raise CommentArchiveError(f"{label}: missing or duplicate IDs")
            return collected
        if next_token in seen_tokens:
            raise CommentArchiveError(f"{label}: pagination repeated page_token")
        seen_tokens.add(next_token)
        token = next_token


def list_comments(call, url: str) -> list[dict]:
    items = _collect_pages(
        call,
        (
            "drive",
            "+list-comments",
            "--url",
            url,
            "--solved-status",
            "all",
            "--need-relation",
            "--page-size",
            "100",
        ),
        "list-comments",
    )
    comments: list[dict] = []
    for item in items:
        has_more = item.get("has_more")
        if not isinstance(has_more, bool):
            raise CommentArchiveError("list-comments: item missing has_more")
        reply_list = item.get("reply_list")
        if not isinstance(reply_list, dict) or not isinstance(reply_list.get("replies"), list):
            raise CommentArchiveError("list-comments: item missing reply_list.replies")
        if not has_more and not reply_list.get("has_more"):
            comments.append(item)
            continue
        comment_id = item.get("comment_id")
        replies = _collect_pages(
            call,
            (
                "drive",
                "+list-replies",
                "--url",
                url,
                "--comment-id",
                comment_id,
                "--page-size",
                "100",
            ),
            "list-replies",
        )
        initial_replies = reply_list["replies"]
        if not all(isinstance(reply, dict) for reply in initial_replies) or not {
            reply.get("reply_id") for reply in initial_replies
        }.issubset({reply["reply_id"] for reply in replies}):
            raise CommentArchiveError("list-replies: incomplete data, replies disappeared")
        item["reply_list"]["replies"] = replies
        item["reply_list"]["has_more"] = False
        item["has_more"] = False
        comments.append(item)
    for item in comments:
        replies = item["reply_list"]["replies"]
        if not replies or not all(
            isinstance(reply, dict) and reply.get("reply_id") and reply.get("content")
            for reply in replies
        ):
            raise CommentArchiveError("Incomplete comment thread")
        if len({reply["reply_id"] for reply in replies}) != len(replies):
            raise CommentArchiveError("Duplicate reply IDs")
    return comments


def _ensure_private_directory(path: Path) -> None:
    if path.is_symlink():
        raise CommentArchiveError(f"refusing to use symlink directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not path.is_dir():
        raise CommentArchiveError(f"archive path is not a directory: {path}")
    os.chmod(path, 0o700)


def _write_private_file(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, 0o600)
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise


def _format_time(value: Any) -> str:
    if value is None or value == "":
        return "unknown"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        seconds = float(value)
        if abs(seconds) >= 100_000_000_000:
            seconds /= 1000.0
        try:
            stamp = datetime.fromtimestamp(seconds, UTC)
            return stamp.strftime("%Y-%m-%d %H:%M:%S UTC")
        except (OverflowError, OSError, ValueError):
            return str(value)
    text = str(value).strip()
    if text.isdigit():
        return _format_time(int(text))
    try:
        stamp = datetime.fromisoformat(text)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        return stamp.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    except ValueError:
        return text


def _element_text(element: Any) -> str:
    if isinstance(element, str):
        return element
    if not isinstance(element, dict):
        return str(element)
    text_run = element.get("text_run")
    if isinstance(text_run, dict) and isinstance(text_run.get("text"), str):
        return text_run["text"]
    for link_key in ("docs_link", "link"):
        link = element.get(link_key)
        if isinstance(link, dict):
            url = link.get("url") or link.get("href")
            if isinstance(url, str):
                return url
        elif isinstance(link, str):
            return link
    for person_key in ("person", "mention"):
        person = element.get(person_key)
        if isinstance(person, dict):
            ident = person.get("user_id") or person.get("open_id") or person.get("id")
            if ident:
                return f"@{ident}"
    if isinstance(element.get("text"), str):
        return element["text"]
    return json.dumps(element, ensure_ascii=False, sort_keys=True)


def _content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        elements = content.get("elements")
        if isinstance(elements, list):
            text = "".join(_element_text(element) for element in elements)
            if text:
                return text
        if isinstance(content.get("text"), str):
            return content["text"]
        if isinstance(content.get("title"), str):
            return content["title"]
        return json.dumps(content, ensure_ascii=False, sort_keys=True)
    if isinstance(content, list):
        return "".join(_element_text(element) for element in content)
    return str(content)


def _render_markdown(comments: list[dict]) -> str:
    lines = ["# Feishu comments", ""]
    for index, item in enumerate(comments, start=1):
        replies = item["reply_list"]["replies"]
        status = {True: "yes", False: "no"}.get(item.get("is_solved"), "unknown")
        lines.extend([f"## Thread {index} ({item['comment_id']})", "", f"Solved: {status}", ""])
        if item.get("quote"):
            lines.extend("> " + line for line in _content_text(item["quote"]).splitlines())
            lines.append("")
        for number, reply in enumerate(replies):
            author = reply.get("user_id", "unknown")
            created = _format_time(reply.get("create_time"))
            label = f"Reply {number}" if number else "Comment"
            lines.extend([f"### {label} · {author} · {created}", ""])
            lines.extend("    " + line for line in _content_text(reply["content"]).splitlines())
            lines.append("")
    return "\n".join(lines)


def archive_comments(comments: list[dict], directory: Path) -> Path | None:
    if not comments:
        return None
    if not isinstance(comments, list):
        raise CommentArchiveError("comments: expected a list")
    for comment in comments:
        if not isinstance(comment, dict):
            raise CommentArchiveError("comments: expected every comment to be an object")
    try:
        json_text = json.dumps(comments, ensure_ascii=False, indent=2) + "\n"
    except (TypeError, ValueError) as exc:
        raise CommentArchiveError(f"comments: cannot serialize archive: {exc}") from exc
    markdown_text = _render_markdown(comments)

    root = Path(directory)
    _ensure_private_directory(root)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = root / timestamp
    suffix = 1
    while target.exists() or target.is_symlink():
        target = root / f"{timestamp}-{suffix}"
        suffix += 1
    target.mkdir(mode=0o700)
    os.chmod(target, 0o700)
    _write_private_file(target / "comments.json", json_text)
    _write_private_file(target / "comments.md", markdown_text)
    return target
