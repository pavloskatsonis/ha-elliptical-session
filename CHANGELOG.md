# Changelog

## 1.10.0
- The clock starts with your first pedal strokes: after Start, the session shows
  **Waiting** until you pedal (up to 10 minutes; Stop cancels it without recording).
- Auto-pause: 5 seconds without pedalling pauses the session, and pedalling again for
  2 seconds resumes it. A pause you press yourself doesn't resume by itself. A dropped
  connection doesn't pause; it reconnects.
- Both under **Configure**, on by default. The paused and resumed events carry `auto`.

## 1.9.1
- Card: clearer calorie line, "312 kcal (average) · from power 300 · from heart rate 324 ·
  console's own 164", with tooltips and an ⓘ that explains each number.

## 1.9.0
- Events for automations: `elliptical_session_started`, `_paused`, `_resumed`,
  `_finished`, `_zone_changed` and `_recovery`, with the session's data.
- Device triggers for each of them in the automation editor; *Heart-rate zone changed* can
  be limited to one zone.
- A zone change fires once the heart rate has stayed in the new zone for 10 seconds.

## 1.8.0
- Time in each heart-rate zone per session: a coloured bar in History, and minutes per zone
  on the live and past sessions' graphs.
- This week: sessions, minutes, calories and activity minutes against a weekly goal
  (zones 2–3 count once, 4–5 twice; default 150, under **Configure**).
- Trends over 12 weeks: activity minutes, calories, efficiency (average power ÷ average
  heart rate) and heart-rate recovery.
- The card suggests raising your maximum heart rate when recent sessions keep going above it.
- Older sessions get zones and efficiency from their saved samples at the first start.
- New websocket command `elliptical_session/stats`.

## 1.7.2
- Calories: two independent estimates, from the work at the pedals (power over time, at an
  adjustable efficiency, default 22 %) and from heart rate (Keytel 2005, from your weight,
  age and sex), averaged. The card's **Calories** tile shows the result; the line under
  the graphs' title shows both estimates and the console's own number.
- New sensor `sensor.elliptical_calories`. Sessions store all three values; the History
  list, logbook and TCX export use the combined one.
- New settings under **Configure**: weight, year of birth, sex, efficiency.

## 1.7.1
- Heart-rate recovery: after Stop, the integration measures how fast your heart rate drops
  in the 2 minutes after the pedals stop (counted from the last pedal stroke), and grades
  the 1-minute drop. It compares with your usual once there are three earlier results.
  Pedalling during the 2 minutes, a heart-rate gap or a new session cancels it.
- Shown on the card during and after, in the History list, on past sessions' graphs, in
  the logbook and in the CSV export. Exports and the disconnect wait until it's done.
- New option under **Configure** to switch it off.

## 1.6.0
- Card: the cadence and power graphs show the session's average and maximum next to their
  name, and a dashed line at the average. Time spent not pedalling (0) is left out, so a
  pause doesn't pull the average down. Past sessions in History show them too.

## 1.5.1
- Card: heart rate moves into the row of tiles, in place of speed, coloured by zone. The
  separate heart-rate line is gone, and avg/max sit at the end of the zone bar, so a phone
  shows more at once. Without heart rate, the speed tile stays.
- Card: the zone's number and name are no longer written out; the zone bar shows it.

## 1.5.0
- Heart rate straight from a Mi Band or Amazfit band: pick the band under **Configure**
  (or type its Bluetooth address). The integration reads its broadcasts from every
  Bluetooth adapter and proxy at once, so one that misses a broadcast doesn't leave a gap.
  No ESPHome package needed.
- The band comes first, then the heart-rate sensor, then the console. The heart rate is
  cleared after 20 seconds without a broadcast.
- README: how to make ESPHome proxies listen most of the time.

## 1.4.0
- Start no longer drops the connection when the console was asleep. It asks for a
  connection only once the console is awake, and leaves a waiting FTMS integration to
  Home Assistant, instead of restarting it on top. Restarts that piled up used to drop the
  connection right after the session started.
- After you press Start, it waits up to 90 seconds for you to wake the console.
- The session only shows as running once the console has actually started. If the
  connection drops while starting, it tries once more.
- If the connection drops during a session, it reconnects by itself and restores the level.
- New action `elliptical_session.connect`; the card's Reconnect button uses it.

## 1.3.4
- Uses the device's single `config_entry_id` on newer Home Assistant versions, instead of the
  deprecated `config_entries` (which stops working in 2027.10). Older versions still work.

## 1.3.3
- Translation strings no longer contain an example URL; it's passed as a placeholder (hassfest).

## 1.3.2
- Integration icon (shown in Home Assistant 2026.3 and newer).
- README: screenshot, requirements, compatibility, troubleshooting, one-click HACS button.
- Works with Home Assistant versions without `async_loaded_entries`.

## 1.3.1
- Nextcloud: private-CA and self-signed certificates are accepted under Python 3.13
  (Home Assistant 2025+). Signature, chain, expiry and hostname are still verified.
- A clearer error when the certificate doesn't list the server's address. The exact TLS
  error goes to the log.

## 1.3.0
- Choose export formats (TCX, CSV) and destinations (local folder, Nextcloud).
- A separate retry queue and status per destination.
- Earlier sessions are exported when a destination is enabled later.

## 1.2.0
- Every session is recorded per second and kept permanently.
- History list on the card; tap a session to see its graphs.
- Export to Nextcloud as TCX and CSV over WebDAV.

## 1.1.0
- Connects when the console wakes up, and starts a session when you begin pedalling.
  Both can be switched off.

## 1.0.1
- "Connecting…" feedback on Start, and a hint to wake the console.

## 1.0.0
- First release: programs, heart-rate program and zones, session graphs, connect on Start
  with auto-disconnect, and a logbook entry per session.
