"""Release notes come from CHANGELOG.md."""

import os
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from release_notes import build_notes, main, sections  # noqa: E402

SAMPLE = """# Changelog

## [Unreleased]
### Added
- Something new

## [0.2.0] - 2026-12-20
### Added
- QA and UAT workflows
### Fixed
- A bug

## [0.1.0] - 2026-12-06
### Added
- First version
"""


def test_sections_are_split_by_version():
    found = sections(SAMPLE)
    assert list(found) == ["Unreleased", "0.2.0", "0.1.0"]
    assert found["0.2.0"][0] == "- 2026-12-20"
    assert "QA and UAT workflows" in found["0.2.0"][1] and "First version" not in found["0.2.0"][1]


def test_version_section_is_used_for_its_tag():
    notes, warning = build_notes(SAMPLE, "v0.2.0")
    assert warning is None
    assert notes.startswith("Duckomo™ v0.2.0, released 2026-12-20\n")
    assert "### Fixed\n- A bug" in notes
    assert "Something new" not in notes and "First version" not in notes


def test_missing_version_falls_back_to_unreleased_with_warning():
    notes, warning = build_notes(SAMPLE, "v0.3.0")
    assert "no [0.3.0] section" in warning
    assert notes.startswith("> ") and "Something new" in notes


def test_nothing_to_release_is_an_error():
    with pytest.raises(ValueError):
        build_notes("# Changelog\n\n## [Unreleased]\n\n## [0.1.0] - 2026-12-06\n", "v0.2.0")


def test_real_changelog_has_notes_for_first_release(capsys):
    assert main(["v0.1.0", "--changelog", os.path.join(ROOT, "CHANGELOG.md")]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Duckomo™ v0.1.0, released 2026-12-06")
    assert "Data contract and roadmap" in out


def test_real_changelog_has_notes_for_the_current_version(capsys):
    import tomllib

    with open(os.path.join(ROOT, "pyproject.toml"), "rb") as f:
        version = tomllib.load(f)["project"]["version"]
    assert main([f"v{version}", "--changelog", os.path.join(ROOT, "CHANGELOG.md")]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith(f"Duckomo™ v{version}, released ")
    assert "::warning" not in captured.err  # the version has its own section, no Unreleased fallback
