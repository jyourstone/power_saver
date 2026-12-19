# CLAUDE.md — Power Saver Integration

Home Assistant custom integration that schedules appliances during cheapest (or most expensive) electricity hours using Nord Pool prices. Supports two scheduling strategies: **Lowest Price** (fixed-period optimization) and **Minimum Runtime** (rolling-window scheduling).

## Post-Change Checklist

- **Always review [README.md](README.md) after any changes** to see if it needs updating to reflect the changes made (new features, config options, sensors, behavior changes, etc.)
- Update [strings.json](custom_components/power_saver/strings.json) AND [translations/en.json](custom_components/power_saver/translations/en.json) when adding/changing UI text or entities
- Update [translations/sv.json](custom_components/power_saver/translations/sv.json) for Swedish translations

## Commands

```bash
# Install test dependencies
pip install -r dev/requirements_test.txt

# Run all tests
pytest tests/

# Run specific test file
pytest tests/test_scheduler.py

# Run with verbose output
pytest -v tests/

# Run with coverage
pytest --cov=custom_components tests/

# Local HA dev environment
docker-compose -f dev/docker-compose.yaml up
```

## Architecture

```
custom_components/power_saver/
├── __init__.py           # Entry point, platform setup, service registration
├── manifest.json         # HA integration metadata (version — kept current by release workflow)
├── const.py              # Constants and config keys
├── config_flow.py        # UI configuration + multi-step options flow
├── coordinator.py        # DataUpdateCoordinator, fetches prices, runs scheduler
├── scheduler.py          # Pure scheduling algorithm (no HA deps, independently testable)
├── nordpool_adapter.py   # Abstracts HACS vs native Nord Pool
├── sensor.py             # Status + diagnostic sensors (7 sensors)
├── binary_sensor.py      # Emergency mode binary sensor
├── switch.py             # Force On / Force Off override switches
├── services.yaml         # Service (action) definitions
├── strings.json          # English source strings (blueprint only)
└── translations/
    ├── en.json           # English runtime translations (REQUIRED)
    └── sv.json           # Swedish translations
```

### Key Components

- **scheduler.py** — Pure functions, no HA imports. Two strategies: `build_lowest_price_schedule()` (per-period optimization) and `build_minimum_runtime_schedule()` (rolling-window slot selection). `build_schedule()` is a thin dispatcher. Testable in isolation.
- **coordinator.py** — `PowerSaverCoordinator` extends `DataUpdateCoordinator` with `update_interval=None`: refreshes are event-driven (listens for Nord Pool sensor/coordinator updates) with a clock-aligned fallback shortly after each quarter-hour boundary. Computes the schedule once and locks it (recomputes only when new prices arrive, settings change, an override changes, or schedule expires). Controls target entities on state changes, then verifies they reached the target state and re-sends (backoff `CONTROL_RETRY_DELAYS`, then a warning) to entities that never got there or were reverted by their integration; changes by a user or automation after reaching the target are left alone. Persists `last_on_time`, the rolling window restart time, Always on/off and service overrides via `Store` (STORAGE_VERSION = 2); the locked schedule is not persisted and is recomputed on startup.
- **nordpool_adapter.py** — Auto-detects HACS (`raw_today` attribute) vs native HA Nord Pool. The sensor picker also offers sensors from any platform whose `raw_today` is in the Nord Pool format (e.g. template sensors). Normalizes both to `[{start, end, value}]` format.
- **config_flow.py** — Strategy-aware setup: step 1 (sensor + name + strategy) → step 2 (strategy-specific required settings). Options flow: step 1 (strategy + sensor) → step 2 (strategy settings) → step 3 (advanced: mode, thresholds, exclusion, entities). ConfigEntry VERSION = 3.
- **switch.py** — `ForceOnSwitch` / `ForceOffSwitch` override switches (mutually exclusive) that bypass the schedule.
- **Services (actions)** — Defined in `services.yaml`, registered in `__init__.py`, targeted by `device_id`: `set_schedule_hours` / `clear_schedule_hours_override` (override hours per period / min hours on) and `set_exclude_times` / `clear_exclude_times_override` (override excluded time range), plus `restart_rolling_window` (Minimum Runtime: count off time from now). Overrides persist across restarts and force immediate schedule recomputation.

### Scheduling Strategies

**Lowest Price**: Activate cheapest N hours within fixed time periods. Supports 24-hour periods anchored at period_from when period_from == period_to (00:00 = calendar days, the default) or custom periods (e.g., 22:00→06:00). Per-period independent quota. Optional min_consecutive_hours constraint. Optional `min_off_hours` fills shorter standby gaps between active blocks (post-pass over the whole schedule, may exceed the quota).

**Minimum Runtime**: Ensure device runs at least `min_hours_on` within each `rolling_window` of hours. UI exposes `rolling_window` (total window size); coordinator derives `max_hours_off = rolling_window - min_hours_on` for the scheduler. Selects cheapest individual 15-minute slots (scattered) unless `min_consecutive_hours` is set. Tracks `last_on_time` persistently; the scheduler gets the later of it and the `restart_rolling_window` time. On first run (no history), schedules within a full `max_hours_off` window.

### Data Flow

1. Coordinator refreshes on Nord Pool updates (event-driven + quarter-hour fallback) and fetches prices via the adapter
2. On first run, new prices, or schedule expiry: `scheduler.build_schedule()` computes and locks the schedule
3. On subsequent refreshes: locked schedule is reused without recomputation
4. `scheduler.find_current_slot()` determines current state from the locked schedule
5. Coordinator controls target entities (switch/input_boolean/light)
6. Sensors read from `coordinator.data` (a `PowerSaverData` dataclass)

## Code Style & Patterns

- **Async/await** throughout — all HA operations are async
- **Type hints** with `from __future__ import annotations`
- **Logging** — module-level `_LOGGER = logging.getLogger(__name__)`
- **CoordinatorEntity pattern** — all entities inherit from `CoordinatorEntity[PowerSaverCoordinator]`
- **Entity naming** — `_attr_has_entity_name = True` + `_attr_translation_key` (no hardcoded names)
- **Device grouping** — entities grouped under a logical device via `DeviceInfo`
- **Optional config fields** — `None` means disabled, handled with `vol.Optional`
- **Error handling** — defensive parsing with try/except and `_LOGGER.warning()`

## Testing

- **pytest** with `asyncio_mode = auto` (see [pytest.ini](pytest.ini))
- **pytest-homeassistant-custom-component** provides HA test fixtures
- [test_scheduler.py](tests/test_scheduler.py) — pure scheduling logic (most comprehensive)
- [test_config_flow.py](tests/test_config_flow.py) — config/options flow tests (2-step setup, 3-step options)
- [test_nordpool_adapter.py](tests/test_nordpool_adapter.py) — adapter tests
- [test_coordinator.py](tests/test_coordinator.py), [test_sensor.py](tests/test_sensor.py), [test_binary_sensor.py](tests/test_binary_sensor.py), [test_switch.py](tests/test_switch.py), [test_services.py](tests/test_services.py) — entity/coordinator/service tests
- Fixtures in [conftest.py](tests/conftest.py): `today_prices()`, `tomorrow_prices()`, `make_nordpool_slot()`; shared helpers in [helpers.py](tests/helpers.py) (imported as `from helpers import ...` — `pytest.ini` sets `pythonpath = tests`)

## Translations Gotcha

`strings.json` is **never read at runtime** by custom components. It's a source/blueprint file only. Custom components **must** have `translations/en.json` manually created — without it, `translation_key` lookups return `None`. Always update both files in sync.

## CI/CD

- **[validate.yaml](.github/workflows/validate.yaml)** — HACS + Hassfest validation on push to main, PRs, and daily
- **[release.yaml](.github/workflows/release.yaml)** — Triggered by `v`-prefixed semver tags (e.g., `v3.3.0`, `v3.3.0-rc.1`). Uses the annotated tag body as release notes, auto-updates manifest version (`v` stripped), creates GitHub release with zip, pushes version bump to main

### Release Process

1. Run `/release patch|minor|major` (or `rc`) — the skill computes the version, writes the changelog into an annotated tag, and pushes it
2. GitHub Actions handles the rest (manifest update, zip, release notes from the tag body)

RC tags (`-rc.N`) are published as prereleases and skip the version bump to main.

## Config Keys (const.py)

**Immutable (ConfigEntry.data):** `CONF_NORDPOOL_SENSOR`, `CONF_NORDPOOL_TYPE`, `CONF_NAME`

**Mutable (ConfigEntry.options):** `CONF_STRATEGY`, `CONF_SELECTION_MODE`, `CONF_HOURS_PER_PERIOD` (LP), `CONF_MIN_HOURS_ON` (MR), `CONF_ALWAYS_CHEAP`, `CONF_ALWAYS_EXPENSIVE`, `CONF_PRICE_SIMILARITY_PCT`, `CONF_EXCLUDE_FROM`, `CONF_EXCLUDE_UNTIL`, `CONF_CONTROLLED_ENTITIES`, `CONF_PERIOD_FROM`, `CONF_PERIOD_TO`, `CONF_MIN_CONSECUTIVE_HOURS` (LP/MR), `CONF_MIN_OFF_HOURS` (LP), `CONF_ROLLING_WINDOW` (MR)

## Common Tasks

### Adding a New Sensor
1. Create sensor class in `sensor.py` extending `CoordinatorEntity` + `SensorEntity`
2. Set `_attr_translation_key` and `_attr_unique_id`
3. Add entries to `strings.json`, `translations/en.json`, and `translations/sv.json`
4. Register in `async_setup_entry()`
5. Add tests
6. **Update README.md** if user-facing

### Adding a New Config Option
1. Add constant to `const.py`
2. Update appropriate step schema in `config_flow.py` (init, lowest_price, or minimum_runtime)
3. Update `strings.json` + both translation files
4. Update `coordinator.py` to read and use the option
5. Add tests to `test_config_flow.py`
6. **Update README.md** configuration table
