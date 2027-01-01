# Elliptical Session

[![Validate](https://github.com/pavloskatsonis/ha-elliptical-session/actions/workflows/validate.yml/badge.svg)](https://github.com/pavloskatsonis/ha-elliptical-session/actions/workflows/validate.yml)
[![GitHub release](https://img.shields.io/github/v/release/pavloskatsonis/ha-elliptical-session)](https://github.com/pavloskatsonis/ha-elliptical-session/releases)
[![HACS custom repository](https://img.shields.io/badge/HACS-custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)

Programs, heart-rate zones, session history and a dashboard card for **ellipticals (cross
trainers) with a Bluetooth FTMS console**, in Home Assistant. It builds on the
[Fitness Machine Service (FTMS) integration](https://github.com/dudanov/hassio-ftms),
which connects to the machine. This integration runs the sessions.

![The card after a Fat burn session: heart-rate recovery, time in zones, graphs with averages, this week's progress and the history](https://raw.githubusercontent.com/pavloskatsonis/ha-elliptical-session/main/docs/desktop.jpg)
*After a Fat burn session on a wide screen: the heart-rate recovery, calories, time in each zone, the graphs with their averages, this week's progress and the history list.*

<img src="https://raw.githubusercontent.com/pavloskatsonis/ha-elliptical-session/main/docs/phone.jpg" alt="The card during a Fat burn session on a phone" width="300">

*During a session on a phone: the program, heart rate coloured by zone, and the graphs below.*

Many FTMS consoles, such as the Zipro iConsole+, blank their own screen while an app is
connected, so the whole session runs from Home Assistant:

- **Live session:** clock, time left, level, heart rate, power, cadence, distance, kcal.
  Without heart rate, speed takes its place. (FTMS ellipticals usually calculate speed from
  cadence, so it adds little; it's still recorded and exported.)
- **Controls:** Start / Pause / Stop, and −/+ level.
- **Programs:** Rolling hills, Hill climb, Intervals, Fat burn and Stairs, stretched over
  your level range and duration. Custom lets you draw your own profile on the chart.
  During a program, −/+ shifts the whole curve.
- **Heart rate program:** after a 2-minute warm-up, adjusts the level every 30 s to hold a
  target heart rate (±5 bpm).
- **Heart-rate zones** by % of your maximum heart rate: Z0 below 50 %, Z1 50–60 %,
  Z2 60–70 %, Z3 70–80 %, Z4 80–90 %, Z5 90 % and above. Average and max per session.
- **Session graphs:** heart rate, cadence, power and resistance on one time axis, from
  Home Assistant's history. Cadence and power show their average and maximum, with a dashed
  line at the average; time spent not pedalling is left out.
- **Connects only when needed:** Home Assistant connects when the console wakes up (press
  a key or pedal), and lets go a few minutes after the session ends. The console then works
  on its own again.
- **Pedal to start:** once connected, a few seconds of pedalling starts a session with the
  selected program. Start on the card works too, even while the console is still dark: it
  waits for you to wake it.
- **The clock starts with your first strokes:** after Start, the session waits until you
  pedal (up to 10 minutes), so getting on the elliptical doesn't count.
- **Auto-pause:** 5 seconds without pedalling pauses the session; pedalling again resumes
  it. A pause you press yourself stays until you resume. Both can be switched off under
  **Configure**.
- **Reconnects by itself:** if the connection drops during a session, it reconnects and
  restores the level. The session keeps going.
- **Training insight:** time in each heart-rate zone per session, this week's totals
  against a goal, 12-week trends and a check on your maximum heart rate. See
  [Training insight](#training-insight).
- **Events for automations:** session started, paused, resumed, finished, heart-rate zone
  changed and recovery measured, as events and as device triggers. See
  [Automations](#automations).
- **Calories:** estimated from the work you did and from your heart rate, and the two
  combined. See [Calories](#calories).
- **Heart-rate recovery:** after Stop, it measures how fast your heart rate drops in the
  2 minutes after the pedals stop, and rates it. See
  [Heart-rate recovery](#heart-rate-recovery).
- **Session history:** every session is recorded second by second and kept permanently. The
  card lists them, and tapping one shows its graphs.
- **Exports (optional):** after each session, TCX and/or CSV files go to a local folder
  and/or your Nextcloud.
- **Logbook entry per session:** program, time, km, kcal and heart rate.

## Requirements

- **Home Assistant:** developed and tested on 2026.2. It should work from 2025.1 on, but
  that's untested. The integration's icon shows from 2026.3.
- The **[Fitness Machine Service integration](https://github.com/dudanov/hassio-ftms)**,
  set up for your elliptical. Choose the *Cross trainer* type if the setup asks.
- **Bluetooth in Home Assistant** that reaches the machine: the host's adapter or an
  ESPHome Bluetooth proxy nearby.
- Optional: heart rate, either from a Mi Band / Amazfit band that broadcasts it (read
  directly, see [Heart rate from a band](#heart-rate-from-a-band)), or from any heart-rate
  sensor in Home Assistant, e.g. a chest strap.

### Compatibility

Tested with a **Zipro elliptical with an iConsole+ console**, which reports itself as an
indoor bike but sends cross-trainer data. Other FTMS cross trainers and bikes should work
if the FTMS integration gives them *Time elapsed* and *Resistance level* sensors and a
*Target resistance* control. Reports for other machines are welcome in the issues, whether
it works or not.

## Install

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=pavloskatsonis&repository=ha-elliptical-session&category=integration)

1. Click the button above. Or, in HACS, go to **⋮ → Custom repositories**, add
   `https://github.com/pavloskatsonis/ha-elliptical-session`, type **Integration**.
2. Install **Elliptical Session** and restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → Elliptical Session**, and fill in:
   - **Elliptical:** your FTMS device.
   - **Heart-rate band (optional):** a Mi Band or Amazfit band, picked from the list of
     bands Home Assistant has heard, or its Bluetooth address typed in.
   - **Heart-rate sensor (optional):** any other heart-rate sensor. Without a band or a
     sensor, the console's heart rate is used if it reports one.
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
| `sensor.elliptical_calories` | Calories of the session, with `from_work`, `from_heart_rate`, `console` and `work_kj` attributes. |
| `sensor.elliptical_heart_rate` | Heart rate, with `zone`, `zone_bounds`, `average`, `peak` and `source` attributes. |
| `select.elliptical_program` | The program. |
| `number.elliptical_duration`, `_level_min`, `_level_max`, `_target_heart_rate` | Program settings. A duration of 0 means no limit, in Manual and Heart rate only. |
| `text.elliptical_custom_profile` | Custom levels, e.g. `4,6,8,10`. |
| `button.elliptical_start` / `_pause` / `_stop` | Session control. |

`sensor.elliptical_session` also reports `sessions` (how many are stored), `exports` (the
active destinations) and `export_status` (per destination: `ok`, `pending` or `error: …`).

**Actions:** `elliptical_session.start`, `.pause`, `.stop`, `.connect` and `.adjust_level`
(`delta`) can be used in automations.

It finds the elliptical's entities by their FTMS keys, so renaming them doesn't break
anything. It needs these FTMS sensors to be **enabled**: *Time elapsed*, *Resistance level*,
*Distance total*, *Energy total*, *Power*, *Cadence* or *Step rate*, and *Speed*.

## Session history and Nextcloud

While a session runs, the integration records one sample per second: heart rate, cadence,
power, speed, distance, kcal, resistance, the program's target level and its segment. It
saves them to disk every minute, so a restart mid-session loses at most a minute. At Stop,
sessions of at least one minute are kept in `/config/elliptical_session/`, independent of
Home Assistant's recorder, so they don't expire after 10 days. The card's **History** list
shows them, and tapping one opens its graphs.

### Exporting files

In **Configure → Export sessions**, choose:

- **File formats:** **TCX** has heart rate, cadence, power, speed and distance per second,
  and fitness apps and trackers can import it. **CSV** has every recorded column, for
  spreadsheets. Pick one, both, or none.
- **Save to:**
  - **Local folder:** a folder on the Home Assistant machine. The default is
    `/media/elliptical`. On Home Assistant OS you can also use `/share/…`, and both are
    reachable through the Samba add-on.
  - **Nextcloud:** uses the settings below.

  Pick either, both, or none.

Files are named after the session, e.g. `2026-12-11 17-05 Rolling hills.tcx`. When you
enable a destination later, the sessions you've already recorded are exported there too.

### Nextcloud settings

Under **Configure → Save sessions to Nextcloud**:

- **Nextcloud address:** e.g. `https://cloud.example.com` or `https://192.168.1.20`.
- **Username** and an **app password**. Create one under Nextcloud's Personal settings →
  Security, e.g. named "Home Assistant".
- **Folder:** default `Fitness/Elliptical`. It's created if it doesn't exist.
- **Certificate file:** only needed if your server uses a private or self-signed
  certificate. Copy its PEM file into Home Assistant, e.g. `/config/nextcloud.pem`, and enter
  that path. Tick **Skip the hostname check** only if the certificate doesn't list the address
  you entered. The certificate itself is still verified.

All of this is checked when you save: the Nextcloud login and folder, and whether the local
folder is writable. If an export fails later, for example because the server is down or the
password has changed, the session stays queued for that destination. It's retried every
hour and at every restart. The card's History heading shows each destination's status, with
⏳ next to sessions that haven't reached every destination yet.

## Heart rate from a band

Mi Band and Amazfit bands can broadcast your heart rate over Bluetooth while a workout runs
on the band (Mi Band 6: start a workout on the band; on some models also turn on heart-rate
sharing). The integration reads those broadcasts directly. There's nothing to install on
the band's phone app, and no connection to the band, so it stays connected to its app as
usual.

Home Assistant collects broadcasts from every Bluetooth adapter: the host's own and every
ESPHome proxy. It keeps the freshest one per device, so a broadcast that one adapter misses
can still arrive through another. The heart rate is cleared after 20 seconds without a
broadcast. The order is: band, then the heart-rate sensor, then the console.

Tested with the Mi Smart Band 6. Other Mi Band and Amazfit models probably use the same
format, but that's untested.

**ESPHome Bluetooth proxies:** by default a proxy listens only about 10 % of the time,
which can miss a band's broadcasts for long stretches, especially while the same proxy
also holds the elliptical's connection. Let it listen most of the time:

```yaml
esp32_ble_tracker:
  scan_parameters:
    interval: 320ms
    window: 300ms
    active: true
```

On a proxy with Wi-Fi, keep the window at 600 ms or below (ESPHome warns otherwise); Wi-Fi
shares the radio. On Ethernet, `interval: 1100ms` and `window: 1100ms` listens all the time.

## Training insight

- **Time in zones:** every session records the minutes in each heart-rate zone. It shows as
  a coloured bar under each session in History, and with the minutes per zone on the
  graphs (live and for past sessions).
- **This week:** sessions, minutes and calories since Monday, plus **activity minutes**
  against a weekly goal (default 150, under **Configure**; 0 hides it). Minutes in zones 2–3
  count once and in zones 4–5 twice, as in the usual health guideline (150 minutes moderate
  or 75 vigorous a week). Sessions without heart rate count their pedalling minutes.
- **Trends** (the *trends* link next to This week): the last 12 weeks of activity minutes,
  calories, **efficiency** and **recovery**. Efficiency is average power ÷ average heart
  rate while pedalling, in W per bpm: when it rises, you produce more power for the same
  heart rate, the clearest sign of improving fitness. It needs at least 5 minutes of
  pedalling with heart rate. Recovery is the average graded 1-minute recovery of the week.
- **Maximum heart rate check:** if 2 of your last 10 sessions peaked at least 2 bpm above
  the maximum you set, the card suggests raising it. The zones are only as good as that
  number.

Sessions recorded before 1.8.0 get their zones and efficiency calculated from their saved
samples at the first start.

## Automations

The integration fires an event on Home Assistant's event bus at each step of a session.
In the automation editor they're also **device triggers**: choose **Device → Elliptical**,
then e.g. *Session started* or *Heart-rate zone changed* (optionally only for one zone).

| Event | When | Data, besides `entry_id`, `device_id`, `program` |
|---|---|---|
| `elliptical_session_started` | the session's clock starts (with the first strokes) | `duration` (seconds, or empty without a limit) |
| `elliptical_session_paused` / `_resumed` | pause and resume | `elapsed`, `auto` (an automatic pause or resume) |
| `elliptical_session_finished` | Stop, or the program's end | `completed`, `session_id`, `active_seconds`, `distance_m`, `kcal`, `hr_avg`, `hr_max`, `zones_s`, `recovery` (a recovery measurement follows) |
| `elliptical_session_zone_changed` | the heart rate stays in a new zone for 10 seconds | `zone` (0–5), `previous`, `heart_rate` |
| `elliptical_session_recovery` | the heart-rate recovery is measured or cancelled | `status`, `hrr1`, `hrr2`, `hr_stop`, `grade`, `reason`, … |

Zone changes wait 10 seconds so that a heart rate hovering on a zone boundary doesn't fire
again and again. They fire only during a session.

Example: a fan on from zone 3, off two minutes after the session.

```yaml
automation:
  - alias: Elliptical fan on
    triggers:
      - trigger: event
        event_type: elliptical_session_zone_changed
    conditions: "{{ trigger.event.data.zone >= 3 }}"
    actions:
      - action: fan.turn_on
        target: { entity_id: fan.office }
  - alias: Elliptical fan off
    triggers:
      - trigger: event
        event_type: elliptical_session_finished
    actions:
      - delay: "00:02:00"
      - action: fan.turn_off
        target: { entity_id: fan.office }
```

## Calories

The console's calorie count knows the work you do but not your body (it never gets your
weight through this integration). A band knows your body and heart rate but not the
machine. The integration makes two independent estimates and averages them:

- **From work:** the console's power, added up second by second, is the work at the pedals
  in kJ. The body turns about 20–25 % of the energy it burns into such work, so calories =
  work ÷ efficiency. The efficiency defaults to 22 % and can be changed under **Configure**.
- **From heart rate:** the Keytel equation (J Sports Sci 2005, without VO2max), from heart
  rate, weight, age and sex. It needs your **weight**, **year of birth** and **sex** under
  **Configure**, and heart rate for at least half the session.

The **Calories** tile shows the average, or the one estimate available, or the console's
number if neither works. The line under the graphs' title shows all of them:
`312 kcal (average) · from power 300 · from heart rate 324 · console's own 164`; tap ⓘ for
an explanation. The console's own number is for comparison only. Both estimates include what your
body burns at rest anyway; bands often show only "active" calories, so theirs is usually
lower. The average is what goes into the History list, the logbook and the TCX export; the
CSV keeps the console's running count per second.

## Heart-rate recovery

How fast the heart rate drops after exercise is a well-studied fitness marker. After
**Stop**, the card shows **Recovery · stop pedalling and stand still**. Get off (or stop
pedalling where you are) and stay still. The 2 minutes are counted from the moment the
pedals stop, not from Stop. If you stopped pedalling a few seconds before pressing Stop,
it counts from the last pedal stroke.

- **The result:** the drop after 1 minute (HRR1) and after 2 minutes (HRR2), from the
  highest heart rate around the stop. A wrist band lags a few seconds, so it looks up to
  10 seconds past the stop for the peak. Readings around 60 s and 114–120 s are averaged.
- **The grade** uses HRR1: 12 bpm or less **slow**, 13–20 **fair**, 21–30 **good**, more
  **excellent**. Only the 12 bpm line comes from research (hospital treadmill tests,
  Cole et al. 1999); the others are a rough guide. After three graded recoveries, the card
  also compares with your usual (the median of your last 10), which says more.
- **No grade** when the heart rate at the stop was below 75 % of your maximum: there was
  too little effort to recover from. The numbers are still kept.
- **Not measured** when you keep pedalling for more than a minute after Stop, pedal again
  during the 2 minutes, or the heart rate drops out for over 10 seconds. Pressing Start also
  ends it.

Posture changes the result: lying down gives the fastest drop, standing the slowest, and
moving slowly keeps the heart rate up. Do it the same way every time: standing still on
the elliptical, or sitting next to it. This is a fitness indicator, not a medical test.

The result appears in the History list (↓ and the 1-minute drop), on the past session's
graphs, in the logbook, and in the CSV export as rows marked `recovery`. Exports wait until
the recovery is done, and the elliptical stays connected until then. It needs heart rate
from a band or sensor, and can be switched off under **Configure**.

## How waking and pedal-start work

Many consoles stop advertising over Bluetooth while they sleep, and they can't be
connected then. When the console has been silent for about 3 minutes (Home Assistant's
Bluetooth timeout) and then advertises again, the integration takes that as "woke up" and
connects. If nobody pedals, it disconnects again after the idle time.

Once connected and without a session, pedalling for 3 seconds starts one. This doesn't
happen within a minute of stopping a session, so coasting down after Stop doesn't start a
new one. If you wake the console again within about 3 minutes of it going quiet, Home
Assistant may not notice the wake-up. In that case, press Start.

The integration asks for a connection only while the console is awake. Asking a sleeping
console makes the FTMS integration restart itself, and Home Assistant restarts it again
when the console wakes up. Restarts that pile up like this drop the connection that was
just made. So after you press Start, it waits up to 90 seconds for the console to wake.

Both behaviours can be switched off under the integration's **Configure**.

## Troubleshooting

- **Start says it couldn't connect.** Wake the console (press a key or pedal), close the
  console's own app on your phone, then try again. Most FTMS consoles accept only one
  Bluetooth connection at a time.
- **The FTMS device says "Failed setup, will retry".** That's normal while the console
  sleeps. Home Assistant sets it up again as soon as the console wakes up.
- **The program doesn't change the resistance.** Check that the FTMS device has a *Target
  resistance* control. Some consoles report resistance but don't accept commands.
- **"FTMS entities not found" in the log.** Enable the listed sensors on the FTMS device,
  under its entities.
- **No heart rate.** Select the band or sensor under **Configure**. Bands such as the Mi
  Band 6 only broadcast heart rate during a workout started on the band.
- **Heart rate comes and goes.** The adapters don't hear the band often enough. Give
  ESPHome proxies a longer scan window (see
  [Heart rate from a band](#heart-rate-from-a-band)), or add a proxy closer to you.
- **Nextcloud: "certificate couldn't be verified".** Use your server's certificate (or the
  CA that issued it) as a PEM file. If the message says the address isn't listed, tick
  **Skip the hostname check**. The log has the exact reason.

Please include the log lines that mention `elliptical_session` when you open an
[issue](https://github.com/pavloskatsonis/ha-elliptical-session/issues).

## Development

```bash
pip install pytest-homeassistant-custom-component
pytest
```

The tests run the integration against a simulated elliptical and Bluetooth stack, and a
small WebDAV server standing in for Nextcloud. See [CHANGELOG.md](CHANGELOG.md) for what
changed in each version.

---

This is a personal project, not affiliated with Zipro, iConsole or Nextcloud. It's MIT
licensed, see [LICENSE](LICENSE).
