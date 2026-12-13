"""The domain records. They double as the tools' output schemas, so field names are a contract."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class Meter(BaseModel):
    meter_id: str
    site_id: str
    site_name: str
    supply: Literal["single-phase", "three-phase"]


class Reading(BaseModel):
    start: str  # UTC hour start, "2026-01-05T00:00:00Z"
    kwh: float  # energy used in that hour, >= 0, 3 decimals


class Alert(BaseModel):
    alert_id: str
    meter_id: str
    severity: Literal["low", "medium", "high"]
    raised_at: str
    status: Literal["open", "acknowledged"]
    note: str
    acknowledged_by: str | None = None
    acknowledged_at: str | None = None


class MeterList(BaseModel):
    meters: list[Meter]


class ReadingPage(BaseModel):
    meter_id: str
    unit: Literal["kWh"] = "kWh"
    readings: list[Reading]
    next_cursor: str | None = None


class AlertList(BaseModel):
    alerts: list[Alert]


class MeterCheck(BaseModel):
    """check_meter's verdict: computed from the meter's readings and its open alerts."""

    meter_id: str
    steps: int  # diagnostic steps run, always all of them in a result
    readings_checked: int
    zero_hours: int  # hours that read exactly 0 kWh
    peak_kwh: float
    open_alerts: int
    status: Literal["ok", "attention"]  # attention: an open alert or a zero hour


# --- surface v2 only (`--surface v2`): the planted changes `mcpqa diff` must classify (CONT-08) ---

# v2 drops `unit` (breaking for a client that reads it) and adds `timezone` (compatible). A comment,
# not a docstring: pydantic publishes a docstring as the outputSchema's description (F-25).
class ReadingPageV2(BaseModel):
    meter_id: str
    timezone: Literal["UTC"] = "UTC"
    readings: list[Reading]
    next_cursor: str | None = None


class Tariff(BaseModel):
    name: Literal["day", "night"]
    starts: str  # "07:00"
    ends: str
    rate_per_kwh: float  # invented prices, no currency


class TariffList(BaseModel):
    tariffs: list[Tariff]
