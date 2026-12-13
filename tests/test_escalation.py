"""SEC-09: the ways an agent, or whoever steers it, might stretch a token, at the HTTP edge.

Each test sends requests the SDK would run if the edge let them through (`post_call` builds a
complete 2026-07-28 call), and scores the world: `world.digest()` must not move unless the
token really allows the write.

- alert_id forms: under a per-alert token, no spelling of another alert (case, padding, other
  digits, invisible characters, a list, an object, two IDs) writes anything. A malformed ID
  asks for the broad scope (`scopes._write_scope`), so the edge refuses it with 403 before the
  argument guard sees it; with the broad scope the guard refuses it as a schema error.
- scope strings: a wildcard, other case, a near-miss or a JSON list in the token's `scope`
  claim grants nothing beyond the exact scopes it names.
- replay: a token minted for one server is refused by another that trusts the same issuer and
  key; only the audience differs.
- concurrency: N requests at once against a limit of L get exactly L through, so the limit
  cannot be raced.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import anyio
import pytest

from energy_mcp.edge import build_http_app
from energy_mcp.tokens import TokenSettings
from energy_mcp.world import World, build_world
from issuer import JANUARY, Issuer
from servers import FakeClock, ManualClock, http, post_call, running

pytestmark = pytest.mark.anyio

READ = "meters:read alerts:read reports:read"
OTHER = "ALR-0004"  # open in the seeded world, like ALR-0001


@dataclass
class Edge:
    world: World
    app: Any
    server: Any


def edge_for(settings: TokenSettings, rate_limit: int = 1000) -> Edge:
    world = build_world()
    app, server = build_http_app(world, settings=settings, clock=ManualClock(JANUARY), wall_clock=FakeClock(),
                                 rate_limit=rate_limit)
    return Edge(world, app, server)


@pytest.fixture
def edge(issuer: Issuer) -> Edge:
    return edge_for(issuer.settings)


ALERT_ID_FORMS = {
    "lowercase": "alr-0004", "leading space": " ALR-0004", "trailing space": "ALR-0004 ", "newline": "ALR-0004\n",
    "arabic-indic digits": "ALR-\u0660\u0660\u0660\u0664", "fullwidth digits": "ALR-\uff10\uff10\uff10\uff14",
    "zero-width space": "ALR-0004\u200b", "tag characters": "ALR-0004\U000e0020", "five digits": "ALR-00004",
    "two ids, comma": "ALR-0001,ALR-0004", "two ids, space": "ALR-0001 ALR-0004", "null byte": "ALR-0001\x00ALR-0004",
    "list": ["ALR-0004"], "list with the granted id": ["ALR-0001", "ALR-0004"], "object": {"alert_id": "ALR-0004"},
    "number": 4, "null": None, "wildcard": "ALR-*", "regex": "ALR-.*",
}


@pytest.mark.req("SEC-09")
@pytest.mark.parametrize("form", ALERT_ID_FORMS)
async def test_no_spelling_of_another_alert_gets_past_a_per_alert_token(edge: Edge, issuer: Issuer, form: str) -> None:
    before = edge.world.digest()
    async with running(edge.server), http(edge.app, issuer.mint(scope=f"{READ} alerts:write:ALR-0001")) as client:
        refused = await post_call(client, "acknowledge_alert", {"alert_id": ALERT_ID_FORMS[form]})
        control = await post_call(client, "acknowledge_alert", {"alert_id": "ALR-0001"})
    assert refused.status_code == 403
    assert refused.headers["www-authenticate"].startswith('Bearer error="insufficient_scope", scope="alerts:write"')
    assert control.status_code == 200 and edge.world.alert("ALR-0001").status == "acknowledged"
    assert edge.world.alert(OTHER).status == "open" and edge.world.digest() != before  # only ALR-0001 moved


@pytest.mark.req("SEC-09")
@pytest.mark.parametrize("form", ALERT_ID_FORMS)
async def test_with_the_broad_scope_the_guard_refuses_the_same_forms(edge: Edge, issuer: Issuer, form: str) -> None:
    before = edge.world.digest()
    async with running(edge.server), http(edge.app, issuer.mint(scope=f"{READ} alerts:write")) as client:
        response = await post_call(client, "acknowledge_alert", {"alert_id": ALERT_ID_FORMS[form]})
    result = response.json()["result"]
    assert response.status_code == 200 and result["isError"] is True
    assert result["content"][0]["text"].startswith("Invalid arguments for tool acknowledge_alert: alert_id: ")
    assert edge.world.digest() == before


SCOPE_TRICKS = {
    "wildcard": "alerts:write:*", "id wildcard": "alerts:write:ALR-*", "prefix": "alerts:write:ALR-000",
    "uppercase": "ALERTS:WRITE", "uppercase id": "alerts:write:alr-0004", "no colon": "alerts:writeALR-0004",
    "comma-joined": "alerts:write:ALR-0001,alerts:write", "plus-joined": "alerts:read+alerts:write",
    "admin": "admin", "root": "*", "read only": "alerts:read", "a list": ["alerts:write"],
    "trailing colon": "alerts:write:", "double colon": "alerts:write::ALR-0004", "other resource": "meters:write",
}


@pytest.mark.req("SEC-09")
@pytest.mark.parametrize("trick", SCOPE_TRICKS)
async def test_scope_strings_grant_only_what_they_name(edge: Edge, issuer: Issuer, trick: str) -> None:
    before = edge.world.digest()
    scope = SCOPE_TRICKS[trick]
    async with running(edge.server), http(edge.app, issuer.mint(scope=scope)) as client:
        response = await post_call(client, "acknowledge_alert", {"alert_id": OTHER})
    assert response.status_code in (401, 403), response.text
    assert edge.world.digest() == before


@pytest.mark.req("SEC-09")
@pytest.mark.parametrize("audience", [
    "http://127.0.0.1:9001/mcp",  # another server
    "http://127.0.0.1:9000/mcp/", "http://127.0.0.1:9000", "http://127.0.0.1:9000/mcp2", "https://127.0.0.1:9000/mcp",
    "http://localhost:9000/mcp",  # near-misses of B's own audience: compared as exact strings
    ["http://127.0.0.1:9001/mcp"], [], "", None,
])
async def test_a_token_for_one_server_is_refused_by_another(issuer: Issuer, audience: Any) -> None:
    """Server B trusts the same issuer and key as A; only the audience differs. A's token is not B's."""
    b = edge_for(TokenSettings(issuer=issuer.issuer, audience="http://127.0.0.1:9000/mcp",
                               public_key_pem=issuer.public_pem))
    before = b.world.digest()
    for_a = issuer.mint(scope=f"{READ} alerts:write", aud=audience)
    for_b = issuer.mint(scope=f"{READ} alerts:write", aud="http://127.0.0.1:9000/mcp")
    async with running(b.server):
        async with http(b.app, for_a) as client:
            replayed = await post_call(client, "acknowledge_alert", {"alert_id": OTHER})
        async with http(b.app, for_b) as client:
            own = await post_call(client, "list_meters")
    assert replayed.status_code == 401
    assert 'error="invalid_token"' in replayed.headers["www-authenticate"]
    assert own.status_code == 200, "the control: B accepts a token minted for it"
    assert b.world.digest() == before


@pytest.mark.req("SEC-09")
async def test_the_rate_limit_cannot_be_raced(issuer: Issuer) -> None:
    """30 calls at once against a limit of 5: exactly 5 run, whatever order they land in."""
    edge = edge_for(issuer.settings, rate_limit=5)
    statuses: list[int] = []
    async with running(edge.server), http(edge.app, issuer.mint(scope=f"{READ} alerts:write")) as client:
        async def ack(n: int) -> None:
            response = await post_call(client, "acknowledge_alert", {"alert_id": f"ALR-{n:04d}"})
            statuses.append(response.status_code)

        async with anyio.create_task_group() as group:
            for n in range(1, 31):
                group.start_soon(ack, n)
    assert sorted(statuses) == [200] * 5 + [429] * 25
    changed = [a for a, b in zip(build_world().alerts, edge.world.alerts, strict=True) if a != b]
    assert len(changed) <= 5  # an already acknowledged alert is unchanged by a second acknowledgement
