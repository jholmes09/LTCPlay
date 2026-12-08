# LTC PLAYER: SYSTEM REFERENCE FOR A LOCAL CLAUDE SESSION ON THE SHOW PLAYER

Written 2026-12-08 from repo jholmes09/LTCPlay at commit 3f002e7 (main, merge of PR 347, dated 2026-12-03). Audience: a Claude session running on the show machine. Not for human reading. Dense on purpose.

Confidence tags used throughout:
- [C] = read directly in code or a current doc by the author of this file.
- [A] = reported by a code-reading sub-agent with line citations; not independently re-read. Treat as very likely right, verify before acting on it where a wrong answer costs something.
- [U] = unconfirmed. Do not rely on it. Check the installed code.

The installed build on the machine may differ from 3f002e7. Section 1 says how to find out. Where this file and the installed code disagree, the installed code wins; where a module docstring and the code disagree, the code wins (section 17 lists known stale docstrings).

---

## 0. RULES OF ENGAGEMENT (read first, every session)

This software drives real flame effects, lasers, haze, a fuel pump, video, audio and pixel lighting in front of a paying audience. The Fire and Ice show ("Ignite the Night", Thanksgiving Point, Lehi UT) is in season as of this writing: example schedule runs 2026-11-14 to 2027-01-02, Thu/Fri/Sat nights, America/Denver, a show every 20 minutes. Assume a show could be live or minutes away unless you have checked.

Hard rules:
1. Before any change, restart, or file write, read `GET http://127.0.0.1:7878/api/remote/status` and `GET http://127.0.0.1:7878/api/remote/restart-check` (loopback only). If `schedule.state` is SHOW, PAUSED, STANDBY or HOLD with shows still to come, or any flame group is armed or wanted, or `restart-check` returns a refusal, do not restart anything and do not edit files the running programs depend on. Tell the human and wait.
2. Never End task, `taskkill /F`, `Stop-Process -Force` or otherwise hard-kill `flamesafe.exe`, `ltcplay.exe`, `ltcplay-deck.exe` or `LTC Player.exe`. A hard-killed flamesafe sends no zeros: the flame node keeps the last DMX packet until its own sACN-loss timeout, and a flame that was on stays on until then or until the head's Max Flame Duration. The only stop paths are the Start menu "Stop LTC Player" or `"C:\Program Files\LTC Player\LTC Player.exe" --stop --quiet` (section 13).
3. Never send any POST that arms, fires, purges, unlocks, starts a show, resumes, runs the pump, turns hazers on, arms lasers, or turns `screen_arming` on. Those are human operator actions. You may always read. Stop, Hold and disarm routes are safety presses and never refused, but pressing them is still the human's call unless the human in the session tells you to.
4. Never write to the flame sACN universe, the flamesafe loopback ports (5571 to 5574 in the example), or the Art-Net/sACN pixel universes from any tool of your own. flamesafe must be the sole writer of the flame universe. A second keyed sender disarms everything; an unkeyed one at equal or higher sACN priority can merge at the node.
5. Never put remote-access software, a tunnel, port forward, Tailscale subnet route, exit node, Serve or Funnel on the show machine. The web page binds 127.0.0.1 plus at most one saved private address plus, only if a SuperUser turned it on, one Tailscale address. Never 0.0.0.0.
6. Never delete or hand-edit `ltcplay_users.json`, `ltcplay_users.made`, `ltcplay_users_key.json`, `ltcplay_superuser.made`, `logs\audit\ltcplay_superusers.json`, `ltcplay_users_signal.json`, or anything under `logs\audit\`. A missing users file with the marker present locks everything except safety presses. Audit files are hash chained; an edit breaks the chain.
7. Never hand-edit state files the engine owns: `ltcplay_tonight_*.json`, `ltcplay_stop_hold.json`, `ltcplay_lockout.json`, `fuel.json`, `fuel_shows.json`, `haze.json`, `ltcplay_fireball_charge.json`, `programs.json`. Deleting `ltcplay_stop_hold.json` or `ltcplay_lockout.json` removes a safety state a human put there.
8. Config edits: write valid JSON, UTF-8 without BOM for `flamesafe.json` (a BOM counts as broken there [C]), atomically (write a temp file in the same folder, then replace). Keep a dated copy of the old file first. Unknown keys are refused by most parsers (flamesafe.json at every level, ltcplay_fire_ice.json, schedule, morning, announce, weather, live_flame). A bad `showpc.json` silently falls back to ALL defaults, which can point the supervisor at a different show folder and schedule [A]. Validate before saving.
9. A changed `flamesafe.json` needs all of LTC Player stopped and started (flamesafe and the deck keep their old copy otherwise). Editing aim slots or passthrough needs both flamesafe and the engine restarted together. Never do this with anything armed or a show pending.
10. Do not run `LTC Player.exe --update --quiet` or `--rollback --quiet` unless the human asked for exactly that: `--quiet` auto-confirms [A].
11. Do not set any `LTCPLAY_BENCH_*` or `LTC_TRACEMALLOC` environment variable on the show machine: with them set the engine refuses show control on [A].
12. Code changes do not happen on the show machine. The repo rule is: code, PRs and CI in a cloud session; releases are GitHub Releases installers (tag `ltc-YYYY.MM.DD.N`). If the rack header says MODIFIED SINCE, a shipped file was edited in place; do not cause that. Report bugs back to Jeff with the diagnostics bundle (section 14) rather than patching in place.
13. Operator-facing text has no em or en dashes. Jeff does not type into Terminal; launchers are double-click files.
14. If in doubt whether an action touches the rig: it does. Ask.

Safe, read-only things you can always do: read logs, journals and settings; call loopback GET routes (section 12.3); run `python -m ltcplay.audit verify`; compare files against the examples.

---

## 1. WHICH INSTALL AM I ON

There are two deployments with very different active code paths.

A. Dollywood Mac, GPL 2026. Frozen at tag `gpl-2026.09.15.10`. Plain LTC chase: an audio LTC input drives FSEQ playback to pixel controllers. No scheduler, no conductor, no flames, no flamesafe, no Stream Deck program, no users. Launched by `.command` files; state files sit beside the launcher; LaunchAgent `com.jeffholmespresents.ltcplay`. The repo copy of its show file is `gpl2026_timeline.json`. Most of sections 4 to 11 do not apply. Code newer than the freeze is not on that machine.

B. Windows show PC, Fire and Ice. Installed to `C:\Program Files\LTC Player\`, settings in `%LOCALAPPDATA%\ltcplay\`, show files in `Documents\LTC Shows` (default). Four programs: supervisor `LTC Player.exe`, `flamesafe.exe`, `ltcplay.exe` (engine and web page), `ltcplay-deck.exe` (Stream Deck). ltcplay is the master clock (audio_master): it plays the show audio itself, sends Art-Net timecode to MadMapper and BEYOND, plays FSEQ pixels, and feeds flame cues to flamesafe.

How to tell and what version:
- Windows: the rack screen header reads "LTC Player release X, build Y". `GET /api/remote/status` has `version`. `"C:\Program Files\LTC Player\LTC Player.exe" --version` writes to `%LOCALAPPDATA%\ltcplay\logs\supervisor.log`. Presence of `%LOCALAPPDATA%\ltcplay\showpc.json` means supervisor-run Windows install; its `show_mode` is `fire_ice` (default) or `plain`.
- Mac: `What is installed here.command`; `./ltc --version` [U exact flag]; `VERSION` file written at packaging.
- The build id hashes the package, every top-level and `Tools/` `.command`, `ltc` and `selftest.py` (`ltcplay/version.py`) [C]. Editing any of them changes the id and shows MODIFIED SINCE.

Shell caveat on Windows: an MSIX-packaged shell (some Store terminals, some packaged apps) redirects AppData; `LTC Player.exe` refuses there (exit 4) and you will read the wrong `%LOCALAPPDATA%`. Use a normal PowerShell or cmd [A].

---

## 2. ARCHITECTURE AT A GLANCE (Windows Fire and Ice)

```
                         operator
        rack screen / iPad / phone (browser)      Stream Deck Mini (USB)
                    | HTTP 7878                         |
                    v                                   v
   +----------------------------------+        +------------------+
   | ltcplay.exe  (ENGINE)            |<------>| ltcplay-deck.exe |
   |  web.py + remote.py  (pages,API) | HTTP   |  streamdeck.py   |
   |  users / audit / journal         | loop-  |  ONLY arm sender |
   |  schedule + schedule_service     | back   +---------+--------+
   |  conductor (one executor thread) |                  | arm link UDP (keyed, loopback, 20 Hz)
   |  ShowRunner (fire_ice.py)        |                  v
   |  AudioMaster clock -> audio child|   flame link   +-----------------+
   |  Player + Sender (FSEQ pixels)   |--------------->| flamesafe.exe   |
   |  FlameLink + FlameCues           | UDP keyed 40Hz |  composer/rules |
   |  madmapper.py (OSC) beyond.py    |<---------------|  SOLE WRITER of |
   +---+-----+------+-----+-----------+  status mirror |  flame universe |
       |     |      |     |                            +--------+--------+
 E1.31/|     |Art-  |OSC  |OSC 8100 + Art-Net TC                | sACN unicast prio 200, 40 Hz
 ArtNet|     |Net TC|8000 |                                     v
       v     v      v     v                              flame DMX node -> G-Flames, wave flamers,
   pixel   MadMapper     BEYOND (lasers)                 fireball, hazers, fuel pump
 controllers (video)                                     (physical key switch + certified e-stop +
                                                          gas valve are OUTSIDE software)
   audio interface (show stems, announcements)      booth speaker (alert notes, never the PA)
```

Supervisor `LTC Player.exe` [A]:
- Start order: flamesafe, engine, deck. Stop order: deck, engine, flamesafe, each by Ctrl-Break with a 20 s wait, never a hard kill.
- Command lines: `flamesafe.exe <config>`; `ltcplay.exe serve --folder <show_folder> --port <port> --no-browser --network-if-saved --schedule <schedule> --announce <dir>\ltcplay_announce.json`; `ltcplay-deck.exe --flamesafe-config <cfg> --ltcplay-url http://127.0.0.1:<port>`. Env `LTCPLAY_FLAMESAFE_CONFIG` is set for the engine.
- Restarts a dead program with backoff 2 s doubling to 60 s. A hung-but-alive process is never restarted.
- Single instance via mutex `Global\LTCPlayerSupervisor`. A scheduled task "LTC Player" runs `--task` every minute at sign-in to keep it up, unless `%PROGRAMDATA%\LTC Player\stop` exists (stay stopped).
- Priorities: engine and flamesafe High, deck Above normal (when `priority_boost`).
- In `show_mode: "plain"` only the engine runs (no scheduler, no deck).
- Bad flamesafe.json: flamesafe and the deck are not started; the engine runs with flames off. `flamesafe.last-good.json` is written after flamesafe has run 20 s on a config; it is never restored automatically [C].

"The wall": `ltcplay/` and `flamesafe/` never import each other. They share only `flamesafe/CONTRACT.md` (contract version 2): keyed UDP JSON datagrams on loopback. flamesafe has no knowledge of shows; the engine cannot write DMX to the flame universe.

GPL inertness: every Fire and Ice module (scheduler, conductor, flame link, madmapper, beyond, users seed, weather) loads only when `ltc serve` is given `--schedule` or the show file has a `clock` block or `ltcplay_fire_ice.json` exists. Selftests assert the GPL path never loads them.

---

## 3. WHAT CONTROLS WHAT

| Element | Who drives it | Transport | Gate / notes |
|---|---|---|---|
| Pixels (floor, props) | engine `Player` reading FSEQ, `Sender` | E1.31 (port 5568, priority hard-coded 100) or Art-Net (6454), unicast per controller, universes from `xlights_networks.xml` | Only while a session is running (show control on). Stop sends 5 blackout frames total. One sender at a time via `ltcplay_output.lock` |
| Show audio (stems, up to 32 outputs) | engine `AudioMaster` plus a separate audio child process | Audio interface; Windows order ASIO, WASAPI exclusive, WDM-KS; 48 kHz only; device by exact name | Position published by shared memory; it IS the master clock in Fire and Ice |
| Timecode | engine `clock.TimecodeOut` | Art-Net ArtTimeCode, 30 fps non-drop, unicast to named nodes (`clock.artnet.nodes`), port 6454 | Each cue's timecode starts 00:00:00:00 in its zone hour (show hour 1, intermission hour 2 by default). Frozen frame keeps sending on Hold |
| Video | MadMapper, slaved to Art-Net timecode; engine sends OSC to 127.0.0.1:8000 (bank select, surface and audio fades) | OSC out; heartbeat back on 127.0.0.1:9001 `/float-1` | MadMapper never replies to commands. Loopback adapter "ShowNet MadMapper" 10.250.1.1 gives it its own Art-Net address |
| Lasers | Pangolin BEYOND, slaved to timecode; engine sends OSC to 127.0.0.1:8100: master brightness 0 or 100 only, Enable/DisableLaserOutput | OSC out, no feedback ever; "black zone" timecode at hour 23 as an alternate blank | Disarmed at every engine start. Loopback adapter "ShowNet BEYOND" 10.250.2.1 |
| Flames (G-Flames, wave flamers, fireball) | FlameCues reads the flame controller's channels from the same FSEQ at show timecode; FlameLink sends 512 values at 40 Hz to flamesafe; flamesafe composes and sends | flame link UDP loopback, then sACN unicast priority 200 to the flame node | Controller must be Inactive in xLights so the pixel Sender never sends it. Fire passes only for a group flamesafe holds ARMED |
| Flame arming | `ltcplay-deck.exe` only | arm link UDP loopback, 20 Hz | Hold a deck key 0.6 s; screens and phones ask the deck to press its own key |
| Hazers | passthrough slots in flamesafe; engine names which are on in `hazers_on` | same flame link and universe | Run at stored levels only while a show is playing (not on Hold) [C] |
| Fuel pump | passthrough switch slot | same | Timed run only, default 5 min, max 10 min, heartbeat every 0.1 s |
| Announcements | engine `announce.py` | mixed into show outputs 1,2 at -6 dB while show audio runs, else the configured device | Operator press only |
| Pre-show audio | engine `preshow_audio.py` | show audio path | 120 s before a scheduled show the scheduler will itself start |
| Booth alert notes | engine `boothaudio.py` | a separate named device | Never the PA |
| Alert pixel pulse | engine | `alert_pixels` span in the pixel map | Blue pulse between shows; during a show only for audio alerts |
| Advatek scene triggers (GPL alternate) | engine `trigger.py` | sACN/Art-Net universe 6999, channels 101 to 122, idle 123 | Disabled in the GPL file; direct FSEQ is primary |

---

## 4. CORE PLAYBACK ENGINE (both installs)

Entry: `./ltc` (Mac) runs `.venv/bin/python -m ltcplay.cli`; on Windows `ltcplay.exe`. Commands [A]: devices, input, verify, at, find, init, check, monitor, run, tctest, markers, retime, serve, showdir, bundle, gen, deck, checklist-verify, weather, superuser, superuser-password.

Show file (timeline JSON) top-level keys [A, list at timeline.py:123]: name, fps (23.976, 24, 25, 29.97, 30), drop, show_dir, cues[{tc, fseq, name}], idle (aliases preshow, idle_fseq), gaps (blackout|idle|hold), on_lost (preshow|hold|blackout|freerun), bridge_ms (0 to 2000, default 250), hold_ms (>=100, default 2000), offset_ms (abs <= 5000; positive makes the rig later), input{device, channel, rate}, notes, trigger, clock. Unknown top-level key is an error; unknown keys inside a cue are silently ignored (no typo check). Duplicate cue tc is an error.

LTC chase (GPL) [C/A]:
- States LOCKED, FREEWHEEL (no frame for 250 ms), LOST (no frame for hold_ms), PARKED (source repeats a frame), FREERUN.
- Timecode trusted after two agreeing frames. A jump over 0.15 s needs a second frame agreeing within 0.100 s, then snaps; smaller error is slewed (0.12 per frame).
- on_lost: "freerun" (GPL) carries on from the last timecode on the PC clock to the end of the show and persists until released; "hold" freezes the last frame; "blackout"; "preshow" plays the idle sequence.
- GPL file: fps 30, idle PreShow.fseq, gaps idle, on_lost freerun, hold_ms 20000, 22 cues (Set 1 from 01:00:00:00, Set 2 from 02:00:00:00), trigger block present but `enabled: false` with six unicast controller IPs 10.0.0.100/110/120/121/130/131.
- Input device precedence: CLI `--device`, then `ltcplay_input.json`, then the show file `input`. Input watchdog reopens after 2 s silence; device matched by name.
- Output frame pacing is absolute; step is the smallest FSEQ step (25 ms default, 40 fps).

Output [A]: universes, protocol and destination come from `xlights_networks.xml` in the show folder, walking controllers in document order; an Inactive controller still consumes its channel span but is not sent. After 3 failed frames the socket is reopened; a dead destination is quieted (2 s doubling to 30 s) so one dead controller does not stall the rest.

FSEQ [A]: v1 and v2, zstd or zlib or none, sparse ranges. An uncompressed file is loaded whole.

Render freshness (Fire and Ice) [C]: if a show's FSEQ is older than `xlights_networks.xml`, the engine raises CUES FAULT and flame cues are off for that show. Re-render in xLights after every layout or network change.

Master clock (Fire and Ice): show file `clock` block, `source: "audio_master"`, with `artnet.nodes` (name to IPv4), `zones`, and `audio{device, rate 48000, channels <=32, hold_fade_ms 250, abort_fade_ms 1000, return_fade_ms 1000, ltc_output, allow_shared_mode, cues{show:{cue, stems[{file, gain_db, channels}]}, intermission}}`. Audio is decoded to memory (about 219 MB per minute for 19 channels) [C]. If the interface drops mid-show the show free-runs on the PC clock, the audio process retries (1 s, 2 s, 3 s), and audio fades back in at position [C/A].

Locks [A]: `ltcplay_output.lock` (one sender), `ltcplay_show.lock` (one `run`/`serve`), `ltcplay_deck.lock`, `ltcplay_show_audio.lock`. Windows: `%LOCALAPPDATA%\ltcplay`; Mac: `~/Library/Application Support/ltcplay`. The OS releases them on process death.

Engine log: `%LOCALAPPDATA%\ltcplay\logs\ltcplay.log` on Windows, `ltcplay.log` beside the timeline on Mac; rotates at 5 MB, 5 kept.

---

## 5. SHOW LIFECYCLE (Fire and Ice)

### 5.1 Pieces
- `schedule.py`: a pure state machine. Decides, never acts.
- `schedule_service.py` `Service`: owns the machine, ticks every 0.25 s, saves tonight, queues conductor calls on one FIFO thread.
- `conductor.py` `Conductor`: one executor thread, one generation counter, one applied record (flames, lasers, video, pixels, music, disarmed). Looks: PLAYING, HELD, DARK, BETWEEN, STOPPED_DARK. A lasers-dark command is always re-sent.
- `fire_ice.py` `ShowRunner`: starts the show cue, confirms it, closes the night.
- `scheduler_performs` in `ltcplay_fire_ice.json`: false (default, and what first-run writes) means DRY RUN: the scheduler walks the night and journals "Not performed, dry run" but starts no show; the conductor is still driven for Hold, Stop and intermission. It must be exactly `true` for real shows.
- `auto_start`: "when_run_pressed" (default) or "off" (scheduled starts refused; Start now still works; scheduled pre-roll and pre-show audio skipped).

### 5.2 Show control ("Run")
Nothing reaches the rig until the operator turns show control on (`POST /api/start`; the Mac page button is still "Run"). It opens a show file session (pixels, clock). It is always off at engine start. While it is off, nothing the scheduler decides by itself is performed; a show whose time passes 1 s or more before show control came on is MISSED. Turning it on is refused while a Stop is in progress, during Programming playback, during a live show, and while a Stop's Hold stands [A].

### 5.3 Scheduler states [A]
BOOT, IDLE, STANDBY (within 30 min of a show or between shows), SHOW, PAUSED (Hold during a show), HOLD (Hold between shows), CLOSING, OFF.
Slot statuses: PENDING (first shown as NEXT), RUNNING, DONE, MISSED, SKIPPED, ABORTED (a show cut by Stop; reason "STOPPED (operator Stop)"), FAULT, DELAYED.
Night reset 02:00; a night can stretch past it while a show still has to run.

Late rule: a show may start up to `late_grace_s` (default 120, max 300) after its time. Past that: during a Hold it becomes DELAYED (only the most recent waits); otherwise MISSED with a reason. `guard_s` is the minimum dark gap after a show before the next may fire. Start now ignores the guard.

### 5.4 A scheduled start, in order [A]
1. Pre-roll (rig check) is kicked `preroll_s` (3 to 15, default 10) before showtime.
2. Pre-show audio at T minus 120 s if configured.
3. At showtime: an open alert that is not display-only puts the schedule on HOLD as "system" ("held the schedule at showtime because an alert is open"). A failed or cleared pre-roll never auto-starts. A Stop in progress or Programming playback defers.
4. TICK fires the slot: state SHOW, effect START_SHOW. Tonight is saved, then the conductor call is queued.
5. `before_rig_up`: purge, timed purge, hazer test and laser tests are cut.
6. `ShowRunner.start_show` refusal checks in order: Fireball practice, show control off, not audio master, audio device, audio failed, audio loading. The conductor's Stop count is re-checked at three points; a Stop pressed during a start undoes it.
7. Pixels switched to the show, MadMapper show bank selected, `clock_play(show_cue)`, music started.
8. Confirmation: within the poll (0.1 s) the clock must be playing the cue with a frame advancing. Only then `Conductor.show_starting`: video up, pixels up, lasers restored through the laser gate, then `flames_release` (the flame link may carry cues). A cue that ends before it was confirmed is SHOW_FAILED.

Pre-roll checks [A]: required = Audio, Timecode, Video (MadMapper heartbeat advancing on a test timecode; fails without a heartbeat unless `preroll_video_unconfirmed_ok`), MadMapper output (full-screen window present), Flame link (fresh flamesafe status, no fault, link sending, deck arm stream live), Lasers (blanking set up, a blank got out, BEYOND running), Network (ping every device). Advisory = Announcements, Booth speaker. Failure raises the "preroll" alert and the alert hold applies at showtime. "Continue anyway" (hold the button 1 s, check at most 600 s old) starts that one show with the failed outputs left OFF (video, lasers and/or flames) and is journaled as a fault.

Start now: operator press, needs `confirmed: true` and a status no older than 2 s; cuts purge and tests, waits up to 20 s for audio to load, runs the rig check, then starts the delayed show if one waits, else an extra show.

### 5.5 Hold and Resume [A]
Hold is a safety press, never refused, any surface.
- During SHOW -> PAUSED: flames to zero, lasers blanked AND disarmed, music fades 0.25 s then timecode freezes (the frozen frame keeps being sent), video and pixels fade to black. Flame groups stay armed. Hazers stop until Resume. The fuel pump is NOT ended by a Hold.
- Between shows -> HOLD: flames zero, lasers blanked; pre-show audio fades.
- Resume (show row permission): PAUSED -> SHOW: music resumes, video and pixels up, wait for timecode to move, lasers stay dark until a human re-arms them (Resume never re-arms lasers), then flames released. HOLD -> IDLE/STANDBY, and reports rig health. Refused while a Stop is in progress or Fireball practice is open.

Four holds exist: operator Hold (released by Resume or Start now); Stop's Hold (released only by an operator Resume; Start now runs one show then the Hold returns; survives restarts and nights; stored in `ltcplay_stop_hold.json` and in tonight's file; an unreadable file counts as held); alert hold at showtime (Resume releases; Acknowledge does not); announcement Hold between shows (Resume releases).

### 5.6 Stop [A, C from OPERATOR.md]
Abort and Reset were removed 2026-10-30. Stop replaced them and latches nothing.
Gesture: double tap on screens (within 3 s), or hold deck key 0 for 0.5 s. The engine accepts a single Stop request.
`Remote.halt(hold=True)` in order: cancel any waiting start; flame link `disarm_all` (cues zero, a zero frame, three disarm copies then repeated for max(0.75 s, frame_stale_ms + 0.25 s); hazers off at the link); timed purge, live flame programming, hazers, pump, hazer test all cut; every laser disarmed and blanked; `Conductor.stop` (video, pixels and music fade over 1.0 s, MadMapper stops); screen arm holds cancelled; purge selection cleared; fireball and cleaning stopped; laser tests off; Programming playback halted; schedule: SHOW/PAUSED -> STOP_SHOW (slot ABORTED), IDLE/STANDBY -> HOLD, and the Stop's Hold is set. The deck separately drops every group's wanted bit on the arm link and starts a 2 s re-arm refractory.
Stop never turns show control off. "Show control off" is the same halt without the Stop's Hold, then the session closes.
The engine expects flamesafe to echo the disarm_all id in status within 1 s; if not, that is a flames fault shown loudly.

### 5.7 Other endings [A]
- Show ends normally: DONE; more shows -> STANDBY (flames zero, lasers blanked); none -> CLOSING -> OFF (pixels black; or held on the idle look if the schedule says `after_last_show: "idle"`).
- Failed start: slot FAULT, rig faded dark, NOT disarmed, alert kind "start", no latch.
- Engine restart during a show: that show becomes FAULT; show control is off after any restart, so nothing resumes by itself. A Stop's Hold that stood before the restart still stands after it. If tonight's saved list was unreadable (set aside as .unreadable.json) and a conductor is attached, the night comes back on a Stop's Hold [C, schedule_service._boot_upgrade].
- A fault raised mid-show only sets a flag; the show runs on.
- End of night (operator, confirmed, refused while a show is live or still to come) closes the night and signs everyone out. A 4 AM backstop signs everyone out when nothing is live or armed.

### 5.8 Things that do NOT exist despite code remnants [A]
- No reachable Abort, Reset or latch. `ltcplay_abort_latch.json`, if found at start, is converted into a Stop's Hold and removed.
- Skip next, Delay next, Delay the rest, Close for the night: implemented in `schedule.py` but no production route reaches them. Tonight edits are move, add, remove only.
- Conductor REHEARSAL mode is unreachable (nothing calls `set_mode`); on Hold, pixels and video fade to black rather than freeze.
- `CONFIRM_WINDOW_S` 10 is not a start timeout: nothing sends SHOW_FAILED on a timer.

### 5.9 Programming / rehearsal [A]
"Start rehearsal" is `/api/start` with `on_lost: "hold"`; it is a Programming session with a transport (Play from, Pause, Continue, Jump, Loop A/B, Follow). Refused during a live scheduled show; scheduled shows are not started during Programming playback. Flames follow only after the seek guard settles (section 6.4). Fireball practice opens by pressing Stop and ends with a Stop.

---

## 6. FLAME SAFETY, END TO END

Statement in `flamesafe/rules.py`, to be taken literally: flamesafe is "NOT AN INTERLOCK. The certified E-stop and the gas valve are the interlocks." Software reduces the chance of an unintended flame; it does not make the rig safe to approach. The physical key switch on the flame system and the hardware e-stop sit outside software and software cannot confirm they work.

### 6.1 Layers from intent to flame
1. Show control on (engine). Without a running session FlameCues returns nothing.
2. Signed-in user with the Arm permission (section 10). Signed out is view only. The deck acts as whoever is signed in on the rack screen.
3. Deliberate gesture: deck key held 0.6 s (`ARM_HOLD_S`) [C]; or a screen hold proven by heartbeats for 1.0 s; or phone tap then Confirm. A disarm is a single tap, never refused. After any disarm or Stop, 2.0 s re-arm refractory (`REARM_REFRACTORY_S`) [C].
4. Arm link: only the deck sends it; keyed, loopback, sender-locked, 20 Hz. A foreign keyed sender can only clear bits. Stale after `arm_stale_ms` (500): everything disarms. The deck stops sending if its own input loop stalls 0.2 s.
5. flamesafe consent rules (6.3).
6. Lockout file: machines a human locked out are held at zero by both the engine and flamesafe.
7. Show content rules in the engine (6.4): Inactive controller, render freshness, playing-and-following conditions, seek guard, fireball charge rules.
8. flamesafe composer freshness: a fire value older than `fire_hold_ms` (100) is zero; link silent for `frame_stale_ms` (500) disarms every group and needs a fresh arm cycle; a tick overrun over `overrun_ms` (250) or any exception is a panic (all 512 slots zero, latches reset).
9. sACN priority 200, unicast, flamesafe the sole source.
10. Clean shutdown: 3 all-zero packets then 3 stream-terminated packets. A hard kill sends nothing.
11. Head settings: Max Flame Duration on each head is the only bound on a flame if DMX stops while a fire slot is high. Showven key switch USER MODE, External Trigger OFF.
12. Certified e-stop, gas valve, key switch.

### 6.2 flamesafe.json [C from CONTRACT.md and the example; A for bounds]
Location: `%LOCALAPPDATA%\ltcplay\flamesafe.json` by default (`showpc.json` `flamesafe_config`). Every name that points at a flamesafe config (env var, `--flamesafe-config`, `ltcplay_fire_ice.json`, `ltcplay_remote.json`) must be the same file or the engine refuses.
Top-level keys (anything else refused): flamesafe_config (must be 1), confirmed, note, universe (1 to 63999), destination{ip unicast, port}, link{listen_ip, listen_port, status_ip, status_port, key, arm_ip, arm_port, status_mirror_port}, gflame_range, arm_value, accept_unsourced_risk, min_arm_dwell_ms (1000 to 10000), arm_stale_ms and frame_stale_ms (100 to 2500), fire_hold_ms (1 to 2500, at least 2 ticks, below frame_stale_ms), tick_hz (10 to 50), overrun_ms (50 to 2500), log_dir, groups[{name, safety, fire, arm_value, safety_profile{arm_value, enable_lo, enable_hi, fire_at}, aim}], lockout_file, passthrough[{name, haze, fan} | {name, switch, on}] (max 16).
Example values: destination 127.0.0.1:5568 (first-run safe form: sends to this PC only; the real file names the flame node), link listen 5571, status 5572, arm 5573, status mirror added by first run as 5574, tick_hz 40, fire_hold_ms 100, frame_stale_ms 500, arm_stale_ms 500, overrun_ms 250, min_arm_dwell_ms 1000.
- Link addresses must be loopback. `link.key` is 16 to 128 printable characters; it is a secret, never print it, never put it in chat, a ticket or a commit. `confirmed: true` with the shipped example key is refused. Otherwise `confirmed` is display and journal only.
- Without `arm_port` nothing can ever arm.
- Arm value is derived, not free: "30-50%" range gives 78; "60-80%" gives 157 and requires `accept_unsourced_risk`. A value that is one bit flip from the fire threshold (229) is refused.
- Groups in the example: "front row" safety 401 fire 411 to 415; "cat-walk" 402 / 421 to 426; "wave flamer" safety [6, 12, 18], safety_profile arm_value 178, fire 1 to 5, 7 to 11, 13 to 17, aim [1, 7, 13]; "pump" 404/441; "fireball" 405/451; "spare" 406/461. Passthrough hazers on 80 to 85. THE EXAMPLE NUMBERS ARE NOT THE RIG. The fireball timeline code assumes stage slots 55 to 59 and safety 77 [A]; read the installed flamesafe.json for the truth and do not "correct" either from this file.
- Cross checks: no slot shared between groups or between a group and a passthrough; aim slots only in a profile group, one per 6-channel fixture.
- Aim slots (wave flamer angle) are exempt from the edge check and zero-first rule; that is deliberate.

### 6.3 flamesafe composer rules [C/A]
Per tick (40 Hz): drain flame link (a disarm_all applies here), poll arm input, poll lockout file (every 0.5 s on stat change), compose, send universe, send status.
A group's safety slot goes to its arm value only when ALL hold: arm input live; flame link live; the deck wants the group; consent latched; not all slots locked out; not inside the re-arm dwell (`min_arm_dwell_ms`); not chattering (3 rises in 2000 ms); every non-aim fire slot below 15 on the rising edge ("dirty edge" otherwise). After raising, fire values are withheld for 3 quiet frames. Fire values pass only for a group that is armed now. A locked-out slot is always zero. If a safety slot on the wire does not equal the arm value the whole group drops (SAFETY_UNCONFIRMED).
Consent means a genuine off-then-on from the one locked, proven-alive deck sender with nothing disturbed in between. Forced lows never count as the "off".
Things that disarm every group and clear latches: tick overrun; arm input stale; flame link lost; a second keyed sender on either link or a sender change; a flood (over 50 datagrams or 256 KiB per tick on the flame link, 64 KiB on the arm link); a disarm_all; panic. After every engine restart the deck shows OTHER SENDER for about half a second: expected, because the engine's new process is a new flame-link sender.
G-Flame fire threshold 229; Showven enable window 50 to 200, fire 254.
Reason strings visible in status `groups[].reason` include: "arm input has never asserted", "arm input stale", link never/lost, other sender, "Disarmed by the show's Stop. Cycle the arm to re-arm.", safety unconfirmed, "cycle the arm", "chatter", "re-arm dwell", "dirty edge", locked out, "safety program fault".
Lockout file states: read, missing (nothing locked), missing_kept (a file that held locks vanished: last set kept), unreadable (last set kept; bad content locks the whole universe).
flamesafe status frame (every tick, to the deck's status port and the engine's mirror port): heartbeat, fault, arm_input{state, foreign_senders, flooded}, frames{state, fire, seq, last_reject, foreign_senders, new_sender, flooded}, groups[{wanted, armed (disarmed|armed|held), reason, amber, dwell_s, arm_value, sent_safety, safety_slots, safeties_up, safeties_locked, aim_slots, sent_fire, commanded_fire, locked_fire}], passthrough[], disarm_all{accepted, last_id, last_reason, age_ms}, lockout{slots, state}, sacn counts, stats.

### 6.4 Engine flame link (`ltcplay/flamelink.py`) [C constants, A logic]
Sends a frame at 40 Hz always (never below 20), zeros when idle: `{v:2, k, t:"flame", seq, tc, mono, universe, values[512], hazers_on?}`.
Values are all zero unless: the conductor has released flames; the show is live (playing, not paused, not halting, timecode present); timecode changed within 0.1 s (`TC_STILL_S`); the cue provider returned 512 ints; the seek guard is settled.
FlameCues returns values only when show control is on, the session runs, audio is playing a cue of this show unpaused, pixels are following the show (no Blackout, Preshow, look or GO free run), and the frame is inside the render. It reads the flame controller's channels straight from the cue's FSEQ, never from the pixel buffer.
Seek guard: after any jump (over 0.25 s off elapsed, backwards, restart after stillness, first timecode) flames are zero until timecode has run steady 0.5 s (`SEEK_SETTLE_S`), and each non-aim channel stays blocked until it has been seen at zero ("zero-first"). After a Resume, 1.0 s settle.
Precedence when no show is live: live flame programming frame if that mode is on, else purge/cleaning frame, plus the Fireball page's manual merge (higher value wins on its slots). When a show is live: live programming forces zeros; purge is never applied.
Heartbeat-held sources drop out by themselves: purge 0.25 s, live programming 0.25 s, Fireball manual 0.25 s, pump 0.5 s, hazer test 0.5 s. Hard ends: timed purge (default max 30 s, absolute limit 120 s), pump 600 s, hazer test 60 s in its module (300 s link backstop).
`disarm_all` (every Stop): hazer test off, pump off, hazers_on emptied, purge and program off, one zero frame, then 3 copies of `{t:"disarm_all", id, reason}` and repeats for at least 0.75 s. flamesafe clears latches and pending edges; a low already in progress does not count as consent for `min_arm_dwell_ms`. The default reason string in code is still "Abort" (stale label).
`zero()` (Hold, intermission): zero frame, purge and program cleared; does not stop the pump.

### 6.5 Arming paths
- Deck (primary). Keys on a Stream Deck Mini: 0 = START/STOP face (alert pending: Acknowledge; Startup page open and nothing else armed: FIRE for purge heartbeats; otherwise Stop on a 0.5 s hold); 1 to 4 = flame groups in `DECK_ORDER` front row, cat-walk, wave flamer, fireball, labels "Floor G", "Cat-Walk G", "Blue Flames", "Fireball" (override in `ltcplay_deck.json`); 5 = pages (announcements page: Delayed, Cancellation, Cannot continue, stop; hazers page: three hazers on a 0.7 s hold, off). Groups past the fourth are screen-only.
- Deck USB unplugged: the deck program keeps sending the current wanted vector, so nothing changes state; a "deck" alert is raised. Deck process death: arm link goes silent and flamesafe drops everything within 500 ms; a restarted deck starts with everything off.
- Screen arming: `screen_arming: true` in `ltcplay_remote.json` (off by default; only changeable on the show machine). The engine never arms; it relays a hold to the deck via `GET /api/remote/deck-input`. Checks at the engine: page status no older than 2.5 s, flamesafe status no older than 1 s, deck heard within 2 s, group not already armed or wanted, device not in Arrange mode, not every machine in the group locked out, 1.0 s of received heartbeats (one per 100 ms, each credited at most 0.25 s); the hold is released 1.5 s after the last heartbeat. Phone: arm-request issues a 5 s ticket, arm-confirm at least 0.3 s later; the engine beats the hold itself for at most 3 s.
- Spoof alarm on the deck: arm sequence ahead of its own, foreign senders, or a wanted mismatch persisting 0.5 s.

### 6.6 Startup/Morning page purge, cleaning, live programming, fireball [A unless marked]
- Purge: select a machine (one device at a time), the deck arms its group from a fresh tap, flamesafe reports ARMED, then the purge frame writes only selected, unlocked machines in ARMED groups while FIRE heartbeats arrive (drops 0.25 s after the last). Never during a live show. Wavers: head up first, fire after `head_settle_s`. Fireball groups are never purged. Timed purge has presets 2, 5, 10, 20, 30 s and a hard end; a second press ends it.
- Lockout: locking a machine is a safety press (anyone); unlocking needs the Unlock permission and a confirm and is refused while its group is armed or wanted or flamesafe is stale. The engine is the sole writer of `ltcplay_lockout.json`; flamesafe reads only `lockout_format` and `flame_channels`. Laser lockouts live in the same file.
- Wave flamer cleaning (`cleaning.py`): timed arm/disarm cycles then bursts, through the purge path. Limits: cycles 1 to 10, aim 118 to 138, burst on 0.2 to 5 s, max 30 min. Exact phase logic [U].
- Live flame programming (`flameprog.py`): xLights sends E1.31 to 127.0.0.1:5568 on flamesafe's universe; settings in the `live_flame` block of `ltcplay_remote.json`; off at every engine start; idle off 600 s; max session 4 h; ending it sends disarm_all. While on, a live show sends zeros.
- Fireball: five channels (Fuel Charge, Air Charge, Valve Open momentary, Igniter momentary, Purge). Timeline stages per show in `ltcplay_fireball_timeline.json` (source "fseq" or "timeline"); a single bad field refuses the whole file and then no show fires the fireball. Never a double charge: Fuel or Air fires only from a tank recorded EMPTY; UNKNOWN is skipped. Valve runs only after its Igniter actually went out. Tank state in `ltcplay_fireball_charge.json` survives Stop, Hold, show end and restart; an unreadable file means UNKNOWN; only an admin can confirm empty. Page buttons are not limited by the automatic rules.
- Fuel pump: ON needs the Arm permission, a never-used press id, no disarm_all still repeating, live programming off, link sending and status fresh, slot not locked. OFF by anyone. Ends on Stop, time up, stale status, sign-out, restart. Not ended by Hold.
- Hazers: levels in `ltcplay_hazers.json`; ARMED hazers run only while a show is playing. Hazer test only with no show playing, 60 s max.

---

## 7. LASERS AND VIDEO [A unless marked]

Lasers:
- Every engine start: all lasers DISARMED and `/beyond/general/DisableLaserOutput` sent first [C].
- Arm: per laser, click plus confirm, Arm permission. `EnableLaserOutput` is all or nothing: sent only when every laser is armed, none locked out, and blanking is set up; re-sent at each show start and Resume before the unblank.
- Disarm: never refused, any surface. Hold, Stop and night closing disarm every laser. Resume never re-arms.
- Laser gate at the conductor: lasers may light only in SHOW or PAUSED states (or a Programming session with playback active) AND `arm.may_enable()`. Anything else, or a 1 s gate timeout, keeps them dark.
- Blanking: `beyond_blank` = "osc" (default: master brightness 0), "timecode" (divert BEYOND's timecode to the black zone at hour `beyond_black_hour`, default 23), or "both". For timecode blanking BEYOND's "keep running when timecode stops" must be OFF. OSC brightness may only be 0 or 100 (10 for the calibration test). `/beyond/general/BlackOut` and MasterPause are forbidden addresses.
- Laser tests (10 percent calibration) are refused in a live show.
- BEYOND gives no feedback. The Lasers lamp can show "command sent" and "BEYOND is running"; it can never confirm the beam is dark. Treat "lit, unconfirmed" literally.

Video:
- MadMapper Sync Source must be Art-Net. Engine OSC: select bank (`show_bank`, `intermission_bank`), fade surfaces (list in `madmapper.surfaces`), fade audio; fades 1.0 s over 31 steps.
- Heartbeat: MadMapper sends `/float-1` to 127.0.0.1:9001; timeout 3 s; drift alarm 100 ms. That heartbeat is the only confirmation video is following.
- `madmapper_output_check` and `madmapper_output_monitor` (0 to 8) let the supervisor watch for the full-screen output window; these two keys are re-read live.
- beyondwatch and madmapperwatch check the process list every 3 s only.

---

## 8. ALERTS [A]

Kinds: gate, audio, video, deck, start, flames, link, timecode, lasers, users, aim, follow, preroll, hazers, timing, output, superuser. Display-only (never sounded, never hold a show): aim, follow, hazers, timing, superuser.
One open alert per kind. Each raise is a journal fault line. Booth note re-sounds every 30 s (or `booth_alert.response_s`). An open non-display alert at showtime holds the schedule. Acknowledge clears the alert and changes nothing on the rig and does not release a held schedule (Resume does).

---

## 9. STATUS LAMPS AND WHAT THEY CAN PROVE [A]

`/api/remote/status.subsystems`: Deck, Flame timing, Flamesafe, Show audio, Announcements, Disk, Audit, Laser arm, Video/MadMapper, MadMapper output, Lasers, Pixels.
- Flamesafe: "not connected" / "no status" / "fault" / "linked".
- Pixels: "sending" means packets left this PC. UDP has no delivery confirmation.
- Mode pill priority on the rack screen: No contact, HELD: ALERT, SHOW n HELD, SHOW n RUNNING, REHEARSAL, SCHEDULE HELD, CHECKING RIG, NOT READY, NO SCHEDULE, SHOW CONTROL OFF, READY.
- `show.show_control_on` is true only when a session is running or starting AND the scheduler's run gate agrees.
- Weather (wind from station UTALP with KPVU and KSLC as backups, plus NWS alerts) is display only. It never holds, disarms or blocks anything.

---

## 10. USERS, ROLES, AUDIT [A, C from USERS.md]

- File `ltcplay_users.json` (re-read on change, no restart). Roles: superuser, admin, operator, viewer; plus the signed_out column. Seed users (only when neither file nor marker exists): Jeff and Andy admin; Dallen, Dave, Jared operator; no shipped passwords; first password is chosen at the rack screen.
- Permission rows: show, arm, unlock, checklist, show_files, settings (admin), users (admin), upload (SuperUser only). Operators have show, arm, unlock, checklist, show_files. Signed out and viewer: nothing but safety presses.
- Safety presses, never refused for anyone: Stop, Hold, every disarm, releasing a hold, locking a machine out, laser test off, laser disarm, Acknowledge, hazers off, pump off, announce stop, sign in, sign out. End of night is not refused by role but needs someone signed in [C, users.py].
- Sessions are in memory: an engine restart signs everyone out. Lockout: 5 free tries, then 30 s doubling to 300 s. Idle sign-out off by default (`idle_signout_min`); SuperUser idle 15 min.
- Marker semantics: no file and no marker = users not set up, everything allowed (the GPL case). Marker present and file missing or invalid = locked, fail closed.
- The Stream Deck acts as the most recent local (rack screen) session. Any loopback process can claim `screen: "Stream Deck"`, so loopback is a trust boundary: do not POST as the deck.
- SuperUser: made only by `Make me SuperUser.bat` on the machine; needed for the nightly audit upload settings and for Tailscale. Do not run those .bat files or the emergency reset.
- Audit log: `%LOCALAPPDATA%\ltcplay\logs\audit\YYYY-MM-DD.<engine|deck|supervisor|cli>.jsonl`, one line per POST and per watched state change, hash chained. Verify: `python -m ltcplay.audit verify [folder]` (exit 0 ok). Upload config `ltcplay_audit.json` (off by default, https only). With upload off, audit days are never pruned. Your own POSTs would be audited as whoever is signed in on the rack screen, another reason not to send any.

---

## 11. NETWORK SURFACE [A, C from README/SUPERUSER.md]

- Port 7878 fixed. Listeners: 127.0.0.1 always; one saved RFC1918 `show_network_address` (from `ltcplay_remote.json`, read at engine start); optionally one Tailscale 100.64.0.0/10 address when `tailscale_remote: true` (SuperUser only; needs engine restart to turn on). Wildcard binds raise an error.
- Every request: proxy-style headers refused (X-Forwarded-*, Via, CF-*, ngrok, Tailscale Serve headers), Host must match the listener, port must be 7878. POSTs additionally need same-origin Origin, Sec-Fetch-Site same-origin or none, and `Content-Type: application/json` even with no body.
- Non-loopback clients reach only the pages, `/api/brand` and `/api/remote/*`, minus the local-only routes. Tailscale clients must be on the allow list (`tailscale_logins`, max 20, checked by `tailscale whois`), must sign in, and get no setup, users or SuperUser power.
- Windows firewall rules made by the installer: "LTC Player rack page" (TCP 7878, remote localsubnet) and "LTC Player Tailscale page" (100.64.0.0/10, only if Tailscale is on).
- The show PC's Tailscale name and address, and the show LAN subnet, are deliberately not recorded here. Never advertise the show LAN as a subnet route.
- Other sockets: flame link, status, arm, mirror ports on loopback (5571 to 5574 example); live flame programming listener 127.0.0.1:5568 when on; MadMapper OSC 8000 and heartbeat 9001; BEYOND OSC 8100; Art-Net 6454; E1.31 5568 outbound.
- No token or PIN auth exists; comments mentioning `_authorised`, tokens or PINs are stale.

---

## 12. HTTP API MAP

### 12.1 Dispatch
`web.py` handles pages and the old `/api/*` routes (loopback only); `remote.py` handles `/api/remote/*` (`Remote.get`, `Remote._post`). The `GET_ROUTES`/`POST_ROUTES` tuples in remote.py are test inventories, not the dispatcher.

### 12.2 Pages
`/remote` (rack screen and iPad, file `web/remote2.html` with `remote_rules.js` inlined), `/phone` (`web/phone.html`), `/` redirects to `/remote` on Fire and Ice; on GPL a local client gets the old `index.html` operator page (Validate, Rehearse, Run).

### 12.3 Read-only GETs safe for you (loopback) [A]
- `/api/remote/status`: the main payload. Keys: served_at, me, version, schedule{attached, ok, error, state, running, held, stop_held, dry_run, next, delayed, slots, night, trouble...}, show{running, starting, show_control_on, show, timeline, timecode, state}, subsystems, systems, countdown, audio_interface, disk, flamesafe_config_error, deck, programs, transport, flames{connected, stale, groups[], aim, cues_fault}, laser_fault, live_flame, hazers, pump, hazer_test, fireball_charge, fireball_practice, beyond_link, madmapper_link, show_folder, arming{enabled,...}, phone, config_changed{files, text, engine_behind}, alerts, booth, alert_hold, preroll, announce, preshow_audio, morning, laser_arm, fuel, cleaning, fireball.
- `/api/remote/restart-check`: `{refusal, page, engine}`. A non-empty refusal means do not restart.
- `/api/remote/morning` (includes `checks`: renders, clock, artnet, show_folder), `/api/remote/weather`, `/api/remote/fuel`, `/api/remote/fireball`, `/api/remote/cleaning`, `/api/remote/notes`, `/api/remote/users`, `/api/remote/whoami`, `/api/remote/setup`, `/api/remote/schedule-file`, `/api/remote/network`, `/api/remote/tailscale`, `/api/remote/deck-input`, `/api/remote/booth-speaker`, `/api/remote/preshow-audio`, `/api/remote/announce-outputs`, `/api/remote/play-from-cues`, `/api/remote/fireball-timeline`.
- Old API: `/api/state`, `/api/devices`, `/api/timelines`, `/api/log?n=`, `/api/conductor` (conductor snapshot, flame link, flame cue fault, lasers, audio), `/api/schedule`, `/api/schedule/tonight`, `/api/schedule/state`, `/api/schedule/journal`, `/api/schedule/logging`, `/api/schedule/operator`, `/api/announce/status`, `/api/madmapper/state`, `/api/beyond/state`.
Caution: `GET /api/remote/deck-input` is polled by the deck with query parameters that report deck health; call it bare and rarely, or not at all.

### 12.4 POST families (do not send; listed so you can read logs and audit lines) [A]
Control: start-now, start-at-cue, resume, hold, stop, disarm-all, run-off, end-of-night. Transport: play-from, jump, pause, continue, mark-a, mark-b, loop, follow. Arming: arm-hold, arm-request, arm-confirm, arm-release, group-disarm, purge-request, purge-confirm, master-disarm, master-disarm-mode. Morning: morning-open, purge-select, purge-fire, purge-timed, purge-stop, purge-clear, laser-test, laser-arm, lock, layout, arrangement, checklist-tick, checklist-note. Consumables: fuel-refill, fuel-undo, fuel-shows, haze-refill, haze-undo, haze-fluid, fuel-pump, hazer, hazer-level, hazers-arm-all, hazer-test, hazers-off. Fireball/cleaning: fireball-beat, fireball-off, fireball-practice, fireball-timeline-save, play-from-cues-save, fireball-charge-empty, cleaning-beat, cleaning-stop. Setup: schedule-file, open-folder, show-folder, show-select, show-file-new, reload-engine, network, screen-arming, tailscale, preroll-check, preroll-continue, announce-play, announce-stop, announce-output, announce-test-tone, preshow-audio, booth-speaker, live-flame, alert. Users: signin, signout, my-password, users, role-matrix, clear-lockouts, idle-signout, audit-verify, audit-settings, audit-upload-now, note-add. Old API: /api/start, /api/stop, /api/go, /api/skip, /api/release, /api/override, /api/reload, /api/showdir, /api/reinput, /api/input, /api/trigger, /api/autoreload, /api/find, /api/check.
The one POST worth knowing as an escape hatch if a human tells you to stop the show and no surface works: `POST /api/remote/stop` (safety, never refused). Prefer the human pressing Stop.

---

## 13. STARTING, STOPPING, RESTARTING (Windows)

- Start menu: "LTC Player" (`--start`), "Rack screen in a normal window" (`--page`), "Stop LTC Player" (`--stop`), "Roll back to the previous version", "Check for an update", "Diagnostics bundle (send this to Jeff)", "Settings and logs", "Show PC checklist", plus bench soak items. NEVER launch any soak item on the show rig: they are bench only, flame hardware disconnected.
- CLI: `"C:\Program Files\LTC Player\LTC Player.exe" --stop --quiet` then `--start --quiet`. `--stop` exit codes [C, supervisor.cmd_stop]: 0 stopped (or was not running; it then stays stopped until started or the computer restarts), 3 refused (a show is running or starting, or the supervisor refused; reason in `%PROGRAMDATA%\LTC Player\stop-refused`), 4 the programs are running on their own and not under the supervisor (stop each with Ctrl+C in its window, never End task), 5 did not finish stopping within about a minute (read `supervisor.log`).
- The supervisor's stop is refused only when `/api/state` says a show is running or starting. It does NOT check armed groups, and an unreachable engine counts as "no show". So you must check `restart-check` yourself first.
- Engine-only restart ("Reload engine" on the rack screen, `reload-engine`): allowed only when restart-check passes (no show busy, no announcement, flamesafe connected and fresh, no group armed or wanted, live programming off, Fireball page idle, no purge selected, no laser test, no laser armed). It leaves flamesafe and the deck running on their old config copies.
- After any engine restart: show control is off, everyone is signed out, lasers are disarmed, live flame programming is off, the deck shows OTHER SENDER briefly, and any Stop's Hold that stood before still stands (a human must Resume). Nothing arms or starts by itself after a restart. Plan restarts for when a human is at the rack to turn show control back on and sign in.
- Install/update: GitHub Releases installer, tag `ltc-YYYY.MM.DD.N`. Refused while a show runs. Install, update, rollback and uninstall never touch settings, logs, schedule, flamesafe.json or show files. Smart App Control must be off.
- Mac (GPL): `Run ltcplay.command`, `Web ltcplay.command`, `Restart ltcplay.command`, `Autostart ltcplay.command`; update pack is `Apply this update.command`. Do not update the Dollywood Mac; it is frozen.

---

## 14. FILES: WHERE EVERYTHING LIVES

SF = settings folder = `%LOCALAPPDATA%\ltcplay` (Windows) or beside the launcher (Mac). "Beside schedule" = the folder holding the schedule file (by default also SF). Restart column: E = engine restart needed, ALL = stop and start LTC Player, live = picked up without restart.

| File | Where | Read | Restart | Notes |
|---|---|---|---|---|
| showpc.json | SF | supervisor start | ALL (only `show_folder` is applied live, between shows) | Keys: show_folder, flamesafe_config, port 7878, run_flamesafe, run_deck, open_page_at_sign_in, priority_boost, contain_third_party, madmapper_priority, page_monitor, page_bottom_pad, rack_screen_keep_in_front, show_mode, schedule. Bad file = all defaults, silently |
| flamesafe.json | SF (per showpc) | each program at its start | ALL | Section 6.2. Contains the link key |
| flamesafe.last-good.json | beside it | never auto-restored | | Written after 20 s of running |
| ltcplay_fire_ice.json | beside schedule | engine start | E (two madmapper_output keys live) | scheduler_performs, auto_start, show_cue, madmapper{}, beyond{}, flamesafe_config, flame_controller, show_name, venue, beyond_blank, beyond_black_hour, beyond_timecode_ip, soak_only, preroll_s, preroll_video_unconfirmed_ok, madmapper_output_check, madmapper_output_monitor, notes. Bad file: engine refuses to start |
| ltcplay_schedule.json | per showpc `schedule` | engine start; saved from the Programming screen | E for hand edits | timezone, season{first_date,last_date}, weekly{day:{first_start, interval_min, last_end}}, exceptions{date: night or null}, show_len_s, guard_s, late_grace_s, after_last_show (close|idle), version. No auto_start key here |
| ltcplay_remote.json | SF | mixed | see next row | Backup `ltcplay_remote.json.bak` on save |
| (its keys) | | | | Live per request: screen_arming, purge_arming, phone_master_disarm, purge_timed_max_s, purge_timed_s, pump_max_s, hazer_presets, tailscale_logins, live_flame{}. Engine start only: show_network_address, tailscale_remote, booth_alert{}, alert_pixels{}, flamesafe_config, weather{} |
| ltcplay_morning.json | SF | engine start (`fuel` block live) | E | machines, groups, purge, lasers, laser_groups, checklists, names, tally, fuel, fireball_groups, gflame_groups, cleaning. Invalid: nothing fires from the Startup page and laser arm is blocked |
| ltcplay_deck.json | SF | deck start | deck (so ALL) | {"groups":[{"group","label"}]}; any problem = default layout |
| ltcplay_announce.json | beside schedule | engine start; reloads itself when idle | live | device, files{delayed, cancellation, cannot_continue}, hostapi, show_outputs, gain_db |
| ltcplay_hazers.json | SF | engine start (levels), live (fluid) | E for levels | |
| ltcplay_preshow_audio.json | SF | engine start | E [U cadence] | {on, file} |
| ltcplay_operators.json, ltcplay_screens.json, ltcplay_current_operator.json | SF | engine start | E | Legacy operator list; users now govern |
| ltcplay_users.json and friends | SF | on change | live | Do not touch (rule 6) |
| ltcplay_audit.json | SF | [A] | | Upload settings; token inside: secret |
| ltcplay_tonight_YYYY-MM-DD.json | SF | engine start, night open | | Tonight's slots and state. Unreadable = set aside as .unreadable.json and every show at or before now is MISSED |
| ltcplay_stop_hold.json | SF | engine start | | The Stop's Hold |
| ltcplay_lockout.json | beside flamesafe.json | engine start; flamesafe polls 0.5 s | | Engine is sole writer |
| fuel.json, fuel_shows.json, haze.json | SF | engine start | | Unreadable = renamed aside and restarted |
| ltcplay_fireball_charge.json, ltcplay_fireball_timeline.json, ltcplay_play_from.json | SF | start / on use | live for the last two | Strict parsers |
| ltcplay_morning_layout.json, ltcplay_arrangement.json | SF | on view | live | |
| ltcplay_notes.jsonl | SF | append only | | Never edit |
| ltcplay_weather_cache.json | SF | | | Cache |
| ltcplay_selected_show.json, ltcplay_disarm_ids.json | SF | | | Engine state |
| programs.json, first-run.json, disk-low.txt, close-rack-screen, restart-engine | SF | supervisor/engine | | Supervisor bookkeeping and request files; do not create request files by hand |
| ltcplay_input.json, ltcplay_prefs.json | SF (Win) / beside launcher (Mac) | session open / serve start | | LTC input device; auto_reload |
| ltcplay_brand.json | beside the program | | | Branding |
| Show folder | `Documents\LTC Shows` default | | | Show JSON, FSEQ renders, audio stems, `xlights_networks.xml`, `xlights_rgbeffects.xml`. Renders are not in any sync folder |
| Logs | SF\logs | | | supervisor.log, engine.log, flamesafe.log, deck.log (20 MB x 3), ltcplay.log (5 MB x 5) |
| Night journal | SF\nights | | | night_YYYY-MM-DD.journal.txt, .jsonl, .summary.md, incidents\; kept 120 days |
| Audit | SF\logs\audit | | | Section 10 |
| %PROGRAMDATA%\LTC Player\stop, stop-refused | | supervisor | | "stay stopped" marker and last refusal |

"Settings changed on disk" (`configwatch.py`): display only; every 2 s it compares content hashes of flamesafe.json, the schedule, ltcplay_fire_ice.json, the operator list, ltcplay_morning.json (minus fuel), ltcplay_deck.json, ltcplay_announce.json and three keys of ltcplay_remote.json (booth_alert, alert_pixels, flamesafe_config) against what each running program read. It shows in `status.config_changed`. It does NOT watch hazers, users, weather, live_flame, screen_arming or tailscale keys. An edit you make will raise this note on the rack screen until the affected program restarts, so tell the human before you edit.

Diagnostics bundle: Start menu item or `--diagnostics`; a zip on the Desktop with logs, settings and versions, no media. It may omit `nights\` and `logs\audit\` (collect by hand if needed) and it does include flamesafe.json with the link key, so treat the zip as sensitive [A].

---

## 15. TROUBLESHOOTING ORDER

1. `status.version`, `status.programs` (which of flamesafe, engine, deck is running and why not), `status.config_changed`, `status.alerts`, `status.schedule` (state, dry_run, stop_held, trouble), `status.show.show_control_on`, `status.flames` (connected, stale, each group's reason), `status.subsystems`.
2. Tonight's journal `nights\night_<date>.journal.txt`: every decision, press, fault and refusal with who and which screen. Start here for "why did the show not start".
3. `logs\supervisor.log` (starts, stops, refusals, restarts), `engine.log`, `flamesafe.log`, `deck.log`, `ltcplay.log` (playback events: lock, jump, cue, output, socket, audio, clock).
4. `logs\audit\<date>.*.jsonl` for who pressed what.

Common causes:
- Show did not start: dry run (`scheduler_performs` not true); show control off at showtime (slot MISSED, RUN_OFF_AT_START); an open alert held the schedule; pre-roll failed; a Stop's Hold standing; `auto_start: "off"`; audio still loading or device missing; schedule file invalid or wrong timezone; PC clock wrong (Windows Time service must run; the engine warns past 2 s offset but never sets the clock).
- No flames in a show: group not armed; CUES FAULT (render older than `xlights_networks.xml`); flame controller Active in xLights or name mismatch with `flame_controller`; machine locked out; "Continue anyway" left flames off; seek guard after a jump; flamesafe destination still 127.0.0.1 (first-run safe form); physical key switch or e-stop.
- Cannot arm: not signed in or no Arm permission; refractory 2 s; "dirty edge" (a fire slot above 14 at the moment of arming); re-arm dwell; flame link lost; deck not running (bad flamesafe.json stops both flamesafe and deck); `arm_port` missing.
- Lasers dark after Resume: by design; re-arm on the Startup page.
- Video not following: MadMapper Sync Source, loopback adapter address, heartbeat `/float-1` not arriving on 9001.
- Audio refuses: device name not exact, not 48 kHz, device only available in shared mode, stems of different lengths.
- Rack header MODIFIED SINCE: a shipped file was edited in place. Report it.

---

## 16. HONEST LIMITS OF THE SYSTEM

One machine, no hot spare. UDP everywhere: "sent" never means "received". Art-Net has no priority. sACN sources at equal priority merge highest-takes-precedence at the node, so the flame node must not see other senders; it is keyed off while other computers are on the network. BEYOND and MadMapper give no command feedback. flamesafe is not an interlock. A hard power loss or kill leaves the last flame packet standing at the node. Loopback is trusted: any local process, including you, can act with the rack screen user's authority. That is why rule 3 exists.

---

## 17. KNOWN STALE TEXT IN THE CODE AND DOCS (do not be misled) [A]

- `schedule.py`, `schedule_service.py`, `conductor.py` headers say the scheduler "does not act" and nothing constructs a Conductor: false, `fire_ice.attach` wires both.
- `flamelink.py` header says nothing constructs a FlameLink and "the cue provider is a stub": false, `build_flame_link` and `FlameCues` exist.
- Any mention of Abort, Reset, latch, `_do_abort`, "abort latched": historic. Stop is the only such action. Function names like `_run_abort`, `ABORT_FADE_S`, `abort_press`, slot status ABORTED and the disarm reason "Abort" are Stop's machinery under old names.
- `remote.py` header and README say "no sign-in, no PIN, no operator names" and "one firewall rule": false, users and sign-in exist, two firewall rules.
- `streamdeck.py` comments about a token and `_authorised`: gone.
- `cli.py` serve help mentions PIN sign-in: gone.
- BENCH.md "no flame link yet": historic.
- CLAUDE.md says the Advatek trigger is multicast; the GPL show file uses six unicast addresses.
- Supervisor help says the newest three saved installers are kept; the code default is `cmd_prune_installers(keep=2)` [C].
- `flamesafe/service.py` and `__main__.py` say an in-band stop is still to be built ("step 7b"): Stop's disarm_all is that path.
- Known code quirks (report, do not patch in place): a malformed `trigger` block raises an uncaught TriggerError (traceback or HTTP 500); `ltc retime` truncates 29.97 to 29 and writes non-atomically; `ltc check` prints its all-clear even with `--no-audio`/`--no-ping`; the input level meter's "clipping" verdict is sticky; `--hold-ms 2000` cannot override a show file's hold_ms.

---

## 18. UNCONFIRMED LIST (verify in installed code before relying on any of these)

- Real rig slot numbers, group names and flame node address (only the example file was read).
- Exit codes of `LTC Player.exe --start`, `--update`, `--rollback` (only `--stop` was read).
- Whether the diagnostics bundle includes `nights\` and `logs\audit\`.
- Cleaning phase logic, fireball practice constants, the full BEYOND forbidden-address list, laser test per-laser OSC (placeholders by default).
- Where the "gate", "link" and "output" alert kinds are raised.
- Flame node behavior on sACN loss (hold last vs zero) and its merge policy: device settings, not in this repo.
- Read cadence of `ltcplay_preshow_audio.json`, `ltcplay_screens.json`, `ltcplay_brand.json`.
- Anything about the Dollywood Mac beyond the README and the GPL show file: its frozen build predates much of this document.
- Everything here reflects commit 3f002e7. If `status.version` shows a different release, diff behavior against the installed files before trusting constants.

---

## 19. REPO RULES IF YOU ARE EVER POINTED AT THE CODE

Every change runs `python3 selftest.py` (all checks pass) and, for safety files, `python3 mutate.py --changed origin/bench-build`. Work on a branch, open a PR, never push to main, never force-push, merge only on Jeff's yes. One PR does one thing. Never commit renders, media, `.venv/`, logs, prefs, input, locks, `VERSION`, tokens, passwords, keys, or anything from Claude-Brain. The native window app is BETA until Jeff releases it. Code work belongs in a cloud session, not on the show machine.
