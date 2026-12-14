"""
Build GitHub release notes for a version tag from CHANGELOG.md (Keep a Changelog format).

    python scripts/release_notes.py v0.2.0 > notes.md

Uses the `## [0.2.0]` section. If that section does not exist yet, it falls back to
`## [Unreleased]` and puts a warning at the top, so the draft release is still created and
the gap is obvious when reviewing it. Exits 1 only when neither section has any entries.
"""

import argparse
import re
import sys

HEADING = re.compile(r"^## \[(?P<name>[^\]]+)\](?P<rest>.*)$")


def sections(text):
    """Map section name (version or 'Unreleased') to (heading rest, body)."""
    found, name, rest, body = {}, None, "", []
    for line in text.splitlines():
        m = HEADING.match(line)
        if m:
            if name is not None:
                found[name] = (rest, "\n".join(body).strip())
            name, rest, body = m["name"].strip(), m["rest"].strip(), []
        elif name is not None:
            body.append(line)
    if name is not None:
        found[name] = (rest, "\n".join(body).strip())
    return found


def build_notes(changelog, tag):
    """Return (notes, warning). warning is None when the version section exists."""
    version = tag[1:] if tag.startswith("v") else tag
    found = sections(changelog)
    if version in found and found[version][1]:
        rest, body = found[version]
        date = rest.lstrip("- ").strip()
        header = f"Duckomo™ {tag}" + (f", released {date}" if date else "")
        return f"{header}\n\n{body}\n", None
    if found.get("Unreleased", ("", ""))[1]:
        warning = (
            f"CHANGELOG.md has no [{version}] section, so these notes are the Unreleased entries. "
            f"Add a [{version}] section before publishing this release."
        )
        return f"> {warning}\n\nDuckomo™ {tag}\n\n{found['Unreleased'][1]}\n", warning
    raise ValueError(f"CHANGELOG.md has no entries for [{version}] or [Unreleased]")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Release notes for a tag from CHANGELOG.md")
    ap.add_argument("tag", help="version tag, for example v0.2.0")
    ap.add_argument("--changelog", default="CHANGELOG.md")
    args = ap.parse_args(argv)
    with open(args.changelog, encoding="utf-8") as f:
        text = f.read()
    try:
        notes, warning = build_notes(text, args.tag)
    except ValueError as exc:
        sys.stderr.write(f"[release] {exc}\n")
        return 1
    if warning:
        # Shows up as a yellow annotation on the workflow run.
        sys.stderr.write(f"::warning title=Release notes::{warning}\n")
    sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
