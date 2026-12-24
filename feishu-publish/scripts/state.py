from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


def snapshot(document, converted) -> dict:
    images = {}
    for path in converted.images:
        with Path(path).open("rb") as image:
            images[str(path)] = hashlib.file_digest(image, "sha256").hexdigest()
    return {
        "body": document.body,
        "title": converted.title,
        "markdown": converted.markdown,
        "images": images,
    }


def read_json(path):
    try:
        value = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    if not isinstance(value, dict):
        raise TypeError(f"Invalid state at {path}")
    return value


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(json.dumps(value, ensure_ascii=False).encode())
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


class State:
    def __init__(self, path: Path):
        home = Path.home()
        self.data = Path(os.getenv("XDG_DATA_HOME") or home / ".local/share") / "publish-to-feishu"
        self.cache = Path(os.getenv("XDG_CACHE_HOME") or home / ".cache") / "publish-to-feishu"
        self.path = path
        key = hashlib.sha256(os.fsencode(path)).hexdigest()
        self.pending = self.data / "pending" / f"{key}.json"

    @contextmanager
    def lock(self, dry_run):
        if dry_run:
            yield
            return
        self.data.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.data / ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Another publication is running") from exc
            yield

    def last(self, ident):
        path = self.cache / f"{ident}.json"
        try:
            return read_json(path)
        except (ValueError, TypeError) as exc:
            raise RuntimeError(f"Invalid local cache. Inspect {path} before publishing.") from exc

    def begin(self, document, snapshot):
        save_json(
            self.pending,
            {
                "path": str(document.path),
                "url": document.url,
                "revision": document.revision,
                "snapshot": snapshot,
            },
        )

    def record(self, receipt, incomplete):
        item = read_json(self.pending)
        item.update(receipt=receipt, incomplete=incomplete)
        save_json(self.pending, item)

    def finish(self, document, receipt, snapshot):
        if (document.url, document.revision) != (receipt["url"], receipt["revision"]):
            document.write_back(receipt["url"], receipt["revision"])
        self.remember(document, receipt["id"], receipt["revision"], snapshot)
        self.pending.unlink()

    def remember(self, document, ident, revision, snapshot):
        save_json(
            self.cache / (ident + ".json"),
            {
                "path": str(document.path),
                "revision": revision,
                "snapshot": snapshot,
            },
        )
