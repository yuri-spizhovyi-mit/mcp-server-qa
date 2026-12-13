"""SRV-09: check_meter is a read-only diagnostic: its result comes from the world, it reports
progress 1..10 of 10 when asked, needs meters:read, and an unknown meter is a tool error."""

from __future__ import annotations

import pytest

from energy_mcp.access import Identity
from energy_mcp.server import CHECK_STEPS, build_server
from energy_mcp.world import build_world
from servers import MODES, connect, writer

pytestmark = [pytest.mark.req("SRV-09"), pytest.mark.anyio, pytest.mark.parametrize("mode", MODES)]


def expected(world, meter_id: str) -> dict:
    series = world.readings[meter_id]
    zero = sum(1 for r in series if r.kwh == 0)
    open_alerts = sum(1 for a in world.alerts if a.meter_id == meter_id and a.status == "open")
    return {"meter_id": meter_id, "steps": CHECK_STEPS, "readings_checked": len(series), "zero_hours": zero,
            "peak_kwh": max(r.kwh for r in series), "open_alerts": open_alerts,
            "status": "attention" if zero or open_alerts else "ok"}


async def test_result_is_computed_from_the_world(mode: str) -> None:
    world = build_world()
    async with connect(build_server(world, check_step_seconds=0), mode) as client:
        for meter in world.meters:
            result = await client.call_tool("check_meter", {"meter_id": meter.meter_id})
            assert result.is_error is False
            assert result.structured_content == expected(world, meter.meter_id)
    assert {expected(world, m.meter_id)["status"] for m in world.meters} == {"ok", "attention"}  # both occur


async def test_acknowledging_changes_the_verdict(mode: str) -> None:
    world = build_world()
    alert = next(a for a in world.alerts if a.status == "open")
    async with connect(build_server(world, identity=writer(), check_step_seconds=0), mode) as client:
        before = (await client.call_tool("check_meter", {"meter_id": alert.meter_id})).structured_content
        await client.call_tool("acknowledge_alert", {"alert_id": alert.alert_id})
        after = (await client.call_tool("check_meter", {"meter_id": alert.meter_id})).structured_content
    assert after["open_alerts"] == before["open_alerts"] - 1


async def test_progress_is_reported_after_each_step(mode: str) -> None:
    seen: list[tuple[float, float | None, str | None]] = []

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        seen.append((progress, total, message))

    async with connect(build_server(check_step_seconds=0), mode) as client:
        await client.call_tool("check_meter", {"meter_id": "MTR-0002"}, progress_callback=on_progress)
    assert seen == [(n, CHECK_STEPS, f"step {n} of {CHECK_STEPS}") for n in range(1, CHECK_STEPS + 1)]


async def test_unknown_meter_is_a_tool_error(mode: str) -> None:
    async with connect(build_server(check_step_seconds=0), mode) as client:
        result = await client.call_tool("check_meter", {"meter_id": "MTR-9999"})
    assert result.is_error is True
    assert "Unknown meter MTR-9999" in result.content[0].text


async def test_needs_meters_read(mode: str) -> None:
    identity = Identity("op-1", frozenset({"alerts:read", "reports:read"}))
    async with connect(build_server(identity=identity, check_step_seconds=0), mode) as client:
        result = await client.call_tool("check_meter", {"meter_id": "MTR-0001"})
    assert result.is_error is True
    assert result.content[0].text == "Not allowed: this call needs scope meters:read"
