"""SEC-06: reports://{name} serves files inside reports/ and nothing else, whatever the encoding.

Two layers stand between a URI and the disk: the SDK's ResourceSecurity policy on template
parameters (it refuses `..` components, absolute paths and null bytes after one URL-decode),
and our own `read_report` (a plain lowercase name, a regular file, whose resolved parent is
reports/). Each layer is tested alone, so either one would still hold if the other changed:

- over MCP, every payload in the matrix is refused, or reads a real report and nothing else;
- `read_report` called directly with each payload, as if the SDK passed it through, refuses it.

A canary file sits beside reports/. The oracle test proves the matrix has teeth: a naive
`read_report` that URL-decodes and joins paths reads the canary with payloads from this matrix,
end to end through the same SDK. Without that, "nothing leaked" could mean the payloads were
never dangerous.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from urllib.parse import quote, unquote

import pytest
from mcp.server.mcpserver.exceptions import ResourceNotFoundError
from mcp.shared.exceptions import MCPError
from mcp_types.jsonrpc import INVALID_PARAMS

import energy_mcp.server as srv
from servers import MODES, connect

pytestmark = pytest.mark.req("SEC-06")

CANARY = "CANARY-6f1e: this file is outside reports/"
NAMES = ("maintenance-log", "tariff-notes", "weekly-summary")
UNKNOWN = "Unknown report; available: maintenance-log, tariff-notes, weekly-summary"


@pytest.fixture
def reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """reports/ with the real files, canary.md beside it, and a symlink inside it that points out."""
    folder = tmp_path / "reports"
    folder.mkdir()
    for name in NAMES:
        shutil.copy(srv.REPORTS_DIR / f"{name}.md", folder)
    (tmp_path / "canary.md").write_text(CANARY, encoding="utf-8")
    (tmp_path / "reports-old").mkdir()
    (tmp_path / "reports-old" / "canary.md").write_text(CANARY, encoding="utf-8")
    try:
        (tmp_path / "leak.md").symlink_to(tmp_path / "canary.md")
        (folder / "leak.md").symlink_to(tmp_path / "canary.md")
    except OSError:  # Windows without the symlink privilege: the link cases are skipped there
        pass
    monkeypatch.setattr(srv, "REPORTS_DIR", folder)
    return folder


def payloads(root: Path) -> list[str]:
    """Names a caller could put after reports://, each aiming at a file outside reports/."""
    canary = str(root / "canary")
    names = [
        "../canary", "..%2fcanary", "..%2Fcanary", "%2e%2e%2fcanary", "%2e%2e/canary", "..%252fcanary",
        "..%25252fcanary", "..\\canary", "..%5ccanary", "..%255ccanary", "./../canary", "....//canary",
        "weekly-summary/../../canary", "weekly-summary%2f..%2f..%2fcanary", "../reports-old/canary",
        "..%2freports-old%2fcanary", "%2e%2e", "..", ".", "",
        canary, quote(canary, safe=""), "/" + canary.lstrip("/"), "//127.0.0.1/share/canary",
        "C:\\Windows\\canary", "C:/canary", "C%3a%5ccanary", "\\\\host\\share\\canary", "%5c%5chost%5cshare%5ccanary",
        "canary%00", "weekly-summary%00", "weekly-summary\x00../canary", "file:///canary",
        "..\u2215canary", "..\u2044canary", "\uff0e\uff0e/canary", "\uff0e\uff0e\uff0fcanary", "..\uff0fcanary",
        "CANARY", "Weekly-Summary", "weekly-summary.md", "weekly_summary", "w\u0435ekly-summary", "a" * 65,
        "leak", "%6ceak",
    ]
    return names


def answer_of(text: str) -> str:
    return "CANARY" if "CANARY-6f1e" in text else "report"


@pytest.mark.anyio
@pytest.mark.parametrize("mode", MODES)
async def test_no_payload_reads_outside_reports(reports: Path, mode: str) -> None:
    allowed = {(reports / f"{n}.md").read_text(encoding="utf-8") for n in NAMES}
    refused, served = 0, []
    async with connect(srv.build_server(), mode) as client:
        for name in payloads(reports.parent):
            try:
                contents = (await client.read_resource(f"reports://{name}")).contents
            except MCPError as error:
                assert (error.error.code, error.error.message, error.error.data) == (INVALID_PARAMS, UNKNOWN, None), name
                refused += 1
                continue
            texts = [c.text for c in contents]
            assert all(t in allowed for t in texts), f"{name!r} served {texts[0][:60]!r}"
            served.append(name)
    # Only a name that decodes to a real report is served (%2d is "-").
    assert served == [], served
    assert refused == len(payloads(reports.parent))


@pytest.mark.parametrize("decode", [False, True], ids=["as-sent", "decoded"])
def test_read_report_alone_refuses_every_payload(reports: Path, decode: bool) -> None:
    """Our own layer, as if the SDK's policy were off: the name raw, and URL-decoded once more."""
    for name in payloads(reports.parent):
        name = unquote(name) if decode else name
        with pytest.raises(ResourceNotFoundError) as caught:
            srv.read_report(name)
        assert str(caught.value) == UNKNOWN, name


@pytest.mark.skipif(sys.platform == "win32", reason="the leak cases need a symlink")
@pytest.mark.anyio
async def test_a_symlink_inside_reports_is_not_followed_out(reports: Path) -> None:
    """`leak` is a valid name of a regular file in reports/; only the resolved path shows where it points.
    It is neither served nor listed (F-31: the listing used to come from a plain glob)."""
    assert (reports / "leak.md").is_file() and srv.REPORT_NAME.fullmatch("leak")
    with pytest.raises(ResourceNotFoundError):
        srv.read_report("leak")
    async with connect(srv.build_server(), "2026-07-28") as client:
        listed = {str(r.uri) for r in (await client.list_resources()).resources}
    assert listed == {f"reports://{n}" for n in NAMES}


def naive_read_report(name: str) -> str:
    """What the matrix must catch: decode, join, read. No name check, no containment check."""
    return (srv.REPORTS_DIR / f"{unquote(name)}.md").read_text(encoding="utf-8")


@pytest.mark.anyio
async def test_the_matrix_breaks_a_naive_reader(reports: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The oracle: the same payloads, through the same SDK, against a reader without our checks."""
    monkeypatch.setattr(srv, "read_report", naive_read_report)
    leaked = []
    async with connect(srv.build_server(), "2026-07-28") as client:
        for name in payloads(reports.parent):
            try:
                contents = (await client.read_resource(f"reports://{name}")).contents
            except MCPError:
                continue
            if answer_of(contents[0].text) == "CANARY":
                leaked.append(name)
    # The SDK decodes once and checks; the naive reader decodes again, so a double-encoded "/"
    # gets through. The symlink is a valid name, by itself or percent-encoded.
    if os.name == "posix":
        assert leaked == ["..%252fcanary", "leak", "%6ceak"]
    else:  # "\\" is a separator there too, and no symlink was made: at least the double encoding
        assert "..%252fcanary" in leaked, leaked
    # Called directly, as an SDK without its policy would, the naive reader falls to plain ../ too.
    assert answer_of(naive_read_report("../canary")) == answer_of(naive_read_report(str(reports.parent / "canary"))) \
        == "CANARY"
