<p align="center">
  <img src="https://brands.home-assistant.io/_/power_saver/icon@2x.png" alt="Power Saver logo" width="128" height="128">
</p>

<h1 align="center">Power Saver</h1>

<p align="center">
  A Home Assistant custom integration that schedules appliances during the cheapest (or most expensive) electricity hours using<br>
  <a href="https://www.home-assistant.io/integrations/nordpool/">Nordpool</a> prices to save money automatically.
</p>

<p align="center">
  <a href="https://github.com/hacs/integration"><img src="https://img.shields.io/badge/HACS-Default-41BDF5.svg" alt="HACS"></a>
  <a href="https://github.com/jyourstone/power_saver/releases"><img src="https://img.shields.io/github/v/release/jyourstone/power_saver" alt="Release"></a>
  <a href="https://github.com/jyourstone/power_saver/blob/main/LICENSE"><img src="https://img.shields.io/github/license/jyourstone/power_saver" alt="License"></a>
  <a href="https://buymeacoffee.com/jyourstone"><img src="https://img.shields.io/badge/Buy_Me_A_Coffee-FFDD00?logo=buy-me-a-coffee&logoColor=black" alt="Buy Me A Coffee"></a>
</p>

---

## Features

- **Two scheduling strategies** — Choose the one that fits your appliance
  - **Lowest Price** — Activate the cheapest hours within fixed time periods (e.g., cheapest 4 hours per day)
  - **Minimum Runtime** — Rolling window scheduling that ensures a minimum number of hours are active within a configurable window, at the cheapest available times (e.g., water heater must run 4 hours within every 28-hour window)
- **Cheapest or most expensive mode** — Select cheapest hours (default) or invert to select the most expensive
- **Always-cheap threshold** — Slots below a price threshold are always activated
- **Always-expensive threshold** — Safety cutoff to never activate above a certain price
- **Price similarity threshold** — Groups slots with nearly identical prices for more natural scheduling
- **Minimum consecutive hours** — Prevents short on/off cycles by requiring a minimum run duration
- **Minimum off time** — Prevents short off periods between runs (Lowest Price)
- **Excluded hours** — Block a time range from ever being activated (e.g., avoid grid fee peak hours)
- **Multiple instances** — Add one per appliance (water heater, floor heating, pool pump, etc.)
- **Currency-aware** — Price threshold fields follow your Nord Pool sensor's currency (SEK, NOK, DKK, EUR, ...)
- **Always on / Always off** — Force all controlled entities ON or OFF via switches, bypassing the schedule
- **Dynamic hours override** — Adjust scheduled hours at runtime via service calls (ideal for automations based on temperature, weather, etc.)
- **Emergency mode** — Keeps appliances running if price data is unavailable
- **No helpers needed** — All configuration is done through the integration's UI

## Requirements

- Home Assistant 2024.11.0 or newer
- Nord Pool integration, either the [native addon](https://www.home-assistant.io/integrations/nordpool/) or the [HACS custom addon](https://github.com/custom-components/nordpool), installed and configured, or another [sensor with prices in the same format](#custom-price-sensors)

## Installation

### HACS (Recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jyourstone&repository=power_saver&category=integration)

1. Click the button above, or search for **Power Saver** in HACS
2. Click **Install**
3. Restart Home Assistant

### Manual

1. Copy the `custom_components/power_saver` folder to your Home Assistant `custom_components` directory
2. Restart Home Assistant

## Configuration

[![Add integration to your Home Assistant instance.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start?domain=power_saver)

Click the button above, or add it manually:

1. Go to **Settings** -> **Devices & Services** -> **Add Integration**
2. Search for **Power Saver**
3. Follow the setup wizard (3 steps)

### Setup wizard

The setup flow guides you through all settings in three steps:

**Step 1 — Basics:** Select a Nord Pool sensor, give the instance a name, and choose a scheduling strategy (`Lowest Price` or `Minimum Runtime`).

**Step 2 — Strategy settings:** Configure strategy-specific parameters.

| Field | Strategy | Description |
|-------|----------|-------------|
| **Hours to activate per period** | Lowest Price | Number of cheapest hours to activate within each period |
| **Period start time** | Lowest Price | Start of the optimization period |
| **Period end time** | Lowest Price | End of the optimization period. Set both to the same value for 24-hour periods starting at that time (00:00 = calendar day). Supports cross-midnight periods (e.g., 22:00 to 06:00) |
| **Minimum consecutive active hours** | Lowest Price | Minimum consecutive hours per active block. Prevents short on/off cycling (empty = disabled) |
| **Minimum off time** | Lowest Price | Shortest allowed off period between two active blocks. Shorter gaps are switched on instead, which adds runtime beyond the configured hours: a lot if active slots are scattered, so combine it with minimum consecutive active hours (empty = disabled) |
| **Minimum hours on** | Minimum Runtime | Total hours the device must run within each rolling window. Runtime is spread across the cheapest available slots (e.g., 4 hours to heat a water tank) |
| **Rolling window** | Minimum Runtime | Size of the rolling time window in hours. The device must run for at least the minimum hours within this window (e.g., 28 hours = at least 4 hours on every 28 hours) |
| **Minimum consecutive active hours** | Minimum Runtime | Minimum consecutive hours per active block. Prevents short on/off cycling (empty = individual 15-min slots allowed) |

**Step 3 — Advanced options:** Price thresholds, time exclusions, and entity control.

| Field | Description |
|-------|-------------|
| **Mode** | `Cheapest hours` selects the cheapest hours; `Most expensive hours` inverts the schedule |
| **Always-cheap price** | Price below which slots are always active (empty = disabled) |
| **Always-expensive price** | Price at/above which slots are never active (empty = disabled) |
| **Price similarity threshold** | Prices within this percentage are treated as equal (empty = disabled) |
| **Exclude from / Exclude until** | Time range during which slots are never activated. Supports cross-midnight (e.g., 22:00 to 06:00). Both fields must be set (empty = disabled) |
| **Controlled entities** | One or more `switch`, `input_boolean`, or `light` entities to turn on/off automatically (empty = disabled) |

When the schedule changes state, Power Saver turns the controlled entities on or off and then checks that they actually reached that state. Any entity that didn't (for example after a cloud API error, or because its integration was still loading at startup) gets the command re-sent up to 5 times over the next several minutes (after about 10 s, 40 s, 100 s, 220 s and 520 s); if it still hasn't switched shortly after the last attempt (about 9 minutes after the change), a warning is logged. Once an entity has been seen in the right state, later changes made by a user or an automation are left alone. A change the device or its integration makes on its own (for example an optimistic state reverted after a failed command) is treated as a failed command and retried.

### Changing settings

All settings can be changed at any time via **Settings** -> **Devices & Services** -> **Power Saver** -> **Configure**. The options flow follows the same 3-step structure. Changes take effect immediately.

### Custom price sensors

To schedule on what you actually pay, for example Nord Pool plus taxes and grid fees, you can use any sensor with prices in the same format as the HACS Nord Pool sensor, such as a template sensor. It shows up in the Nord Pool sensor list when it has these attributes:

| Attribute | Description |
|-----------|-------------|
| `raw_today` | List of today's prices: `{"start": ..., "end": ..., "value": ...}`, one entry per 15 minutes |
| `raw_tomorrow` | The same for tomorrow. Can be empty or missing until the prices are published |

`start` must include the UTC offset (e.g. `2026-01-01T00:00:00+01:00`) and `value` must be a number, not text. The entries must be 15 minutes long: with hourly entries, the device would run four times as long as configured.

## Scheduling Strategies

### Lowest Price

Activates the cheapest N hours within fixed, repeating time periods. Best for appliances with a regular schedule.

**Example:** Run floor heating for the cheapest 6 hours per day.

How it works:
1. The schedule is computed once when price data becomes available and locked — it is never recalculated until new prices arrive or settings change
2. Slots are partitioned into periods based on period start/end times
3. Within each period, the cheapest slots are activated up to the minimum hours quota
4. Thresholds (always-cheap, always-expensive, similarity) are applied per period
5. If minimum consecutive hours is set, short blocks are moved to wherever they cost least (extending a block or forming a new one), keeping the total hours unchanged
6. If minimum off time is set, any shorter off gap between two active blocks is switched on, joining the blocks, also across period boundaries such as midnight. Gaps containing excluded slots, slots outside every period, or slots that may never be activated (always-expensive, or always-cheap in most-expensive mode) are left alone

### Minimum Runtime

Rolling window scheduling for appliances that must run for a minimum time within a given window. Best for water heaters, storage tanks, and similar appliances.

**Example:** Water heater must run at least 4 hours within every 28-hour rolling window, at the cheapest available times.

How it works:
1. The schedule is computed once when price data becomes available and locked — it is never recalculated until new prices arrive or settings change
2. A rolling window defines the total period (e.g., 28 hours). The device must be on for at least the minimum hours within this window
3. Within each window, the cheapest available slots are activated up to the minimum hours quota
4. Runtime can be spread across individual 15-minute slots or grouped into consecutive blocks inside each window (if minimum consecutive hours is set)
5. The window counts from when the device was last active, so after a long time off it runs right away. On first run (no history), the full window is available for scheduling. Use the `power_saver.restart_rolling_window` action to start over from now, for example when an EV is plugged in
6. Always-cheap slots get bonus activations outside the scheduled window

## Sensors

Each instance creates the following sensors:

### Status sensor

| State | Description |
|-------|-------------|
| `active` | The appliance should be running in the current time slot |
| `standby` | The appliance should be off in the current time slot |
| `excluded` | The slot is in the excluded time range and will never activate |
| `forced_on` | Always on is active — all controlled entities are forced ON |
| `forced_off` | Always off is active — all controlled entities are forced OFF |

### Attributes

| Attribute | Description |
|-----------|-------------|
| `current_price` | Electricity price for the current time slot |
| `min_price` | Lowest price today |
| `max_price` | Highest price today |
| `active_slots` | Total number of active slots in the schedule |
| `strategy` | Current scheduling strategy (`lowest_price` or `minimum_runtime`) |
| `schedule_hours_override` | Current hours override value (only present when an override is active) |

### Override switches

Each instance includes two override switches:

- **Always on** — Forces all controlled entities ON regardless of the schedule. The status sensor shows `forced_on`.
- **Always off** — Forces all controlled entities OFF regardless of the schedule. The status sensor shows `forced_off`.

The two switches are mutually exclusive — enabling one automatically disables the other. Turn both OFF to resume normal scheduling. Switch states persist across Home Assistant restarts.

### Service calls

Power Saver exposes services for adjusting the schedule at runtime. This is useful when the required runtime depends on external factors like outdoor temperature, solar production, or weather forecasts — call the service from an automation to adjust the schedule on the fly.

| Service | Description |
|---------|-------------|
| `power_saver.set_schedule_hours` | Override the number of hours to activate. Works for both strategies (Lowest Price: hours per period; Minimum Runtime: minimum hours on). The schedule is recomputed immediately. The override persists across restarts until cleared. |
| `power_saver.clear_schedule_hours_override` | Remove a previously set override and revert to the value in the integration options. |
| `power_saver.set_exclude_times` | Override the excluded time range. The schedule is recomputed immediately. The override persists across restarts until cleared. |
| `power_saver.clear_exclude_times_override` | Remove a previously set exclude times override and revert to the integration options. |
| `power_saver.restart_rolling_window` | Minimum Runtime only. Start the rolling window over from now, as if the device had just been active, so earlier off time no longer counts. The schedule is recomputed immediately. |

All services require a `device_id` parameter — the Power Saver device to target. In the UI the device picker only shows Power Saver devices.

**Example automation** — Set heat pump runtime based on outdoor temperature:

```yaml
automation:
  - alias: "Adjust heat pump runtime"
    trigger:
      - platform: time
        at: "00:05:00"
    action:
      - service: power_saver.set_schedule_hours
        data:
          device_id: abc123  # Your Power Saver device ID
          hours: >-
            {% set temp = states('sensor.outdoor_temperature') | float(0) %}
            {% if temp < -15 %}24
            {% elif temp < -5 %}18
            {% elif temp < 5 %}12
            {% elif temp < 15 %}6
            {% else %}0
            {% endif %}
```

When an override is active, the status sensor exposes a `schedule_hours_override` attribute with the current value.

### Diagnostic sensors

| Sensor | Type | Description |
|--------|------|-------------|
| **Schedule** | Sensor | Full schedule with all time slots, prices, and statuses |
| **Last Active** | Sensor | Timestamp of the most recent past active slot |
| **Active Hours in Period** | Sensor | Scheduled active hours in the current period |
| **Next Change** | Sensor | Timestamp of the next state transition |
| **Next Active** | Sensor | Timestamp of the next transition into an active slot |
| **Next Inactive** | Sensor | Timestamp of the next transition out of an active slot |
| **Emergency Mode** | Binary sensor | Indicates if running without price data (problem badge) |

## Upgrading to v3.x

v3.x is a **breaking change**. Existing Power Saver entries must be removed and recreated. The setup flow now asks for a scheduling strategy upfront (`Lowest Price` or `Minimum Runtime`) and shows only the relevant settings for each strategy.

## Dashboard example

You can visualize the electricity price alongside the Power Saver schedule using the [ApexCharts Card](https://github.com/RomRider/apexcharts-card) for Home Assistant. This gives you a clear overview of when the appliance is active and how it correlates with the price.

<p>
  <img src="images/apexcharts_example.png" alt="ApexCharts price and schedule graph">
</p>

Replace `sensor.heater_power_saver_schedule` with your own schedule sensor entity ID.

<details>
<summary>ApexCharts card YAML</summary>

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: Price 48t + Powersaver
now:
  show: true
  label: Now
graph_span: 2d
span:
  start: day
yaxis:
  - id: price
    show: true
  - id: usage
    show: true
    opposite: true
  - id: powersaver
    show: false
    min: 0
    max: 1
apex_config:
  stroke:
    width: 2
  dataLabels:
    enabled: true
  fill:
    type: gradient
    gradient:
      shadeIntensity: 1
      inverseColors: false
      opacityFrom: 0.45
      opacityTo: 0.05
      stops:
        - 10
        - 50
        - 75
        - 1000
  legend:
    show: false
  yaxis:
    - decimalsInFloat: 1
      floating: false
      forceNiceScale: true
    - decimalsInFloat: 0
      floating: false
      forceNiceScale: true
    - decimalsInFloat: 0
      floating: false
series:
  - entity: sensor.heater_power_saver_schedule
    yaxis_id: price
    extend_to: now
    name: Price
    type: area
    curve: stepline
    color: tomato
    show:
      legend_value: false
    data_generator: |
      return entity.attributes.schedule.map((entry) => {
        return [new Date(entry.time).getTime(), entry.price];
      });
  - entity: sensor.heater_power_saver_schedule
    data_generator: |
      return entity.attributes.schedule.map((entry) => {
        return [new Date(entry.time).getTime(), entry.status === "active" ? 1 : 0];
      });
    yaxis_id: powersaver
    extend_to: now
    name: " "
    type: area
    color: rgb(0, 255, 0)
    opacity: 0.2
    stroke_width: 0
    curve: stepline
    show:
      legend_value: false
      in_header: false
      name_in_header: false
      datalabels: false
```

</details>

## Disclaimer

The vast majority of this project was developed by an AI assistant. While I do have some basic experience with programming from a long time ago, I'm essentially the architect, guiding the AI, fixing its occasional goofs, and trying to keep it from becoming self-aware.
