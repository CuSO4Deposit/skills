from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

import feishu
from comments import archive_comments, list_comments
from convert import convert
from frontmatter import read_document
from state import State, read_json, snapshot


def preflight(document):
    path = document.path
    if not path.stat().st_mode & 0o222 or not os.access(path, os.W_OK):
        raise PermissionError(f"Source is read-only: {path}")
    with tempfile.NamedTemporaryFile(dir=path.parent):
        pass


def plan(document, remote, last, current, force):
    if remote is None:
        return "create"
    if not force:
        if document.revision is None:
            return "adopt"
        if document.revision != remote.revision:
            return "conflict"
        if last:
            original = Path(last["path"])
            if original != document.path and original.exists():
                return "copy"
            if last["revision"] == remote.revision and last["snapshot"] == current:
                return "skip"
    return "overwrite"


def recover(call, state, pending, document, converted, current, dry_run):
    print(f"Pending publication: {state.pending}")
    receipt = pending.get("receipt")
    if not receipt:
        raise RuntimeError(
            "Previous write outcome unknown. Check Feishu before clearing the pending record."
        )
    print(f"Target: {receipt['url']} (revision {receipt['revision']})")
    if pending.get("incomplete"):
        raise RuntimeError("Previous write was incomplete or warned. Inspect the remote document.")
    binding = (document.url, document.revision)
    if (
        pending["path"] != str(document.path)
        or current != pending["snapshot"]
        or binding
        not in ((pending["url"], pending["revision"]), (receipt["url"], receipt["revision"]))
    ):
        raise RuntimeError("Local source or binding changed. Review before recovering.")
    feishu.verify(call, receipt, converted)
    if dry_run:
        print("Plan: recover local binding only")
    else:
        state.finish(document, receipt, current)
        print(f"Recovered: {receipt['url']}")
    return 0


def describe(document, converted, remote, action):
    print(f"Title: {converted.title}")
    if remote:
        print(f"Target: {document.url} ({remote.title})")
        print(f"Revision: local {document.revision}, remote {remote.revision}")
    else:
        print("Target: new personal document")
    print(f"Plan: {action}")
    print(
        f"Local images: {len(converted.images)}, diagrams: {converted.mermaids}, "
        f"converted links: {converted.links}"
    )


def publish(args, call=None):
    path = args.file.resolve(strict=True)
    if path.suffix.lower() not in (".md", ".markdown", ".mdown", ".mkd") or not path.is_file():
        raise ValueError("Expected one Markdown file")
    state = State(path)
    with state.lock(args.dry_run):
        document = read_document(path)
        converted = convert(document, render_mermaid=not args.keep_mermaid)
        for warning in converted.warnings:
            print(f"Warning: {warning}", file=sys.stderr)
        if not converted.markdown.strip():
            raise ValueError("Refusing to publish an empty body")
        if not args.dry_run:
            preflight(document)
        current = snapshot(document, converted)
        pending = read_json(state.pending)
        if pending is not None:
            return recover(
                call or feishu.Lark(path.parent),
                state,
                pending,
                document,
                converted,
                current,
                args.dry_run,
            )
        remote = last = None
        if document.url and not args.new:
            call = call or feishu.Lark(path.parent)
            remote = feishu.fetch(call, document.url)
            last = state.last(remote.document_id)
        action = plan(document, remote, last, current, args.force)
        describe(document, converted, remote, action)
        if action == "skip":
            if not args.dry_run and last["path"] != str(path):
                state.remember(document, remote.document_id, remote.revision, current)
            return 0
        if action in ("conflict", "copy", "adopt"):
            if action == "conflict":
                print(feishu.conflict_diff(call, document.url, remote, document.revision))
            elif action == "copy":
                print(f"Another source exists: {last['path']}")
            print(
                "Stopped. Confirm the exact target before using --force, or use --new for a separate document."
            )
            return 2

        if remote:
            comments = list_comments(call, document.url)
            if not remote.comment_ids.issubset({item["comment_id"] for item in comments}):
                raise RuntimeError("Drive did not return all comments visible in the document")
            print(f"Comment threads: {len(comments)}")
            if not args.dry_run and comments:
                archive = archive_comments(comments, state.data / remote.document_id)
                if not archive:
                    raise RuntimeError("Comments not archived")
                print(f"Comment archive: {archive}")
        if args.dry_run:
            return 0

        call = call or feishu.Lark(path.parent)
        fresh = read_document(path)
        if (
            fresh != document
            or snapshot(fresh, convert(fresh, render_mermaid=not args.keep_mermaid)) != current
        ):
            raise RuntimeError("Source or resources changed during preparation")
        state.begin(document, current)
        try:
            result = feishu.write(call, document.url, remote, converted)
            receipt = feishu.receipt(result, document.url, remote)
            incomplete = bool(
                result.get("warnings") or result.get("result", "success") != "success"
            )
            state.record(receipt, incomplete)
            print(f"Written: {receipt['url']} (revision {receipt['revision']})")
            feishu.verify(call, receipt, converted)
            if incomplete:
                raise RuntimeError(
                    "Feishu returned warnings or partial success. Review before continuing."
                )
            state.finish(document, receipt, current)
        except Exception:
            print(f"Recovery record: {state.pending}", file=sys.stderr)
            raise
        print(f"Verified: {receipt['url']}")
        return 0


def main(argv=None, *, call=None):
    parser = argparse.ArgumentParser(
        prog="publish-to-feishu", description="Publish a single Markdown file to Feishu."
    )
    parser.add_argument("file", type=Path)
    parser.add_argument(
        "--dry-run", action="store_true", help="preview without modifying files or Feishu"
    )
    parser.add_argument("--keep-mermaid", action="store_true", help="keep Mermaid as source code")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--force", action="store_true", help="approve overwrite of the current target revision"
    )
    mode.add_argument(
        "--new", action="store_true", help="create a new document and replace the local binding"
    )
    args = parser.parse_args(argv)
    try:
        return publish(args, call)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
