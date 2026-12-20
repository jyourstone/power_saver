"""Adapter for fetching prices from HACS Nordpool or native HA Nordpool."""

from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import NORDPOOL_TYPE_HACS, NORDPOOL_TYPE_NATIVE

_LOGGER = logging.getLogger(__name__)

DEFAULT_PRICE_UNIT = "SEK/kWh"


def derive_price_unit(attributes: dict) -> str:
    """Derive the price unit (e.g. "SEK/kWh") from a Nord Pool sensor's attributes.

    Prefers the sensor's own unit_of_measurement when it is a per-kWh unit
    (native and HACS Nord Pool both report e.g. "EUR/kWh"); falls back to
    the HACS integration's currency attribute; defaults to SEK/kWh so
    existing installs are unaffected when neither is present.
    """
    unit = attributes.get("unit_of_measurement")
    if isinstance(unit, str) and unit.endswith("/kWh"):
        return unit
    currency = attributes.get("currency")
    if isinstance(currency, str) and currency:
        return f"{currency}/kWh"
    return DEFAULT_PRICE_UNIT


def split_by_local_day(
    slots: list[dict], now: datetime
) -> tuple[list[dict], list[dict]]:
    """Bucket price slots into Home Assistant's local today and tomorrow.

    Nord Pool delivery days are defined in CET, and the API labels each batch
    with deliveryDateCET. Sorting batches by that label assigns whole CET days
    to "today", which silently shifts the scheduling day for anyone outside
    CET — EET (Finland, Baltics) runs an hour ahead, the UK an hour behind.

    Slots are therefore assigned by their own start timestamp converted to
    local time. Slots outside today and tomorrow are dropped, so callers that
    supply only the CET days overlapping the local ones may come up short at
    one edge; that is preferable to mislabelling a whole day.
    """
    today = now.date()
    tomorrow = today + timedelta(days=1)

    buckets: dict[date, list[tuple[datetime, dict]]] = {today: [], tomorrow: []}
    for slot in slots:
        start = slot.get("start")
        try:
            start_dt = (
                start if isinstance(start, datetime) else datetime.fromisoformat(start)
            ).astimezone(now.tzinfo)
        except (TypeError, ValueError):
            continue

        bucket = buckets.get(start_dt.date())
        if bucket is not None:
            bucket.append((start_dt, slot))

    return (
        [slot for _dt, slot in sorted(buckets[today], key=lambda p: p[0])],
        [slot for _dt, slot in sorted(buckets[tomorrow], key=lambda p: p[0])],
    )


def detect_nordpool_type(hass: HomeAssistant, entity_id: str) -> str:
    """Detect whether an entity is a HACS Nord Pool or native HA Nord Pool sensor.

    Returns:
        "hacs", "native", or "unknown".
    """
    state = hass.states.get(entity_id)
    if state is not None and state.attributes.get("raw_today") is not None:
        return NORDPOOL_TYPE_HACS

    registry = er.async_get(hass)
    entity_entry = registry.async_get(entity_id)
    if entity_entry is not None and entity_entry.platform == "nordpool":
        return NORDPOOL_TYPE_NATIVE

    return "unknown"


def _get_friendly_name(hass: HomeAssistant, entity_id: str) -> str:
    """Get the friendly name for an entity, falling back to entity_id."""
    state = hass.states.get(entity_id)
    if state is not None:
        return state.attributes.get("friendly_name", entity_id)
    return entity_id


def _is_price(value: Any) -> bool:
    """Whether value is a usable price (HACS Nord Pool uses inf for missing)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _has_nordpool_format(prices: Any) -> bool:
    """Whether a raw_today value is a list of {"start", "value", ...} entries.

    start needs a UTC offset, or it would be read in the system's time zone.
    """
    try:
        start, value = prices[0]["start"], prices[0]["value"]
        if not isinstance(start, datetime):
            start = datetime.fromisoformat(start)
    except (IndexError, KeyError, TypeError, ValueError):
        return False
    return start.tzinfo is not None and _is_price(value)


def find_all_nordpool_sensors(
    hass: HomeAssistant,
) -> list[tuple[str, str, str]]:
    """Find all available Nord Pool sensors (HACS and native).

    For native Nord Pool, only returns the main "current price" sensor per
    config entry (filters out diagnostic/statistical sensors).

    Returns:
        List of (entity_id, nordpool_type, label) tuples.
    """
    registry = er.async_get(hass)
    found: list[tuple[str, str, str]] = []
    seen_entity_ids: set[str] = set()

    # Check for HACS Nord Pool, and sensors from other platforms with prices in
    # the same format (e.g. a template sensor that adds taxes and fees). Goes
    # by state, since template sensors without a unique_id aren't registered.
    for state in hass.states.async_all("sensor"):
        raw_today = state.attributes.get("raw_today")
        if raw_today is None:
            continue
        entity_entry = registry.async_get(state.entity_id)
        is_nordpool = entity_entry is not None and entity_entry.platform == "nordpool"
        if not is_nordpool and not _has_nordpool_format(raw_today):
            continue
        _LOGGER.debug("Found HACS-compatible Nord Pool sensor: %s", state.entity_id)
        label = _get_friendly_name(hass, state.entity_id)
        found.append((state.entity_id, NORDPOOL_TYPE_HACS, label))
        seen_entity_ids.add(state.entity_id)

    # Check for native Nord Pool: all config entries with domain "nordpool"
    # Native unique_id format: "{area}-{key}" — only include "current_price" sensors
    for config_entry in hass.config_entries.async_entries("nordpool"):
        entity_entries = er.async_entries_for_config_entry(
            registry, config_entry.entry_id
        )
        for entity_entry in entity_entries:
            if (
                entity_entry.domain == "sensor"
                and entity_entry.entity_id not in seen_entity_ids
                and entity_entry.unique_id is not None
                and entity_entry.unique_id.endswith("-current_price")
            ):
                label = _get_friendly_name(hass, entity_entry.entity_id)
                _LOGGER.debug(
                    "Found native Nord Pool sensor: %s",
                    entity_entry.entity_id,
                )
                found.append((entity_entry.entity_id, NORDPOOL_TYPE_NATIVE, label))
                seen_entity_ids.add(entity_entry.entity_id)

    return found


def auto_detect_nordpool(
    hass: HomeAssistant,
) -> tuple[str, str] | tuple[None, None]:
    """Auto-detect a Nord Pool integration (HACS or native).

    Checks for HACS Nord Pool first (entity with raw_today attribute),
    then falls back to native HA Nord Pool (config entry with domain "nordpool").

    Returns:
        Tuple of (entity_id, nordpool_type) or (None, None) if not found.
    """
    sensors = find_all_nordpool_sensors(hass)
    if sensors:
        entity_id, nordpool_type, _label = sensors[0]
        return entity_id, nordpool_type
    return None, None


async def async_get_prices(
    hass: HomeAssistant,
    entity_id: str,
    nordpool_type: str,
) -> tuple[list[dict], list[dict]]:
    """Fetch today's and tomorrow's prices, normalized to [{start, end, value}].

    Args:
        hass: Home Assistant instance.
        entity_id: The Nord Pool sensor entity ID.
        nordpool_type: "hacs" or "native".

    Returns:
        Tuple of (raw_today, raw_tomorrow) in HACS-compatible format.
    """
    if nordpool_type == NORDPOOL_TYPE_HACS:
        return _get_hacs_prices(hass, entity_id)
    if nordpool_type == NORDPOOL_TYPE_NATIVE:
        return await _async_get_native_prices(hass, entity_id)

    _LOGGER.error("Unknown nordpool_type: %s", nordpool_type)
    return [], []


def _get_hacs_prices(
    hass: HomeAssistant, entity_id: str
) -> tuple[list[dict], list[dict]]:
    """Read prices from HACS Nord Pool sensor attributes."""
    state = hass.states.get(entity_id)
    if state is None:
        return [], []

    def _read(key: str) -> list[dict]:
        # Skip entries without a price, e.g. before tomorrow's are published
        return [
            slot
            for slot in state.attributes.get(key) or []
            if isinstance(slot, dict) and _is_price(slot.get("value"))
        ]

    return _read("raw_today"), _read("raw_tomorrow")


async def _async_get_native_prices(
    hass: HomeAssistant, entity_id: str
) -> tuple[list[dict], list[dict]]:
    """Fetch prices from native HA Nord Pool.

    Tries to read directly from the native coordinator's cached data first
    (which already contains tomorrow's prices from the batch API call).
    Falls back to individual service calls if direct read is unavailable.
    """
    registry = er.async_get(hass)
    entity_entry = registry.async_get(entity_id)
    if entity_entry is None or entity_entry.config_entry_id is None:
        _LOGGER.error(
            "Cannot find config entry for native Nord Pool entity %s", entity_id
        )
        return [], []

    config_entry_id = entity_entry.config_entry_id

    # Primary: read directly from native coordinator's cached data.
    # The native coordinator fetches yesterday+today+tomorrow in a single
    # batch API call (async_get_delivery_periods). Reading from its cache
    # is more reliable than the service call which uses a different API
    # method (async_get_delivery_period, singular) that may not return
    # future dates reliably.
    config_entry = hass.config_entries.async_get_entry(config_entry_id)
    if config_entry is not None:
        result = _get_native_coordinator_prices(config_entry)
        if result is not None:
            raw_today, raw_tomorrow = result
            _LOGGER.debug(
                "Read prices from native coordinator cache: today=%d, tomorrow=%d",
                len(raw_today),
                len(raw_tomorrow),
            )
            return raw_today, raw_tomorrow

    # Fallback: individual service calls. The service takes a CET delivery
    # date, so the two days fetched here are re-bucketed by local day rather
    # than assumed to be the local today/tomorrow.
    _LOGGER.debug("Falling back to service calls for native Nord Pool prices")
    now = dt_util.now()
    today = now.date()
    tomorrow = today + timedelta(days=1)

    fetched = await _async_fetch_native_date(hass, config_entry_id, today)
    fetched += await _async_fetch_native_date(hass, config_entry_id, tomorrow)

    return split_by_local_day(fetched, now)


def _get_native_coordinator_prices(
    config_entry,
) -> tuple[list[dict], list[dict]] | None:
    """Read prices directly from the native Nord Pool coordinator's cached data.

    The native coordinator stores DeliveryPeriodsData with entries for
    yesterday, today, and tomorrow. Each entry has a requested_date (str)
    and entries (list of DeliveryPeriodEntry with start, end, entry attrs).

    pynordpool changed the container type of DeliveryPeriodsData.entries in
    0.4.0 (shipped with HA 2026.8) from list[DeliveryPeriodData] to
    dict[date, DeliveryPeriodData]. Iterating the dict yields date keys, so
    both shapes are normalized to the delivery periods themselves here.

    Returns (today_prices, tomorrow_prices) or None if unable to read.
    """
    coordinator = getattr(config_entry, "runtime_data", None)
    if coordinator is None:
        return None

    data = getattr(coordinator, "data", None)
    if data is None:
        return None

    entries = getattr(data, "entries", None)
    if not entries:
        return None

    delivery_periods = entries.values() if isinstance(entries, dict) else entries

    # Get area(s) from the native config entry's data
    areas = config_entry.data.get("areas", [])
    if not areas:
        _LOGGER.debug("No areas configured in native Nord Pool config entry")
        return None
    area = areas[0]

    slots: list[dict] = []

    try:
        for delivery_period in delivery_periods:
            for entry in getattr(delivery_period, "entries", []):
                price_mwh = entry.entry.get(area)
                if price_mwh is None:
                    continue

                start = entry.start
                end = entry.end
                slots.append({
                    "start": (
                        start if isinstance(start, str) else start.isoformat()
                    ),
                    "end": end if isinstance(end, str) else end.isoformat(),
                    "value": float(price_mwh) / 1000.0,
                })
    except (AttributeError, TypeError, KeyError, ValueError) as exc:
        _LOGGER.warning(
            "Malformed cached Nord Pool data: %s", exc,
            exc_info=True,
        )
        return None

    today_prices, tomorrow_prices = split_by_local_day(slots, dt_util.now())

    if not today_prices:
        return None

    return today_prices, tomorrow_prices


async def _async_fetch_native_date(
    hass: HomeAssistant, config_entry_id: str, target_date: date
) -> list[dict]:
    """Call nordpool.get_prices_for_date and convert to standard format."""
    try:
        response = await hass.services.async_call(
            "nordpool",
            "get_prices_for_date",
            {
                "config_entry": config_entry_id,
                "date": str(target_date),
            },
            blocking=True,
            return_response=True,
        )
    except (HomeAssistantError, aiohttp.ClientError, TimeoutError, KeyError, ValueError):
        # pynordpool only wraps its own NordPool* errors, so transport-level
        # failures (connection refused, DNS, TLS) surface as raw aiohttp
        # errors through the service call. Uncaught, they escape the
        # coordinator and mark every entity unavailable.
        _LOGGER.debug(
            "Failed to fetch native Nord Pool prices for %s (may not be available yet)",
            target_date,
            exc_info=True,
        )
        return []

    if not response:
        return []

    return _convert_native_response(response)


def _convert_native_response(response: dict | list) -> list[dict]:
    """Convert native Nord Pool service response to HACS-compatible format.

    Native response is grouped by area: {"SE4": [{"start": ..., "end": ..., "price": ...}, ...]}
    We pick the first area and convert price from Currency/MWh to Currency/kWh.
    """
    # The response may be a dict keyed by area or a list directly
    price_list: list[dict] = []

    if isinstance(response, dict):
        # Grouped by area — pick the first area
        for _area, prices in response.items():
            if isinstance(prices, list):
                price_list = prices
                _LOGGER.debug("Using prices from area: %s", _area)
                break
    elif isinstance(response, list):
        price_list = response

    if not price_list:
        return []

    converted: list[dict] = []
    for entry in price_list:
        try:
            start = entry.get("start")
            end = entry.get("end")
            # Native uses "price" in Currency/MWh
            price_mwh = entry.get("price")

            if start is None or price_mwh is None:
                continue

            # Convert MWh to kWh
            price_kwh = float(price_mwh) / 1000.0

            # If no explicit end, assume 1-hour slots
            if end is None:
                start_dt = (
                    start
                    if isinstance(start, datetime)
                    else datetime.fromisoformat(start)
                )
                end_dt = start_dt + timedelta(hours=1)
                # Preserve the same type as start
                end = end_dt if isinstance(start, datetime) else end_dt.isoformat()

            converted.append({
                "start": start,
                "end": end,
                "value": price_kwh,
            })
        except (ValueError, TypeError) as exc:
            _LOGGER.warning("Error converting native Nord Pool entry: %s", exc)
            continue

    return converted
