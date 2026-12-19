"""DataUpdateCoordinator for the Power Saver integration."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hashlib
import json
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import (
    CALLBACK_TYPE,
    CoreState,
    Event,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from homeassistant.const import SERVICE_TURN_OFF, SERVICE_TURN_ON, STATE_OFF, STATE_ON

from .const import (
    CONF_ALWAYS_CHEAP,
    CONF_ALWAYS_EXPENSIVE,
    CONF_CONTROLLED_ENTITIES,
    CONF_EXCLUDE_FROM,
    CONF_EXCLUDE_UNTIL,
    CONF_ROLLING_WINDOW,
    CONF_MIN_CONSECUTIVE_HOURS,
    CONF_MIN_OFF_HOURS,
    CONF_HOURS_PER_PERIOD,
    CONF_MIN_HOURS_ON,
    CONF_NORDPOOL_SENSOR,
    CONF_NORDPOOL_TYPE,
    CONF_PERIOD_FROM,
    CONF_PERIOD_TO,
    CONF_PRICE_SIMILARITY_PCT,
    CONF_SELECTION_MODE,
    CONF_STRATEGY,
    DEFAULT_ROLLING_WINDOW,
    DEFAULT_HOURS_PER_PERIOD,
    DEFAULT_MIN_HOURS_ON,
    DEFAULT_PERIOD_FROM,
    DEFAULT_PERIOD_TO,
    DEFAULT_SELECTION_MODE,
    DEFAULT_STRATEGY,
    DOMAIN,
    NORDPOOL_TYPE_HACS,
    NORDPOOL_TYPE_NATIVE,
    STATE_ACTIVE,
    STATE_FORCED_OFF,
    STATE_FORCED_ON,
    STATE_STANDBY,
    STRATEGY_LOWEST_PRICE,
    STRATEGY_MINIMUM_RUNTIME,
    UPDATE_INTERVAL_MINUTES,
    validate_time_format,
)
from . import scheduler
from .nordpool_adapter import async_get_prices

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 2
CLOCK_REFRESH_DELAY_SECONDS = 10
CLOCK_REFRESH_SUPPRESS_SECONDS = CLOCK_REFRESH_DELAY_SECONDS * 2
CLOCK_REFRESH_MINUTES = tuple(range(0, 60, UPDATE_INTERVAL_MINUTES))
# Seconds to wait before each check that controlled entities reached their
# target state. A mismatch re-sends the command; the last check only confirms
# the final re-send and gives up.
CONTROL_RETRY_DELAYS = (10, 30, 60, 120, 300, 30)


@dataclass
class PowerSaverData:
    """Data returned by the Power Saver coordinator."""

    schedule: list[dict] = field(default_factory=list)
    current_state: str = STATE_STANDBY
    current_price: float | None = None
    min_price: float | None = None
    max_price: float | None = None
    next_change: str | None = None
    next_active: str | None = None
    next_inactive: str | None = None
    active_slots: int = 0
    active_hours_in_period: float = 0.0
    strategy: str = STRATEGY_LOWEST_PRICE
    emergency_mode: bool = False


def _is_valid_time(value: object) -> bool:
    """Return whether value is a supported HH:MM or HH:MM:SS time string."""
    is_valid, _error = validate_time_format(value)
    return is_valid


class PowerSaverCoordinator(DataUpdateCoordinator[PowerSaverData]):
    """Coordinator that manages Power Saver schedule updates."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            config_entry=entry,
            update_interval=None,
        )
        self._nordpool_entity = entry.data[CONF_NORDPOOL_SENSOR]
        self._nordpool_type = entry.data.get(CONF_NORDPOOL_TYPE, NORDPOOL_TYPE_HACS)
        self._store = Store(hass, STORAGE_VERSION, f"power_saver.{entry.entry_id}")
        self._last_on_time: datetime | None = None
        self._state_loaded = False
        self._refresh_tracking_setup = False
        self._unsub_nordpool: CALLBACK_TYPE | None = None
        self._unsub_native_coordinator: CALLBACK_TYPE | None = None
        self._unsub_clock_refresh: CALLBACK_TYPE | None = None
        self._unsub_delayed_clock_refresh: CALLBACK_TYPE | None = None
        self._unsub_control_verify: CALLBACK_TYPE | None = None
        self._last_nordpool_refresh_request: datetime | None = None
        self._previous_state: str | None = None
        self._force_on: bool = False
        self._force_off: bool = False
        self._locked_schedule: list[dict] | None = None
        self._schedule_has_tomorrow: bool = False
        self._options_fingerprint: str | None = None
        self._hours_override: float | None = None
        self._exclude_from_override: str | None = None
        self._exclude_until_override: str | None = None
        self._window_restart_time: datetime | None = None
        # Whether Always on/off has been loaded or set. Stores from before v3.4
        # don't have it, so the switches restore it once from their own state.
        self.force_state_known: bool = False

    @property
    def last_on_time(self) -> datetime | None:
        """Return the last time the device was active."""
        return self._last_on_time

    @property
    def force_on_active(self) -> bool:
        """Return whether Always on is active."""
        return self._force_on

    @property
    def force_off_active(self) -> bool:
        """Return whether Always off is active."""
        return self._force_off

    @property
    def hours_override(self) -> float | None:
        """Return the current hours override, or None if not set."""
        return self._hours_override

    @property
    def exclude_times_override(self) -> dict[str, str] | None:
        """Return the current exclude times override, or None if not set."""
        exclude_from = getattr(self, "_exclude_from_override", None)
        exclude_until = getattr(self, "_exclude_until_override", None)
        if exclude_from is None or exclude_until is None:
            return None
        return {
            "exclude_from": exclude_from,
            "exclude_until": exclude_until,
        }

    async def async_set_hours_override(self, hours: float) -> None:
        """Set a runtime hours override, replacing the config entry value."""
        self._hours_override = hours
        self._locked_schedule = None  # Force schedule recomputation
        _LOGGER.info("Schedule hours override set to %s", hours)
        await self._async_save_state()
        await self.async_request_refresh()

    async def async_clear_hours_override(self) -> None:
        """Clear the runtime hours override, reverting to config entry value."""
        self._hours_override = None
        self._locked_schedule = None  # Force schedule recomputation
        _LOGGER.info("Schedule hours override cleared")
        await self._async_save_state()
        await self.async_request_refresh()

    async def async_set_exclude_times_override(
        self, exclude_from: str, exclude_until: str
    ) -> None:
        """Set a runtime exclude times override, replacing config entry values."""
        self._exclude_from_override = exclude_from
        self._exclude_until_override = exclude_until
        self._locked_schedule = None  # Force schedule recomputation
        _LOGGER.info(
            "Exclude times override set to %s - %s",
            exclude_from,
            exclude_until,
        )
        await self._async_save_state()
        await self.async_request_refresh()

    async def async_clear_exclude_times_override(self) -> None:
        """Clear the runtime exclude times override, reverting to config values."""
        self._exclude_from_override = None
        self._exclude_until_override = None
        self._locked_schedule = None  # Force schedule recomputation
        _LOGGER.info("Exclude times override cleared")
        await self._async_save_state()
        await self.async_request_refresh()

    async def async_restart_rolling_window(self) -> None:
        """Start the Minimum Runtime rolling window over from now.

        last_on_time is left alone, so the Last Active sensor stays correct.
        """
        strategy = self.config_entry.options.get(CONF_STRATEGY, DEFAULT_STRATEGY)
        if strategy != STRATEGY_MINIMUM_RUNTIME:
            raise ServiceValidationError(
                "Restarting the rolling window only works with the "
                "Minimum Runtime strategy"
            )
        self._window_restart_time = dt_util.now()
        self._locked_schedule = None  # Force schedule recomputation
        _LOGGER.info("Rolling window restarted")
        await self._async_save_state()
        await self.async_request_refresh()

    async def async_set_force_on(self, active: bool) -> None:
        """Set or clear the Always on state."""
        if self._force_on and not active:
            self._cancel_control_verify()  # Stop retrying the cleared override
        self._force_on = active
        self.force_state_known = True
        if active:
            self._force_off = False
            await self._control_entities(STATE_FORCED_ON)
            self._previous_state = STATE_FORCED_ON
        else:
            self._previous_state = None  # Force re-evaluation on next update
        await self._async_save_state()
        await self.async_request_refresh()

    async def async_set_force_off(self, active: bool) -> None:
        """Set or clear the Always off state."""
        if self._force_off and not active:
            self._cancel_control_verify()  # Stop retrying the cleared override
        self._force_off = active
        self.force_state_known = True
        if active:
            self._force_on = False
            await self._control_entities(STATE_FORCED_OFF)
            self._previous_state = STATE_FORCED_OFF
        else:
            self._previous_state = None  # Force re-evaluation on next update
        await self._async_save_state()
        await self.async_request_refresh()

    async def _async_setup(self) -> None:
        """Set up the coordinator (called once on first refresh)."""
        self.async_setup_refresh_tracking()

    @callback
    def async_setup_refresh_tracking(self) -> None:
        """Set up event-driven and clock-aligned refresh tracking."""
        if self._refresh_tracking_setup:
            return

        self._refresh_tracking_setup = True

        # Register Nord Pool state change listener for immediate recalculation
        self._unsub_nordpool = async_track_state_change_event(
            self.hass, [self._nordpool_entity], self._on_nordpool_update
        )

        # For native Nord Pool, also subscribe to the native coordinator's
        # data updates. The native coordinator fetches prices hourly (including
        # tomorrow's) but the current_price sensor state only changes when
        # the price itself changes — it does NOT fire a state change when
        # tomorrow's data becomes available. Subscribing directly ensures
        # we refresh promptly when new price data is fetched.
        if self._nordpool_type == NORDPOOL_TYPE_NATIVE:
            self._subscribe_native_coordinator()

        # Fallback refresh shortly after each Nord Pool quarter-hour boundary.
        # The delay gives upstream sensors a small window to publish fresh state.
        self._unsub_clock_refresh = async_track_time_change(
            self.hass,
            self._schedule_clock_refresh,
            minute=CLOCK_REFRESH_MINUTES,
            second=0,
        )

    @callback
    def _schedule_clock_refresh(self, _now: datetime) -> None:
        """Schedule a delayed refresh after a quarter-hour boundary."""
        if self._unsub_delayed_clock_refresh:
            self._unsub_delayed_clock_refresh()
            self._unsub_delayed_clock_refresh = None

        if self._recent_nordpool_refresh_request():
            _LOGGER.debug(
                "Skipping clock-aligned fallback refresh because Nord Pool "
                "already requested a refresh near the boundary"
            )
            return

        self._unsub_delayed_clock_refresh = async_call_later(
            self.hass,
            CLOCK_REFRESH_DELAY_SECONDS,
            self._on_clock_refresh_delay_elapsed,
        )

    @callback
    def _on_clock_refresh_delay_elapsed(self, _now: datetime) -> None:
        """Refresh after the quarter-hour boundary grace period."""
        self._unsub_delayed_clock_refresh = None
        _LOGGER.debug("Clock-aligned refresh boundary reached, requesting refresh")
        self.hass.async_create_task(self.async_request_refresh())

    def _recent_nordpool_refresh_request(self) -> bool:
        """Return whether Nord Pool recently requested a refresh."""
        if self._last_nordpool_refresh_request is None:
            return False

        elapsed = dt_util.utcnow() - self._last_nordpool_refresh_request
        return elapsed <= timedelta(seconds=CLOCK_REFRESH_SUPPRESS_SECONDS)

    @callback
    def _request_refresh_from_nordpool(self, source: str) -> None:
        """Request refresh from a Nord Pool event and suppress fallback polling."""
        self._last_nordpool_refresh_request = dt_util.utcnow()

        if self._unsub_delayed_clock_refresh:
            self._unsub_delayed_clock_refresh()
            self._unsub_delayed_clock_refresh = None
            _LOGGER.debug("Cancelled pending clock-aligned fallback refresh")

        _LOGGER.debug("%s updated, requesting refresh", source)
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _on_nordpool_update(self, event: Event) -> None:
        """Handle Nord Pool sensor state change."""
        self._request_refresh_from_nordpool("Nord Pool sensor")

    def _subscribe_native_coordinator(self) -> None:
        """Subscribe to native Nord Pool coordinator updates.

        Called at setup and retried on each refresh until successful.
        """
        if self._unsub_native_coordinator is not None:
            return

        try:
            registry = er.async_get(self.hass)
            entity_entry = registry.async_get(self._nordpool_entity)
            if entity_entry is None or entity_entry.config_entry_id is None:
                return

            config_entry = self.hass.config_entries.async_get_entry(
                entity_entry.config_entry_id
            )
            if config_entry is None:
                return

            coordinator = getattr(config_entry, "runtime_data", None)
            if coordinator is None or not hasattr(coordinator, "async_add_listener"):
                return

            self._unsub_native_coordinator = coordinator.async_add_listener(
                self._on_native_coordinator_update
            )
            _LOGGER.debug("Subscribed to native Nord Pool coordinator updates")
        except Exception:
            _LOGGER.warning(
                "Could not subscribe to native Nord Pool coordinator",
                exc_info=True,
            )

    @callback
    def _on_native_coordinator_update(self) -> None:
        """Handle native Nord Pool coordinator data update."""
        self._request_refresh_from_nordpool("Native Nord Pool coordinator")

    # Options that affect schedule computation (excludes CONF_CONTROLLED_ENTITIES)
    _SCHEDULE_OPTIONS_KEYS = (
        CONF_STRATEGY,
        CONF_HOURS_PER_PERIOD,
        CONF_MIN_HOURS_ON,
        CONF_ALWAYS_CHEAP,
        CONF_ALWAYS_EXPENSIVE,
        CONF_PRICE_SIMILARITY_PCT,
        CONF_MIN_CONSECUTIVE_HOURS,
        CONF_MIN_OFF_HOURS,
        CONF_SELECTION_MODE,
        CONF_EXCLUDE_FROM,
        CONF_EXCLUDE_UNTIL,
        CONF_PERIOD_FROM,
        CONF_PERIOD_TO,
        CONF_ROLLING_WINDOW,
    )

    def _compute_options_fingerprint(self) -> str:
        """Compute a deterministic fingerprint of schedule-affecting options."""
        options = self.config_entry.options
        relevant = {k: options.get(k) for k in self._SCHEDULE_OPTIONS_KEYS}
        relevant["_hours_override"] = self._hours_override
        relevant["_exclude_from_override"] = getattr(
            self, "_exclude_from_override", None
        )
        relevant["_exclude_until_override"] = getattr(
            self, "_exclude_until_override", None
        )
        raw = json.dumps(relevant, sort_keys=True)
        return hashlib.md5(raw.encode()).hexdigest()

    def _should_recompute_schedule(
        self, raw_tomorrow: list[dict], now: datetime
    ) -> bool:
        """Determine whether the locked schedule needs recomputing.

        Recompute triggers:
        1. No locked schedule (first run or restart without persisted data)
        2. Tomorrow prices newly appeared
        3. All slots in the locked schedule are in the past (day rollover)
        4. User options changed (fingerprint mismatch)
        """
        if not self._locked_schedule:
            _LOGGER.info("No locked schedule, will compute")
            return True

        current_fingerprint = self._compute_options_fingerprint()
        if current_fingerprint != self._options_fingerprint:
            _LOGGER.info("Options changed, recomputing schedule")
            return True

        if raw_tomorrow and not self._schedule_has_tomorrow:
            _LOGGER.info("Tomorrow prices now available, recomputing schedule")
            return True

        if raw_tomorrow:
            # Check if raw_tomorrow contains data beyond the schedule's last slot.
            # This happens after midnight when "tomorrow" (new day+1) prices arrive
            # but the locked schedule only covers today+yesterday's-tomorrow.
            try:
                last_slot_time = datetime.fromisoformat(
                    self._locked_schedule[-1]["time"]
                ).astimezone(now.tzinfo)
                last_tomorrow_time = max(
                    scheduler._to_datetime(s.get("start")).astimezone(now.tzinfo)
                    for s in raw_tomorrow
                )
                if last_tomorrow_time > last_slot_time:
                    _LOGGER.info(
                        "Tomorrow prices extend beyond locked schedule, recomputing"
                    )
                    return True
            except Exception as exc:
                _LOGGER.warning(
                    "Failed to check if tomorrow prices extend beyond schedule, "
                    "recomputing to be safe: %s",
                    exc,
                )
                return True

        # Check if the schedule has expired (all slots in the past)
        try:
            last_slot_time = datetime.fromisoformat(
                self._locked_schedule[-1]["time"]
            ).astimezone(now.tzinfo)
        except (KeyError, TypeError, ValueError) as exc:
            _LOGGER.warning(
                "Malformed last slot in locked schedule, recomputing: %s", exc
            )
            return True

        if now > last_slot_time + timedelta(minutes=15):
            _LOGGER.info("Locked schedule expired (all slots in past), recomputing")
            return True

        return False

    async def _async_update_data(self) -> PowerSaverData:
        """Fetch data from Nord Pool sensor and compute schedule."""
        # Retry native coordinator subscription if not yet established
        if self._nordpool_type == NORDPOOL_TYPE_NATIVE:
            self._subscribe_native_coordinator()

        now = dt_util.now()

        # Read Nord Pool state
        nordpool_state = self.hass.states.get(self._nordpool_entity)
        if nordpool_state is None:
            raise UpdateFailed(
                f"Nord Pool sensor {self._nordpool_entity} not available"
            )

        raw_today, raw_tomorrow = await async_get_prices(
            self.hass, self._nordpool_entity, self._nordpool_type
        )

        # Load persisted state on first run
        if not self._state_loaded:
            await self._async_load_state()
            self._state_loaded = True

        # Read options
        options = self.config_entry.options
        strategy = options.get(CONF_STRATEGY, DEFAULT_STRATEGY)
        if strategy == STRATEGY_MINIMUM_RUNTIME:
            min_hours = options.get(CONF_MIN_HOURS_ON, DEFAULT_MIN_HOURS_ON)
        else:
            min_hours = options.get(CONF_HOURS_PER_PERIOD, DEFAULT_HOURS_PER_PERIOD)
        if self._hours_override is not None:
            min_hours = self._hours_override
        always_cheap = options.get(CONF_ALWAYS_CHEAP)
        always_expensive = options.get(CONF_ALWAYS_EXPENSIVE)
        price_similarity_pct = options.get(CONF_PRICE_SIMILARITY_PCT)
        min_consecutive_hours = options.get(CONF_MIN_CONSECUTIVE_HOURS)
        min_off_hours = options.get(CONF_MIN_OFF_HOURS)
        selection_mode = options.get(CONF_SELECTION_MODE, DEFAULT_SELECTION_MODE)
        exclude_from = options.get(CONF_EXCLUDE_FROM)
        exclude_until = options.get(CONF_EXCLUDE_UNTIL)
        if self.exclude_times_override is not None:
            exclude_from = self._exclude_from_override
            exclude_until = self._exclude_until_override
        # Strategy-specific options
        period_from = options.get(CONF_PERIOD_FROM, DEFAULT_PERIOD_FROM)
        period_to = options.get(CONF_PERIOD_TO, DEFAULT_PERIOD_TO)
        rolling_window = options.get(CONF_ROLLING_WINDOW, DEFAULT_ROLLING_WINDOW)
        max_hours_off = rolling_window - min_hours
        if max_hours_off < 0:
            _LOGGER.warning(
                "rolling_window (%s) < min_hours (%s); clamping max_hours_off to 0",
                rolling_window, min_hours,
            )
            max_hours_off = 0

        # A single failed price read is not an emergency. Nord Pool refreshes
        # on the hour and can briefly return nothing; while the locked schedule
        # still covers the current time it stays authoritative.
        if not raw_today and self._locked_schedule:
            if scheduler.find_current_slot(self._locked_schedule, now) is not None:
                _LOGGER.warning(
                    "No price data from Nord Pool sensor, reusing locked schedule"
                )
                return await self._build_data(
                    self._locked_schedule, now, strategy, period_from, period_to, []
                )

        # While Home Assistant is starting, the sensor may just not have its
        # prices yet (template sensors get theirs last). That isn't an emergency:
        # setup is retried once Home Assistant has started.
        if not raw_today and self.hass.state in (
            CoreState.not_running,
            CoreState.starting,
        ):
            raise UpdateFailed("No prices yet, waiting for Home Assistant to start")

        # Emergency mode: no price data at all
        if not raw_today and not raw_tomorrow:
            _LOGGER.error(
                "No price data available from Nord Pool sensor! Activating emergency mode"
            )

            # Force on/off overrides take precedence over emergency mode
            if self._force_on:
                current_state = STATE_FORCED_ON
            elif self._force_off:
                current_state = STATE_FORCED_OFF
            else:
                current_state = STATE_ACTIVE

            # Emergency mode is the safety net that keeps the appliance running
            # without prices, so it has to actually drive the entities — an
            # appliance that was off when prices vanished used to stay off
            # while this reported it as active.
            if current_state != self._previous_state:
                await self._control_entities(current_state)
                self._previous_state = current_state

            emergency_schedule = []
            for i in range(96):  # 24 hours * 4 slots per hour
                slot_time = now + timedelta(minutes=i * 15)
                slot_time = slot_time.replace(
                    minute=(slot_time.minute // 15) * 15, second=0, microsecond=0
                )
                emergency_schedule.append({
                    "price": 0.0,
                    "time": slot_time.isoformat(),
                    "status": STATE_ACTIVE,
                })

            return PowerSaverData(
                schedule=emergency_schedule,
                current_state=current_state,
                active_slots=96,
                active_hours_in_period=24.0,
                strategy=strategy,
                emergency_mode=True,
            )

        # No today data but have tomorrow — can't schedule
        if not raw_today:
            _LOGGER.warning("No price data for today from Nord Pool sensor")
            raise UpdateFailed("No price data available for today")

        # Compute or reuse locked schedule
        if self._should_recompute_schedule(raw_tomorrow, now):
            schedule = scheduler.build_schedule(
                raw_today=raw_today,
                raw_tomorrow=raw_tomorrow,
                min_hours=min_hours,
                now=now,
                strategy=strategy,
                # Lowest Price specific
                period_from=period_from,
                period_to=period_to,
                min_consecutive_hours=min_consecutive_hours,
                min_off_hours=min_off_hours,
                # Max Off Time specific
                max_hours_off=max_hours_off,
                # In UTC, so hours added to it are real hours across DST changes
                last_on_time=max(
                    (
                        dt_util.as_utc(t)
                        for t in (self._last_on_time, self._window_restart_time)
                        if t is not None
                    ),
                    default=None,
                ),
                # Shared
                always_cheap=always_cheap,
                always_expensive=always_expensive,
                price_similarity_pct=price_similarity_pct,
                selection_mode=selection_mode,
                exclude_from=exclude_from,
                exclude_until=exclude_until,
            )
            self._locked_schedule = schedule
            self._schedule_has_tomorrow = bool(raw_tomorrow)
            self._options_fingerprint = self._compute_options_fingerprint()
            await self._async_save_state()
            _LOGGER.info(
                "Schedule computed and locked (has_tomorrow=%s, slots=%d)",
                self._schedule_has_tomorrow, len(schedule),
            )
        else:
            schedule = self._locked_schedule

        return await self._build_data(
            schedule, now, strategy, period_from, period_to, raw_today
        )

    async def _build_data(
        self,
        schedule: list[dict],
        now: datetime,
        strategy: str,
        period_from: str,
        period_to: str,
        raw_today: list[dict],
    ) -> PowerSaverData:
        """Derive the current state and sensor values from a schedule.

        ``raw_today`` may be empty when prices are temporarily unavailable and
        the locked schedule is being reused; min/max price are then omitted.
        """
        # Find current slot
        current_slot = scheduler.find_current_slot(schedule, now)
        if current_slot:
            current_state = current_slot.get("status", STATE_STANDBY)
            current_price = current_slot.get("price")
        else:
            current_state = STATE_STANDBY
            current_price = None

        # Find next state change
        next_change = scheduler.find_next_change(schedule, current_slot, now)
        next_active = scheduler.find_next_active(schedule, current_slot, now)
        next_inactive = scheduler.find_next_inactive(schedule, current_slot, now)

        # Calculate min/max price from today
        today_prices = [s.get("value") for s in raw_today if s.get("value") is not None]
        min_price = round(min(today_prices), 3) if today_prices else None
        max_price = round(max(today_prices), 3) if today_prices else None

        # Update last_on_time for Minimum Runtime strategy
        if strategy == STRATEGY_MINIMUM_RUNTIME and current_state == STATE_ACTIVE:
            self._last_on_time = now

        # Save last_on_time on active→non-active transitions
        if (
            strategy == STRATEGY_MINIMUM_RUNTIME
            and self._previous_state == STATE_ACTIVE
            and current_state != STATE_ACTIVE
        ):
            await self._async_save_state()

        # Compute active hours in period
        active_slots = sum(1 for s in schedule if s.get("status") == STATE_ACTIVE)
        if strategy == STRATEGY_MINIMUM_RUNTIME:
            active_hours_in_period = active_slots / 4.0
        else:
            active_hours_in_period = scheduler.active_hours_in_current_period(
                schedule, period_from, period_to, now
            )

        # Force on/off mode: bypass schedule
        if self._force_on:
            current_state = STATE_FORCED_ON
        elif self._force_off:
            current_state = STATE_FORCED_OFF

        # Control entities on state change
        if current_state != self._previous_state:
            await self._control_entities(current_state)
            self._previous_state = current_state

        return PowerSaverData(
            schedule=schedule,
            current_state=current_state,
            current_price=round(current_price, 3) if current_price is not None else None,
            min_price=min_price,
            max_price=max_price,
            next_change=next_change,
            next_active=next_active,
            next_inactive=next_inactive,
            active_slots=active_slots,
            active_hours_in_period=active_hours_in_period,
            strategy=strategy,
            emergency_mode=False,
        )

    async def _control_entities(self, new_state: str) -> None:
        """Turn controlled entities on/off based on the new state."""
        # A new transition supersedes any pending check of the previous one
        self._cancel_control_verify()
        if self._shutdown_requested:
            return  # A refresh that outlived async_shutdown must not control

        entities = self.config_entry.options.get(CONF_CONTROLLED_ENTITIES, [])
        if not entities:
            return

        service = SERVICE_TURN_ON if new_state in (STATE_ACTIVE, STATE_FORCED_ON) else SERVICE_TURN_OFF
        _LOGGER.info(
            "State changed to %s, calling homeassistant.%s for %s",
            new_state, service, entities,
        )

        self._schedule_control_verify(service, entities, 0)
        await self._async_send_control(service, entities)

    async def _async_send_control(self, service: str, entities: list[str]) -> None:
        """Call homeassistant.turn_on/turn_off without waiting for the result."""
        try:
            await self.hass.services.async_call(
                "homeassistant",
                service,
                {"entity_id": entities},
            )
        except Exception:
            _LOGGER.exception("Failed to control entities %s", entities)

    @callback
    def _cancel_control_verify(self) -> None:
        """Cancel any pending check of controlled entities."""
        if self._unsub_control_verify:
            self._unsub_control_verify()
            self._unsub_control_verify = None

    @callback
    def _schedule_control_verify(
        self, service: str, entities: list[str], attempt: int
    ) -> None:
        """Re-send the command to entities not seen in the target state in time.

        The service call is fire-and-forget, so a device error (e.g. a cloud
        API failure) or an entity whose integration has not loaded yet at
        startup only shows up in the entity's state. Entities seen in the
        target state are not retried, so a user or automation change made
        after they switched is left alone.
        """
        target = STATE_ON if service == SERVICE_TURN_ON else STATE_OFF
        reached = {
            entity_id
            for entity_id in entities
            if (state := self.hass.states.get(entity_id)) is not None
            and state.state == target
        }

        @callback
        def _on_state_change(event: Event) -> None:
            new_state = event.data["new_state"]
            if new_state is not None and new_state.state == target:
                reached.add(event.data["entity_id"])
            elif event.context.user_id is None and event.context.parent_id is None:
                # Not a user or an automation: the integration undid the
                # command (e.g. an optimistic state reverted on failure)
                reached.discard(event.data["entity_id"])

        @callback
        def _on_verify_elapsed(_now: datetime) -> None:
            self._cancel_control_verify()  # Stop tracking state changes
            controlled = self.config_entry.options.get(CONF_CONTROLLED_ENTITIES, [])
            mismatched = [
                entity_id
                for entity_id in entities
                if entity_id in controlled  # Not removed in the options since
                and entity_id not in reached
                and (
                    (state := self.hass.states.get(entity_id)) is None
                    or state.state != target
                )
            ]
            if not mismatched:
                _LOGGER.debug("Controlled entities %s reached %s", entities, target)
                return

            if attempt + 1 >= len(CONTROL_RETRY_DELAYS):
                _LOGGER.warning(
                    "Controlled entities %s did not turn %s after %d retries, giving up",
                    mismatched, target, attempt,
                )
                return

            _LOGGER.info(
                "Controlled entities %s are not %s yet, retrying homeassistant.%s",
                mismatched, target, service,
            )
            self._schedule_control_verify(service, mismatched, attempt + 1)
            # Eager start dispatches the (non-blocking) call before this returns,
            # so no queued re-send can outlive a newer transition's cancel
            self.hass.async_create_task(
                self._async_send_control(service, mismatched), eager_start=True
            )

        unsub_track = async_track_state_change_event(
            self.hass, entities, _on_state_change
        )
        unsub_timer = async_call_later(
            self.hass, CONTROL_RETRY_DELAYS[attempt], _on_verify_elapsed
        )

        @callback
        def _unsub() -> None:
            unsub_track()
            unsub_timer()  # No-op once fired

        self._unsub_control_verify = _unsub

    async def _async_load_state(self) -> None:
        """Load persisted state from storage."""
        try:
            data = await self._store.async_load()
            if not data:
                _LOGGER.debug("No previous state found in storage")
                return
            # The schedule is always recomputed on startup using current prices.
            # Only last_on_time is restored (needed by Minimum Runtime).
            last_on_iso = data.get("last_on_time")
            if last_on_iso:
                try:
                    self._last_on_time = datetime.fromisoformat(last_on_iso)
                    _LOGGER.info(
                        "Restored last_on_time: %s", last_on_iso,
                    )
                except (ValueError, TypeError):
                    self._last_on_time = None
            # The switches restore after the first refresh, which must not
            # control the entities against an active override.
            self.force_state_known = "force_on" in data
            self._force_on = data.get("force_on") is True
            self._force_off = data.get("force_off") is True
            self._window_restart_time = dt_util.parse_datetime(
                data.get("window_restart_time") or ""
            )
            hours_override = data.get("hours_override")
            if hours_override is not None:
                if isinstance(hours_override, (int, float)) and 0 <= hours_override <= 24:
                    self._hours_override = hours_override
                    _LOGGER.info("Restored hours_override: %s", hours_override)
                else:
                    _LOGGER.warning(
                        "Ignoring invalid hours_override from storage: %r",
                        hours_override,
                    )
            exclude_from_override = data.get("exclude_from_override")
            exclude_until_override = data.get("exclude_until_override")
            if (
                exclude_from_override is not None
                or exclude_until_override is not None
            ):
                if (
                    _is_valid_time(exclude_from_override)
                    and _is_valid_time(exclude_until_override)
                ):
                    self._exclude_from_override = exclude_from_override
                    self._exclude_until_override = exclude_until_override
                    _LOGGER.info(
                        "Restored exclude times override: %s - %s",
                        exclude_from_override,
                        exclude_until_override,
                    )
                else:
                    _LOGGER.warning(
                        "Ignoring invalid exclude times override from storage: "
                        "%r - %r",
                        exclude_from_override,
                        exclude_until_override,
                    )
        except Exception:
            _LOGGER.exception("Failed to load state from storage")

    async def _async_save_state(self) -> None:
        """Save state to persistent storage."""
        try:
            await self._store.async_save(
                {
                    "last_on_time": (
                        self._last_on_time.isoformat()
                        if self._last_on_time
                        else None
                    ),
                    "window_restart_time": (
                        self._window_restart_time.isoformat()
                        if self._window_restart_time
                        else None
                    ),
                    **(
                        {"force_on": self._force_on, "force_off": self._force_off}
                        if self.force_state_known
                        else {}
                    ),
                    "hours_override": self._hours_override,
                    "exclude_from_override": getattr(
                        self, "_exclude_from_override", None
                    ),
                    "exclude_until_override": getattr(
                        self, "_exclude_until_override", None
                    ),
                }
            )
        except Exception:
            _LOGGER.exception("Failed to save state to storage")

    async def async_shutdown(self) -> None:
        """Clean up listeners and persist state."""
        await self._async_save_state()
        self._refresh_tracking_setup = False
        if self._unsub_nordpool:
            self._unsub_nordpool()
            self._unsub_nordpool = None
        if self._unsub_native_coordinator:
            self._unsub_native_coordinator()
            self._unsub_native_coordinator = None
        if self._unsub_clock_refresh:
            self._unsub_clock_refresh()
            self._unsub_clock_refresh = None
        if self._unsub_delayed_clock_refresh:
            self._unsub_delayed_clock_refresh()
            self._unsub_delayed_clock_refresh = None
        self._cancel_control_verify()
        await super().async_shutdown()
