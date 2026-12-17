"""ENV-08: the README opens with the story, short enough to read in two minutes, and true.

"True" is the part a reviewer can't check in two minutes: the counts in the story are compared
with the files they count, and every local link must lead to a file.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
STORY = README[:README.index("\n## ")]

pytestmark = pytest.mark.req("ENV-08")


def test_the_story_comes_first_and_fits_in_two_minutes() -> None:
    assert len(re.findall(r"\S+", STORY)) <= 400  # about two minutes at 200 words a minute


def test_the_story_says_what_was_found_what_is_not_measured_and_where_the_evidence_is() -> None:
    for part in ("**What the tests found.**", "**What is not measured.**", "**Evidence.**"):
        assert part in STORY
    assert "AGT-D8" in STORY and "gate/accept.json" in STORY
    assert "/releases/tag/v1.0.0" in STORY


def test_the_storys_counts_are_the_repos() -> None:
    requirements = len((ROOT / "docs" / "requirements.csv").read_text(encoding="utf-8").strip().splitlines()) - 1
    findings = len(re.findall(r"^## F-\d+:", (ROOT / "docs" / "findings.md").read_text(encoding="utf-8"), re.MULTILINE))
    assert f"Each of the {requirements} requirements has a test" in STORY
    assert f"{findings} findings" in STORY


def test_every_local_link_in_the_story_leads_to_a_file() -> None:
    links = [t for t in re.findall(r"\]\(([^)#]+)", STORY) if not t.startswith("http")]
    assert links
    for target in links:
        assert (ROOT / target).exists(), target
