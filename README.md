# Elliptical Session

A Home Assistant integration and dashboard card for ellipticals (cross trainers) that
speak Bluetooth FTMS, through the
[Fitness Machine Service integration](https://github.com/dudanov/hassio-ftms).

Ellipticals like the Zipro iConsole+ blank their own screen while connected, so the whole
session runs from Home Assistant:

- **Live session:** clock, time left, level, power, cadence, speed, distance, kcal.
- **Controls:** Start / Pause / Stop, and −/+ level.
- **Programs:** Rolling hills, Hill climb, Intervals, Fat burn and Stairs, stretched over
  your level range and duration. Custom lets you draw your own profile on the chart.
  During a program, −/+ shifts the whole curve.
- **Heart rate program:** after a 2-minute warm-up, adjusts the level every 30 s to hold a
  target heart rate (±5 bpm).
- **Heart-rate zones** by % of your maximum heart rate: Z0 below 50 %, Z1 50–60 %,
  Z2 60–70 %, Z3 70–80 %, Z4 80–90 %, Z5 90 % and above. Average and max per session.
- **Session graphs:** heart rate, cadence, power and resistance on one time axis, from
  Home Assistant's history.
- **Connects only when needed:** Home Assistant connects when the console wakes up (press
  a key or pedal), and lets go a few minutes after the session ends. The console then works
  on its own again.
- **Pedal to start:** once connected, a few seconds of pedalling starts a session with the
  selected program. Start on the card works too.
- **Logbook entry per session:** program, time, km, kcal and heart rate.

## Install

1. In HACS: **⋮ → Custom repositories**, add this repository's URL, type **Integration**.
2. Install **Elliptical Session** and restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → Elliptical Session**, and fill in:
   - **Elliptical:** your FTMS device.
   - **Heart-rate sensor (optional):** e.g. a band's heart-rate sensor. Without it, the
     console's heart rate is used if it reports one.
   - **Maximum heart rate:** the zones are calculated from it.
   - **Disconnect after a session:** default 5 minutes.
   - **Connect when the console wakes up** and **Start a session when you begin pedalling:**
     both on by default.

   You can change these later under the integration's **Configure**.
4. Add the card to a dashboard. A Panel view works best on a tablet:
   ```yaml
   type: custom:elliptical-card
   ```
   The card registers itself, so there's no resource to add and no cache to clear after
   updates.

## Entities

The integration creates one device, **Elliptical**:

| Entity | What it is |
|---|---|
| `sensor.elliptical_session` | idle / running / paused / finished. Its attributes carry what the card needs. |
| `sensor.elliptical_elapsed` | Session time in seconds, with pauses left out. |
| `sensor.elliptical_heart_rate` | Heart rate, with `zone`, `zone_bounds`, `average`, `peak` and `source` attributes. |
| `select.elliptical_program` | The program. |
| `number.elliptical_duration`, `_level_min`, `_level_max`, `_target_heart_rate` | Program settings. A duration of 0 means no limit, in Manual and Heart rate only. |
| `text.elliptical_custom_profile` | Custom levels, e.g. `4,6,8,10`. |
| `button.elliptical_start` / `_pause` / `_stop` | Session control. |

**Actions:** `elliptical_session.start`, `.pause`, `.stop` and `.adjust_level` (`delta`)
can be used in automations.

It finds the elliptical's entities by their FTMS keys, so renaming them doesn't break
anything. It needs these FTMS sensors to be **enabled**: *Time elapsed*, *Resistance level*,
*Distance total*, *Energy total*, *Power*, *Cadence* or *Step rate*, and *Speed*.

## How waking and pedal-start work

Many consoles stop advertising over Bluetooth while they sleep, and they can't be
connected then. When the console has been silent for about 3 minutes (Home Assistant's
Bluetooth timeout) and then advertises again, the integration takes that as "woke up" and
connects. If nobody pedals, it disconnects again after the idle time.

Once connected and without a session, pedalling for 3 seconds starts one. This doesn't
happen within a minute of stopping a session, so coasting down after Stop doesn't start a
new one. If you wake the console again within about 3 minutes of it going quiet, Home
Assistant may not notice the wake-up. In that case, press Start.

Both behaviours can be switched off under the integration's **Configure**.

## Moving from the YAML package

If you used the earlier `packages/elliptical.yaml` + `/local/elliptical-card.js` setup:

1. Delete `/config/packages/elliptical.yaml` and `/config/www/elliptical-card.js`.
2. Under **Settings → Dashboards → ⋮ → Resources**, delete the `/local/elliptical-card.js`
   resource.
3. Restart Home Assistant.
4. Under **Settings → Entities**, remove any leftover entities shown as unavailable, e.g.
   the old `sensor.elliptical_heart_rate`. Otherwise the new one gets a `_2` suffix.
5. Install this integration as above. In the card config, remove the `prefix:` line.

Your old sessions stay in Home Assistant's history. The new graphs and logbook entries
start with the first session after the switch.

## Development

```bash
pip install pytest-homeassistant-custom-component
pytest
```

The tests run the integration against a simulated elliptical. They cover start/connect,
the program runner, pause handling, the heart-rate program, zones, auto-disconnect and
settings persistence.
