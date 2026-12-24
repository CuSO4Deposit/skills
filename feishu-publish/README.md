# feishu-publish

Publish one UTF-8 Markdown file at a time. Local Markdown is authoritative.
The first publication creates a personal Feishu document. Later publications
can replace the entire bound document, including its original block IDs.

## Running

```sh
publish-to-feishu --dry-run design.md
publish-to-feishu design.md
```

From this directory, `nix run . -- /absolute/path/to/design.md` runs the
same command. The standalone package includes Python and a fallback
`lark-cli`. Home Manager can import `default.nix` with its own package set.
For a non-Nix installation use Python 3.11+ on Linux or macOS, install
`ruamel.yaml` and `markdown-it-py` and run `python3 scripts/publish.py design.md`.
Use an authenticated Feishu user with access to Docs and Drive comments.
Set `LARK_CLI_BIN` to override the executable.

## Binding and conversion

The script strips YAML from the published body. It writes the binding back
after verification, preserving unrelated fields and comments. YAML formatting
may be normalized. No binding is needed to start.

```yaml
---
title: Design
feishu:
  url: https://example.feishu.cn/docx/DocumentToken
  revision: 42
---
```

- A URL without a revision requires approval to adopt the document.
  Both `/docx/` and `/wiki/` links are supported.
- A revision without a URL is invalid. A changed remote revision stops
  publication and shows a diff when history is available.
- `--force` approves overwrite of the current remote version. The script still
  passes that version to Feishu and requires a successful comment archive.
- `--new` creates and binds a new document, leaving the old one alone.
- The title comes from `title`, an opening H1 or the filename. A matching
  opening H1 is omitted from the published body.
- Keep local images inside the document directory or its subdirectories.
  The CLI downloads HTTP(S) images. Relative links to other Markdown files
  use their bound URLs when available. Unbound links produce warnings.
- Mermaid fences become whiteboards. Use `--keep-mermaid` for source code.
  Nested or empty diagrams stay as code. Arbitrary DocxXML is escaped.
  Feishu can render Markdown differently, particularly tables and formulas.

## State

Under `$XDG_DATA_HOME/publish-to-feishu` (default
`~/.local/share/publish-to-feishu`), each overwrite with visible comments
gets a private `<document-id>/<timestamp>/` directory containing
`comments.json` and `comments.md`. The script requests resolved and
unresolved threads and all pages of replies. These archives preserve
discussion data. They cannot reattach original comments. Comments added
during the gap between listing and writing may be missed.

The private cache under `$XDG_CACHE_HOME/publish-to-feishu` (default
`~/.cache/publish-to-feishu`) includes plaintext source and rendered text,
local image digests, the source path and last revision. Deleting it disables
skip and copy detection until the next successful publish. Remote revision
checks still apply. Remote image contents are not polled for changes.

## Recovery

On an uncertain write, the command prints a private JSON record in
`pending/`. A second invocation with the original file and flags checks
the saved result and attempts local recovery without another remote write.
Preview recovery with `--dry-run`. The record contains the source snapshot.

If the result is unknown, incomplete, or has changed, inspect Feishu first.
Check whether a new document exists before publishing again. Compare the
document, local file and record. Only after resolving the discrepancy, move
the record aside and, if needed, bind the confirmed URL without a revision
to request adoption. Never force a second overwrite to diagnose a failure.

## Tests

```sh
nix run .#python -- -B -m unittest discover -s tests
```

The tests use temporary files and simulated CLI responses. They do not
connect to a Feishu account.
