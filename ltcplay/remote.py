"""The show-network remote: the few show controls an iPad (or the rack
screen) may press, over web.py's server. No sign-in (Jeff, 2026-10-07).

What this is, and what it is not
================================

The engine and the show live in the `ltc serve` process. The page is only a
window onto them: closing it, an iPad that sleeps or loses the Wi-Fi, a
connection that drops, none of those is an event this module acts on. There
is no timer here that does anything to the show when a page goes quiet, and
the selftest proves a dropped page changes nothing.

Who may press what
------------------
- No sign-in, no PIN, no operator names (Jeff, 2026-10-07). What keeps the
  page to the show is the network: the engine listens only on the one
  listed show-network address and on 127.0.0.1 (never 0.0.0.0), and
  refuses anything that looks proxied, cross-site or misaddressed.
- The journal names the surface a press came from, never a person: "Rack
  screen" for the machine itself, "iPad at <its address>" for a device on
  the show network (screen "iPad"). Taken from the request's own address,
  never from the request body.
- The Stream Deck keeps Jeff's 2026-10-01 rule and never comes through here.

The controls
------------
Start now, Hold and Resume are the scheduler's own operator events
(schedule_service.Service.operator_press: the same schedule.step every
press goes through, journaled with who and which screen). Stop is the
engine's complete halt (Remote.halt). There is no Abort and no Reset (Jeff,
2026-10-30): Stop does everything Abort did, and Resume ends a Hold.
"Disarm all flame groups" is a PLAIN disarm (Jeff, 2026-10-23): every
group's disarm handed to the Stream Deck process, exactly as a group's own
Disarm is, so no fresh arm cycle is forced; only when that cannot be
trusted to land (the deck not reading this engine, or flamesafe not
confirming every group off within PLAIN_CONFIRM_S) does the show's own
flames_disarm_all go (the flame link's disarm_all, Stop's, which forces
one). Journaled with the surface and which screen.

ARMING (Jeff, 2026-10-03, its own PR): the page never arms anything. A
hold to arm (arm-hold, repeated every 100 ms while the
finger is down) is read by the Stream Deck process (deck-input) as a remote
press of that group's key. The deck owns flamesafe's arm link and runs its
own rules (the hold, the refractory window) and flamesafe runs all of its
own (consent, dwell, the window after a disarm_all, the
round-4 veto, the second-copy guard) exactly as for a finger on the deck.
It needs a listed address (above), a page status no older than
ARM_PAGE_FRESH_S and a flamesafe status no older than ARM_FRESH_S,
heartbeats the engine actually received for SCREEN_HOLD_S (each gap counted
for ARM_BEAT_CREDIT_S at most), and screen_arming on in ltcplay_remote.json
(OFF unless the file says true; the Programming screen on the show machine
itself turns it on and off, route screen-arming). A gap in the heartbeats
longer than ARM_BEAT_GAP_S, a Stop, a disarm or a sign out lets the hold
go; an interrupted hold never carries on. A group once armed is never
disarmed by a page going quiet (Jeff, 2026-11-24).

TAP, THEN CONFIRM (Jeff, 2026-11-27; confirmarm.py): a phone's two taps
(arm-request, then arm-confirm with its one-use ticket, the same device
and person, 0.3 to 5 s apart) stand in for the finger. The engine then
makes that hold's first press itself and beats it, 0.1 s apart and for
3 s at most, through arm_hold above with every rule above. Nothing else
changes: the Stream Deck program and flamesafe see a screen hold. A Stop,
a disarm, a sign out or arming switched off ends it; lifting a finger does
not, and neither does the schedule's Hold, which cuts no hold to arm.

Every refusal is said on the page in a sentence that names the reason
(2026-10-22, Jeff: "I'm supposed to be able to enable flames via the
screen"; a hold that went nowhere used to look like a working one). The
engine refuses, and says why, what the Stream Deck would refuse anyway:
screen arming off, the Stream Deck program not reading
this engine, this device in Arrange mode on the Morning page, every machine
in the group locked out. What only the deck knows (its re-arm wait after a
disarm) it reports back on its next deck-input read
(`refused`), and the hold's next heartbeat carries the sentence. None of
this loosens anything: each one is a refusal of a press the deck or
flamesafe would refuse anyway, said out loud.


Fresh state
-----------
Start now and Resume act on what the page shows, so they are refused
when the page's last status is more than FRESH_S old (the page sends the
`served_at` of the status it is showing). Stop, Hold and disarm are never
refused for that: they only take risk
away, and a press that reduces risk must never wait on a stale page.

The network
-----------
The engine listens on ONE show-network address (ltcplay_remote.json,
`show_network_address`, set from the page on the show machine) on the fixed
port FIXED_PORT, plus loopback for the machine itself. Anything that looks
proxied (a Forwarded, X-Forwarded-For, Via or similar header) is refused,
from anywhere, loopback included: a proxy or tunnel on the show machine
would make the whole world look like the machine itself. NEVER put remote
access software, a tunnel or a port forward on the show machine.

On the Windows show PC (2026-10-28) the supervisor starts the engine with
--network-if-saved: the saved address when there is one (a saved address
this PC does not have falls back to this PC only, said on the card), else
this PC only. The installer's one firewall rule (FIREWALL_RULE) lets in
port 7878 for ltcplay.exe from this PC's own subnet only. The Show network
card (network_view) says what is saved, where the engine listens, whether
that rule is there (read with netsh, never changed) and the address to
type. A request by another name for this PC gets a short page naming that
address (web.wrong_host_page); the Host check is not loosened.

Remote access over Tailscale (Jeff, 2026-11-12) is the one exception to
"one address": OFF unless turned on, it adds a second door on this PC's
own Tailscale address, for the Tailscale logins on an allow list only;
past that a device there is an iPad that signs in to act (Jeff,
2026-11-13). See "remote access over Tailscale" below (TAILSCALE_NET,
tailscale_whois).
"""
import contextlib
import hmac
import ipaddress
import itertools
import json
import math
import os
import re
import socket
import threading
import time

from . import appdata
from . import settings as settings_mod
from . import users as users_mod
from . import version as version_mod
from .morning import (TIMED_DEFAULT_S, TIMED_MAX_DEFAULT_S,
                      TIMED_MAX_LIMIT_S, TIMED_MIN_S, TIMED_PRESETS_S,
                      TRANSIENT_S as PURGE_TRANSIENT_S)
from .fuelpump import (DEFAULT_S as PUMP_DEFAULT_S,
                       MAX_DEFAULT_S as PUMP_MAX_DEFAULT_S,
                       MAX_LIMIT_S as PUMP_MAX_LIMIT_S, MIN_S as PUMP_MIN_S)
from .playhead import ShowAudioPlayhead

# The count of starts under way (Remote._start_begin and _start_end): its
# own lock, held only to change the number.
_STARTS_LOCK = threading.Lock()
# Why a new laser arm is refused during a Programming Pause (Jeff,
# 2026-11-14: it stays refused; Continue would light it at once). Resume
# does not end that Pause: Continue on the Programming screen does.
PROGRAMMING_PAUSE_ARM = ("Programming playback is paused; press Continue on "
                         "the Programming screen first, then arm")

FIXED_PORT = 7878
DISK_FILE = "disk-low.txt"          # packaging/windows/housekeeping.DISK_FILE
DISK_READ_S = 30.0
SETTINGS_FILE = "ltcplay_remote.json"
# How old the page's status may be for a press that acts on what it shows.
FRESH_S = 2.0
# How old flamesafe's last status may be before the lamps read "stale"
# (CONTRACT.md: no status frame for 1 s is red for the safety program).
FLAME_STALE_S = 1.0

# The routes this module answers, and nothing else. No "arm" among them.
CONTROL_ROUTES = ("start-now", "hold", "resume",
                  "disarm-all", "stop", "run-off", "start-at-cue")
# End of night (Jeff, 2026-11-14 and 2026-11-28): the idle look the
# schedule holds after the last show (after_last_show "idle") ends, to
# black, when one is held, and EVERYONE is signed out, everywhere,
# Tailscale included. There for a signed-in person, any role, once the
# night's last show is over, idle look held or not; with users set up,
# never for nobody (2026-11-28, reversing 2026-11-14's "anyone"). Never
# while a show is live or still to come tonight. The page sends it only after a
# deliberate second tap, and the engine takes it only with
# {"confirmed": true}.
END_OF_NIGHT_ROUTES = ("end-of-night",)
END_OF_NIGHT_CONFIRM = ("Tap End of night twice. Nothing was changed.")
END_OF_NIGHT_SIGN_IN = ("Sign in to press End of night. Nothing was "
                        "changed.")
END_OF_NIGHT_LIVE = ("A show is playing. End of night is for after the "
                     "last show. Nothing was changed.")
END_OF_NIGHT_TO_COME = ("A show is still to come tonight. End of night is "
                        "for after the last show. Nothing was changed.")
# The backstop: this hour, in the show's time zone, after a night that had
# shows on the schedule, everyone signed in before it is signed out.
SIGNOUT_BACKSTOP_HOUR = 4
SIGNOUT_BACKSTOP_DAYS = 8
# Stop from a screen (Jeff, 2026-10-28; review of #144, F7): the Stream
# Deck's complete halt (Remote.halt). Since 2026-10-30 Stop leaves Run on
# and holds the schedule instead; "run-off" is the halt with no Hold and
# then playback stopped, Show control off (Jeff, 2026-11-19). A live show's
# fade is let
# run this long at most first (web.HALT_FADE_WAIT_S).
STOP_FADE_WAIT_S = 3.0
# Play from with the box left empty (Windows stress round 3, 2026-11-10:
# the box's grey example was taken for a typed time). Still refused: an
# empty box never means "from the top".
PLAY_FROM_EMPTY = ("Nothing to play from: the box is empty. Type a "
                   "timecode (example: 00:01:30:00) or a cue name; the grey "
                   "example in the box is not a value.")
# Programming-session transport (Jeff, 2026-10-03): play from a timecode,
# jump, pause and continue, an A/B loop, back to following timecode. Only
# in a programming session (a show started from the page as Rehearse, or in
# Rehearsal mode, or a rehearsal conductor), and never while a scheduled
# show is live; see programming(). While the show's flame cues follow the
# transport (programming_flames_follow), a press that moves it needs the
# show machine or the Settings permission: programming_move_refusal.
TRANSPORT_ROUTES = ("play-from", "jump", "pause", "continue", "mark-a",
                    "mark-b", "loop", "follow")
# Start at a cue (play_from.py part 2, Jeff 2026-10-31): Start now from a
# saved play-from cue, in Show mode. The Show row (operators may), every
# guard Start now has, and the cue resolved by the engine from the saved
# list (Remote.start_at_cue), never a time from the page.
FRESH_ROUTES = frozenset(("start-now", "resume", "start-at-cue")
                         + TRANSPORT_ROUTES)
JUMP_MAX_S = 600.0
CONFIRM_ROUTES = frozenset(("start-now", "start-at-cue"))
# Arming from a screen (Jeff, 2026-10-03; its own PR and safety review).
# The page never arms anything itself: a hold here is a remote press of the
# group's key on the Stream Deck process, which owns flamesafe's arm link
# and runs every one of its own and flamesafe's rules on it. See
# flamesafe/CONTRACT.md, "Arming from a screen".
ARM_ROUTES = ("arm-hold", "arm-release", "group-disarm")
# Tap, then confirm, to arm one flame group from a phone (confirmarm.py,
# Jeff 2026-11-27). No new way to arm: the engine beats its own arm-hold.
CONFIRM_ARM_ROUTES = ("arm-request", "arm-confirm")
# Tap, then confirm, for a timed purge from a phone (confirmpurge.py, Jeff
# 2026-11-27). No new way to purge: the engine asks the Startup page's own
# routes (morning_post) in the phone's name.
CONFIRM_PURGE_ROUTES = ("purge-request", "purge-confirm")
# The phone page's master DISARM (Jeff, 2026-11-27): one press, one
# request, and the engine does every step itself. It ALWAYS disarms every
# flame group (the fireball's is one of them): that is not a setting.
# What else it does is this show machine's setting, phone_master_disarm in
# ltcplay_remote.json, three switches:
#   "hazers": true   also every hazer off
#   "lasers": true   also every laser disarmed
#   "stop": false    then Stop the show
# A setting that is missing or cannot be read is hazers and lasers on,
# Stop off (a stored Stop is not kept by a file that cannot be read: the
# button's label says what it does either way). master-disarm is a
# safety press, never refused. master-disarm-mode changes the switches:
# the settings row (an admin), and never while a show plays or anything is
# armed, so the red button never changes its meaning under someone relying
# on it.
PHONE_MASTER_DEFAULT = {"hazers": True, "lasers": True, "stop": False}
# A master DISARM older than this when it arrives (a phone that lost its
# link and kept trying) disarms everything and does not Stop.
MASTER_STOP_FRESH_S = 10.0
# An arm of a hazer or a laser, or a laser test, from the network that
# carries the status it was pressed on (`seen`; the phone page and the
# station page both send it) is refused when a Stop came, or anything of
# that kind went off by any path, after that status was served: a request
# delayed in flight never arms over a disarm it could not have known of.
# Never judged for a press on this machine itself (its own screen, the
# Stream Deck program), and a press with no `seen` is as before.
ARM_AFTER_CUT = ("A Stop, a Hold or a Disarm was pressed after this screen "
                 "last heard from the show PC. Nothing was armed. Tap "
                 "again.")


def master_switches(v, path=""):
    """phone_master_disarm checked: a dict of the three switches, each the
    JSON word true or false; one left out keeps its default."""
    where = f"{path}: " if path else ""
    if not isinstance(v, dict) or any(k not in PHONE_MASTER_DEFAULT
                                      for k in v):
        raise ValueError(f"{where}phone_master_disarm must be an object "
                         f"with hazers, lasers and stop.")
    out = dict(PHONE_MASTER_DEFAULT)
    for k, x in v.items():
        if x is not True and x is not False:
            raise ValueError(f"{where}phone_master_disarm.{k} must be true "
                             f"or false.")
        out[k] = x
    return out


MASTER_ROUTES = ("master-disarm", "master-disarm-mode")
ARM_FRESH_S = 1.0      # the page's status, and flamesafe's, no older
# Disarm all flame groups is a plain disarm through the Stream Deck (Jeff,
# 2026-10-23): it goes that way only while the deck read this engine within
# The Lasers lamp's tooltip while it reads lit (review of PR #97, P3): what
# the BEYOND watch can and cannot tell.
BEYOND_LAMP_TITLE = ("Lit is what this program last sent. BEYOND never "
                     "answers, and the watch only sees that BEYOND's program "
                     "is running on this PC: a hung BEYOND, or one whose OSC "
                     "input is off, still reads as running.")
# The Video lamp's tooltip (Jeff, 2026-10-26): what the MadMapper watch can
# and cannot tell.
MADMAPPER_LAMP_TITLE = ("MadMapper is running; whether the screens show the "
                        "picture is not something it can tell. MadMapper "
                        "never answers, and the watch only sees that its "
                        "program is running on this PC.")
# The same, while it is not seen running (or cannot be told).
MADMAPPER_LINK_TITLE = ("This is a link check, never a picture check: "
                        "MadMapper never answers, so whether the screens "
                        "show the picture is not something it can tell.")
# PLAIN_DECK_FRESH_S, and flamesafe must report every group off within
# PLAIN_CONFIRM_S, else the flame link's disarm_all (the Abort's) goes.
PLAIN_DECK_FRESH_S = 0.5
PLAIN_CONFIRM_S = 1.0
# A screen's per-group Disarm (2026-10-29, Jeff's "armed in 2.0 but
# disarmed in 1.0"): the same rule as Disarm all, answered only once it is
# known. Confirmed only by a fresh flamesafe status received at least
# GROUP_DISARM_SETTLE_S after the Stream Deck read the disarm (its next
# main-loop pass and flamesafe's next tick both fit in that), looked at
# every GROUP_DISARM_STEP_S for up to PLAIN_CONFIRM_S.
GROUP_DISARM_SETTLE_S = 0.15
GROUP_DISARM_STEP_S = 0.02
# Before a show starts or resumes, how long the engine waits for flamesafe
# to confirm every group the purge armed is off (Remote.
# purge_off_before_start; #266 with #269, 2026-11-14): longer than the
# Stream Deck's PURGE_STALE_GRACE_S (1 s) plus a status and the settle.
PURGE_START_CONFIRM_S = 1.5
_START_WAIT_LOCK = threading.Lock()   # Remote._start_wait_groups
# A wave flamer cleaning that ended this long ago or less, by anything, is
# still waited for at a show start (its disarm is confirmed within 1 s,
# else Disarm all goes).
CLEANING_END_RECENT_S = 3.0
PURGE_STILL_ARMED = ("A purge group is still armed: press Clear, then try "
                     "again.")
SCREEN_HOLD_S = 1.0    # beat-evidenced hold before the deck may fire
# Arming from a phone on a slow link (Jeff, 2026-11-24: "I don't think you
# should drop the arm at all if a phone loses signal"). Over Tailscale and
# 5G, round trips of 250 ms or more cut every hold when a gap of 0.25 s
# between beats let it go. The proof that a finger is down is now split in
# two, so a slow link costs time and never adds it:
#   ARM_BEAT_GAP_S: a hold with no beat for this long is let go (was
#     0.25 s). It covers the page's first beat, which waits for the
#     start's answer (one round trip, up to 0.4 s plus jitter), and a 1.0 s
#     stall of the link plus the 0.1 s beat period, with 0.4 s to spare
#     for a lost packet's resend. It is also the bound on a dead phone or
#     a lifted finger whose let-go never arrives: the hold ends, and the
#     Stream Deck lets go of it, within this of the last beat.
#   ARM_BEAT_CREDIT_S: the most of any one gap that counts toward
#     SCREEN_HOLD_S (the old 0.25 s, the most a gap could ever count
#     before), so a stall followed by a bunched burst counts 0.25 s.
#   ARM_BEAT_PERIOD_S: the page's beat period (remote2.html HOLD_BEAT_MS,
#     selftest pins the two together). The engine times beats when they
#     ARRIVE; a link that queues (a 5G uplink) can deliver beats sent in
#     a 0.5 s touch spread over 1.5 s (cold review of #303, F1). The page
#     sends the first beat only once the press is answered (one round
#     trip) and at most one a tick after it, so the Nth beat was sent at
#     least one round trip plus (N - 1) periods after the press: a hold
#     counts min(the gaps credited, N x ARM_BEAT_PERIOD_S). SCREEN_HOLD_S
#     then needs 10 beats, a finger proved down for at least 0.9 s plus a
#     round trip whatever the link does to arrival times. On a good link
#     the gaps still decide, so a hold completes at the same beat as
#     before (the 11th from the page, the 10th from the cleaning's own
#     beats 0.1 s apart).
#   ARM_PAGE_FRESH_S: how old the page's status (the `seen` it sends) may
#     be at a press or beat of a hold (was ARM_FRESH_S, 1 s). The page
#     reads the status every 0.25 s after the last answer, so on a 0.4 s
#     link its status is up to two round trips, a poll gap and the
#     engine's time old when a beat lands (about 1.2 s), and a 1.0 s stall
#     adds to that: 2.5 s. A hold may never start from a status older than
#     a Stop or a disarm that cut holds (ARM_CUT), whatever its age.
# flamesafe's own status stays at ARM_FRESH_S: that is the engine's link
# to flamesafe on the show PC, not the phone's.
ARM_BEAT_GAP_S = 1.5
ARM_BEAT_CREDIT_S = 0.25
ARM_BEAT_PERIOD_S = 0.1
# The press to its first beat (round 2 of the cold review of #303, N2):
# the page beats only once the press's answer is back, so that gap holds
# one whole round trip (0.4 s) more than any other, and a 1.0 s stall
# right after the press made it 1.54 to 1.57 s. It may be ARM_BEAT_GAP_S
# plus that round trip, with the same slack: 2.0 s. The press proves
# nothing by itself (no beat, nothing counted), so only the bound on a
# phone that vanishes straight after its press moves, to 2.0 s; after any
# beat it is ARM_BEAT_GAP_S again. Every check of whether a hold is live
# goes through Remote.hold_live.
ARM_FIRST_GAP_S = 2.0
ARM_PAGE_FRESH_S = 2.5
ARM_CUT = ("A Stop or a disarm came after the status this screen is "
           "showing. Lift your finger and hold again.")
CONFIRM_ARM_CUT = ("A Stop or a disarm came after Arm was tapped. Tap Arm "
                   "again. Nothing was armed.")
# The Morning and Shutdown page (Jeff, 2026-10-17; morning.py, MORNING.md).
# None of these touches the arm link: the purge selection is published on
# deck-input for the Stream Deck process to act on, the fire heartbeat sets
# the flame link's purge frame, the lockout writes the file flamesafe reads.
MORNING_GET_ROUTES = ("morning", "checklist-pdf", "checklist-export")
MORNING_POST_ROUTES = ("morning-open", "purge-select", "purge-fire",
                       "purge-timed",
                       "purge-stop", "purge-clear", "laser-test",
                       "open-beyond",
                       "laser-arm", "lock",
                       "layout", "arrangement",
                       "checklist-tick", "checklist-note",
                       "checklist-verify", "checklist-tally-retry")
# The Fuel page (fuel.py, FUEL.md): read by anyone on the show network; a
# refill needs a signed-in operator or admin, an undo an admin (fuel.py).
FUEL_GET_ROUTES = ("fuel",)
FUEL_POST_ROUTES = ("fuel-refill", "fuel-undo")
# Haze fluid (fuelhaze.py, 2026-11-12): the Fuel page's Hazers section, in
# the fuel GET; a refill needs what a fuel refill needs, an undo an admin.
HAZE_POST_ROUTES = ("haze-refill", "haze-undo")
# The Settings tab's Haze fluid card (fuelhaze.route_fluid, Jeff
# 2026-11-19): litres per hour, tank litres, Set level now and Reset
# learning; the Settings row, on the show machine only (LOCAL_ONLY).
# Records only: it never reaches a hazer.
HAZE_FLUID_POST_ROUTES = ("haze-fluid",)
# The Fireball page (fireball.py): read by anyone; a channel ON needs the
# arm row (users.classify), everything off never.
FIREBALL_GET_ROUTES = ("fireball",)
FIREBALL_POST_ROUTES = ("fireball-beat", "fireball-off")
# Wave flamer cleaning (cleaning.py, the Shutdown page): read by anyone; a
# beat that runs it is an arm press (users.classify), Stop never.
CLEANING_GET_ROUTES = ("cleaning",)
CLEANING_POST_ROUTES = ("cleaning-beat", "cleaning-stop")
# The hazers (hazers.py, Jeff 2026-10-29): read by anyone in the status;
# arming a hazer and setting its levels are arm presses (users.classify)
# and from the show network need screen_arming; a disarm and Hazers off
# never.
HAZER_POST_ROUTES = ("hazer", "hazers-off", "hazer-level", "hazers-arm-all")
# The hazer test (hazertest.py, Jeff 2026-11-11): read by anyone in the
# status; {"on": true} and its page's {"beat": run} are arm presses
# (users.classify) and from the show network need screen_arming; anything
# else turns it off, never refused.
HAZER_TEST_POST_ROUTES = ("hazer-test",)
# Play-from cues (play_from.py, the cue list per show file): read by anyone
# signed in; a save is the role matrix's Settings row (admin by default,
# users.py), a signed-in person, from the show network with screen_arming
# too. They send nothing and start nothing.
PLAY_FROM_GET_ROUTES = ("play-from-cues",)
# One play-from Store per engine, made under this lock (play_from_store).
_PFC_STORE_LOCK = threading.Lock()
PLAY_FROM_POST_ROUTES = ("play-from-cues-save",)
# The fireball's fuel pump (fuelpump.py, Jeff 2026-10-30): read by anyone in
# the status; {"on": true} is an arm press (users.classify) and from the
# show network needs screen_arming; anything else turns it off, never
# refused.
PUMP_POST_ROUTES = ("fuel-pump",)
# House lights (houselights.py, Jeff 2026-12-19): read by anyone in the
# status; Up, Down and Auto are the Show row's, the two settings the
# Settings row's (users.py).
HOUSE_POST_ROUTES = ("house-lights", "house-lights-settings")
# The fireball timeline (fireball_timeline.py, Jeff 2026-10-30): read by
# anyone; a save is the role matrix's Settings row (admin by default,
# users.py), a signed-in person, from the show network with screen_arming
# too. Restricted by who, never by when: a save during a show is allowed.
FIREBALL_TIMELINE_GET_ROUTES = ("fireball-timeline",)
FIREBALL_TIMELINE_POST_ROUTES = ("fireball-timeline-save",)
# The fuel and air charge record (fireball_charge.py): an admin confirms
# NOT KNOWN tanks are empty (the Settings row, signed in, screen_arming
# from the show network). It only changes the record; it sends nothing.
FIREBALL_CHARGE_POST_ROUTES = ("fireball-charge-empty",)
# Fireball practice (fireball_practice.py, design rev 5): read by anyone;
# open and Step for anyone with the Show and Arm rows, on any screen (an
# operator on an iPad too; with sign-in off, the show PC); Done from
# anywhere (it only takes things away).
FIREBALL_PRACTICE_GET_ROUTES = ("fireball-practice",)
FIREBALL_PRACTICE_POST_ROUTES = ("fireball-practice",)
# Refused while practice is open (press Done first): every start, every
# move of the playhead but practice's own, Resume, setup that reloads the
# show or the schedule, and anything else that could put flame, sound or
# a second source on the rig. A Hold, a Pause and Follow are never
# refused: they end practice after they are done.
PRACTICE_REFUSED_ROUTES = ("start-now", "start-at-cue", "resume",
                           "play-from", "jump", "continue", "loop", "mark-a",
                           "mark-b", "preroll-continue", "announce-play",
                           "schedule-file", "show-folder", "show-select",
                           "show-file-new", "reload-engine")
PRACTICE_ENDS_ROUTES = ("hold", "pause", "follow")
GET_ROUTES = ("whoami", "status", "network", "tailscale", "deck-input",
              "announce-outputs", "preshow-audio") + \
    MORNING_GET_ROUTES + FUEL_GET_ROUTES + FIREBALL_GET_ROUTES + \
    CLEANING_GET_ROUTES + PLAY_FROM_GET_ROUTES + FIREBALL_TIMELINE_GET_ROUTES
# "alert" (alerts.py, 2026-10-12): raise and clear only from this machine
# (the Stream Deck process, over loopback); Acknowledge from any page.
POST_ROUTES = CONTROL_ROUTES + TRANSPORT_ROUTES + ARM_ROUTES + \
    CONFIRM_ARM_ROUTES + CONFIRM_PURGE_ROUTES + MASTER_ROUTES + (
    "network", "tailscale", "screen-arming", "alert", "live-flame",
    "announce-output", "announce-test-tone", "preshow-audio") + \
    MORNING_POST_ROUTES + FUEL_POST_ROUTES + FIREBALL_POST_ROUTES + \
    CLEANING_POST_ROUTES + HAZER_POST_ROUTES + PLAY_FROM_POST_ROUTES + \
    PUMP_POST_ROUTES + FIREBALL_TIMELINE_POST_ROUTES + \
    FIREBALL_CHARGE_POST_ROUTES + HAZER_TEST_POST_ROUTES + \
    HAZE_POST_ROUTES + HOUSE_POST_ROUTES
# Live flame programming (flameprog.py, LIVE_FLAME_PROGRAMMING.md): ON only
# on the show machine itself (and the role matrix's Settings, users.py), with
# a confirm; OFF from any surface, signed in or not: it only takes risk away.
LIVE_FLAME_ENABLES = (
    "On, LTC Player listens for xLights on this PC only (E1.31 to "
    "127.0.0.1), or also from the one Mac named in its settings, and passes the flame controller's channels to flamesafe "
    "through its own flame link. flamesafe still fires only a group that "
    "is armed (hold to arm on the Stream Deck), and still applies lockouts "
    "and Stop. One flame group may be armed at a time. It turns itself "
    "off, and disarms every flame group, on Off, Stop, Hold, Start now, "
    "Run, a show starting, a second sender, no xLights data for a while, "
    "or the session limit. Never use xLights' test tools while a group is "
    "armed.")
# Shows per refill (fuel.py, fuelshows.py, Jeff 2026-11-13): Refueled +1
# and Fill selected need what a fuel refill needs, a type's shows per
# refill an admin (fuel.py checks). Kept apart from FUEL_POST_ROUTES.
SHOWS_POST_ROUTES = ("fuel-shows",)
POST_ROUTES = POST_ROUTES + SHOWS_POST_ROUTES + HAZE_FLUID_POST_ROUTES
# End of night (Jeff, 2026-11-14), above with CONTROL_ROUTES.
POST_ROUTES = POST_ROUTES + END_OF_NIGHT_ROUTES
# Operator notes (notes.py; Jeff, 2026-11-29): GET the newest, POST one
# more. From any screen; adding one is the checklist row (users.py).
NOTES_GET_ROUTES = ("notes",)
NOTES_POST_ROUTES = ("note-add",)
GET_ROUTES = GET_ROUTES + NOTES_GET_ROUTES
POST_ROUTES = POST_ROUTES + NOTES_POST_ROUTES
# The Booth speaker card (boothcard.py, Jeff 2026-11-19): GET the card,
# POST {"action": "save"} or {"action": "test"}. The show PC only
# (LOCAL_ONLY below), the Settings row (users.py).
BOOTH_ROUTES = ("booth-speaker",)
GET_ROUTES = GET_ROUTES + BOOTH_ROUTES
POST_ROUTES = POST_ROUTES + BOOTH_ROUTES
# The switch "Fire flames while scrubbing" is gone (Jeff, 2026-10-29: "as
# long as I am armed, then jumping around timecode will work"). On a show
# that plays from the show audio, Programming playback is the show's own
# path, so its flame cues go to flamesafe whenever it plays; flamesafe
# fires only armed groups. The Programming screen says so in one line.
# The scheduler states in which Programming playback may light the lasers
# (Jeff, 2026-11-06): before the night (BOOT, IDLE) and after it (OFF).
# Never intermission (STANDBY), a Hold, CLOSING, or a live show (where the
# show's own laser gate decides, conductor.LASER_STATES).
PROGRAMMING_LASER_STATES = ("IDLE", "OFF", "BOOT")
PROGRAMMING_FLAMES_LINE = ("Flames follow the show while you play here. "
                           "Only armed groups fire. Hold or Stop ends "
                           "it.")
# A page from before the change may still post the switch's route: it is
# answered, never acted on.
REMOVED_ROUTES = {
    "scrub-flames": ("Fire flames while scrubbing is not needed any more, so "
                     "it was removed. Flames follow the show while you play "
                     "on the Programming screen, and only armed groups "
                     "fire. To stop flames press Hold or Stop, or "
                     "disarm on the Stream Deck. Reload this page. Nothing "
                     "was changed."),
}
# screen-arming (2026-10-22): the switch for arming from a screen, set on
# the show machine itself, never from the network. announce-output (Jeff's
# field report, 2026-10-28, item 10): the announcement output picker,
# Programming, Announcement output; Settings permission (users.py).
LOCAL_ONLY = frozenset(("network", "screen-arming", "announce-output",
                        "announce-test-tone", "preroll-check"))
# Pre-show audio (preshow_audio.py, Jeff 2026-11-12): its On/Off and file,
# set on the show machine itself, Settings permission, like the
# announcement output beside it.
LOCAL_ONLY = LOCAL_ONLY | {"preshow-audio"}
# Remote access over Tailscale (2026-11-12): switched on the show PC only.
LOCAL_ONLY = LOCAL_ONLY | frozenset(("tailscale",))
# The Booth speaker card (Jeff, 2026-11-19): the show PC only, like the
# announcement output beside it.
LOCAL_ONLY = LOCAL_ONLY | frozenset(("booth-speaker",))
# The haze fluid settings (Jeff, 2026-11-19): on the Settings tab of the
# show PC, like the cards beside them.
LOCAL_ONLY = LOCAL_ONLY | frozenset(HAZE_FLUID_POST_ROUTES)
# Operator announcements (announce.py; Jeff, 2026-10-26): the rack screen's
# three buttons and its Stop, and the Stream Deck's page 2 keys, which post
# here from this machine. One press plays (no double tap). From the show
# network too (Jeff, 2026-11-29, for the phone page's SHOW tab: before
# that, the show machine only): a Play there is a show press like Start
# now (users.py: the Show permission, signed in), tapped and then
# confirmed on the phone. Between shows
# a Play Holds the schedule first; during a show it plays over the show and
# Holds, pauses and stops nothing. Stop ends the announcement's audio only.
ANNOUNCE_ROUTES = ("announce-play", "announce-stop")
# How long the rack screen's announcement block is reused before the
# service is asked again (it asks the audio system for the device): the
# page polls four times a second. A press always asks at once.
ANNOUNCE_VIEW_S = 1.0
# A snapshot older than this is not shown as fact (announce_view).
ANNOUNCE_STALE_S = 4.0
# What the Stream Deck reports back about a screen hold it would not take
# (deck-input's `refused`, streamdeck.ScreenKeys): its code, and what the
# page says. The deck's own rules decide; the engine only passes it on.
DECK_REFUSALS = {
    "neverpurged": ("The Stream Deck refused it: {g} is never purged, so a "
                    "purge click never arms it."),
    "screenonly": ("The Stream Deck refused it: {g} has no key on the deck, "
                   "so a purge click never arms it. Hold its Hold to arm "
                   "button instead."),
    "refractory": ("The Stream Deck refused it: {g} was disarmed less than "
                   "2 s ago, and it waits that long before it takes a new "
                   "arm. Lift your finger, wait a moment, then hold again."),
    "operator": ("The Stream Deck refused it: no operator is chosen for it "
                 "(Programming, Stream Deck operator, on the show machine)."),
    "role": ("The Stream Deck refused it: the role matrix does not let the "
             "person signed in on the show machine arm."),
    "key": ("The Stream Deck refused it: {g}'s own key on the deck is being "
            "pressed. Let go of one of them."),
}
DECK_REFUSED_MAX = 16
# How long a hold whose group became asked for waits for the deck to say it
# armed it from this hold (deck-input `taken`) before it ends uncredited.
TAKEN_WAIT_S = 0.5
# Everything the screen_arming switch lets screens do (review of PR #90,
# P2-1). The page's card and confirm box say the same words (selftest).
SCREEN_ARMING_ENABLES = (
    "On: this screen and every show network device can hold to arm a "
    "flame group and disarm one flame group, under the Stream Deck's and "
    "flamesafe's rules. Show network devices can also select and fire a "
    "purge, unlock a machine, turn a laser test on and arm a laser; this "
    "screen can without the switch.")
# What the page says when screen arming is switched off (the default).
ARMING_OFF = ("Arming from a screen is switched off. Arm from the Stream "
              "Deck, or turn it on at the show machine itself: Programming, "
              "Arming from a screen, Turn on.")
# Users and the audit log (users.py, Jeff, 2026-10-20). Sign in and out
# from any page; the Users screen's changes from the show machine only.
USER_GET_ROUTES = ("users",)
# What a refused upload route answers (users.UPLOAD_REFUSED): the words of
# a route that is not there.
UPLOAD_REFUSED = "no such thing here"
# The nightly upload card's script (web/upload_card.js): served only to a
# SuperUser signed in on this show PC's rack screen, never part of the page.
UPLOAD_CARD_ROUTE = "upload-card.js"
# The Tailscale card's script (web/tailscale_card.js) and its routes: only
# users.may_manage_tailscale (a SuperUser on the show PC); everyone else
# gets the answer of a route that is not there.
TAILSCALE_CARD_ROUTE = "tailscale-card.js"
TAILSCALE_CARD_JS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "web", "tailscale_card.js")
UPLOAD_CARD_JS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "web", "upload_card.js")
# An upload change without the SuperUser's own password typed again.
UPLOAD_PASSWORD = "Type your password to save. Nothing was changed."
USER_POST_ROUTES = ("signin", "signout", "my-password", "users",
                    "role-matrix", "clear-lockouts", "idle-signout",
                    "audit-settings", "audit-upload-now", "audit-verify")

# Any of these on a request means something forwarded it. A browser on the
# show network never sends them; a reverse proxy, tunnel or CDN does.
PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host",
                 "x-forwarded-proto", "x-forwarded-port",
                 "x-forwarded-server", "x-real-ip", "via",
                 "x-original-forwarded-for", "cf-connecting-ip",
                 "true-client-ip", "x-client-ip", "x-cluster-client-ip",
                 "fastly-client-ip", "client-ip", "x-proxyuser-ip",
                 "x-original-url", "x-rewrite-url", "cf-ray",
                 "x-amzn-trace-id", "ngrok-trace-id",
                 # Tailscale Serve and Funnel (2026-11-12): proxies too.
                 "tailscale-user-login", "tailscale-user-name",
                 "tailscale-user-profile-pic", "tailscale-headers-info",
                 "tailscale-funnel-request")

LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1", "[::1]")

# First run and setup (Jeff, 2026-10-17: a fresh install was "just a
# shell", with no screen to make a schedule or choose the show folder).
# This machine only, never the network: they read and write files beside
# the settings. None of them touches the rig: the show folder change asks
# the Windows supervisor to restart the engine, which it refuses during a
# show; the schedule is refused while a show is live.
SETUP_GET_ROUTES = ("setup", "schedule-file")
SETUP_POST_ROUTES = ("schedule-file", "open-folder", "show-folder", "screen",
                     "show-select", "show-file-new", "reload-engine")
PROGRAMS_FILE = "programs.json"      # packaging/windows/supervisor.py writes
FIRST_RUN_FILE = "first-run.json"    # what the supervisor wrote at first run
SHOWPC_FILE = "showpc.json"          # the supervisor's own settings
SCREEN_CLOSE_FILE = "close-rack-screen"   # the supervisor closes its Edge
RESTART_ENGINE_FILE = "restart-engine"    # the supervisor restarts ltcplay
# This engine process, told apart from the next one (restart-check's
# "engine"): the rack screen waits after Restart the engine until another
# answers (2026-11-19). Display only, never a decision.
ENGINE_ID = f"{os.getpid()}.{int(time.time() * 1000)}"
# The scheduler's states a restart may happen in (restart_refusal): no show
# running and none held mid-run. SHOW and PAUSED refuse with their own
# sentence; any other word, or a schedule that cannot be read, refuses too
# (fail closed). BOOT, IDLE, STANDBY, HOLD, CLOSING and OFF as schedule.py
# spells them, spelled here so a GPL engine does not load the scheduler.
RESTART_OK_STATES = ("BOOT", "IDLE", "STANDBY", "HOLD", "CLOSING", "OFF")
PROGRAMS_READ_S = 3.0
FLAMESAFE_ENV = "LTCPLAY_FLAMESAFE_CONFIG"     # cli.py and ltcwin.py agree


def settings_folder():
    """The same place as this machine's other settings."""
    return appdata.folder() if appdata.WINDOWS else settings_mod.folder()


# ------------------------------------------------- the show folder served --
# Soak 2026-10-21: showpc.json named soak_show, and the engine served
# Documents\LTC Shows. The supervisor gives the engine showpc.json's
# show_folder as its --folder, so that is the folder meant; it read the
# file only when it started, and adopted an engine already running, so a
# hand edit did not reach the engine. The supervisor now follows the file;
# the rack screen says which folder is served, and says it loudly when
# showpc.json names another.

def _norm_folder(p):
    return os.path.normcase(os.path.normpath(os.path.abspath(
        os.path.expanduser(str(p)))))


def _rate_words(fps, drop):
    fps = float(fps)
    if round(fps) == 30:
        return f"{fps:g} fps {'drop-frame' if drop else 'non-drop'}"
    return f"{fps:g} fps{' drop-frame' if drop else ''}"


# The timecode is "arriving" while its last frame is at most this old:
# the decoder keeps its last rate reading after the feed stops, and a rate
# is never said for a feed that is not there (review of #140).
RATE_ARRIVING_S = 1.0


def rate_mismatch(cs):
    """A sentence when the timecode coming in (the engine's own reading,
    session.snapshot's rate_in, rate_drop and rate_confident, the same one
    display.warnings_for judges) does not match the running show file's
    fps and drop, else "". Only while timecode is arriving (ltc_age under
    RATE_ARRIVING_S). The frame count and the drop bit are read off every
    frame; a rate (29.97 against 30, which count alike) is said only once
    it is measured (rate_confident), and the show file's own rate is never
    said as the incoming one. Display only. Never raises."""
    try:
        rate = cs.get("rate_in")
        fps = cs.get("timeline_fps")
        age = cs.get("ltc_age")
        arriving = age is not None and float(age) <= RATE_ARRIVING_S
        if not cs.get("running") or rate is None or fps is None or \
                not arriving:
            return ""
        rate, fps = float(rate), float(fps)
        drop = bool(cs.get("rate_drop"))
        tdrop = bool(cs.get("timeline_drop"))
        sure = bool(cs.get("rate_confident"))
        count_off = round(rate) != round(fps)
        speed_off = sure and abs(rate - fps) > 0.01
        drop_off = drop != tdrop
        if not (count_off or speed_off or drop_off):
            return ""
        dword = "drop-frame" if drop else "non-drop"
        if count_off or speed_off:
            if sure:
                incoming = f"runs at {_rate_words(rate, drop)}"
            else:
                incoming = (f"counts {round(rate)} frames a second, "
                            f"{dword}")
            keys = '"fps" and "drop"' if drop_off else '"fps"'
        else:
            incoming = f"is {dword}"
            keys = '"drop"'
        return (f"The timecode coming in {incoming}; the show file says "
                f"{_rate_words(fps, tdrop)}. Cues drift until {keys} in "
                f"the show file match the timecode.")
    except Exception:                            # noqa: BLE001
        return ""


def show_folder_mismatch(served, wanted):
    """The sentence when showpc.json's show_folder (`wanted`) is not the
    folder this engine serves (`served`, its --folder); "" when they are
    the same or showpc.json names none."""
    if not isinstance(wanted, str) or not wanted.strip():
        return ""
    wanted = wanted.strip()
    if served and _norm_folder(served) == _norm_folder(wanted):
        return ""
    # A headline, bullets, the paths behind More (Jeff, 2026-11-11).
    return (f"Wrong show folder in use.\n"
            f"- It switches by itself once no show runs.\n"
            f"- If it stays: stop and start LTC Player.\n"
            f"\n"
            f"More: showpc.json names the show folder {wanted}, but this engine "
            f"is serving {served or 'no folder'}: the show files listed "
            f"here, and the show that runs, come from "
            f"{served or 'nowhere'}. LTC Player restarts the engine with "
            f"the folder in showpc.json by itself once no show is running "
            f"(press Stop on the Programming screen). If this stays, set "
            f"the folder there (Show folder, Use this folder), or Stop LTC "
            f"Player and start it again.")


# ------------------------------------------------------ the PC's clock --
# Soak 2026-10-21: the show PC's clock was 2.7 s behind with the Windows
# Time service stopped. Shows start by this clock.
CLOCK_LOUD_S = 0.5
TIME_SERVICE_READ_S = 60.0
CHECKS_READ_S = 15.0
_TIME_FIX = ("Start it: press Windows+R, type services.msc, open Windows "
             "Time, set Startup type to Automatic and press Start. Then "
             "Settings, Time and language, Date and time, Sync now.")


def windows_time_service(run=None, windows=None):
    """"running", "stopped", or "" when it cannot be told (not Windows,
    no answer). From `sc query w32time`'s state number (4 running, 1
    stopped, 2 and 3 on the way), which no Windows language changes."""
    windows = appdata.WINDOWS if windows is None else windows
    if not windows:
        return ""
    if run is None:
        import subprocess
        run = subprocess.run
    try:
        r = run(["sc", "query", "w32time"], capture_output=True, text=True,
                timeout=5, creationflags=0x08000000)
    except Exception:                            # noqa: BLE001
        return ""
    m = re.search(r"STATE\s*:\s*(\d+)", str(getattr(r, "stdout", "") or ""))
    if not m:
        return ""
    return "running" if m.group(1) in ("2", "4") else "stopped"


def judge_pc_clock(offset_s, service):
    """(level, sentence) for the Morning checks: `offset_s` is the
    scheduler's last time server check (positive: this PC is behind; None
    not known), `service` windows_time_service(). "bad" (loud) when the
    clock is off by more than CLOCK_LOUD_S and the time service is
    stopped: nothing will correct it."""
    known = isinstance(offset_s, (int, float)) and \
        not isinstance(offset_s, bool) and math.isfinite(offset_s)
    size = abs(offset_s) if known else None
    way = ("behind" if known and offset_s > 0 else "ahead of")
    off = known and size > CLOCK_LOUD_S
    if service == "stopped":
        if off:
            return ("bad", f"This PC's clock is {size:.1f} s {way} the time "
                           f"server and the Windows Time service is "
                           f"STOPPED, so nothing will correct it. Shows "
                           f"start by this clock. {_TIME_FIX}")
        if known:
            return ("warn", f"The Windows Time service is stopped. The clock "
                            f"is within {size:.2f} s of the time server now, "
                            f"but it drifts without it (2.7 s behind in the "
                            f"soak of 2026-10-21). {_TIME_FIX}")
        return ("warn", f"The Windows Time service is stopped, and this PC's "
                        f"clock could not be checked against a time server. "
                        f"{_TIME_FIX}")
    if off:
        tail = (" The Windows Time service is running; Settings, Time and "
                "language, Date and time, Sync now puts it right at once."
                if service == "running" else "")
        return ("warn", f"This PC's clock is {size:.1f} s {way} the time "
                        f"server. Shows start by this clock.{tail}")
    if not known:
        return ("unknown", "This PC's clock could not be checked against a "
                           "time server" + (", though the Windows Time "
                           "service is running." if service == "running"
                           else "."))
    return ("ok", f"This PC's clock is within {size:.2f} s of the time "
                  f"server" + (", and the Windows Time service is running."
                               if service == "running" else "."))


# Each write has a temp file of its own: two threads of this process
# writing the same file never share one (review of PR #180: two saves at
# once could interleave in "<path>.<pid>.tmp").
_TMP_SEQ = itertools.count(1)


def _write_json(path, doc, private=False):
    tmp = (f"{path}.{os.getpid()}.{threading.get_ident()}."
           f"{next(_TMP_SEQ)}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        if private and os.name != "nt":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# Held by Remote.save_schedule_file from the check to the answer.
_SCHEDULE_SAVE_LOCK = threading.Lock()


# --------------------------------------------------------- the network --

# A plain IP address and nothing else: digits, hex letters, dots and
# colons. No IPv6 zone ID (the "%..." suffix ipaddress accepts with any
# characters in it), no spaces, quotes or semicolons (review of #164, B2).
PLAIN_IP = re.compile(r"[0-9A-Fa-f.:]+")


def check_show_address(text):
    """The show-network address as written, or ValueError with a sentence.
    One real address of this machine: never every interface, never
    loopback, never multicast, never a zone ID or anything but the plain
    address."""
    text = str(text or "").strip()
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        raise ValueError(f"{text!r} is not an address. Write this machine's "
                         f"address on the show Wi-Fi, like 10.20.0.5.")
    if not PLAIN_IP.fullmatch(text) or getattr(ip, "scope_id", None):
        raise ValueError(f"{text!r} is not a plain address. Write only this "
                         f"machine's address on the show Wi-Fi, like "
                         f"10.20.0.5.")
    if ip.is_unspecified:
        raise ValueError(f"{text} means every network this machine is on, "
                         f"the venue's and the internet's included. Use its "
                         f"address on the show Wi-Fi only.")
    if ip.is_loopback:
        raise ValueError(f"{text} is the machine itself; an iPad cannot "
                         f"reach it. Use the address on the show Wi-Fi.")
    if ip.is_multicast or ip.is_link_local and ip.version == 6:
        raise ValueError(f"{text} cannot be served on. Use the address on "
                         f"the show Wi-Fi.")
    return str(ip)


# Hazer presets (Jeff, 2026-11-29: "High/Med/Low presets so it jumps to
# pre-determined settings rather than being a specific number that we
# click up and down", on the phone and the rack screen). One press sets a
# hazer's Haze and Fan together. The numbers are this file's
# "hazer_presets" (percent), these when it says nothing.
HAZER_PRESET_IDS = ("low", "med", "high")
HAZER_PRESET_NAMES = {"low": "LOW", "med": "MED", "high": "HIGH"}
# Haze 30, 65 and 100 are Jeff's (2026-11-29); the Fan numbers are
# placeholders until he gives his.
HAZER_PRESETS_DEFAULT = {"low": {"haze": 30, "fan": 50},
                         "med": {"haze": 65, "fan": 75},
                         "high": {"haze": 100, "fan": 100}}


def check_hazer_presets(v, path):
    """ "hazer_presets" as it must be: low, med and high, each a Haze from
    1 to 100 and a Fan from 0 to 100, whole percent. Else ValueError."""
    if not isinstance(v, dict) or sorted(v) != sorted(HAZER_PRESET_IDS):
        raise ValueError(f"{path}: hazer_presets must have exactly low, "
                         f"med and high.")
    out = {}
    for k in HAZER_PRESET_IDS:
        d = v[k]
        if not isinstance(d, dict) or sorted(d) != ["fan", "haze"]:
            raise ValueError(f"{path}: hazer_presets {k} must have a haze "
                             f"and a fan.")
        for f, lo in (("haze", 1), ("fan", 0)):
            n = d[f]
            if isinstance(n, bool) or not isinstance(n, int) or \
                    not lo <= n <= 100:
                raise ValueError(f"{path}: hazer_presets {k} {f} must be a "
                                 f"whole number from {lo} to 100.")
        out[k] = {"haze": d["haze"], "fan": d["fan"]}
    return out


def load_settings(folder=None):
    """{"show_network_address": str or None, "flamesafe_config": str or
    None}. A missing file is all None; a broken one raises ValueError."""
    path = os.path.join(folder or settings_folder(), SETTINGS_FILE)
    # screen_arming is OFF unless the file says true (review of PR #43,
    # P0-4): arming from a screen came in from PR #41, whose own safety
    # review decides whether it is switched on.
    # purge_arming (Jeff, 2026-10-17, the Morning and Shutdown page) is ON
    # unless the file says false: a click on that page arms a machine for
    # a purge, from the Rack screen itself; from a device on the show
    # network it also needs screen_arming (MORNING.md).
    # purge_timed_max_s (Jeff, 2026-10-29, the timed purge): the longest
    # timed purge this show machine allows, 30 s unless an admin sets it in
    # this file, never more than morning.TIMED_MAX_LIMIT_S; purge_timed_s
    # the duration last started here, the page's default.
    # pump_max_s (Jeff, 2026-10-30, the fuel pump): the longest run time,
    # 10 minutes unless an admin sets it lower; never more than
    # fuelpump.MAX_LIMIT_S (600 s), read and written. The default run is
    # always 5 minutes.
    # tailscale_remote (Jeff, 2026-11-12): OFF unless the file says true.
    # On, the engine also listens on this PC's own Tailscale address.
    out = {"show_network_address": None, "flamesafe_config": None,
           "screen_arming": False, "purge_arming": True, "booth_alert": None,
           "tailscale_remote": False, "tailscale_logins": [],
           "phone_master_disarm": dict(PHONE_MASTER_DEFAULT),
           "alert_pixels": None,
           "purge_timed_max_s": TIMED_MAX_DEFAULT_S,
           "purge_timed_s": TIMED_DEFAULT_S,
           "pump_max_s": PUMP_MAX_DEFAULT_S,
           "hazer_presets": {k: dict(d) for k, d in
                             HAZER_PRESETS_DEFAULT.items()},
           "path": path}
    if not os.path.exists(path):
        return out
    try:
        with open(path, encoding="utf-8-sig") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        raise ValueError(f"{path} could not be read: {e}")
    return settings_from_doc(doc, path, out)


def settings_from_doc(doc, path, out=None):
    """load_settings's checks on a parsed document: the settings, or
    ValueError naming the file and what is wrong. save_settings runs the
    same checks on what it is about to write, before writing it."""
    if out is None:
        out = {"show_network_address": None, "flamesafe_config": None,
               "screen_arming": False, "purge_arming": True,
               "tailscale_remote": False, "tailscale_logins": [],
           "phone_master_disarm": dict(PHONE_MASTER_DEFAULT),
               "booth_alert": None, "alert_pixels": None,
               "purge_timed_max_s": TIMED_MAX_DEFAULT_S,
               "purge_timed_s": TIMED_DEFAULT_S,
               "pump_max_s": PUMP_MAX_DEFAULT_S,
               "path": path}
    out.setdefault("hazer_presets",
                   {k: dict(d) for k, d in HAZER_PRESETS_DEFAULT.items()})
    if isinstance(doc, dict) and "hazer_presets" in doc:
        out["hazer_presets"] = check_hazer_presets(doc["hazer_presets"],
                                                   path)
    if not isinstance(doc, dict):
        raise ValueError(f"{path} is not a settings object.")
    if doc.get("show_network_address"):
        out["show_network_address"] = check_show_address(
            doc["show_network_address"])
    if doc.get("flamesafe_config"):
        out["flamesafe_config"] = str(doc["flamesafe_config"])
    if "screen_arming" in doc:
        # One switch for screen and browser arming, off by default. Only
        # the JSON word true turns it on; anything else that is not false
        # is refused rather than guessed at.
        v = doc["screen_arming"]
        if v is not True and v is not False:
            raise ValueError(f"{path}: screen_arming must be true or false.")
        out["screen_arming"] = v
    if "phone_master_disarm" in doc:
        out["phone_master_disarm"] = master_switches(
            doc["phone_master_disarm"], path)
    if "tailscale_remote" in doc:
        # Only the JSON word true turns it on, as for screen_arming.
        v = doc["tailscale_remote"]
        if v is not True and v is not False:
            raise ValueError(f"{path}: tailscale_remote must be true or "
                             f"false.")
        out["tailscale_remote"] = v
    if "tailscale_logins" in doc:
        out["tailscale_logins"] = check_tailscale_logins(
            doc["tailscale_logins"], path)
    if "purge_arming" in doc:
        v = doc["purge_arming"]
        if v is not True and v is not False:
            raise ValueError(f"{path}: purge_arming must be true or false.")
        out["purge_arming"] = v
    for k, lo in (("purge_timed_max_s", TIMED_MIN_S),
                  ("purge_timed_s", TIMED_MIN_S)):
        if k not in doc:
            continue
        v = doc[k]
        if isinstance(v, bool) or not isinstance(v, int) or \
                not lo <= v <= TIMED_MAX_LIMIT_S:
            # Never unlimited, never a guess: a wrong value is refused.
            raise ValueError(f"{path}: {k} must be a whole number of "
                             f"seconds from {lo} to {TIMED_MAX_LIMIT_S}.")
        out[k] = v
    for k in ("pump_max_s",):
        if k not in doc:
            continue
        v = doc[k]
        if isinstance(v, bool) or not isinstance(v, int) or v < PUMP_MIN_S:
            # Never a guess: a value that is not a run time is refused.
            raise ValueError(f"{path}: {k} must be a whole number of "
                             f"seconds, at least {PUMP_MIN_S}; above "
                             f"{PUMP_MAX_LIMIT_S} it is read and saved as "
                             f"{PUMP_MAX_LIMIT_S} (ten minutes).")
        # Jeff (2026-10-30): never more than 10 minutes. A larger one, from
        # before this ceiling, is read as the ceiling, never refused, so
        # the settings file still loads.
        out[k] = min(v, PUMP_MAX_LIMIT_S)
    if doc.get("booth_alert") is not None:
        # Checked by boothaudio.parse_config, which owns the shape; a bad
        # block is refused here, at load, never at show time.
        from .boothaudio import parse_config
        out["booth_alert"] = parse_config(doc["booth_alert"],
                                          f"{path} booth_alert")
    if doc.get("alert_pixels") is not None:
        out["alert_pixels"] = check_alert_pixels(doc["alert_pixels"], path)
    return out


def check_alert_pixels(doc, path="ltcplay_remote.json"):
    """The floor pixels the blue alert pulse paints (player.py):
    {"start": 1, "count": 300, "order": "RGB"}, start the 1-based
    absolute channel of the first pixel. Returns (start0, count, order)
    with start0 counted from 0, or raises ValueError."""
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: alert_pixels has to be an object like "
                         f'{{"start": 1, "count": 300, "order": "RGB"}}.')
    start, count = doc.get("start"), doc.get("count")
    order = str(doc.get("order", "RGB") or "RGB").upper()
    for name, v in (("start", start), ("count", count)):
        if not isinstance(v, int) or isinstance(v, bool) or v < 1:
            raise ValueError(f"{path}: alert_pixels {name} has to be a "
                             f"whole number from 1 up.")
    if sorted(order) != ["B", "G", "R"]:
        raise ValueError(f"{path}: alert_pixels order has to be the three "
                         f"letters R, G and B in the pixels' order, like "
                         f"RGB or GRB.")
    return (start - 1, count, order)


def save_settings(folder, **changes):
    """Change some settings in ltcplay_remote.json and keep every other one
    (review of PR #90, P2-2). A file that cannot be read or parsed is
    never overwritten: ValueError naming it, nothing written. What would
    be written is checked first (settings_from_doc); a change that fails
    is ValueError and nothing is written. The old file is kept beside it
    as ltcplay_remote.json.bak, and the new one goes in whole (a temp file,
    then a replace)."""
    path = os.path.join(folder or settings_folder(), SETTINGS_FILE)
    doc = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8-sig") as fh:
                doc = json.load(fh)
        except (OSError, ValueError) as e:
            raise ValueError(f"{path} could not be read ({e}), so it was "
                             f"not changed. Fix or remove that file on the "
                             f"show machine, then try again.")
        if not isinstance(doc, dict):
            raise ValueError(f"{path} is not a settings object, so it was "
                             f"not changed. Fix or remove that file on the "
                             f"show machine, then try again.")
    doc = dict(doc)
    doc.update(changes)
    settings_from_doc(doc, path)            # ValueError: nothing written
    # The fuel pump's longest run is never written above 600 s (Jeff,
    # 2026-10-30), as it is never read above it.
    v = doc.get("pump_max_s")
    if isinstance(v, int) and not isinstance(v, bool) and \
            v > PUMP_MAX_LIMIT_S:
        doc["pump_max_s"] = PUMP_MAX_LIMIT_S
    if os.path.exists(path):
        import shutil
        shutil.copyfile(path, path + ".bak")
    _write_json(path, doc)
    return load_settings(folder)


# The private IPv4 ranges (RFC 1918): the only addresses the page offers
# to save. Never loopback, link-local (169.254), carrier or public ones; a
# show network on another range can still be typed, and is checked by
# check_show_address the same way as always.
RFC1918 = tuple(ipaddress.ip_network(n) for n in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def is_rfc1918(text):
    """True for a private IPv4 address (10/8, 172.16/12, 192.168/16)."""
    try:
        ip = ipaddress.ip_address(str(text or "").strip())
    except ValueError:
        return False
    return ip.version == 4 and any(ip in n for n in RFC1918)


def address_candidates(found=None):
    """This machine's private IPv4 addresses (RFC 1918 only), for the page
    to offer. Best effort: the stdlib has no interface list, so this asks
    the name service and the routing table, and the operator can also type
    one. `found` replaces that lookup (tests)."""
    seen = []
    for a in (_local_ipv4s() if found is None else found):
        if a not in seen and is_rfc1918(a):
            seen.append(a)
    return seen


def _local_ipv4s():
    out = []
    try:
        for fam, _t, _p, _c, sa in socket.getaddrinfo(
                socket.gethostname(), None, socket.AF_INET):
            out.append(sa[0])
    except OSError:
        pass
    try:
        k = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            k.connect(("192.0.2.1", 9))        # TEST-NET-1; nothing is sent
            out.append(k.getsockname()[0])
        finally:
            k.close()
    except OSError:
        pass
    return out


# The Windows Firewall rule the installer adds (installer.iss) and removes
# on uninstall: inbound TCP 7878, ltcplay.exe only, from this PC's own
# subnet only. The page only reads it (netsh ... show rule), never changes
# it.
FIREWALL_RULE = "LTC Player rack page"
FIREWALL_READ_S = 30.0
# Windows' own programs, started by their full path under
# %SystemRoot%\System32, never by a bare name a folder on PATH or the
# engine's own folder could answer to (security review of #164).
NETSH = ("netsh.exe",)
POWERSHELL = ("WindowsPowerShell", "v1.0", "powershell.exe")


def system_tool(*parts, root=None, exists=None):
    """The full path of a program under %SystemRoot%\\System32, or None
    when it is not there."""
    import ntpath
    root = root or os.environ.get("SystemRoot") or r"C:\Windows"
    path = ntpath.join(root, "System32", *parts)
    return path if (exists or os.path.isfile)(path) else None


def firewall_rule_state(run=None, windows=None, find=None):
    """("present" | "off" | "missing" | "unknown" | "none", sentence) for
    the Windows Firewall rule, read with netsh. Read only. Never raises.
    "none": not Windows, no rule needed."""
    windows = (os.name == "nt") if windows is None else windows
    if not windows:
        return ("none", "This is not a Windows PC, so there is no Windows "
                        "Firewall rule to check.")
    exe = (find or system_tool)(*NETSH)
    if exe is None:
        return ("unknown", "The Windows Firewall rule could not be read "
                           "(netsh.exe is not in System32).")
    try:
        import subprocess
        if run is None:
            run = subprocess.run
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # One command line as typed: netsh reads name="..." itself.
        p = run(f'"{exe}" advfirewall firewall show rule '
                f'name="{FIREWALL_RULE}" verbose',
                capture_output=True, text=True, timeout=10, **kw)
        text = (p.stdout or "") + (p.stderr or "")
    except Exception as e:                       # noqa: BLE001
        return ("unknown", f"The Windows Firewall rule could not be read "
                           f"({type(e).__name__}).")
    if p.returncode != 0:
        return ("missing", f"The Windows Firewall rule \"{FIREWALL_RULE}\" "
                           f"is missing, so other machines are blocked. Run "
                           f"the LTC Player installer again: it adds the "
                           f"rule.")
    enabled = [ln.split(":", 1)[1].strip().lower() for ln in
               text.splitlines() if ln.strip().lower().startswith(
                   "enabled:")]
    if enabled and all(v == "no" for v in enabled):
        return ("off", f"The Windows Firewall rule \"{FIREWALL_RULE}\" is "
                       f"there but switched off, so other machines are "
                       f"blocked. Run the LTC Player installer again.")
    return ("present", f"The Windows Firewall lets machines on this PC's "
                       f"own subnet in on port {FIXED_PORT} (rule "
                       f"\"{FIREWALL_RULE}\").")


# The address goes in as $env:LTC_SHOW_ADDRESS: PowerShell takes a
# variable's value as one argument and never parses it as code.
CATEGORY_ENV = "LTC_SHOW_ADDRESS"
CATEGORY_COMMAND = ("(Get-NetConnectionProfile -InterfaceIndex "
                    "(Get-NetIPAddress -IPAddress $env:LTC_SHOW_ADDRESS "
                    "-ErrorAction Stop).InterfaceIndex -ErrorAction Stop)"
                    ".NetworkCategory")


def network_category(address, run=None, windows=None, find=None):
    """(category, sentence) for the network that owns `address` on this
    PC, as Windows names it: "Public", "Private", "DomainAuthenticated",
    "unknown", or "none" (not Windows). Read only (Get-NetIPAddress and
    Get-NetConnectionProfile). Only a private IPv4 address (RFC 1918) is
    ever looked up, and it reaches PowerShell as an environment variable,
    never pasted into the command text (review of #164, B2). Never
    raises."""
    windows = (os.name == "nt") if windows is None else windows
    if not windows:
        return "none", ""
    if not is_rfc1918(address):
        return "unknown", ""
    ip = str(ipaddress.ip_address(str(address).strip()))
    exe = (find or system_tool)(*POWERSHELL)
    if exe is None:
        return "unknown", ("Which kind of network Windows calls this one "
                           "could not be read (powershell.exe is not in "
                           "System32).")
    try:
        import subprocess
        if run is None:
            run = subprocess.run
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        env = dict(os.environ)
        env[CATEGORY_ENV] = ip
        p = run([exe, "-NoProfile", "-NonInteractive", "-Command",
                 CATEGORY_COMMAND],
                capture_output=True, text=True, timeout=15, env=env, **kw)
        words = [w.strip() for w in (p.stdout or "").splitlines()
                 if w.strip()]
        cat = words[-1] if p.returncode == 0 and words else ""
    except Exception:                            # noqa: BLE001
        cat = ""
    if cat == "Public":
        return cat, ("Windows calls the network with this address Public. "
                     "The firewall rule still lets this subnet in, but if "
                     "Windows Security blocks every incoming connection on "
                     "public networks, other machines are blocked. To make "
                     "it Private: Settings, Network and internet, Wi-Fi or "
                     "Ethernet, this network, Network profile type, "
                     "Private network.")
    if cat in ("Private", "DomainAuthenticated"):
        return cat, (f"Windows calls the network with this address "
                     f"{'Domain' if cat.startswith('Domain') else cat}.")
    return "unknown", ("Which kind of network Windows calls this one "
                       "(Public or Private) could not be read.")


def page_url(address, port=FIXED_PORT):
    """The address to type on another machine, or None."""
    if not address:
        return None
    a = str(address)
    if ":" in a:
        a = f"[{a}]"
    return f"http://{a}:{port}/"


# ------------------------------------------- remote access over Tailscale --
# Jeff (2026-11-12): open the page from his own device over Tailscale,
# "similar to how an iPad would". OFF unless ltcplay_remote.json says
# "tailscale_remote": true (the Schedule tab's card on the show PC, the
# Settings row). On, the engine ALSO listens on this PC's own Tailscale
# IPv4 address (web.serve's `tailscale`), never on 0.0.0.0 and never on any
# other address, and that door answers only a peer in 100.64.0.0/10 that
# names exactly that address and port. Tailscale Serve and Funnel are
# proxies: their requests carry forwarding headers (PROXY_HEADERS) and are
# refused like any other proxy.
#
# Who gets in, and what they may do (Jeff, 2026-11-13, option A): only a
# Tailscale login on the allow list ("tailscale_logins" in
# ltcplay_remote.json, empty = nobody; an admin edits it on the show PC),
# asked of this PC's own Tailscale for every connection (tailscale_whois,
# cached briefly); a lookup that fails, or a login not on the list, is
# refused. Past that, a Tailscale device is an iPad on the show network:
# the same role matrix, the same "Arming from a screen" switch, the same
# show-PC-only settings. One difference: every press that needs a role
# (users.classify: anything but a safety press) needs a signed-in person
# from Tailscale, users set up or not (tailscale_sign_in_refusal).
# Signed out, the allowed login sees the page and may Stop, Hold,
# Acknowledge and disarm, like a signed-out iPad.
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
# Tailscale's own service address (MagicDNS): never this PC's.
TAILSCALE_SERVICE_IP = "100.100.100.100"
TAILSCALE_FIREWALL_RULE = "LTC Player Tailscale page"
# A press that needs a role, from Tailscale with nobody signed in.
TAILSCALE_SIGN_IN_WORDS = "Sign in first. Tailscale needs a sign-in."
# A Tailscale login that is not on the allow list, or cannot be told.
TAILSCALE_LOGIN_WORDS = "This Tailscale login is not allowed here."
# How long one answer of `tailscale whois`, and one read of the allow
# list, is kept: a hand edit of the list takes effect within this.
TAILSCALE_WHOIS_S = 3.0
# A tagged device (a server, not a person) is never let in, whatever the
# list says (cold review of #244, M3).
TAILSCALE_TAGGED = "tagged-devices"
# A tagged device refused is audited at most this often per address.
TAILSCALE_TAGGED_AUDIT_S = 60.0
TAILSCALE_WHOIS_TIMEOUT_S = 3.0
TAILSCALE_LOGINS_MAX = 20
# What the installer last read for the second firewall rule
# (installer.iss TailscaleOn): the LOCALAPPDATA it read and on or off, in
# %PROGRAMDATA%\LTC Player.
TAILSCALE_SETUP_FILE = "tailscale-setup.txt"
TAILSCALE_NETS_WORDS = ("100.64.0.0/10", "100.64.0.0-100.127.255.255")


def is_tailscale_address(text):
    """True for an IPv4 address in 100.64.0.0/10 (Tailscale's, which is
    also the carrier-grade NAT range), other than Tailscale's own service
    address. Never 0.0.0.0, loopback or anything else."""
    try:
        ip = ipaddress.ip_address(str(text or "").strip())
    except ValueError:
        return False
    return ip.version == 4 and ip in TAILSCALE_NET and \
        str(ip) != TAILSCALE_SERVICE_IP


def tailscale_host_ok(host_header, address, port, names=()):
    """The Tailscale door's Host check: exactly "<its address>:<port>",
    the way a browser sends it for http://100.x.y.z:7878/, or exactly one
    of this PC's own MagicDNS names (tailscale_dns_names, learned with the
    address) with the same port: "ignite-player.tail342a0a.ts.net:7878" or
    "ignite-player:7878". Nothing else: no other name, no missing port, no
    other address. The peer and its login are checked apart from this."""
    h = str(host_header or "").strip().lower()
    return h == f"{address}:{port}" or \
        h in {f"{n}:{port}" for n in names or () if n}


def tailscale_sign_in_refusal(route, body, ctx):
    """TAILSCALE_SIGN_IN_WORDS when a POST from the Tailscale surface needs
    a role (users.classify: not a safety press, not harmless) and nobody
    is signed in on that page; else "". The role matrix then asks as for
    an iPad. Fails closed: a body that cannot be classified needs a
    sign-in."""
    from . import users as users_mod
    try:
        perm = users_mod.classify(route, body)
    except Exception:                            # noqa: BLE001
        perm = "unknown"
    if perm in ("safety", None) or getattr(ctx, "user", ""):
        return ""
    return TAILSCALE_SIGN_IN_WORDS


def check_tailscale_logins(value, path="ltcplay_remote.json"):
    """The allow list as stored: a list of Tailscale login names (like
    "andy@example.com"), each one word, at most TAILSCALE_LOGINS_MAX; an
    empty list lets nobody in. ValueError with a sentence otherwise."""
    if not isinstance(value, list) or \
            len(value) > TAILSCALE_LOGINS_MAX:
        raise ValueError(f"{path}: tailscale_logins must be a list of at "
                         f"most {TAILSCALE_LOGINS_MAX} Tailscale logins.")
    out = []
    for v in value:
        if not isinstance(v, str) or not v.strip() or \
                len(v.strip()) > 254 or re.search(r"\s", v.strip()) or \
                not is_user_login(v):
            raise ValueError(f"{path}: {v!r} is not a person's Tailscale "
                             f"login (like andy@example.com).")
        if v.strip().lower() not in out:
            out.append(v.strip().lower())
    return out


def is_user_login(text):
    """True for a person's Tailscale login (name@domain, or a GitHub-style
    name@github): never "tagged-devices", a tag:, or anything without an
    @."""
    t = str(text or "").strip().lower()
    return bool(t) and "@" in t and not t.startswith("@") and \
        not t.endswith("@") and t != TAILSCALE_TAGGED and \
        not t.startswith("tag:")


def tailscale_whois(ip, run=None, cli=None):
    """{"login", "node", "tagged"} for the peer at `ip`, asked of this
    PC's own Tailscale (`tailscale whois --json <ip>`, by its full path, a
    short timeout): its login lower case, its device name, and whether it
    is a tagged device (a server, never a person). None when it cannot be
    told (Tailscale missing, not running, no answer, an answer that names
    nobody). Only an address in 100.64.0.0/10 is ever asked. Never
    raises."""
    if not is_tailscale_address(ip):
        return None
    path = tailscale_cli() if cli is None else cli
    if not path:
        return None
    try:
        import subprocess
        if run is None:
            run = subprocess.run
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = run([path, "whois", "--json", str(ipaddress.ip_address(ip))],
                capture_output=True, text=True,
                timeout=TAILSCALE_WHOIS_TIMEOUT_S, **kw)
        if p.returncode != 0:
            return None
        doc = json.loads(p.stdout or "null") or {}
        login = (doc.get("UserProfile") or {}).get("LoginName")
        node = doc.get("Node") or {}
        tags = node.get("Tags") or []
        name = str(node.get("ComputedName") or node.get("Name") or "")
    except Exception:                            # noqa: BLE001
        return None
    login = str(login or "").strip().lower()
    if not login and not tags:
        return None
    return {"login": login, "node": name[:80],
            "tagged": bool(tags) or login == TAILSCALE_TAGGED}


_DNS_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


def tailscale_dns_names(run=None, cli=None):
    """This PC's own MagicDNS names from `tailscale status --json` (full
    path, a short timeout): Self.DNSName without its trailing dot (like
    ignite-player.tail342a0a.ts.net) and Self.HostName (like
    ignite-player), lower case, each a plain DNS name (no wildcard, no
    other characters). [] when it cannot be told: the Tailscale door then
    answers to its address only (fail closed on names). Never raises."""
    me = _tailscale_self(run, cli)
    out = []
    for raw in (str((me or {}).get("DNSName") or "").rstrip("."),
                str((me or {}).get("HostName") or "")):
        n = raw.strip().lower()
        if n and len(n) <= 253 and \
                all(_DNS_LABEL.match(x) for x in n.split(".")) and \
                n not in out:
            out.append(n)
    return out


def _tailscale_self(run=None, cli=None):
    """`tailscale status --json`'s "Self", or None. Never raises."""
    path = tailscale_cli() if cli is None else cli
    if not path:
        return None
    try:
        import subprocess
        if run is None:
            run = subprocess.run
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = run([path, "status", "--json"], capture_output=True, text=True,
                timeout=TAILSCALE_WHOIS_TIMEOUT_S, **kw)
        if p.returncode != 0:
            return None
        me = (json.loads(p.stdout or "null") or {}).get("Self")
        return me if isinstance(me, dict) else None
    except Exception:                            # noqa: BLE001
        return None


def tailscale_routes(run=None, cli=None):
    """True when `tailscale status --json` says this PC offers subnet
    routes or is an exit node (the card warns: tailnet devices could reach
    the show LAN, and the flame controllers, past the engine), False when
    it says neither, None when it cannot be told. Read only, by its full
    path, a short timeout. Never raises."""
    path = tailscale_cli() if cli is None else cli
    if not path:
        return None
    try:
        import subprocess
        if run is None:
            run = subprocess.run
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = run([path, "status", "--json"], capture_output=True, text=True,
                timeout=TAILSCALE_WHOIS_TIMEOUT_S, **kw)
        if p.returncode != 0:
            return None
        me = (json.loads(p.stdout or "null") or {}).get("Self") or {}
    except Exception:                            # noqa: BLE001
        return None
    own = set(me.get("TailscaleIPs") or [])
    extra = [a for a in (me.get("AllowedIPs") or [])
             if str(a).split("/")[0] not in own]
    return bool(me.get("ExitNodeOption") or me.get("PrimaryRoutes") or
                extra)


# Where Tailscale's command line program is, by where its installer puts
# it. Started by its full path, never a bare name a folder on PATH could
# answer to.
TAILSCALE_CLI_WINDOWS = ("Tailscale", "tailscale.exe")
TAILSCALE_CLI_MAC = ("/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                     "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale",
                     "/usr/bin/tailscale")
TAILSCALE_READ_S = 30.0
# The Tailscale card's fixed lines (tailscale_view). A problem line says
# what to do; an info line only says how it works.
TAILSCALE_NO_LISTEN = "Nothing listens for Tailscale now."
TAILSCALE_RESTART_WHEN = "Restart between shows, every flame disarmed."
TAILSCALE_ROUTES_HEAD = "Security: this PC shares routes"
TAILSCALE_ROUTES_FIX = "Security: turn off subnet routes and exit node."
TAILSCALE_ROUTES_HOW = (
    "Security problem: this PC offers subnet routes or an exit node over "
    "Tailscale, so a device on your Tailscale network could reach the show "
    "network, and the flame controllers on it, without going through LTC "
    "Player. To turn it off: in the Tailscale admin console open Machines, "
    "choose the show PC, then Edit route settings, and untick every subnet "
    "route and Exit node. Or on this PC run: tailscale set "
    "--advertise-routes= --advertise-exit-node=false")


def tailscale_cli(windows=None, exists=None):
    """The full path of Tailscale's command line program, or None."""
    windows = (os.name == "nt") if windows is None else windows
    exists = exists or os.path.isfile
    if windows:
        import ntpath
        for root in (os.environ.get("ProgramFiles"),
                     os.environ.get("ProgramW6432"), r"C:\Program Files"):
            if root:
                path = ntpath.join(root, *TAILSCALE_CLI_WINDOWS)
                if exists(path):
                    return path
        return None
    for path in TAILSCALE_CLI_MAC:
        if exists(path):
            return path
    return None


def _tailscale_route_ipv4():
    """The address this PC sends from towards Tailscale's own service
    address: its Tailscale address while Tailscale is up. Nothing is
    sent (a UDP socket's connect only picks the route). "" on any
    error."""
    try:
        k = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            k.connect((TAILSCALE_SERVICE_IP, 9))
            return k.getsockname()[0]
        finally:
            k.close()
    except OSError:
        return ""


def find_tailscale(run=None, cli=None, found=None):
    """{"state", "address", "head", "bullets"} for this PC's Tailscale
    address. state: "found" (address is this PC's own Tailscale IPv4),
    "not_installed", "not_running" or "not_here" (Tailscale names an
    address this PC does not have). Both have to agree: Tailscale's own
    program says which address is Tailscale's (`tailscale ip -4`), and
    this PC's own address list (the name service and the route towards
    Tailscale) says the PC has it. A carrier's 100.64 address that is not
    Tailscale's is never taken. `run`, `cli` and `found` replace the
    program, its path and the address list (tests). Never raises."""
    path = tailscale_cli() if cli is None else cli
    if not path:
        return {"state": "not_installed", "address": None,
                "head": "Tailscale is not installed",
                "bullets": ["Install Tailscale on this PC first.",
                            TAILSCALE_NO_LISTEN]}
    try:
        import subprocess
        if run is None:
            run = subprocess.run
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = run([path, "ip", "-4"], capture_output=True, text=True,
                timeout=10, **kw)
        words = [w.strip() for w in (p.stdout or "").split()
                 if w.strip()] if p.returncode == 0 else []
    except Exception:                            # noqa: BLE001
        words = []
    ts = [w for w in words if is_tailscale_address(w)]
    if not ts:
        return {"state": "not_running", "address": None,
                "head": "Tailscale is not running",
                "bullets": ["Start Tailscale and sign in.",
                            TAILSCALE_NO_LISTEN]}
    mine = list(found) if found is not None else \
        _local_ipv4s() + [_tailscale_route_ipv4()]
    for a in ts:
        if a in mine:
            return {"state": "found", "address": a,
                    "names": tailscale_dns_names(run=run, cli=path),
                    "head": "Tailscale is running",
                    "bullets": [f"This PC's Tailscale address is {a}."]}
    return {"state": "not_here", "address": None,
            "head": "Tailscale address not found",
            "bullets": ["Tailscale named an address this PC lacks.",
                        "Restart Tailscale, then restart the engine."]}


def tailscale_firewall_state(run=None, windows=None, find=None):
    """("present" | "off" | "wide" | "missing" | "unknown" | "none", words)
    for the second firewall rule, TAILSCALE_FIREWALL_RULE, read with
    netsh like firewall_rule_state. "wide": the rule is there but not
    limited to 100.64.0.0/10. Read only. Never raises."""
    windows = (os.name == "nt") if windows is None else windows
    if not windows:
        return ("none", "Not Windows: no firewall rule needed.")
    exe = (find or system_tool)(*NETSH)
    if exe is None:
        return ("unknown", "The firewall rule could not be read.")
    try:
        import subprocess
        if run is None:
            run = subprocess.run
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # One command line as typed, the full path first, as above.
        cmd = (f'"{exe}" advfirewall firewall show rule '
               f'name="{TAILSCALE_FIREWALL_RULE}" verbose')
        p = run(cmd, capture_output=True, text=True, timeout=10, **kw)
        text = (p.stdout or "") + (p.stderr or "")
    except Exception:                            # noqa: BLE001
        return ("unknown", "The firewall rule could not be read.")
    if p.returncode:
        return ("missing", "Firewall rule missing. Use the installer again.")
    low = [ln.strip().lower() for ln in text.splitlines()]
    enabled = [ln.split(":", 1)[1].strip() for ln in low
               if ln.startswith("enabled:")]
    if enabled and all(v == "no" for v in enabled):
        return ("off", "Firewall rule is off. Use the installer again.")
    remote = [ln.split(":", 1)[1].strip() for ln in low
              if ln.startswith("remoteip:")]
    if not remote or any(r not in TAILSCALE_NETS_WORDS for r in remote):
        return ("wide", "Firewall rule too wide. Use the installer again.")
    return ("present", "Firewall rule lets Tailscale in.")


def looks_proxied(headers):
    """The first forwarding header on the request, or ""."""
    for h in PROXY_HEADERS:
        if headers.get(h) is not None:
            return h
    return ""


def host_ok(host_header, client_is_loopback, bind, port):
    """True when the Host header names this server the way the client
    reached it. Stops a web page elsewhere from steering a browser at the
    engine under another name (DNS rebinding)."""
    if not host_header:
        return client_is_loopback          # curl and the launcher's checks
    h = host_header.strip().lower()
    if h.startswith("["):
        name = h[:h.find("]") + 1] if "]" in h else h
        rest = h[len(name):]
    else:
        name, _, rest = h.partition(":")
        rest = ":" + rest if rest else ""
    if rest and rest != f":{port}":
        return False
    if client_is_loopback:
        return name in LOOPBACK_NAMES
    want = bind.lower()
    return name == want or name == f"[{want}]"


def _open_in_file_manager(path):
    """The folder in Explorer (Windows) or the Finder (Mac). On Windows the
    new Explorer window is then brought to the front: opened by the engine
    (a background process) it has no right to the foreground and appeared
    BEHIND the rack screen, so Jeff saw nothing (2026-10-19)."""
    import subprocess
    import sys
    if os.name == "nt":
        import threading
        before = _explorer_windows()
        os.startfile(path)                       # noqa: S606
        threading.Thread(target=_explorer_to_front, args=(path, before),
                         daemon=True, name="ltcplay-explorer-front").start()
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open",
                          path], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)


EXPLORER_CLASSES = ("CabinetWClass", "ExploreWClass")
EXPLORER_FRONT_WAIT_S = 4.0


def pick_explorer_window(path, before, now, reuse=False):
    """The window handle of the Explorer window just opened for `path`, from
    the top-level windows `before` and `now` as [(hwnd, class, title)]: a
    new Explorer window whose title is the folder's name or its full path
    (Explorer shows one or the other), else the one new Explorer window.
    None while there is none yet, or two new ones and neither is titled
    for this folder (nothing else's window is ever pulled forward). With
    `reuse` (the wait is over and nothing new came), an Explorer window
    that was already open on this folder: Explorer reuses it instead of
    opening a second one, and it is still behind the rack screen."""
    seen = {w[0] for w in before}
    new = [w for w in now if w[0] not in seen and w[1] in EXPLORER_CLASSES]
    full = os.path.normpath(path).rstrip("\\/").lower()
    name = full.replace("\\", "/").rsplit("/", 1)[-1] or full
    titled = [w for w in new if (w[2] or "").strip().lower() in (name, full)]
    if titled:
        return titled[0][0]
    if len(new) == 1:
        return new[0][0]
    if reuse and not new:
        again = [w for w in now if w[1] in EXPLORER_CLASSES and
                 (w[2] or "").strip().lower() in (name, full)]
        if again:
            return again[0][0]
    return None


def _explorer_windows():
    """Every visible top-level window as (hwnd, class, title). Windows
    only; [] anywhere else or on any error."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        out = []
        proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                   wintypes.LPARAM)

        def each(hwnd, _lp):
            if u.IsWindowVisible(hwnd):
                cls = ctypes.create_unicode_buffer(64)
                u.GetClassNameW(hwnd, cls, 64)
                title = ctypes.create_unicode_buffer(512)
                u.GetWindowTextW(hwnd, title, 512)
                out.append((int(hwnd), cls.value, title.value))
            return True
        u.EnumWindows(proto(each), 0)
        return out
    except Exception:                            # noqa: BLE001
        return []


def _explorer_to_front(path, before, wait_s=EXPLORER_FRONT_WAIT_S):
    """Wait for the Explorer window opened for `path` (up to wait_s) and
    put it in front, restored if it was minimized. Best effort: a window
    that cannot be found or moved is left to the taskbar, which the page
    says. Windows only."""
    if os.name != "nt":
        return False
    import time as _t
    deadline = _t.monotonic() + wait_s
    hwnd = None
    while hwnd is None and _t.monotonic() < deadline:
        hwnd = pick_explorer_window(path, before, _explorer_windows())
        if hwnd is None:
            _t.sleep(0.1)
    if hwnd is None:
        hwnd = pick_explorer_window(path, before, _explorer_windows(),
                                    reuse=True)
    if hwnd is None:
        return False
    try:
        import ctypes
        u = ctypes.windll.user32
        SW_RESTORE, VK_MENU, KEYEVENTF_KEYUP = 9, 0x12, 0x0002
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, SW_RESTORE)
        # A background process may not take the foreground; a tap of the
        # Alt key releases Windows' foreground lock for the next call, the
        # usual way round it. SwitchToThisWindow is the belt behind that.
        u.keybd_event(VK_MENU, 0, 0, 0)
        u.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        u.SetForegroundWindow(hwnd)
        u.SwitchToThisWindow(hwnd, True)
        u.BringWindowToTop(hwnd)
        return True
    except Exception:                            # noqa: BLE001
        return False


# ------------------------------------------------ flamesafe's status --

def load_flamesafe_status_link(path):
    """(ip, mirror_port, key, group names) from a flamesafe config, read as
    plain JSON (ltcplay never imports flamesafe). ValueError when it has no
    status_mirror_port: the deck holds status_port."""
    with open(path, encoding="utf-8-sig") as fh:
        doc = json.load(fh)
    link = doc.get("link") or {}
    if "status_mirror_port" not in link:
        raise ValueError(f"{path} has no link.status_mirror_port, so "
                         f"flamesafe sends this engine no copy of its "
                         f"status. Add one (a free loopback port, like "
                         f"5574) to show the flame lamps on the page.")
    names = [str(g.get("name")) for g in (doc.get("groups") or [])]
    return (link.get("status_ip", "127.0.0.1"),
            int(link["status_mirror_port"]), str(link["key"]), names)


def decode_status(data, key):
    """A flamesafe status frame, or None unless it is keyed with ours."""
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(obj, dict) or obj.get("t") != "status":
        return None
    if not hmac.compare_digest(str(obj.get("k", "")), key):
        return None
    return obj


def _list(v):
    """`v` if it is a list, else an empty one (a status field from an older
    flamesafe that does not send it)."""
    return v if isinstance(v, list) else []


def _ints(v):
    """A status list of whole numbers, or None when it is not one (a field
    from an older flamesafe that does not send it, or a bad one)."""
    if not isinstance(v, list) or any(
            isinstance(x, bool) or not isinstance(x, int) for x in v):
        return None
    return list(v)


def _arm(v):
    """A status arm value: a whole number 1..255, else None."""
    if isinstance(v, bool) or not isinstance(v, int) or not 0 < v < 256:
        return None
    return v


class FlameStatus:
    """flamesafe's status frames, read for display only. CONTRACT.md:
    there is no path from a status frame to flame output, and nothing read
    here is ever sent anywhere."""

    def __init__(self, ip, port, key, names=(), clock=time.monotonic):
        self.ip, self.port, self.key = ip, port, key
        self.offs = 0     # groups seen going from armed to not
        self.names = list(names)
        self.clock = clock
        self.last = None
        self.last_at = None
        self._sock = None
        self._stop = threading.Event()

    @classmethod
    def from_config(cls, path, clock=time.monotonic):
        ip, port, key, names = load_flamesafe_status_link(path)
        return cls(ip, port, key, names, clock=clock)

    def start(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind((self.ip, self.port))
        s.settimeout(0.2)
        self._sock = s
        threading.Thread(target=self._loop, daemon=True,
                         name="ltcplay-flame-status").start()
        return self

    def _loop(self):
        while not self._stop.is_set():
            try:
                data, _a = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    return
                time.sleep(0.2)
                continue
            self.note(data)

    def note(self, data):
        obj = decode_status(data, self.key)
        if obj is not None:
            # A group flamesafe reported armed and now does not: counted
            # (never sent anywhere), so a disarm on the Stream Deck's own
            # key, which this engine is not told of, is still a cut to
            # the confirmed purge (Remote.purge_cut_mark).
            try:
                was = [str(g.get("armed", "")) == "armed"
                       for g in (self.last or {}).get("groups") or []]
                now = [str(g.get("armed", "")) == "armed"
                       for g in obj.get("groups") or []]
                self.offs += sum(1 for i, w in enumerate(was)
                                 if w and not (i < len(now) and now[i]))
            except Exception:                    # noqa: BLE001
                self.offs += 1
            self.last, self.last_at = obj, self.clock()

    def stop(self):
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass

    def view(self):
        age = (None if self.last_at is None
               else self.clock() - self.last_at)
        stale = age is None or age > FLAME_STALE_S
        groups = []
        last = self.last or {}
        for g in last.get("groups") or []:
            groups.append({"name": str(g.get("name", "")),
                           "armed": str(g.get("armed", "")),
                           "wanted": bool(g.get("wanted")),
                           "reason": str(g.get("reason", "")),
                           "dwell_s": g.get("dwell_s", 0),
                           "locked_fire": list(g.get("locked_fire") or []),
                           # flamesafe multi-safety (2026-10-26): one entry
                           # per safety slot; the card shows the count line
                           # only for a group with more than one.
                           "safeties_up": [bool(x) for x in
                                           _list(g.get("safeties_up"))],
                           "safeties_locked": [bool(x) for x in
                                               _list(g.get(
                                                   "safeties_locked"))],
                           # The value this group arms at (2026-10-26, a
                           # safety_profile may give it its own); None from
                           # an older flamesafe that does not send it.
                           "arm_value": _arm(g.get("arm_value")),
                           # Aim slots (2026-10-28): flamesafe's own list,
                           # None from an older flamesafe that does not
                           # send it; with the fire slots and what was asked
                           # and sent on them, for the card's aim line.
                           "aim_slots": _ints(g.get("aim_slots")),
                           "fire_slots": _ints(g.get("fire_slots")) or [],
                           # The safety slots (None from an older
                           # flamesafe): the group's arm value is put on
                           # them whenever it is armed (round-10 review).
                           "safety_slots": _ints(g.get("safety_slots")),
                           "commanded_fire": _ints(
                               g.get("commanded_fire")),
                           "sent_fire": _ints(g.get("sent_fire"))})
        if not groups:
            groups = [{"name": n, "armed": "unknown", "wanted": False,
                       "reason": "", "dwell_s": 0} for n in self.names]
        if stale:
            # Never show a lamp from an old frame as if it were now.
            for g in groups:
                g["armed"] = "unknown"
        lk = last.get("lockout") if isinstance(last.get("lockout"), dict) \
            else None
        return {"connected": True, "stale": stale,
                "age_ms": None if age is None else int(age * 1000),
                "fault": str(last.get("fault", "")) if not stale else "",
                # flamesafe's own top-level `confirmed` (CONTRACT.md: false
                # until Andy confirms the config's numbers). The rack
                # screen's Info popup says it; the Stream Deck's keys no
                # longer carry a mark for it (2026-10-19). None while no
                # fresh frame says either way.
                "confirmed": (bool(last.get("confirmed", True))
                              if self.last is not None and not stale
                              else None),
                "groups": groups,
                # The hazers as flamesafe reports them (2026-10-29), None
                # while stale or from an older flamesafe.
                # Each entry's kind (2026-10-30): "hazer", or "switch" for
                # the fuel pump with its on value; an entry from a
                # flamesafe that says no kind is a hazer.
                "passthrough": ([
                    {"name": str(p.get("name", "")),
                     "kind": str(p.get("kind") or "hazer"),
                     "on": (p.get("on") if isinstance(p.get("on"), int)
                            and not isinstance(p.get("on"), bool)
                            else None),
                     # None when it is missing or not a list of whole
                     # numbers: the charge record then does not take the
                     # entry for "nothing on 55 to 59" (round-10 delta
                     # review 1).
                     "slots": _ints(p.get("slots")),
                     "asked": bool(p.get("asked")),
                     "enabled": bool(p.get("enabled")),
                     "passing": bool(p.get("passing")),
                     "why": str(p.get("why", ""))}
                    for p in last["passthrough"] if isinstance(p, dict)]
                    + [{"name": "", "kind": "malformed", "on": None,
                        "slots": None, "asked": False, "enabled": False,
                        "passing": False, "why": "not an entry"}
                       for p in last["passthrough"]
                       if not isinstance(p, dict)]
                    if isinstance(last.get("passthrough"), list)
                    and not stale else None),
                # What flamesafe says it is holding at zero (the lockout
                # file as it read it), for the page to compare with its own.
                "lockout": ({"slots": [int(s) for s in lk.get("slots") or []
                                       if isinstance(s, int)],
                             "state": str(lk.get("state", ""))}
                            if lk is not None and not stale else None)}


def _preroll_hold_s():
    from .preroll import CONTINUE_HOLD_S
    return CONTINUE_HOLD_S


# ------------------------------------------------------- the remote --

def cookie_token(header):
    """The users.COOKIE value from a Cookie header, or ""."""
    for part in str(header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == "ltcplay_user" and re.match(r"^[A-Za-z0-9_-]{16,64}$", v):
            return v
    return ""


class Ctx:
    """Where a request came from: the machine itself, or a device on the
    show network, and who is signed in on that page, if anyone (users.py;
    nobody has to be). `session` is users.Users.session()'s dict."""

    def __init__(self, local, ip, session=None, token="", window="",
                 tailscale=False, login=""):
        self.local = local
        self.ip = ip
        self.session = session
        self.token = token
        self.window = window
        # Came in over Tailscale (web.py: the Tailscale door, or a peer in
        # 100.64.0.0/10 on any door but loopback). Never the machine
        # itself, whatever else is said. `login`: the Tailscale login this
        # PC's own Tailscale named for the peer (on the allow list).
        self.tailscale = bool(tailscale) and not local
        self.login = str(login or "") if self.tailscale else ""

    @property
    def user(self):
        """The signed-in name, or "" for nobody."""
        return (self.session or {}).get("name") or ""

    @property
    def source(self):
        """The audit log's source: the device, and the page's window id.
        From Tailscale exactly "Tailscale at <address> (<login>)"."""
        if self.tailscale:
            return self.device
        return f"{self.device} {self.window}".strip()

    @property
    def screen(self):
        """The screen-list name the scheduler checks. A Tailscale device
        is the show network's screen kind, "iPad" (Jeff, 2026-11-13: it
        follows the iPad's settings)."""
        return "Rack screen" if self.local else "iPad"

    @property
    def device(self):
        """What the journal calls it: the surface, never a person."""
        if self.tailscale:
            return f"Tailscale at {self.ip} ({self.login or 'unknown'})"
        return "Rack screen" if self.local else f"iPad at {self.ip}"


def countdown_view(sched, show, cue_now):
    """What the page's countdown shows (Jeff, 2026-10-07). During a show,
    running or held, the time left in THAT show: its length minus where
    the engine's own show clock is in it (session.snapshot()'s "now", so a
    Hold, which freezes the clock, freezes this too), and the show's length
    (Jeff, 2026-11-14: the page shows time elapsed too, as the length less
    the time left, so the two always add up). A show whose length
    is not known shows no countdown at all, never a guess. Between shows,
    the countdown to the next one, as before. None means show nothing.
    Display only: nothing here starts or stops anything."""
    sched = sched or {}
    if sched.get("attached"):
        live = sched.get("state") in ("SHOW", "PAUSED")
        held = sched.get("state") == "PAUSED"
    else:
        live = bool((show or {}).get("running")) and cue_now is not None
        held = False
    if live:
        now = cue_now if isinstance(cue_now, dict) else {}
        dur, el = now.get("duration"), now.get("elapsed")
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool)
                   and math.isfinite(x) for x in (dur, el)) or dur <= 0:
            return None
        return {"kind": "left", "label": "Left in this show",
                "s": round(max(0.0, dur - max(0.0, el)), 1),
                "length": round(dur, 1),
                "running": not held}
    nx = sched.get("next") if sched.get("attached") else None
    if isinstance(nx, dict):
        # The exact figure when the engine gives one: the page counts down
        # from it on its own clock. Whole seconds, rounded down, aged by
        # the page, made the last digit flicker (soak 2026-10-21).
        for key in ("in_s_exact", "in_s"):
            v = nx.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool) \
                    and math.isfinite(v):
                return {"kind": "next", "label": "Next show", "s": v,
                        "running": True}
    return None


# The deck's worst USB key image write (deck-input's usb_ms) at or past
# which the rack screen's Deck chip turns amber: the same 1 s the deck's own
# journal line uses (streamdeck.USB_SLOW_S; selftest pins the two together).
DECK_USB_SLOW_MS = 1000


def deck_usb_ms(query):
    """usb_ms from a deck-input query string, as an int from 0 to 10
    minutes, or None when absent or not a number. Never raises."""
    import urllib.parse
    try:
        vals = urllib.parse.parse_qs(query or "").get("usb_ms") or []
        ms = int(vals[-1])
    except (ValueError, TypeError, IndexError):
        return None
    if ms < 0:
        return None
    return min(ms, 600000)


def deck_nokey(query):
    """The flamesafe group indices a deck-input query says have no key on
    the Stream Deck (`nokey=4,5`; review of #126, P1), for the Rack
    screen's flame card. Display only. Never raises."""
    import urllib.parse
    out = set()
    try:
        vals = urllib.parse.parse_qs(query or "").get("nokey") or []
        for part in ",".join(vals).split(",")[:DECK_REFUSED_MAX]:
            if part.isdigit():
                out.add(int(part))
    except (ValueError, TypeError):
        return set()
    return out


def deck_layout_default(query):
    """True when a deck-input query says `layout=default`: the Stream Deck
    could not use ltcplay_deck.json and keys the default layout (review of
    PR #120, P2-1), for the Deck chip. Display only. Never raises."""
    import urllib.parse
    try:
        vals = urllib.parse.parse_qs(query or "").get("layout") or []
    except (ValueError, TypeError):
        return False
    return bool(vals) and vals[-1] == "default"


def deck_usb_fail(query):
    """usb_fail from a deck-input query string: key image writes the deck
    did not take in the last minute (review of PR #83, P2-2), as an int
    from 0 to 100000, 0 when absent or not a number. Never raises."""
    import urllib.parse
    try:
        vals = urllib.parse.parse_qs(query or "").get("usb_fail") or []
        n = int(vals[-1])
    except (ValueError, TypeError, IndexError):
        return 0
    return max(0, min(n, 100000))


# The Deck chip's live truth (Jeff, 2026-10-26, the Pico: the chip said
# ok with the Stream Deck unplugged and its FAULT acknowledged, because the
# deck PROGRAM keeps reading this engine while the hardware is away). Green
# only while all three hold, each read off the deck's latest deck-input
# read: the program was heard within PLAIN_DECK_FRESH_S, it says the USB
# deck is present (hw=1), and its last arm frame went out within
# DECK_ARM_FRESH_MS (arm_ms), flamesafe's own arm_stale_ms. Display only:
# nothing that arms, disarms or stops reads these.
DECK_ARM_FRESH_MS = 500


def deck_hw(query):
    """hw from a deck-input query string: True when the Stream Deck program
    says its USB deck is present (hw=1), False when it says it is not
    (hw=0), None when it says nothing (an older deck program) or anything
    else. Never raises."""
    import urllib.parse
    try:
        vals = urllib.parse.parse_qs(query or "").get("hw") or []
        v = vals[-1]
    except (ValueError, TypeError, IndexError):
        return None
    return True if v == "1" else False if v == "0" else None


def deck_arm_ms(query):
    """arm_ms from a deck-input query string: how long before the read the
    deck's last arm frame went out, as an int from 0 to 10 minutes, or None
    when absent or not a number. Never raises."""
    import urllib.parse
    try:
        vals = urllib.parse.parse_qs(query or "").get("arm_ms") or []
        ms = int(vals[-1])
    except (ValueError, TypeError, IndexError):
        return None
    if ms < 0:
        return None
    return min(ms, 600000)


def deck_refused(query):
    """[(hold id, code)] from a deck-input query's `refused`, "7.refractory"
    entries joined by commas (streamdeck.ScreenKeys), only codes
    DECK_REFUSALS knows, at most DECK_REFUSED_MAX. Never raises."""
    import urllib.parse
    out = []
    try:
        vals = urllib.parse.parse_qs(query or "").get("refused") or []
        for part in ",".join(vals).split(",")[:DECK_REFUSED_MAX]:
            hid, _, code = part.partition(".")
            if code in DECK_REFUSALS and hid.isdigit():
                out.append((int(hid), code))
    except (ValueError, TypeError):
        return []
    return out


# A deck's rearm and prefused words are shown only while its reads keep
# coming (it reads 20 times a second); older than this, nothing is said.
DECK_REARM_FRESH_S = 1.0
DECK_REARM_MAX_MS = 60000


def deck_rearm(query):
    """({group: ms left in the Stream Deck's re-arm refractory window},
    {group: purge refusal code}) from a deck-input query's `rearm`
    ("0.1500,2.300") and `prefused` ("1.refractory"); codes DECK_REFUSALS
    knows only. Display only: the page's "Re-arm in 1.5 s" (Jeff,
    2026-10-26). Never raises."""
    import urllib.parse
    left, pref = {}, {}
    try:
        q = urllib.parse.parse_qs(query or "")
        for part in ",".join(q.get("rearm") or []).split(",")[:DECK_REFUSED_MAX]:
            gi, _, ms = part.partition(".")
            if gi.isdigit() and ms.isdigit():
                left[int(gi)] = min(int(ms), DECK_REARM_MAX_MS)
        for part in ",".join(q.get("prefused") or []).split(",")[:DECK_REFUSED_MAX]:
            gi, _, code = part.partition(".")
            if gi.isdigit() and code in DECK_REFUSALS:
                pref[int(gi)] = code
    except (ValueError, TypeError):
        return {}, {}
    return left, pref


def deck_taken(query):
    """[hold id] from a deck-input query's `taken`: screen holds the Stream
    Deck itself armed a group from (streamdeck.ScreenKeys.note_taken), at
    most DECK_REFUSED_MAX. Never raises."""
    import urllib.parse
    try:
        vals = urllib.parse.parse_qs(query or "").get("taken") or []
        return [int(h) for h in ",".join(vals).split(",")[:DECK_REFUSED_MAX]
                if h.isdigit()]
    except (ValueError, TypeError):
        return []


def sent_words(sent):
    """What an announcement actually sent, in plain words: the route, the
    output and its audio system, the channels, the seconds and the peak
    level (Jeff's field report, 2026-10-28)."""
    if not isinstance(sent, dict):
        return "no details"
    where = ("through the show audio on " if sent.get("route") ==
             "show audio" else "on its own output ") + \
        str(sent.get("device") or "?")
    if sent.get("hostapi"):
        where += f" ({sent['hostapi']})"
    peak = sent.get("peak_dbfs")
    return (f"{where}, {sent.get('channels')} channel(s), "
            f"{float(sent.get('length_s') or 0):.1f} s, peak "
            f"{'silence' if peak is None else f'{peak:.1f} dBFS'}")


class Remote:
    """The routes under /api/remote/. `control` is web.Control, `schedule`
    the scheduler service (or None), `flame_status` a FlameStatus (or
    None), `flame_disarm` a callable(reason) returning something with .ok
    and .sentence (the show's flames_disarm_all), or None to take it from
    the scheduler's conductor when one is attached."""

    def __init__(self, control, schedule=None, folder=None,
                 flame_status=None, flame_disarm=None,
                 clock=time.monotonic, wall=time.time, log=print):
        self.control = control
        self.schedule = schedule
        self.folder = folder or (schedule.state_dir if schedule is not None
                                 else settings_folder())
        self.flame_status = flame_status
        self._flame_disarm = flame_disarm
        self.flame_cues = None       # fire_ice.FlameCues, set by web.serve
        # The rig check before each show (preroll.PreRoll), set by
        # web.serve with the scheduler's; None without one.
        self.preroll = None
        # () -> why a hold to arm a flame group is for nothing in a show
        # whose flames were left off, or "" (fire_ice.ShowRunner.
        # arm_refusal), set by web.serve; None without Fire & Ice.
        self.flames_off_refusal = None
        # Where this engine really listens, set by web.serve:
        # {"addresses": [...], "port": int, "why": sentence or ""}. None
        # (a Remote built without serve) reads "not known".
        self.listen = None
        # configwatch.ConfigWatch, set by web.serve for `ltc serve`: the
        # settings files changed on disk since this engine (or the deck,
        # flamesafe, the supervisor) read them. Display only.
        self.config_watch = None
        # Aim slots (2026-10-28): (this engine's aim slots, the flamesafe
        # config it read them from), set by web.serve once the flame link
        # is built; None without one. aim_view compares them with
        # flamesafe's own and raises a display only "aim" alert while
        # they differ.
        self.flame_aim = None
        self._aim_said = None        # the mismatch sentence last raised
        self._aim_alert_id = None    # ...and its alert's id
        # Flame frame timing (2026-10-29): () -> the FlameLink or None, set
        # by web.serve; the late frames last raised as the display only
        # "timing" alert (_frame_timing_work).
        self.flame_link_get = None
        self._timing_said = 0
        self._timing_alert_id = None  # the "timing" alert raised here
        # Flame groups flamesafe disarmed by itself (_self_disarm_work):
        # each group's (armed, wanted) at the last look, and the alert
        # raised for the groups it took down: (alert id, their names).
        self._flames_seen = None
        self._self_disarm = None
        self._timing_keep = False     # ...had a gap over TIMING_CLICK_MS
        self._timing_link = None      # ...from this link's counts
        self._timing_last_t = None    # the newest late frame handled
        self._timing_alert_link = None  # the link the alert was raised on
        self._aim_lock = threading.Lock()
        # beyondwatch.BeyondWatch, set by web.serve with BEYOND configured:
        # the Lasers lamp never says lit while BEYOND is not running.
        self.beyond_watch = None
        # Open BEYOND on the Startup page (windowfront.py, Jeff,
        # 2026-10-26): BEYOND's OSC host from the settings, set by
        # web.serve (None: not set, BEYOND is looked for on this PC), and
        # the call that brings its window forward (a fake in the selftest).
        self.beyond_host = None
        self.open_beyond_fn = None
        # MadMapper's video output (showwindows.OutputLook), or None with
        # the reason it is not checked (web._attach_mm_output).
        self.mm_output = None
        self.mm_output_why = ""
        # madmapperwatch.MadMapperWatch, set by web.serve with MadMapper
        # configured, and its heartbeat Watchdog and HeartbeatConfig: the
        # Video lamp says whether MadMapper is running before a show plays.
        self.madmapper_watch = None
        self.madmapper_heartbeat = None
        self.madmapper_heartbeat_cfg = None
        # madmapperwatch.FollowCheck, made on the first _follow_work, and
        # the id of the "follow" alert it raised (Jeff's field report,
        # 2026-10-28: MadMapper not following the show's timecode).
        self._follow = None
        self._follow_alert_id = None
        self.morning = None          # morning.Morning, set by web.serve
        self.fuel = None             # fuel.FuelTracker, set by web.serve
        self.haze = None             # fuelhaze.HazeTracker, set by web.serve
        self.fireball = None         # fireball.FireballPanel, web.serve
        # fireball_charge.ChargeTracker, web.serve (display only here)
        self.fireball_charge = None
        # fireball_cues.FireballCues, web.serve (display only here)
        self.fireball_cues = None
        # fireball_practice.Practice, web.serve
        self.fireball_practice = None
        self.cleaning = None         # cleaning.CleaningPanel, web.serve
        # confirmarm.ConfirmArm, built on the first Arm tap (confirm_arming).
        # A test sets confirm_arm_threaded False and ticks it itself.
        self.confirm_arm = None
        self.confirm_arm_threaded = True
        self._confirm_arm_lock = threading.Lock()
        self._master_mode = None     # (clock, mode): read once a second
        self._master_lock = threading.RLock()
        self._master_last = None     # the last mode read, whatever its age
        # Arms delayed in flight (ARM_AFTER_CUT): when each kind last went
        # off (clock, wall), and what was armed when last looked at.
        self._risk_cuts = {}
        self._risk_prev = {}
        self._risk_lock = threading.Lock()
        # confirmpurge.ConfirmPurge, built on the first Purge tap.
        self.confirm_purge = None
        self.confirm_purge_threaded = True
        # hazers.Hazers, set by web.serve (Fire & Ice with a flame link),
        # and the "hazers" mismatch alert's sentence and id.
        self.hazers = None
        # houselights.HouseLights, set by web.serve for Fire & Ice.
        self.house = None
        self._hz_said = None
        self._hz_alert_id = None
        self._hz_lock = threading.Lock()
        # fuelpump.FuelPump, set by web.serve when flamesafe's config has a
        # fuel pump (2026-10-30).
        self.pump = None
        self._pump_users_busy = {}
        # hazertest.HazerTest, set by web.serve with the hazers
        # (2026-11-11).
        self.hazer_test = None
        # Resume, Start now, Start at a cue and Continue anyway under way
        # (a count; start_underway): no new operator test starts meanwhile
        # (Jeff, 2026-11-14), as while a show file is starting.
        self._starts = 0
        self.live_flame = None       # flameprog.LiveFlame, set by web.serve
        self.clock = clock
        self.wall = wall
        # An engine start is a cut to every arm pressed on a status from
        # the engine before it (everything starts disarmed).
        self._risk_cut("all")
        self._log = log
        self.marks = {"a": None, "b": None}     # loop marks, show seconds
        # The Programming playhead on the show audio (playhead.py): one
        # per engine, so its watchdog and its record of the playback it
        # started outlive a single press.
        self.playhead = ShowAudioPlayhead(
            control, schedule, threaded=True,
            journal=lambda text, outcome: self._journal(
                "", "Programming screen", "programming playback", outcome,
                text))
        # Lasers lit while Programming may no longer light them (the
        # schedule left IDLE, OFF or BOOT, a laser test came on) are
        # blanked by the playhead's watch, whether or not anything told
        # the conductor (Jeff, 2026-11-06).
        self.playhead.lasers_refusal = self.programming_lasers_refusal
        # Start now asks again under the scheduler's lock, after its tick
        # and any wait for the show audio (a Play from may have landed).
        if schedule is not None and hasattr(schedule, "start_veto"):
            schedule.start_veto = self.programming_playback_refusal
        # Start at a cue (play_from.py part 2): the scheduler's Continue
        # anyway and the show runner ask again, at the start itself, whether
        # the cue still stands (review A of #201).
        if schedule is not None and hasattr(schedule, "start_at_check"):
            schedule.start_at_check = self.start_at_check
        # Screen arm holds: group index -> {token, who, device, start,
        # beat, id}; per-group disarms waiting for the deck to read them.
        import collections
        self._arm_lock = threading.Lock()
        self._holds = {}
        self._hold_ids = 0
        # When holds were last cut (engine wall seconds), for every group
        # ("all") and per group: a hold never starts from a page status
        # served before that (ARM_CUT), however young ARM_PAGE_FRESH_S
        # would call it.
        self._arm_cut = {}
        self._disarms = collections.deque(maxlen=64)
        # Disarm ids start from the wall clock in milliseconds (review of
        # PR #97, P2-3): the Stream Deck's ScreenKeys keeps the highest id
        # it has seen across an engine restart, so a new engine's ids must
        # always be above the old one's, or its first disarms are dropped.
        # The show engine (web.serve with accounts, `ltc serve`) then
        # lifts it to the range the last engine reserved (reserve_disarm_
        # ids, second review of #97, P3-3).
        try:
            self._disarm_ids = max(0, int(wall() * 1000))
        except Exception:                        # noqa: BLE001
            self._disarm_ids = int(time.time() * 1000)
        # The show in use, written to SELECTED_SHOW_FILE off the request
        # (review of #102, P2-c): the name waiting to be written, the lock
        # the writes take in turn, and an event set while none is waiting.
        self._sel_pending = None
        self._sel_lock = threading.Lock()
        self._sel_idle = threading.Event()
        self._sel_idle.set()
        # Disarm all flame groups (plain): which press is the latest, and
        # how its confirmation is scheduled (a test runs it by hand).
        self._plain_gen = 0
        self._later = self._timer
        self._deck_seen = None       # clock() of the deck's last read
        # How many times the deck has read deck-input: a per-group Disarm
        # is confirmed only on a status after the deck's next read.
        self._deck_reads = 0
        # How a per-group Disarm waits between looks (a test steps it).
        self._pause = time.sleep
        # The deck's worst USB frame write of its last minute, in ms, as
        # its last deck-input read carried it (streamdeck.UsbMeter), or
        # None: the rack screen's Deck chip. Display only.
        self._deck_usb_ms = None
        self._deck_usb_fail = 0
        # The deck's own word, on its last deck-input read, on its USB
        # hardware (deck_hw: True, False, or None from an older deck) and
        # on its arm link (deck_arm_ms). The Deck chip's; display only.
        self._deck_hw = None
        self._deck_arm_ms = None
        # The deck's re-arm waits and purge refusals: (left, prefused,
        # clock() read), display only (deck_rearm).
        self._deck_rearm = ({}, {}, None)
        # Screen holds the Stream Deck would not take, as its deck-input
        # reads reported them: hold id -> DECK_REFUSALS code.
        self._deck_refused = {}
        self._version = None         # version_line(), once asked
        self.audio_watch = None      # audiowatch.AudioInterfaceWatch, F&I
        # The rack screen's Weather block (weather.py, WEATHER.md), set by
        # web.serve. Display only; None: the block says it is not running.
        self.weather = None
        # announce.AnnounceService, set by web.serve when announcements are
        # configured (the `announce` property); None: the rack screen's
        # block says they are not. Its view is refreshed on a thread of its
        # own (_ann_loop), never on a status or deck-input request: those
        # never take the service's lock or ask the audio system.
        self._announce = None
        self._ann_cache = None       # (clock(), view)
        self._ann_thread = None
        # Pre-show audio (preshow_audio.PreShowAudio), set by web.serve when
        # the announcements and the scheduler both run; None: its card says
        # it is not available here.
        self.preshow_audio = None
        # The Booth speaker card (boothcard.py): the audio module the booth
        # player uses (web.serve sets it; None imports sounddevice when it
        # is needed), and one save or test at a time.
        self.booth_sd = None
        self._booth_lock = threading.Lock()
        # The Windows supervisor's word on the disk (housekeeping.py writes
        # disk-low.txt in the settings folder while it is low or critical,
        # and removes it when it is fine again). Read at most every 30 s.
        self.disk_file = os.path.join(settings_folder(), DISK_FILE)
        self._disk = (None, 0.0)
        # flamesafe's config is not valid JSON (cli.serve, Jeff
        # 2026-11-06): the sentence for the screens' red line, "" when it
        # is fine. This engine then has no flame link and no flame groups.
        self.flamesafe_problem = ""
        # The alert service (alerts.py, 2026-10-12): the rack screen's
        # banners, the booth note and the blue pulse. web.serve gives it
        # the booth player and the pulse's pixel range from the settings;
        # the scheduler raises its failed-start alert through alert_sink.
        from .alerts import Alerts
        self.alerts = Alerts(journal=self._alert_journal, clock=clock,
                             wall=wall, show_running=self._show_live,
                             on_change=self._apply_pulse)
        self.alert_pixels = None     # (start0, count, order) or None
        if schedule is not None and hasattr(schedule, "alert_sink"):
            schedule.alert_sink = self.alerts.raise_
        # The alert hold (alerthold.py, Jeff 2026-10-26): at showtime with
        # an alert open the schedule Holds and the booth speaker says so.
        # Nothing plays on the public PA automatically (Jeff, 2026-10-30).
        # The booth re-sound runs after every scheduler tick
        # (_alert_tick), on a worker of its own.
        from .alerthold import AlertHold
        self._booth_wake = threading.Event()
        self._alert_stop = threading.Event()
        self._alert_lock = threading.Lock()
        self._booth_thread = None
        self.alert_hold = AlertHold(self.alerts, schedule, clock=clock)
        if schedule is not None and hasattr(schedule, "showtime_gate"):
            schedule.showtime_gate = self.alert_hold.gate
            schedule.on_alert_hold = self.alert_hold.started
            schedule.tick_hooks.append(self._alert_tick)
        # Users and the audit log (users.py, audit.py, auditsend.py; Jeff,
        # 2026-10-20), set by web.serve. None: no sign-in, nothing logged,
        # every press as before.
        self.users = None
        self.audit = None
        self.uploader = None
        self.journal_uploader = None

    DISARM_IDS_FILE = "ltcplay_disarm_ids.json"
    DISARM_ID_RESERVE = 10_000_000

    def reserve_disarm_ids(self):
        """At the show engine's start, before any press: the next disarm id
        is the larger of the wall clock's (set in __init__) and the range
        the last engine reserved in the settings folder (a PC clock stepped
        back between two runs must not put the new ids under the old,
        which the Stream Deck would drop); then this engine reserves its
        own range (DISARM_ID_RESERVE ids) for the next one. Written once,
        here, never on a press. Never raises."""
        with self._arm_lock:
            seed = self._disarm_ids
        path = os.path.join(self.folder, self.DISARM_IDS_FILE)
        try:
            with open(path, encoding="utf-8") as fh:
                seed = max(seed, int(json.load(fh).get("next", 0)))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"next": seed + self.DISARM_ID_RESERVE}, fh)
        except OSError:
            pass
        with self._arm_lock:
            self._disarm_ids = max(self._disarm_ids, seed)
        return seed

    def _alert_journal(self, text, fault=False, action="alert",
                       outcome="", who="", screen="", **_kw):
        self._journal(who or "system", screen or "engine", action,
                      outcome or ("fault" if fault else "done"), text,
                      fault=fault)

    def _show_live(self):
        """True while the scheduler says a show is live (SHOW or PAUSED):
        the pulse's during-show rule (alerts.py)."""
        svc = self.schedule
        if svc is None:
            return False
        try:
            return svc.state_view().get("state") in ("SHOW", "PAUSED")
        except Exception:                # noqa: BLE001
            return False

    def _apply_pulse(self):
        """The blue floor pulse follows the open alerts: a flag the live
        player reads on its own tick (player.alert_pulse), set here on
        every alert change and again on every status read, so a Run
        pressed after the alert was raised still shows it."""
        s = getattr(self.control, "session", None)
        p = getattr(s, "player", None)
        if p is None:
            return
        try:
            p.alert_pixels = self.alert_pixels
            p.alert_pulse = self.alerts.pulse_wanted()
        except Exception:                # noqa: BLE001
            pass

    # -- who ---------------------------------------------------------------
    def context(self, local, ip):
        return Ctx(local, ip)

    def users_active(self):
        """True once any user exists (users.py): then every name in the
        journal is the signed-in user's, never one a body carries. False
        without users, or when the users file cannot be asked."""
        u = getattr(self, "users", None)
        if u is None:
            return False
        try:
            return bool(u.active())
        except Exception:                        # noqa: BLE001
            return False

    def signed_in_name(self, ctx, body=None):
        """The authenticated name a press is from, with users on: this
        page's own session, or for the Stream Deck process (this machine,
        screen "Stream Deck") whoever is signed in on this machine's rack
        screen; users.UNSIGNED when nobody is. Never a name from the body
        (Jeff's field report, 2026-10-28: the journal said "By Jeff" with
        nobody signed in)."""
        from . import users as users_mod
        name = getattr(ctx, "user", "")
        if name:
            return name
        body = body if isinstance(body, dict) else {}
        if getattr(ctx, "local", False) and \
                str(body.get("screen") or "") == "Stream Deck":
            try:
                mu = self.users.machine_user()
            except Exception:                    # noqa: BLE001
                mu = None
            if mu and mu.get("name"):
                return mu["name"]
        return users_mod.UNSIGNED

    def _actor(self, ctx, body=None):
        """(who, screen, surface) for a press. With users on (users.py):
        who is the signed-in user (signed_in_name), or "unsigned", and
        never looked up on the operator list; the screen is the one the
        Stream Deck process names on this machine, else the request's own.
        Without users, as before: from the network the surface it came
        from, by the request's own address, whatever the body says; on the
        machine itself the Stream Deck process names its chosen operator
        (or none) and "Stream Deck" (EngineConductor), and that is kept,
        checked against the lists as before; the page sends neither, and
        is the Rack screen."""
        body = body if isinstance(body, dict) else {}
        if self.users_active():
            screen = ctx.screen
            if ctx.local:
                screen = str(body.get("screen") or "").strip() or screen
            if getattr(ctx, "tailscale", False):
                # The journal names the surface too (Jeff, 2026-11-12).
                return (f"{self.signed_in_name(ctx, body)}, {ctx.device}",
                        screen, True)
            return self.signed_in_name(ctx, body), screen, True
        if ctx.local:
            who = str(body.get("who") or "").strip()
            screen = str(body.get("screen") or "").strip()
            if who or screen:
                return who, screen or "Rack screen", False
        # Signed in (users.py): the journal names the person, the surface
        # stays the screen. Still a surface press: no operator list lookup.
        user = getattr(ctx, "user", "")
        if user:
            return user, ctx.screen, True
        return ctx.device, ctx.screen, True

    def _journal(self, who, screen, action, outcome, text, fault=False):
        if self.schedule is not None:
            try:
                self.schedule.journal_press(who, screen, action, outcome,
                                            text, fault=fault)
                return
            except Exception:
                pass
        s = getattr(self.control, "session", None)
        log = getattr(s, "log", None)
        try:
            if log is not None:
                log.event("remote", text)
            else:
                self._log(text)
        except Exception:
            pass

    # -- the routes --------------------------------------------------------
    def get(self, route, ctx, query=""):
        name = route[len("/api/remote/"):]
        if self.upload_refused(name, ctx, "GET"):
            return 404, {"error": UPLOAD_REFUSED}
        if self.tailscale_card_refused(name, ctx, "GET"):
            return 404, {"error": UPLOAD_REFUSED}
        if name == TAILSCALE_CARD_ROUTE:
            # The Tailscale card's script: a SuperUser here only (above).
            try:
                with open(TAILSCALE_CARD_JS, encoding="utf-8") as fh:
                    return 200, fh.read(), \
                        "application/javascript; charset=utf-8"
            except OSError:
                return 404, {"error": UPLOAD_REFUSED}
        if name == UPLOAD_CARD_ROUTE:
            # The upload card's script: a SuperUser here only (above).
            try:
                with open(UPLOAD_CARD_JS, encoding="utf-8") as fh:
                    return 200, fh.read(), \
                        "application/javascript; charset=utf-8"
            except OSError:
                return 404, {"error": UPLOAD_REFUSED}
        if name in SETUP_GET_ROUTES:
            if not ctx.local:
                return 403, {"error": "Only on the show machine itself."}
            return 200, (self.setup_view() if name == "setup"
                         else self.schedule_file_view())
        if name == "whoami":
            return 200, self.whoami(ctx)
        if name in USER_GET_ROUTES:
            return self.users_get(ctx)
        if name == "deck-input":
            # The Stream Deck process, on this machine. Never the network:
            # it carries the holds the deck acts on.
            if not ctx.local:
                return 403, {"error": "Only on the show machine itself."}
            return 200, self.deck_input(query)
        if name == "status":
            return 200, self.status(ctx)
        if name == "restart-check":
            # The Windows supervisor, on this machine, right before it
            # stops the engine for a restart-engine request.
            if not ctx.local:
                return 403, {"error": "Only on the show machine itself."}
            return 200, self.restart_check()
        if name == "weather":
            # Display only: what the weather thread last stored.
            from . import weather as weather_mod
            w = self.weather
            return 200, (w.view() if w is not None
                         else weather_mod.view_when_missing())
        if name == "network":
            if not ctx.local:
                return 403, {"error": "Only on the show machine itself."}
            return 200, self.network_view()
        if name == "tailscale":
            if not ctx.local:
                return 403, {"error": "Only on the show machine itself."}
            return 200, self.tailscale_view()
        if name == "announce-outputs":
            if not ctx.local:
                return 403, {"error": "Only on the show machine itself."}
            return self.announce_outputs()
        if name == "preshow-audio":
            if not ctx.local:
                return 403, {"error": "Only on the show machine itself."}
            return self.preshow_audio_get(ctx)
        if name == "booth-speaker":
            if not ctx.local:
                return 403, {"error": "Only on the show machine itself."}
            return self.booth_speaker_get(ctx)
        if name in MORNING_GET_ROUTES:
            return self.morning_get(name, query, ctx)
        if name in FUEL_GET_ROUTES:
            from . import fuel as fuel_mod
            code, out = fuel_mod.route_get(self.fuel, ctx, self.users,
                                           self.wall)
            if code == 200:
                # The hazers' section (fuelhaze.py): display only.
                from . import fuelhaze
                try:
                    out["haze"] = fuelhaze.route_view(self.haze, ctx,
                                                     self.users)
                except Exception as e:           # noqa: BLE001
                    out["haze"] = {"available": False,
                                   "fault": f"{type(e).__name__}: {e}"}
            return code, out
        if name in FIREBALL_GET_ROUTES:
            from . import fireball as fireball_mod
            return fireball_mod.route_get(self.fireball, ctx, self.wall)
        if name in CLEANING_GET_ROUTES:
            from . import cleaning as cleaning_mod
            return cleaning_mod.route_get(self.cleaning, ctx, self.wall)
        if name in PLAY_FROM_GET_ROUTES:
            return self.play_from_get(query, ctx)
        if name in NOTES_GET_ROUTES:
            v = self._notes().view()
            v["served_at"] = int(self.wall() * 1000)
            return 200, v
        if name in FIREBALL_TIMELINE_GET_ROUTES:
            return self.fireball_timeline_get(query)
        if name in FIREBALL_PRACTICE_GET_ROUTES:
            return self.fireball_practice_get(ctx)
        return 404, {"error": "no such thing here"}

    def post(self, route, body, ctx):
        """(code, body, extra headers). Every press is bracketed by a look
        at what is armed (_risk_observe), before it and after it: whatever
        a press from any screen, or the Stream Deck, took off is a cut by
        the time the next arm is judged, with no status poll in between."""
        self._risk_observe()
        try:
            return self._post(route, body, ctx)
        finally:
            self._risk_observe()

    def _post(self, route, body, ctx):
        name = route[len("/api/remote/"):]
        body = body if isinstance(body, dict) else {}
        # The nightly upload (users.UPLOAD): a SuperUser here, or the same
        # answer as a route that is not there. Before everything else, so
        # no other route's check can say more.
        if self.upload_refused(name, ctx, "POST"):
            return 404, {"error": UPLOAD_REFUSED}, {}
        if self.tailscale_card_refused(name, ctx, "POST"):
            return 404, {"error": UPLOAD_REFUSED}, {}
        if getattr(ctx, "tailscale", False):
            # Remote access over Tailscale: a press that needs a role needs
            # a signed-in person (web.py asks the same first).
            why = tailscale_sign_in_refusal(route, body, ctx)
            if why:
                return 403, {"error": why, "tailscale_refused": "sign in",
                             "role_refused": True}, {}
        if name in REMOVED_ROUTES:
            # A page from before the change: told plainly, nothing done.
            return 410, {"error": REMOVED_ROUTES[name], "removed": True}, {}
        why = self.fireball_practice_route_refusal(name, body)
        if why:
            return 409, {"ok": False, "error": why, "text": why}, {}
        if "who" in body and self.users_active():
            # A name in the body (the Morning page's checklist, the Stream
            # Deck's chosen operator) is never who pressed: the signed-in
            # user is, or "unsigned" (2026-10-28).
            body = dict(body, who=self.signed_in_name(ctx, body))
        if name in SETUP_POST_ROUTES:
            if not ctx.local:
                return 403, {"error": "The show folder, the schedule file "
                                      "and this window are set on the show "
                                      "machine itself, not from here."}, {}
            return (*self.setup_post(name, body),) + ({},)
        if name in LOCAL_ONLY and not ctx.local:
            what = ("Arming from a screen is switched on and off"
                    if name == "screen-arming" else
                    "The rig is checked" if name == "preroll-check" else
                    "The announcement output is picked"
                    if name == "announce-output" else
                    "Remote access over Tailscale is switched"
                    if name == "tailscale" else
                    "The test tone is played"
                    if name == "announce-test-tone" else
                    "Pre-show audio is set"
                    if name == "preshow-audio" else
                    "The booth speaker is set"
                    if name == "booth-speaker" else
                    "The haze fluid settings are changed"
                    if name in HAZE_FLUID_POST_ROUTES else
                    "The show network is set")
            return 403, {"error": f"{what} on the show machine itself, not "
                                  f"from here. Nothing was changed."}, {}
        if name == "network":
            return (*self.set_network(body),) + ({},)
        if name == "tailscale":
            return (*self.set_tailscale(body, ctx),) + ({},)
        if name == "screen-arming":
            return (*self.set_screen_arming(body, ctx),) + ({},)
        if name == "preroll-check":
            return (*self.preroll_check(body, ctx),) + ({},)
        if name == "preroll-continue":
            return (*self.preroll_continue(body, ctx),) + ({},)
        if name == "announce-output":
            return (*self.announce_output(body, ctx),) + ({},)
        if name == "announce-test-tone":
            return (*self.announce_test_tone(ctx),) + ({},)
        if name == "preshow-audio":
            return (*self.preshow_audio_post(body, ctx),) + ({},)
        if name == "booth-speaker":
            return (*self.booth_speaker_post(body, ctx),) + ({},)
        if name == "live-flame":
            return (*self.live_flame_post(body, ctx),) + ({},)
        if name in USER_POST_ROUTES:
            return self.users_post(name, body, ctx)
        if name in SHOWS_POST_ROUTES:
            if body.get("action") != "set" and self.morning is not None:
                # As fuel-refill below (#257): Refueled +1 and Fill
                # selected from a device arranging the machine rows are
                # refused; shows per refill is a setting, not a refill.
                held = self.morning.rows_refill_refusal(ctx.device)
                if held:
                    return 409, {"error": held}, {}
            from . import fuel as fuel_mod
            return (*fuel_mod.route_post(self.fuel, name, body, ctx,
                                         self.users, haze=self.haze),) + ({},)
        if name in MORNING_POST_ROUTES:
            return (*self.morning_post(name, body, ctx),) + ({},)
        if name in ("fuel-refill", "fuel-undo") and \
                self.morning is not None:
            # The Fuel step's Arrange (morning.Arrangement): while this
            # device arranges the machine rows, no refill is logged from
            # it, whatever its page let through. A drag is never a refill.
            # An Undo from Refills and notes is held back the same way.
            why = self.morning.rows_refill_refusal(ctx.device)
            if why:
                return 409, {"error": why}, {}
        if name in FUEL_POST_ROUTES:
            from . import fuel as fuel_mod
            return (*fuel_mod.route_post(self.fuel, name, body, ctx,
                                         self.users),) + ({},)
        if name in HAZE_POST_ROUTES:
            from . import fuelhaze
            return (*fuelhaze.route_post(self.haze, name, body, ctx,
                                         self.users),) + ({},)
        if name in HAZE_FLUID_POST_ROUTES:
            from . import fuelhaze
            return (*fuelhaze.route_fluid(self.haze, body, ctx, self.users,
                                          getattr(self, "audit", None)),) + \
                ({},)
        if name in FIREBALL_POST_ROUTES:
            from . import fireball as fireball_mod
            return (*fireball_mod.route_post(self.fireball, self, name, body,
                                             ctx),) + ({},)
        if name in CLEANING_POST_ROUTES:
            from . import cleaning as cleaning_mod
            return (*cleaning_mod.route_post(self.cleaning, self, name, body,
                                             ctx),) + ({},)
        if name in ANNOUNCE_ROUTES:
            return (*self.announce_post(name, body, ctx),) + ({},)
        if name in NOTES_POST_ROUTES:
            return (*self.note_add(body, ctx),) + ({},)
        if name in HAZER_POST_ROUTES:
            return (*self.hazer_post(name, body, ctx),) + ({},)
        if name in PLAY_FROM_POST_ROUTES:
            return (*self.play_from_save(body, ctx),) + ({},)
        if name in HOUSE_POST_ROUTES:
            return (*self.house_post(name, body, ctx),) + ({},)
        if name in PUMP_POST_ROUTES:
            return (*self.pump_post(body, ctx),) + ({},)
        if name in HAZER_TEST_POST_ROUTES:
            return (*self.hazer_test_post(body, ctx),) + ({},)
        if name in FIREBALL_TIMELINE_POST_ROUTES:
            return (*self.fireball_timeline_save(body, ctx),) + ({},)
        if name in FIREBALL_CHARGE_POST_ROUTES:
            return (*self.fireball_charge_empty(body, ctx),) + ({},)
        if name in FIREBALL_PRACTICE_POST_ROUTES:
            return (*self.fireball_practice_post(body, ctx),) + ({},)
        if name in END_OF_NIGHT_ROUTES:
            # Never refused for a stale page; with users set up, for
            # nobody signed in (end_of_night_press).
            stamp = getattr(self.schedule, "stamp_press", None)
            if stamp is not None:
                stamp()
            who, screen, _surface = self._actor(ctx, body)
            return (*self.end_of_night_press(who, screen, body, ctx),) + (
                {},)
        if name in CONTROL_ROUTES or name in TRANSPORT_ROUTES:
            out = self.press(name, body, ctx)
            if name in PRACTICE_ENDS_ROUTES:
                pr = self.fireball_practice
                if pr is not None:
                    pr.request_end(f"{name.capitalize()} was pressed")
            return (*out,) + ({},)
        if name == "master-disarm":
            return (*self.master_disarm(body, ctx),) + ({},)
        if name == "master-disarm-mode":
            return (*self.master_mode_set(body, ctx),) + ({},)
        if name == "purge-request":
            return (*self.purge_request(body, ctx),) + ({},)
        if name == "purge-confirm":
            return (*self.purge_confirm(body, ctx),) + ({},)
        if name == "arm-request":
            return (*self.arm_request(body, ctx),) + ({},)
        if name == "arm-confirm":
            return (*self.arm_confirm(body, ctx),) + ({},)
        if name == "arm-hold":
            return (*self.arm_hold(body, ctx),) + ({},)
        if name == "arm-release":
            return (*self.arm_release(body, ctx),) + ({},)
        if name == "group-disarm":
            return (*self.group_disarm(body, ctx),) + ({},)
        if name == "alert":
            return (*self.alert(body, ctx),) + ({},)
        return 404, {"error": "no such thing here"}, {}

    # -- the rig check (preroll.py) ------------------------------------------
    def preroll_view(self):
        """The latest rig check for every screen, or None without one.
        Display only; never raises."""
        pr = self.preroll
        if pr is None:
            return None
        try:
            v = pr.view()
        except Exception as e:                   # noqa: BLE001
            return {"state": "idle", "items": [], "text": "",
                    "error": f"{type(e).__name__}: {e}"}
        if v.get("cleared"):
            # A failure a later check cleared (Jeff's field report,
            # 2026-10-29): what to press now, in the same words on every
            # screen. Nothing starts by itself.
            v["cleared"]["say"] = self._cleared_say(v["cleared"])
        return v

    def _cleared_say(self, cleared=None):
        m = getattr(self.schedule, "machine", None)
        st = getattr(m, "state", None)
        held = (cleared or {}).get("shows", 1)
        if m is not None and m.delayed() is not None:
            # A delayed show waits for Start now, held or not (review A
            # round 2 of #176): Resume does not start it.
            return (f"Rig check passed. Press Start now for show "
                    f"{m.delayed().n}.")
        if st == "HOLD" and held:
            # Resume releases the show it cleared, which is then checked
            # again. A cleared alert alone ("could not run") leaves no show
            # for Resume to release (review 2 of #176): Start now, below.
            return "Rig check passed. Press Resume."
        # Not held: the show it failed for is never started by itself
        # after a failure, so Start now (it checks again).
        return "Rig check passed. Press Start now to start the show."


    PRECHECK_CLEAR_S = 60.0

    def preroll_check(self, body, ctx):
        """Pre-check, and Check again after a failure (the rack screen, an
        admin: the role matrix's Settings row, web.py): the same checks a
        show's pre-roll makes, with nothing started. It raises no alert of
        its own; a pass clears a failure in force (and its preroll alert),
        and a failure while one is in force refreshes it
        (preroll.PreRoll._clear_failure, _refresh_failure). Only between
        shows, with Run pressed, never in the minute before a show (its
        own pre-roll runs then) unless a failure is in force: a failed
        show is never checked again by itself (preroll.PreRoll.claim), so
        Check again is let through then. Returns at once; the result is
        in the status's "preroll"."""
        pr = self.preroll
        who = ctx.user or "unsigned"
        if pr is None:
            return 409, {"error": "The rig check runs only in the Fire & Ice "
                                  "engine with the scheduler performing. "
                                  "Nothing was changed."}
        svc = self.schedule
        m = getattr(svc, "machine", None)
        why = ""
        if m is not None and m.state in self.LIVE_STATES:
            why = "a show is live"
        elif getattr(self.control, "session", None) is None:
            why = ("show control is off; turn show control on first")
        elif self.programming_playback_refusal():
            why = "Programming is playing"
        elif pr.checking():
            why = "the rig is being checked already"
        elif svc is not None and svc.halting():
            why = "a Stop is under way"
        elif m is not None and m.next_slot() is not None:
            left = (m.next_slot().start - svc.clock()).total_seconds()
            if 0 <= left < self.PRECHECK_CLEAR_S + pr.window_s and \
                    not pr.failure_in_force():
                why = (f"show {m.next_slot().n} is due in {left:.0f} s and "
                       f"its own rig check runs by itself")
        if why:
            return 409, {"error": f"Check the rig was refused: {why}. "
                                  f"Nothing was changed."}
        self._precheck_n = getattr(self, "_precheck_n", 0) + 1
        key = ("pre-check", self._precheck_n)
        threading.Thread(target=pr.run, daemon=True,
                         name="ltcplay-precheck",
                         args=(key, f"a Pre-check by {who}"),
                         kwargs={"alerts": False, "manual": True,
                                 "by": f"Check again by {who}"}).start()
        return 200, {"ok": True, "text": "Checking the rig. Nothing is "
                                         "started, nothing is armed and "
                                         "nothing is played; the screens "
                                         "go black until the next show."}

    def preroll_continue(self, body, ctx):
        """Continue anyway after a failed rig check (Jeff, 2026-10-28): a
        signed-in person with the run permission (the role matrix's Show
        row, web.py) HOLDS the button: {"phase": "begin", "token"} when the
        finger goes down, {"phase": "done", "token"} once it has been held
        preroll.CONTINUE_HOLD_S, timed here, not by the page. A tap, an
        unsigned screen or no failed check does nothing. The show then
        starts now with every failed output left off for it
        (Service.continue_anyway)."""
        pr = self.preroll
        svc = self.schedule
        if pr is None or svc is None:
            return 409, {"error": "Continue anyway is only in the Fire & Ice "
                                  "engine with the rig check. Nothing was "
                                  "changed."}
        who = ctx.user or ""
        if not self.users_active() or not who:
            return 403, {"error": "Continue anyway needs a signed-in "
                                  "operator or admin. Nothing was changed."}
        token = str(body.get("token") or "")[:64]
        # The screen as the screen list names it ("iPad", "Phone"), from
        # the network too: the scheduler refuses any other name, and with
        # the device's own ("iPad at 10.20.0.44") a Continue anyway from
        # an iPad or a phone ended in an error and no show.
        screen = ctx.screen
        r = pr.last_failed()
        if r is None:
            return 409, {"error": "There is no failed rig check to continue "
                                  "past. Nothing was changed."}
        if body.get("phase") == "begin":
            if not token:
                return 400, {"error": "No hold token. Nothing was changed."}
            pr.hold_begin(token, who)
            return 200, {"ok": True, "holding": True,
                         "hold_s": _preroll_hold_s()}
        if body.get("phase") != "done" or not pr.hold_done(token, who):
            return 409, {"error": "Continue anyway needs the button held "
                                  "until it fills; a tap does nothing. "
                                  "Nothing was changed."}
        seq0 = getattr(self, "_halt_seq", 0)
        self._start_begin()
        try:
            said = self.tests_off_for_show("Continue anyway", who, screen)
            why = self.purge_off_before_start("Continue anyway", who, screen,
                                              seq0=seq0)
            if why:
                return 409, {"ok": False, "error": why, "text": why,
                             "tests_off": said}
            got = svc.continue_anyway(who, screen)
        finally:
            self._start_end()
        if said and isinstance(got, dict):
            got = dict(got, tests_off=said,
                       text=f"{said} {got.get('text') or ''}".strip())
        return (200 if got.get("ok") else 409), (
            got if got.get("ok") else {"error": got.get("text", "")})

    # -- alerts (alerts.py) ------------------------------------------------
    def alert(self, body, ctx):
        """POST /api/remote/alert. From this machine only: {"raise": kind,
        "text": sentence, "options": [...]} and {"clear": kind}, the
        Stream Deck process's and the scheduler's. From any page: {"id":
        n, "action": "acknowledge"}; an Acknowledge with no id clears
        every open alert (a deck key). Acknowledge changes nothing on the
        rig; the options that choose are refused with a sentence."""
        who, screen, _surface = self._actor(ctx, body)
        if "raise" in body or "clear" in body:
            if not ctx.local:
                return 403, {"error": "Alerts are raised on the show "
                                      "machine itself, not from here."}
            if "raise" in body:
                try:
                    a = self.alerts.raise_(body.get("raise"),
                                           body.get("text"),
                                           body.get("options") or
                                           ("Acknowledge",))
                except ValueError as e:
                    return 400, {"error": str(e)}
                return 200, {"text": f"Alert {a.kind} is up: {a.text}",
                             "alert": a.view()}
            ok, text = self.alerts.clear(kind=str(body.get("clear") or ""),
                                         action="Confirm", who=who,
                                         screen=screen, address=ctx.ip)
            return (200 if ok else 409), ({"text": text} if ok
                                          else {"error": text})
        action = str(body.get("action") or "").strip()
        aid = body.get("id")
        if aid is not None and (not isinstance(aid, int) or
                                isinstance(aid, bool)):
            return 400, {"error": "id has to be the alert's number."}
        # The words the page showed (alerts.Alert.view "ver"): with it,
        # only those clear; words raised since (same id) are refused, and
        # stay up. A count that only ticks keeps them. Without it (the
        # deck, an older page), as before.
        ver = body.get("ver")
        if ver is not None and (aid is None or not isinstance(ver, int) or
                                isinstance(ver, bool)):
            return 400, {"error": "ver has to be the alert's version "
                                  "number, with its id."}
        ok, text = self.alerts.clear(id=aid, action=action or "Acknowledge",
                                     who=who, screen=screen, address=ctx.ip,
                                     ver=ver)
        if not ok and ver is not None and any(
                a.id == aid for a in self.alerts.open()):
            text = ("The alert changed since it was shown. Nothing was "
                    "cleared.")
        if not ok:
            # A cleared alert journals itself (alerts.py). A press that
            # clears nothing (the alert already gone, a wrong id, an
            # option that chooses) used to leave no line at all, so an ACK
            # pressed on the deck could never be found in the journal
            # afterwards (the Pico, 2026-10-18). Who, when and what, every
            # time.
            label = ("Acknowledge" if (action or "").lower() == "acknowledge"
                     else action or "Acknowledge")
            self._journal(who, screen, "alert", "refused",
                          f"{label} pressed by "
                          f"{who or 'someone'} on the {screen or 'unknown screen'}"
                          f"{' for alert ' + str(aid) if aid is not None else ''}"
                          f" cleared nothing: {text}")
            return 409, {"error": text}
        return 200, {"text": text}

    def whoami(self, ctx):
        out = {"local": ctx.local, "device": ctx.device,
               "screen": ctx.screen, "fresh_s": FRESH_S}
        if getattr(ctx, "tailscale", False):
            # Remote access over Tailscale: which login this page is.
            out["tailscale"] = {"login": ctx.login}
        u = self.users
        if u is not None:
            s = getattr(ctx, "session", None) or {}
            out["user"] = s.get("name") or None
            out["role"] = s.get("role") or None
            try:
                out["users_active"] = u.active()
            except Exception:                    # noqa: BLE001
                out["users_active"] = False
            # The truth about this screen (Jeff's field report,
            # 2026-10-28): with users on and nobody signed in it is view
            # only, on this machine too; "may" is what the role matrix lets
            # this page do, the same answer the web layer gives a press.
            # Safety presses are not in it: they always may.
            from . import users as users_mod
            try:
                out["may"] = {p: bool(u.may(out["role"], p))
                              for p in users_mod.PERM_KEYS}
            except Exception:                    # noqa: BLE001
                out["may"] = {p: False for p in users_mod.PERM_KEYS}
            out["view_only"] = bool(out["users_active"] and
                                    not out["user"])
            if ctx.local:
                # Who the Stream Deck acts as: whoever is signed in on
                # this machine's rack screen, or nobody.
                try:
                    mu = u.machine_user()
                except Exception:                # noqa: BLE001
                    mu = None
                out["machine_user"] = (mu or {}).get("name") or None
        a = self.audit
        if a is not None:
            try:
                st = a.status()
                out["audit_fault"] = st["fault"] or (
                    f"{st['waiting_gap']} audit event(s) not written yet"
                    if st["waiting_gap"] else "")
            except Exception as e:               # noqa: BLE001
                out["audit_fault"] = f"{type(e).__name__}: {e}"
        return out

    # -- users and the audit log (users.py, audit.py, auditsend.py) ---------
    def user_view_for_deck(self):
        """deck-input's "user": who is signed in on this machine, and what
        the role matrix lets the deck's arm keys do for them (or for
        nobody signed in). None without users."""
        u = self.users
        if u is None:
            return None
        try:
            mu = u.machine_user()
            role = mu["role"] if mu else None
            # "active": users are on, so the deck names the signed-in user
            # (or unsigned) in its journal, never its chosen operator.
            return {"name": mu["name"] if mu else None, "role": role,
                    "active": bool(u.active()),
                    "may": {p: u.may(role, p) for p in ("arm", "show")}}
        except Exception:                        # noqa: BLE001
            # Who is signed in could not be worked out: the deck may not
            # arm or start on it (fail closed; review of PR #143, 5). Its
            # Stop, Hold and disarms never ask.
            return {"name": None, "role": None, "active": True,
                    "fault": True, "may": {"arm": False, "show": False}}

    def users_get(self, ctx):
        """GET users: what the sign-in card and the Users screen show. The
        names to pick from for anyone; the list, the matrix, the settings
        and the audit status only on the show machine itself."""
        u = self.users
        if u is None:
            return 404, {"error": "Users are not set up in this engine."}
        me = getattr(ctx, "session", None) or {}
        out = {"active": u.active(), "names": u.names(),
               "me": {"name": me.get("name"), "role": me.get("role")},
               "local": ctx.local}
        if ctx.local:
            from . import users as users_mod
            out.update(u.view())
            out["may_admin"] = u.may(me.get("role"), "users")
            # A SuperUser this program wrote, reading as an admin now: the
            # screen offers them Confirm (users op confirm-superuser).
            try:
                out["may_confirm"] = bool(me.get("name")) and \
                    me.get("local") is True and u.may_confirm(me["name"])
            except Exception:                    # noqa: BLE001
                out["may_confirm"] = False
            out["may_settings"] = u.may(me.get("role"), "settings")
            out["audit"] = self.audit_view()
            su = self.superuser_here(ctx)
            # Who this screen may change: a SuperUser only by a SuperUser
            # here; the superuser role offered only to one.
            out["users"] = [dict(x, edit=su or x.get("role") !=
                                 users_mod.SUPERUSER)
                            for x in out.get("users") or []]
            if not su:
                out["roles"] = [r for r in out.get("roles") or []
                                if r != users_mod.SUPERUSER]
            else:
                # Only a SuperUser here gets the upload's card, its state
                # and its fixed row in who may do what. Nobody else gets
                # a word of it (selftest walks the answer).
                out["may_superuser"] = True
                out["upload"] = self.upload_view()
                # The Tailscale card (users.may_manage_tailscale): only
                # here, so no other screen asks for it at all.
                out["tailscale_card"] = bool(users_mod.may_manage_tailscale(
                    getattr(ctx, "session", None), ctx.local,
                    bool(getattr(ctx, "tailscale", False))))
                out["perms"] = list(out.get("perms") or []) + [
                    {"key": k, "label": l}
                    for k, l in users_mod.SUPERUSER_ROWS]
                m = out.get("matrix") or {}
                for c in m:
                    for k in users_mod.SUPERUSER_PERMS:
                        m[c][k] = users_mod.allowed(None, c, k)
                out["fixed"] = list(out.get("fixed") or []) + [
                    [c, k] for c in m for k in users_mod.SUPERUSER_PERMS]
        return 200, out

    def audit_view(self):
        """The Users screen's audit card: the writer and the chain. Never
        the upload (upload_view, a SuperUser's alone)."""
        out = {"writer": None, "chain": None}
        a = self.audit
        if a is not None:
            try:
                # Never a folder: where the settings live is not said on
                # this card (Jeff, 2026-11-13: nothing a non-SuperUser sees
                # says where the upload's settings are).
                out["writer"] = {k: v for k, v in a.status().items()
                                 if k != "folder"}
            except Exception as e:               # noqa: BLE001
                out["writer"] = {"fault": f"{type(e).__name__}: {e}"}
        out["chain"] = getattr(self, "_chain_said", None)
        return out

    def upload_view(self):
        """The nightly upload's card: its settings (never the token) and
        state. Only users_get for superuser_here() calls this; a later
        upload (the night journal's, PR #246) puts its state here too."""
        out = {"upload": None}
        up = self.uploader
        if up is not None:
            try:
                out["upload"] = up.status()
            except Exception as e:               # noqa: BLE001
                out["upload"] = {"last_error": f"{type(e).__name__}: {e}"}
        jup = getattr(self, "journal_uploader", None)
        if jup is not None:
            try:
                out["journal_upload"] = jup.status()
            except Exception as e:               # noqa: BLE001
                out["journal_upload"] = {
                    "last_error": f"{type(e).__name__}: {e}"}
        return out

    def superuser_here(self, ctx):
        """users.superuser_here for this request: a SuperUser signed in on
        this show PC's rack screen, never Tailscale, never a users file
        that cannot be used. False on any fault (fail closed)."""
        u = self.users
        if u is None:
            return False
        try:
            from . import users as users_mod
            if not u.active() or u.broken():
                return False
            return users_mod.superuser_here(
                getattr(ctx, "session", None), getattr(ctx, "local", False),
                bool(getattr(ctx, "tailscale", False)))
        except Exception:                        # noqa: BLE001
            return False

    def rank(self, ctx):
        """The rank a Users screen change is made with: SUPERUSER only for
        superuser_here(); a SuperUser anywhere else acts as an admin."""
        from . import users as users_mod
        if self.superuser_here(ctx):
            return users_mod.SUPERUSER
        role = ((getattr(ctx, "session", None) or {}).get("role"))
        return "admin" if role == users_mod.SUPERUSER else role

    def upload_refused(self, name, ctx, method):
        """True (and an audit line: who, what) when `name` is a route of
        the nightly upload and this request is not superuser_here(). Fails
        closed: a fault refuses."""
        try:
            from . import users as users_mod
            if not users_mod.is_upload_route(name):
                return False
            if self.superuser_here(ctx):
                return False
        except Exception:                        # noqa: BLE001
            pass
        self._audit_rank("upload-refused", ctx, f"{method} {name}")
        return True

    def tailscale_card_refused(self, name, ctx, method):
        """True (and an audit line that does not name the feature) when
        `name` is one of the Tailscale card's routes and
        users.may_manage_tailscale says no. Fails closed."""
        try:
            if name not in users_mod.TAILSCALE_ROUTES:
                return False
            if users_mod.may_manage_tailscale(
                    getattr(ctx, "session", None),
                    getattr(ctx, "local", False),
                    bool(getattr(ctx, "tailscale", False))):
                return False
        except Exception:                        # noqa: BLE001
            pass
        self._audit_rank("superuser-route-refused", ctx, method)
        return True

    def superuser_alert(self, found):
        """users.Users.on_alert: the SuperUsers in the users file changed
        outside this program (users.Users._trust). A display only alert on
        every screen; it never holds a show. Never raises."""
        more = " ".join(str(x) for x in (found or []))[:900]
        text = ("SuperUser record changed outside LTC Player.\n"
                "- Unconfirmed SuperUsers act as admins.\n"
                "- Do: A SuperUser checks the Users screen.\n"
                "\n"
                f"More: {more} The audit log says the same (superuser-set-"
                f"changed). A SuperUser confirms someone by making them "
                f"superuser again on the Users screen of the show PC.")
        try:
            self.alerts.raise_("superuser", text)
        except Exception:                        # noqa: BLE001
            try:
                self._journal("system", "engine", "users", "fault", text,
                              fault=True)
            except Exception:                    # noqa: BLE001
                pass

    def _audit_rank(self, action, ctx, target, reason=""):
        """One audit line for a SuperUser's power asked or used: who (the
        signed-in name, or unsigned) and from where. Never a body, a token
        or a password. Never raises."""
        a = self.audit
        if a is None:
            return
        try:
            s = getattr(ctx, "session", None) or {}
            refused = action.endswith("-refused")
            a.event(user=s.get("name") or "unsigned", surface="web",
                    action=action, target=str(target)[:120],
                    result="refused" if refused else "accepted",
                    reason=reason or (
                        f"role {s.get('role') or 'none'}"
                        f"{', tailscale' if getattr(ctx, 'tailscale', False) else ''}"
                        f"{'' if getattr(ctx, 'local', False) else ', not the show PC'}"),
                    source=getattr(ctx, "source", ""))
        except Exception:                        # noqa: BLE001
            pass

    def audit_verify(self):
        """Every day file here, verified now (audit.verify_folder)."""
        from . import audit as audit_mod
        a = self.audit
        if a is None:
            return 404, {"error": "The audit log is not on in this engine."}
        a.flush(2.0)
        sent = audit_mod._load_sent(a.folder)
        ok, results, problems = audit_mod.verify_folder(
            a.folder, sent, today=audit_mod.local_day(self.wall()))
        said = {"ok": ok, "files": len(results),
                "lines": sum(r["count"] for r in results),
                "problems": problems[:20],
                "checked_at": time.strftime("%Y-%m-%d %H:%M:%S",
                                            time.localtime(self.wall()))}
        self._chain_said = said
        return 200, said

    def users_post(self, name, body, ctx):
        """The sign-in and Users routes. Passwords pass through to users.py
        and are never journaled, logged or answered back."""
        u = self.users
        if u is None:
            return 404, {"error": "Users are not set up in this engine."}, {}
        from . import users as users_mod
        cookie = (f"{users_mod.COOKIE}=%s; HttpOnly; SameSite=Strict; "
                  f"Path=/")
        if name == "signin":
            # From Tailscale the lockout counts that address only, so the
            # tailnet can never lock a name out on the rack screen or an
            # iPad (cold review of #244, M3).
            ok, text, token, needs_new = u.sign_in(
                body.get("name"), body.get("password"), ctx.local,
                ctx.source, new_password=body.get("new_password"),
                from_only=(f"Tailscale at {ctx.ip}"
                           if getattr(ctx, "tailscale", False) else False))
            if ok and token and getattr(ctx, "tailscale", False):
                # The session is this login's, from this address, only
                # (web.py ends it if another presents it).
                u.bind_tailscale(token, ctx.login, ctx.ip)
            if not ok:
                return 401, {"error": text, "needs_new_password": needs_new}, {}
            return 200, {"ok": True, "text": text}, {
                "Set-Cookie": cookie % token}
        if name == "signout":
            # The session ends at the engine, not just in the page: on this
            # machine every session made here ends with it (users.sign_out),
            # and any hold to arm under way on a screen is let go now
            # (Jeff's field report, 2026-10-28).
            ended = u.sign_out(getattr(ctx, "token", ""), ctx.source,
                               local=ctx.local)
            if ended:
                # A timed purge this sign-in started ends with it (Jeff,
                # 2026-10-29); the purge's own check on every send is the
                # belt.
                _who = ctx.user or "the person who started it"
                self.timed_purge_cut(f"{_who} signed out on the {ctx.device}",
                                     ctx.user, ctx.device,
                                     token=getattr(ctx, "token", "") or "")
                # The fuel pump too (Jeff, 2026-10-30: signing out stops
                # the pump); its timer's own check is the belt.
                self.pump_after_signout(
                    f"{_who} signed out on the {ctx.device}", ctx.user,
                    ctx.device, getattr(ctx, "token", "") or "")
                # The hazer test too; its timer's own check is the belt.
                ht = self.hazer_test
                if ht is not None:
                    ht.end_for_token(getattr(ctx, "token", "") or "",
                                     f"{_who} signed out on the "
                                     f"{ctx.device}", ctx.user, ctx.device)
                # The Fireball page's channels end here too, at once, not on
                # the page's next beat or the 0.25 s backstop (round-4
                # review, s28/s48): this screen's run, and on the show
                # machine (every session made here ended) any run.
                self.fireball_signout_cut(
                    f"{_who} signed out on the {ctx.device}", ctx)
            if ended:
                # Only this device's own hold (a hold belongs to the device
                # it came from), and only when a sign-in really ended: a
                # sign-out from somewhere else never lets go of another
                # screen's hold (review of PR #143, 1).
                try:
                    self.cancel_holds("the screen was signed out",
                                      device=ctx.device)
                except Exception:                # noqa: BLE001
                    pass
            return 200, {"ok": True, "text": "Signed out. This screen is "
                                             "view only now: Stop, Hold, "
                                             "Acknowledge and every disarm "
                                             "still work."}, {
                "Set-Cookie": (cookie % "") + "; Max-Age=0"}
        me = getattr(ctx, "session", None) or {}
        if name == "my-password":
            if not me.get("name"):
                return 403, {"error": "Sign in first."}, {}
            try:
                text = u.change_own_password(me["name"], body.get("old"),
                                             body.get("new"))
            except ValueError as e:
                return 400, {"error": str(e)}, {}
            return 200, {"ok": True, "text": text}, {}
        if name == "audit-verify":
            return (*self.audit_verify(),) + ({},)
        # The nightly upload's own check, before anything else can answer
        # (post() already refused it): only a SuperUser on this rack
        # screen, everyone else the words of a route that is not there,
        # never the role check's, which would name the setting.
        if users_mod.is_upload_route(name) and \
                not self.superuser_here(ctx):
            return 404, {"error": UPLOAD_REFUSED}, {}
        # Everything else changes users or settings: the show machine only.
        if not ctx.local:
            return 403, {"error": "Users and settings are changed on the "
                                  "show machine itself, not from here."}, {}
        perm = users_mod.REMOTE_ROUTES.get(name)
        if not u.may(me.get("role"), perm):
            return 403, {"error": f"Sign in as someone who may: "
                                  f"{users_mod.perm_label(perm)}. Nothing "
                                  f"was changed.", "role_refused": True}, {}
        by = self.rank(ctx)
        try:
            if name == "users":
                op = str(body.get("op") or "")
                who = body.get("name")
                # Every SuperUser change asks for the SuperUser's own
                # password again (verification review of #251, M3): a
                # SuperUser's screen left signed in is not enough.
                su_change = by == users_mod.SUPERUSER and (
                    (op in ("add", "role") and
                     body.get("role") == users_mod.SUPERUSER) or
                    (op in ("role", "password", "clear-password", "remove")
                     and u.role_of(who) == users_mod.SUPERUSER))
                if su_change and not u.confirm(
                        me.get("name"), body.get("my_password"), ctx.source):
                    self._audit_rank("superuser-password-refused", ctx,
                                     f"users {op} {who}")
                    return 403, {"error": UPLOAD_PASSWORD,
                                 "password_again": True}, {}
                if op == "confirm-superuser":
                    # A SuperUser this program wrote, reading as an admin
                    # (lockdown, or a record changed outside it), confirms
                    # themselves with their password, signed in on this
                    # rack screen (B1b).
                    if not (ctx.local and me.get("local") is True and
                            not getattr(ctx, "tailscale", False)):
                        raise ValueError("Confirm on the show PC's rack "
                                         "screen. Nothing was changed.")
                    text = u.confirm_superuser(me.get("name"),
                                               body.get("my_password"),
                                               ctx.source)
                elif op == "add":
                    text = u.add(who, body.get("role"), body.get("password"),
                                 by=by)
                elif op == "remove":
                    if str(who or "").lower() == str(me.get("name") or
                                                     "").lower():
                        raise ValueError("You cannot remove yourself while "
                                         "signed in.")
                    text = u.remove(who, by=by)
                elif op == "role":
                    text = u.set_role(who, body.get("role"), by=by)
                    if body.get("role") == users_mod.SUPERUSER:
                        self._audit_rank("superuser-set", ctx, str(who),
                                         "made a SuperUser by a SuperUser")
                elif op == "password":
                    text = u.set_password(who, body.get("password"), by=by)
                elif op == "clear-password":
                    text = u.clear_password(who, by=by)
                else:
                    raise ValueError("op has to be add, remove, role, "
                                     "password, clear-password or "
                                     "confirm-superuser.")
            elif name == "role-matrix":
                mx = body.get("matrix")
                if isinstance(mx, dict) and any(
                        isinstance(r, dict) and set(r) & set(
                            users_mod.SUPERUSER_PERMS) for r in mx.values()):
                    # Refused below with the words of any unknown row;
                    # written down here with who asked.
                    self._audit_rank("superuser-refused", ctx,
                                     "role matrix: the upload row")
                text = u.set_matrix(mx)
            elif name == "clear-lockouts":
                text = u.clear_lockouts()
            elif name == "idle-signout":
                text = u.set_idle(body.get("minutes"))
            elif name == "audit-settings":
                from . import auditsend
                # Every upload change asks for the SuperUser's password
                # again (review of #251, M3).
                if not u.confirm(me.get("name"), body.get("password"),
                                 ctx.source):
                    self._audit_rank("upload-password-refused", ctx,
                                     "audit-settings")
                    return 403, {"error": UPLOAD_PASSWORD}, {}
                ch = {k: body[k] for k in ("enabled", "url", "token", "time",
                                           "keep_days") if k in body}
                before, _e = auditsend.load_config(self.folder)
                auditsend.save_config(self.folder, ch)
                after, _e = auditsend.load_config(self.folder)
                said = [k for k in ("enabled", "url", "time", "keep_days")
                        if before.get(k) != after.get(k)]
                if ch.get("token"):
                    said.append("token")
                self._audit_rank(
                    "upload-settings", ctx, ", ".join(said) or "no change",
                    f"on {after.get('enabled')}, at {after.get('time')}, "
                    f"keep {after.get('keep_days')} days")
                text = "The audit upload settings were saved."
            elif name == "audit-upload-now":
                if not u.confirm(me.get("name"), body.get("password"),
                                 ctx.source):
                    self._audit_rank("upload-password-refused", ctx,
                                     "audit-upload-now")
                    return 403, {"error": UPLOAD_PASSWORD}, {}
                self._audit_rank("upload-now", ctx, "audit-upload-now")
                up = self.uploader
                if up is None:
                    raise ValueError("The audit upload is not running in "
                                     "this engine.")
                threading.Thread(target=up.run, kwargs={"force": True},
                                 daemon=True,
                                 name="ltcplay-audit-upload-now").start()
                jup = getattr(self, "journal_uploader", None)
                if jup is not None:
                    # Send now also tries the nights the server refused
                    # for good: it may have been updated since.
                    threading.Thread(target=jup.run,
                                     kwargs={"force": True,
                                             "retry_refused": True},
                                     daemon=True,
                                     name="ltcplay-journal-upload-now"
                                     ).start()
                text = ("Sending now, in the background. The status below "
                        "says how it went.")
            else:
                return 404, {"error": "no such thing here"}, {}
        except users_mod.RankRefused as e:
            # An admin asking for a SuperUser's change: refused, and the
            # audit log says who asked for what (never a password).
            self._audit_rank("superuser-refused", ctx, e.what)
            return 403, {"error": str(e), "role_refused": True}, {}
        except (ValueError, OSError) as e:
            return 400, {"error": str(e)}, {}
        return 200, {"ok": True, "text": text}, {}

    def firewall_view(self):
        """firewall_rule_state(), read at most every FIREWALL_READ_S."""
        now = self.clock()
        got = getattr(self, "_firewall_cache", None)
        if got is None or now - got[0] >= FIREWALL_READ_S:
            got = (now, firewall_rule_state(
                run=getattr(self, "_firewall_run", None),
                windows=getattr(self, "_firewall_windows", None),
                find=getattr(self, "_tool_find", None)))
            self._firewall_cache = got
        return got[1]

    def category_view(self, addr):
        """network_category(addr), read at most every FIREWALL_READ_S."""
        now = self.clock()
        got = getattr(self, "_category_cache", None)
        if got is None or got[1] != addr or now - got[0] >= FIREWALL_READ_S:
            got = (now, addr, network_category(
                addr, run=getattr(self, "_category_run", None),
                windows=getattr(self, "_firewall_windows", None),
                find=getattr(self, "_tool_find", None)))
            self._category_cache = got
        return got[2]

    def network_view(self):
        """The Show network card on the show PC (GET network, LOCAL_ONLY):
        the address saved, whether this engine listens on it, the firewall
        rule, the address to type on another machine, and whether a
        restart of the engine is needed. Read only."""
        try:
            saved = load_settings(self.folder)
            err = None
        except ValueError as e:
            saved, err = {}, str(e)
        addr = saved.get("show_network_address")
        listen = getattr(self, "listen", None) or {}
        addrs = list(listen.get("addresses") or [])
        port = listen.get("port") or FIXED_PORT
        on_saved = bool(addr) and addr in addrs
        fw_state, fw_text = self.firewall_view()
        lines = []
        if err:
            lines.append(err)
        elif not addr:
            lines.append("No show network address is saved, so only this "
                         "PC can open the page. Pick this PC's address on "
                         "the show network below and save it.")
        else:
            lines.append(f"Saved address: {addr}.")
        if addrs:
            lines.append("The engine is listening on " +
                         " and ".join(f"{a}:{port}" for a in addrs) + ".")
        else:
            lines.append("Where the engine is listening is not known.")
        why = str(listen.get("why") or "")
        if why:
            lines.append(why)
        restart = None
        if addr and not on_saved and addrs:
            reason = self.reload_engine_refusal()
            restart = {"needed": True, "offered": reason is None,
                       "why": reason or ""}
            lines.append(f"The engine is not listening on {addr} yet. "
                         f"Restart the engine between shows to use it.")
        lines.append(fw_text)
        category = None
        if fw_state != "none":
            if port != FIXED_PORT:
                # The installer's rule opens 7878 only (review of #164).
                lines.append(f"The engine runs on port {port}, but the "
                             f"firewall rule opens port {FIXED_PORT} only, "
                             f"so other machines are blocked. Set \"port\" "
                             f"back to {FIXED_PORT} in showpc.json.")
            if addr:
                category, cat_text = self.category_view(addr)
                if cat_text:
                    lines.append(cat_text)
        url = page_url(addr, port) if on_saved else None
        if url and fw_state in ("present", "none"):
            lines.append(f"On your Mac or iPad, on the same network, type "
                         f"{url}")
        elif url:
            lines.append(f"Once the firewall rule is there, type {url} on "
                         f"your Mac or iPad, on the same network.")
        return {"saved": addr, "error": err, "port": port,
                "candidates": address_candidates(),
                "listening": addrs, "on_saved": on_saved,
                "firewall": {"state": fw_state, "text": fw_text},
                "category": category,
                "url": url, "restart": restart, "lines": lines}

    def set_network(self, body):
        try:
            addr = check_show_address(body.get("address"))
            save_settings(self.folder, show_network_address=addr)
        except (ValueError, OSError) as e:
            return 400, {"error": str(e)}
        view = self.network_view()
        if view["on_saved"]:
            note = "Saved. The engine is already listening on it."
        elif os.path.isfile(os.path.join(settings_folder(), SHOWPC_FILE)):
            note = ("Saved. The engine starts listening on it after a "
                    "restart: press Restart the engine between shows.")
        else:
            note = ("Saved. Quit the Web ltcplay window and start it again "
                    "on the show network to use it.")
        return 200, dict(view, ok=True, note=note)

    # -- remote access over Tailscale (Jeff, 2026-11-12) ------------------
    def tailscale_logins(self):
        """The allow list (check_tailscale_logins), read at most every
        TAILSCALE_WHOIS_S. A file that cannot be read lets nobody in."""
        now = self.clock()
        got = getattr(self, "_ts_logins_cache", None)
        if got is None or now - got[0] >= TAILSCALE_WHOIS_S:
            try:
                logins = list(load_settings(self.folder).get(
                    "tailscale_logins") or [])
            except ValueError:
                logins = []
            got = (now, logins)
            self._ts_logins_cache = got
        return got[1]

    def tailscale_login(self, ip):
        """(login or None, why, seen) for the Tailscale peer at `ip`: its
        login, when this PC's own Tailscale names one AND it is on the
        allow list; `seen` is whatever login Tailscale named, for the
        audit. Asked of Tailscale at most every TAILSCALE_WHOIS_S per
        address. Fails closed: no answer, an error or an unlisted login is
        (None, TAILSCALE_LOGIN_WORDS, seen). Never raises."""
        login = ""
        try:
            now = self.clock()
            cache = getattr(self, "_ts_whois_cache", None)
            if cache is None:
                cache = self._ts_whois_cache = {}
            got = cache.get(ip)
            if got is None or now - got[0] >= TAILSCALE_WHOIS_S:
                fn = getattr(self, "_tailscale_whois", None) or \
                    tailscale_whois
                got = (now, fn(ip))
                cache[ip] = got
                if len(cache) > 256:
                    cache.pop(next(iter(cache)))
            ans = got[1]
            if isinstance(ans, str):
                ans = {"login": ans, "node": "", "tagged": False}
            ans = ans if isinstance(ans, dict) else {}
            login = str(ans.get("login") or "").strip().lower()
            if ans.get("tagged") or (login and not is_user_login(login)):
                # A tagged device, or no person's login: never in.
                self._tailscale_tagged_audit(ip, ans)
                return None, TAILSCALE_LOGIN_WORDS, \
                    login or TAILSCALE_TAGGED
            allowed = self.tailscale_logins()
            if login and login in allowed:
                return login, "", login
        except Exception:                        # noqa: BLE001
            pass
        return None, TAILSCALE_LOGIN_WORDS, login

    def _tailscale_tagged_audit(self, ip, ans):
        """One audit line "refused: tagged device" with its node name, at
        most every TAILSCALE_TAGGED_AUDIT_S per address. Never raises."""
        try:
            now = self.clock()
            seen = getattr(self, "_ts_tagged_said", None)
            if seen is None:
                seen = self._ts_tagged_said = {}
            if now - seen.get(ip, -1e18) < TAILSCALE_TAGGED_AUDIT_S:
                return
            seen[ip] = now
            if self.audit is not None:
                self.audit.event(
                    user="unsigned", surface="web", action="tailscale",
                    target=f"node={ans.get('node') or 'unknown'}",
                    result="refused", reason="tagged device",
                    source=f"Tailscale at {ip} "
                           f"({ans.get('login') or TAILSCALE_TAGGED})")
        except Exception:                        # noqa: BLE001
            pass

    def tailscale_view(self):
        """The Schedule tab's Remote access over Tailscale card on the show
        PC (GET tailscale, LOCAL_ONLY): on or off, the address to type,
        whether the engine listens on it, the firewall rule, and whether a
        restart is needed. A bold headline and up to three short bullets.
        Read only."""
        try:
            on = bool(load_settings(self.folder).get("tailscale_remote"))
            err = None
        except ValueError as e:
            on, err = False, str(e)
        listen = getattr(self, "listen", None) or {}
        port = listen.get("port") or FIXED_PORT
        ts_listen = listen.get("tailscale") or None
        found = self.tailscale_found()
        addr = found.get("address")
        url = page_url(ts_listen, port) if ts_listen else None
        # The URL by name (MagicDNS): the full name, the one a device
        # shared in from another tailnet can use. Shown second on the card:
        # it needs HTTPS, which Chrome tries first on a name (2026-11-19).
        names = [n for n in listen.get("tailscale_names") or [] if "." in n]
        name_url = f"http://{names[0]}:{port}/" if ts_listen and names \
            else None
        fw_state, fw_text = self.tailscale_firewall_view()
        restart = None
        detail = ""
        unsaved = getattr(self, "_tailscale_unsaved", "")
        # Two kinds of line (Jeff, 2026-11-19: "I can't tell if it's
        # telling me there is an error or just how this works"): a problem
        # (fix) needs someone to act, an info line only says how it works.
        # The card marks each; problems come first and an info line never
        # pushes one out.
        fix, info = [], []
        if unsaved and not ts_listen:
            head = "Closed now, setting not saved"
            fix = ["The settings file could not be written."]
            info = ["It opens again after a restart."]
        elif err:
            head = "Settings file cannot be read"
            fix = ["Fix ltcplay_remote.json in Settings and logs."]
        elif not on and not ts_listen:
            head = "Off: Tailscale cannot reach this"
            info = ["Turn on to open the page remotely.",
                    "Stop, Hold and disarm only, signed out."]
        elif not on:
            head = "Off: restart the engine"
            fix = ["Still listening until the engine restarts."]
            info = [TAILSCALE_RESTART_WHEN]
        elif found["state"] != "found" and not ts_listen:
            head = found["head"]
            fix = [b for b in found["bullets"] if b != TAILSCALE_NO_LISTEN]
            info = [b for b in found["bullets"] if b == TAILSCALE_NO_LISTEN]
        elif not ts_listen and listen.get("tailscale_why"):
            head = "Could not listen on Tailscale"
            fix = ["Restart Tailscale, then restart the engine."]
        elif not ts_listen:
            head = "On: restart the engine"
            fix = ["Restart the engine to start listening."]
            info = [TAILSCALE_RESTART_WHEN]
        else:
            head = "On: listening on Tailscale"
            info = [f"Type {url} on your device."]
            if addr and addr != ts_listen:
                fix.append("Tailscale address changed. Restart the engine.")
        if (on and not ts_listen and found["state"] == "found") or \
                (not on and ts_listen) or \
                (on and ts_listen and addr and addr != ts_listen):
            reason = self.reload_engine_refusal()
            restart = {"needed": True, "offered": reason is None,
                       "why": reason or ""}
        if (on or ts_listen) and self.tailscale_routes_view():
            # Never subnet routes or an exit node from here (cold review
            # of #244, M1): a security problem, first, whatever else is
            # said, with how to turn it off (2026-11-19).
            head = TAILSCALE_ROUTES_HEAD
            fix = [TAILSCALE_ROUTES_FIX] + fix
            detail = TAILSCALE_ROUTES_HOW
        if on and fw_state == "missing" and self.tailscale_setup_other():
            # Setup read another Windows account's settings (an elevated
            # account that is not this one), so it did not add the rule.
            fix.append("Setup ran from another Windows account.")
        elif on and fw_state not in ("present", "none"):
            fix.append(fw_text)
        elif not on and fw_state in ("present", "off", "wide"):
            # Removed by the installer, which needs Windows' permission.
            fix.append("Use the installer again to remove the rule.")
        try:
            logins = list(load_settings(self.folder).get(
                "tailscale_logins") or [])
        except ValueError:
            logins = []
        if on and not logins:
            fix.append("Nobody gets in: add Tailscale logins.")
        # Up to three lines in all: every problem first (at most three),
        # then info in what room is left.
        fix = fix[:3]
        info = info[:3 - len(fix)]
        return {"on": on, "error": err, "port": port, "logins": logins,
                "name_url": name_url,
                "names": list(listen.get("tailscale_names") or []),
                "found": found["state"], "address": addr,
                "listening": ts_listen, "url": url,
                "firewall": {"state": fw_state, "text": fw_text},
                "restart": restart, "head": head, "problems": fix,
                "info": info, "detail": detail, "bullets": fix + info}

    def tailscale_setup_other(self, read=None, env=None):
        """True when the installer last read the setting from another
        Windows account's LOCALAPPDATA than this engine's (TAILSCALE_SETUP_
        FILE, written by installer.iss TailscaleOn). False when it cannot
        be told. Never raises."""
        env = os.environ if env is None else env
        try:
            path = os.path.join(env.get("PROGRAMDATA") or r"C:\ProgramData",
                                "LTC Player", TAILSCALE_SETUP_FILE)
            text = (read or (lambda p: open(p, encoding="utf-8-sig",
                                            errors="replace").read()))(path)
            lines = [ln.strip() for ln in str(text).splitlines()]
            mine = str(env.get("LOCALAPPDATA") or "").strip()
            return bool(lines and mine and
                        os.path.normcase(lines[0].rstrip("\\/")) !=
                        os.path.normcase(mine.rstrip("\\/")))
        except Exception:                        # noqa: BLE001
            return False

    def tailscale_routes_view(self):
        """tailscale_routes(), asked at most every TAILSCALE_READ_S; True
        only when it says so. Never raises."""
        try:
            now = self.clock()
            got = getattr(self, "_ts_routes_cache", None)
            if got is None or now - got[0] >= TAILSCALE_READ_S:
                fn = getattr(self, "_tailscale_routes", None) or \
                    tailscale_routes
                got = (now, fn())
                self._ts_routes_cache = got
            return got[1] is True
        except Exception:                        # noqa: BLE001
            return False

    def tailscale_found(self):
        """find_tailscale(), asked at most every TAILSCALE_READ_S."""
        now = self.clock()
        got = getattr(self, "_tailscale_cache", None)
        if got is None or now - got[0] >= TAILSCALE_READ_S:
            fn = getattr(self, "_tailscale_find", None) or find_tailscale
            got = (now, fn())
            self._tailscale_cache = got
        return got[1]

    def tailscale_firewall_view(self):
        """tailscale_firewall_state(), read at most every FIREWALL_READ_S."""
        now = self.clock()
        got = getattr(self, "_ts_firewall_cache", None)
        if got is None or now - got[0] >= FIREWALL_READ_S:
            got = (now, tailscale_firewall_state(
                run=getattr(self, "_firewall_run", None),
                windows=getattr(self, "_firewall_windows", None),
                find=getattr(self, "_tool_find", None)))
            self._ts_firewall_cache = got
        return got[1]

    def set_tailscale(self, body, ctx):
        """POST tailscale {"on": true|false}, on the show PC only
        (LOCAL_ONLY; the role matrix's Settings row to turn it on,
        users.py). Only the JSON words true and false. Off closes the
        Tailscale door at once (close_tailscale_door), before anything is
        saved, during a show too; a save that then fails says so on the
        card. On is saved here and starts listening at the engine's next
        restart (Restart the engine, between shows with every flame group
        disarmed, refused during a show)."""
        if "logins" in body:
            return self.set_tailscale_logins(body, ctx)
        on = body.get("on")
        if not isinstance(on, bool):
            return 400, {"error": "on has to be true or false. Nothing was "
                                  "changed."}
        who = ctx.user or "unsigned"
        screen = ctx.screen
        if not on:
            # Off closes the Tailscale door FIRST, during a show too: it
            # only takes access away (cold review of #244, M1). A save that
            # fails below never leaves it open (verification, m2).
            close = getattr(self, "tailscale_close", None)
            if close is not None:
                try:
                    close()
                except Exception:                # noqa: BLE001
                    pass
            # And every Tailscale sign-in ends with it, saved or not.
            self._end_tailscale_sessions(None)
        try:
            save_settings(self.folder, tailscale_remote=on)
        except (ValueError, OSError) as e:
            self._tailscale_cache = None
            if on:
                return 409, {"error": f"{e} Nothing was changed."}
            self._tailscale_unsaved = str(e)
            return 500, dict(self.tailscale_view(), error=(
                "Tailscale closed now. Setting not saved."), detail=str(e))
        self._tailscale_unsaved = ""
        self._tailscale_cache = None
        self._journal(who, screen, "tailscale", "on" if on else "off",
                      f"{who} switched remote access over Tailscale "
                      f"{'ON' if on else 'OFF'} on the {screen}. "
                      + ("It takes effect when the engine restarts." if on
                         else "The Tailscale door is closed now."))
        view = self.tailscale_view()
        return 200, dict(view, ok=True,
                         note="Saved. Restart the engine to apply." if on
                         else "Off. Tailscale is closed now.")

    def _end_tailscale_sessions(self, keep_logins):
        """users.Users.end_tailscale, never raising: taking access away
        is never held up by it."""
        try:
            fn = getattr(self.users, "end_tailscale", None)
            return fn(keep_logins) if fn is not None else []
        except Exception:                        # noqa: BLE001
            return []

    def set_tailscale_logins(self, body, ctx):
        """POST tailscale {"logins": [...]}: the allow list of Tailscale
        logins, on the show PC only (LOCAL_ONLY; the role matrix's Users
        row, admin, users.classify). Saved whole; empty lets nobody in.
        Takes effect within TAILSCALE_WHOIS_S. Only who
        users.may_edit_tailscale_allowlist allows (a SuperUser, signed in
        on the show PC's rack screen)."""
        if not users_mod.may_edit_tailscale_allowlist(
                getattr(ctx, "session", None), ctx.local,
                bool(getattr(ctx, "tailscale", False))):
            return 403, {"error": f"Only a signed-in "
                                  f"{users_mod.TAILSCALE_ALLOWLIST_ROLE} on "
                                  f"the show PC may change who gets in. "
                                  f"Nothing was changed.",
                         "role_refused": True}
        try:
            logins = check_tailscale_logins(body.get("logins"))
            save_settings(self.folder, tailscale_logins=logins)
        except ValueError as e:
            return 400, {"error": f"{e} Nothing was changed."}
        except OSError as e:
            return 500, {"error": f"ltcplay_remote.json could not be "
                                  f"written ({e}). Nothing was changed."}
        self._ts_logins_cache = None
        self._ts_whois_cache = {}
        # A login taken off the list is signed out now, not only refused
        # at the door.
        self._end_tailscale_sessions(logins)
        who = ctx.user or "unsigned"
        self._journal(who, ctx.screen, "tailscale logins", "saved",
                      f"{who} set the Tailscale logins allowed in: "
                      f"{', '.join(logins) or 'nobody'}.")
        return 200, dict(self.tailscale_view(), ok=True,
                         note="Saved. Logins: " + str(len(logins)) + ".")

    def set_screen_arming(self, body, ctx):
        """POST screen-arming {"on": true|false}, on the show machine only
        (LOCAL_ONLY; the role matrix's Settings to turn it on, users.py).
        Only the JSON words true and false: anything else changes nothing
        (the lesson of PR #84). Turning it off lets every screen hold go."""
        on = body.get("on")
        if on is not True and on is not False:
            return 400, {"error": "on has to be true or false. Nothing was "
                                  "changed."}
        # Who: the signed-in person or "unsigned", never a name the caller
        # wrote in the body (review of PR #90, P3-4).
        who, screen = (ctx.user or "unsigned"), ctx.screen
        try:
            save_settings(self.folder, screen_arming=on)
        except ValueError as e:
            # Nothing was written (save_settings checks before writing).
            return 409, {"error": f"{e} Arming from a screen was not "
                                  f"changed."}
        except OSError as e:
            return 500, {"error": f"ltcplay_remote.json could not be "
                                  f"written ({e}). Arming from a screen "
                                  f"was not changed."}
        if not on:
            self.cancel_holds("arming from a screen was switched off")
            # A purge selection made from a device on the show network
            # needed this switch: it goes too (review of PR #90, P3-6).
            m = self.morning
            pg = getattr(m, "purge", None) if m is not None else None
            try:
                if pg is not None and pg.owner and \
                        pg.owner != "Rack screen":
                    pg.clear("arming from a screen was switched off")
            except Exception:                    # noqa: BLE001
                pass
        text = (f"Arming from a screen is ON. {SCREEN_ARMING_ENABLES}"
                if on else
                "Arming from a screen is OFF. Arm from the Stream Deck.")
        self._journal(who, screen, "screen arming",
                      "on" if on else "off",
                      f"{who} switched arming from a screen "
                      f"{'ON' if on else 'OFF'} on the {screen}.")
        return 200, {"ok": True, "enabled": on, "text": text}

    def _booth_notes(self):
        """How many of the recorded booth notes this machine has, for the
        rack screen's booth line (boothaudio.notes_view): the booth
        player's own files and folders, or with no player the folders a
        note would be looked for in. None when it cannot be said."""
        try:
            from . import boothaudio
            view = getattr(self.alerts.booth, "notes", None)
            if callable(view):
                return view()
            return boothaudio.notes_view(
                {}, boothaudio.note_folders(self.folder))
        except Exception:                        # noqa: BLE001
            return None

    def _alert_tick(self):
        """After each scheduler tick, on the scheduler's thread: wakes the
        booth worker and returns at once. The work itself (the booth
        re-sound's device lookup and file read) is the worker's, so a slow
        disk or device never stalls a scheduler tick (review of PR #133,
        4)."""
        if self._alert_stop.is_set():
            return
        self._booth_wake.set()
        with self._alert_lock:
            self._start_alert_workers()

    def _start_alert_workers(self):
        """Called with _alert_lock held: one booth worker, ever, whichever
        thread ticks first (a second one could sound a note twice)."""
        if self._booth_thread is None:
            self._booth_thread = threading.Thread(
                target=self._worker, daemon=True,
                args=(self._booth_wake, self._booth_work),
                name="ltcplay-alert-booth")
            self._booth_thread.start()

    def _worker(self, wake, work):
        while True:
            wake.wait()
            wake.clear()
            if self._alert_stop.is_set():
                return
            work()

    def close_alerts(self):
        """Stop the alert worker (web.serve's server_close)."""
        self._alert_stop.set()
        self._booth_wake.set()

    def _booth_work(self):
        """The booth note again for alerts still open. Never raises."""
        self._frame_timing_work()
        self._self_disarm_work()
        self._follow_work()
        try:
            self.alerts.tick()
        except Exception:                        # noqa: BLE001
            pass

    def rig_health(self):
        """righealth.summary() of this engine as it is now: (sentence,
        items). Display only: reads what the rack screen already shows.
        Never raises."""
        from . import righealth
        try:
            try:
                cs = self.control.state() or {}
            except Exception:                    # noqa: BLE001
                cs = {}
            try:
                fl = self.flame_status.view() if self.flame_status else None
            except Exception:                    # noqa: BLE001
                fl = None
            clk = cs.get("clock")
            if isinstance(clk, dict):
                # Where a held frame can go (TimecodeOut.held_dests): never
                # said to be held for MadMapper when it cannot be.
                clk = dict(clk, held_to=None)
                try:
                    out = getattr(getattr(self.control.session, "clock",
                                          None), "out", None)
                    held = getattr(out, "held_dests", None)
                    if callable(held):
                        clk["held_to"] = [str(lb) for lb, _ip in held()]
                except Exception:                # noqa: BLE001
                    pass
            return righealth.summary(
                lamps=self.subsystems(cs), clock=clk,
                madmapper=self.madmapper_link(False),
                beyond=self.beyond_link(), flames=fl,
                announce=self.announce_view())
        except Exception as e:                   # noqa: BLE001
            return (f"The rig's state could not be read "
                    f"({type(e).__name__}).", [])

    def _resume_health(self, r, who, screen):
        """A Resume that went through says, in plain words, how every
        subsystem stands (Jeff's field report, 2026-10-28, for Reset; Reset
        is removed, Jeff, 2026-10-30, and Resume is what carries on after a
        Stop or a Hold now), in its answer and in the journal. A refused
        Resume is answered as before. Never raises."""
        try:
            if not isinstance(r, dict) or not r.get("ok"):
                return r
            text, items = self.rig_health()
            said = str(r.get("text") or "").strip()
            out = dict(r, text=" ".join(x for x in (said, text) if x),
                       health=items)
            self._journal(who, screen, "resume", "rig state",
                          f"After {who or 'someone'}'s Resume on the "
                          f"{screen}: {text}",
                          fault=any(i.get("ok") is False for i in items))
            return out
        except Exception:                        # noqa: BLE001
            return r

    def _follow_work(self):
        """Is MadMapper following the show's timecode (madmapperwatch.
        FollowCheck)? On the alert worker, after each scheduler tick: a
        display only "follow" alert (alerts.DISPLAY_ONLY: no booth note,
        no pulse, never holds a show, never on the Stream Deck) once the
        timecode has moved for the heartbeat block's follow_s with no
        heartbeat from MadMapper, cleared when the heartbeat arrives.
        Only with a "madmapper.heartbeat" block; never while MadMapper is
        not running (its own alert). Sends nothing anywhere. Never
        raises."""
        try:
            from . import madmapperwatch as mmw
            wd = self.madmapper_heartbeat
            cfg = self.madmapper_heartbeat_cfg
            if wd is None or cfg is None:
                return
            if self._follow is None:
                self._follow = mmw.FollowCheck(clock=self.clock)
            fc = self._follow
            aid = self._follow_alert_id
            if fc.raised and aid is not None and \
                    not any(a.id == aid for a in self.alerts.open()):
                fc.dropped()
                self._follow_alert_id = None
            _length, pos = mmw.show_reading(
                getattr(self.control, "session", None))
            w = self.madmapper_watch
            link = w.state().get("link") if w is not None else "unknown"
            can = not getattr(wd, "bind_error", None) and link != "lost"
            what = fc.step(pos, wd.heard_age_s(),
                           float(getattr(cfg, "timeout_s", 3.0) or 3.0),
                           float(getattr(cfg, "follow_s", 5.0) or 5.0), can)
            if what == "raise":
                a = self.alerts.raise_("follow", mmw.FOLLOW_TEXT)
                self._follow_alert_id = getattr(a, "id", None)
            elif what == "clear":
                aid, self._follow_alert_id = self._follow_alert_id, None
                self._journal("system", "engine", "video", "following",
                              "MadMapper is following timecode again: its "
                              "heartbeat arrived.")
                if aid is not None and any(a.id == aid
                                           for a in self.alerts.open()):
                    # Only the one raised here, by its id.
                    self.alerts.clear(id=aid, who="LTC Player",
                                      action="Confirm", screen="engine")
        except Exception:                        # noqa: BLE001
            pass

    def _flame_link(self):
        get = self.flame_link_get
        try:
            return get() if get is not None else None
        except Exception:                        # noqa: BLE001
            return None

    # A headline, bullets and the numbers behind More (Jeff, 2026-11-11:
    # less prose); the rack screen's Details shows the lines (opText).
    TIMING_TEXT = ("Flame frames late, last hour: {n}.\n"
                   "- Why: A flame pulse may be cut short.\n"
                   "- The show carries on. Nothing was changed.\n"
                   "- {last}\n"
                   "\n"
                   "More: worst {w} ms between two frames to flamesafe. "
                   "flamesafe holds a fire value for {lim} ms after the "
                   "last frame (its fire_hold_ms). Counted here only while "
                   "a flame can fire: a show, a Hold, a purge or test, "
                   "Programming, the Fireball page.")
    TIMING_AUTO = "Clears by itself after an hour."
    TIMING_CLICK = "A gap over {big} ms: acknowledge it."
    # A gap this long (ms) keeps the alert open until a person
    # acknowledges it; shorter ones clear by themselves once the last hour
    # has none (Jeff, 2026-11-18). Display only either way.
    TIMING_CLICK_MS = 250

    # After a Stop, a Hold or a disarm sent from here, a group going down
    # this soon is that press's doing, not flamesafe's own.
    SELF_DISARM_QUIET_S = 5.0
    # flamesafe's own reason for a group the show's Stop (or any disarm
    # sent from this engine through the flame link) took down: commanded,
    # not flamesafe's own doing. The selftest holds it to flamesafe's
    # words (composer.ABORT_DISARMED).
    STOP_DISARMED = "Disarmed by the show's Stop"

    def _self_disarm_work(self):
        """A flame group that was armed and is not any more while the
        Stream Deck still asks for it was taken down by flamesafe itself
        (the show program stopped answering for 500 ms, a fault, a
        lockout), not by a person: a "flames" alert on every screen names
        the groups and flamesafe's own reason (Jeff, 2026-12-08: if
        something gets disarmed automatically, the operator should know.
        Show PC, 12-04 to 12-07: five engine freezes disarmed armed
        groups, and the only sign was the Stream Deck's flashing keys).
        A group a person disarmed is no longer asked for; one flamesafe
        says the show's Stop took down (STOP_DISARMED) was commanded; and
        a Stop, Hold or disarm sent from here in the last
        SELF_DISARM_QUIET_S is that press's own. The alert clears by itself once every group it names
        is armed again or no longer asked for. On the alert worker; sends
        nothing anywhere. Never raises."""
        try:
            fs = self.flame_status
            fl = fs.view() if fs is not None else None
            if not fl or fl.get("stale"):
                return                   # not known: neither raise nor clear
            now = {g["name"]: (g.get("armed") == "armed", bool(g.get(
                "wanted")), str(g.get("reason") or ""))
                for g in fl.get("groups") or []}
            was, self._flames_seen = self._flames_seen, now
            up = self._self_disarm
            if up is not None:
                aid, names = up
                if not any(a.id == aid for a in self.alerts.open()):
                    self._self_disarm = None     # acknowledged
                elif all(now.get(n, (False, False))[0] or
                         not now.get(n, (False, False))[1] for n in names):
                    self._self_disarm = None
                    self.alerts.clear(kind="flames", id=aid,
                                      action="Confirm",
                                      who="LTC Player (the groups are "
                                          "armed again, or disarmed by a "
                                          "person)", screen="engine")
            if was is None:
                return
            down = [n for n, (armed, wanted, r) in now.items()
                    if was.get(n, (False,))[0] and not armed and wanted
                    and not r.startswith(self.STOP_DISARMED)]
            if not down:
                return
            mono = self.clock()
            with self._arm_lock:
                cuts = [c for c in self._arm_cut.values() if c is not None]
            if any(0 <= mono - c[0] <= self.SELF_DISARM_QUIET_S
                   for c in cuts):
                return                   # a Stop, Hold or disarm from here
            why = "; ".join(sorted({now[n][2] for n in down if now[n][2]}))
            text = (f"Flames DISARMED by flamesafe: {', '.join(down)}"
                    + (f" ({why})" if why else "")
                    + ". Disarm, then hold to arm.")
            a = self.alerts.raise_("flames", text)
            self._self_disarm = (getattr(a, "id", None), tuple(down))
        except Exception:                        # noqa: BLE001
            pass

    def _frame_timing_work(self):
        """Flame frames late (flamelink.FrameTiming, 2026-10-29): on the
        alert worker, a display only "timing" alert (alerts.DISPLAY_ONLY:
        shown and journaled, no booth note, never holds a show) each time
        the last hour has more frames over flamesafe's fire_hold_ms IN A
        FIRE WINDOW (a show, a Hold, a purge or test, Programming, the
        Fireball page, or a state the link could not read) than when it
        was last raised (Jeff, 2026-11-18). Late frames outside one are
        still counted, journaled and on the Flame timing line, never an
        alert. It clears by itself once the last hour has no such frame,
        unless one was over TIMING_CLICK_MS: that one stays until a person
        acknowledges it. Sends nothing anywhere. Never raises."""
        try:
            link = self._flame_link()
            if link is None:
                return
            if link is not self._timing_link:
                # Another link (never at run time today; web.serve sets it
                # once): its counts start again, so nothing it says can
                # clear the alert the last one raised.
                self._timing_link = link
                self._timing_last_t = None
                self._timing_said = 0
            newest = None
            reader = getattr(link, "late_fire_hour", None)
            if reader is not None:
                got = reader()
                if got is None:
                    # Unreadable: never taken for "none late", so it
                    # neither raises nor clears.
                    return
                n, worst, newest = got
            else:
                # A link that cannot tell the fire window: every late frame
                # counts (unknown is a fire window).
                n, worst = link.late_last_hour()
            aid = self._timing_alert_id
            up = aid is not None and \
                any(a.id == aid for a in self.alerts.open())
            if not up:
                self._timing_alert_id = None
                self._timing_keep = False
            # A late frame newer than the last one handled is new, even
            # when older ones left the hour as fast (a steady rate).
            new = newest is not None and (self._timing_last_t is None or
                                          newest[0] > self._timing_last_t)
            if n > self._timing_said or new:
                # The limit from the link itself: this module never
                # imports the flame link (the GPL wall).
                lim = (link.timing_view() or {}).get("limit_ms", 100)
                if worst > self.TIMING_CLICK_MS or \
                        (new and newest[1] > self.TIMING_CLICK_MS):
                    self._timing_keep = True
                last = self.TIMING_CLICK.format(big=self.TIMING_CLICK_MS) \
                    if self._timing_keep else self.TIMING_AUTO
                a = self.alerts.raise_("timing", self.TIMING_TEXT.format(
                    n=n, w=f"{worst:.0f}", lim=lim, last=last))
                self._timing_alert_id = getattr(a, "id", None)
                self._timing_alert_link = link
            elif n == 0 and up and not self._timing_keep and \
                    reader is not None and self._timing_alert_link is link:
                # The hour it describes is over: cleared here, only the one
                # raised here, by its id, from the same link's counts.
                self._timing_alert_id = None
                self.alerts.clear(id=aid, who="LTC Player",
                                  action="Confirm", screen="engine")
            if newest is not None:
                self._timing_last_t = newest[0]
            self._timing_said = n
        except Exception:                        # noqa: BLE001
            pass

    # -- announcements (announce.py) ----------------------------------------
    ANNOUNCE_OFF = ("Announcements are not running in this engine. LTC "
                    "Player starts them with ltcplay_announce.json in the "
                    "settings folder; restart LTC Player once it is there.")

    @property
    def announce(self):
        return self._announce

    @announce.setter
    def announce(self, ann):
        """Attach the announcements service: its view is read once now (at
        startup, not on a request) and then every ANNOUNCE_VIEW_S on a
        thread of its own."""
        self._announce = ann
        self._ann_cache = None
        if ann is None:
            return
        self._ann_refresh()
        if self._ann_thread is None:
            self._ann_thread = threading.Thread(
                target=self._ann_loop, daemon=True,
                name="ltcplay-announce-view")
            self._ann_thread.start()

    def _ann_loop(self):
        while True:
            time.sleep(ANNOUNCE_VIEW_S)
            if self._announce is not None:
                self._ann_refresh()

    @staticmethod
    def _ann_view_from(st):
        return {"configured": True, "ok": bool(st.get("ok")),
                "error": st.get("error"), "device": st.get("device"),
                "device_set": bool(st.get("device_set")),
                "device_available": bool(st.get("device_available")),
                "device_reason": st.get("device_reason"),
                "hostapi": st.get("hostapi"),
                "route": st.get("route"),
                "route_ok": bool((st.get("route") or {}).get("ok")),
                "last_sent": st.get("last_sent"),
                "over_show": bool(st.get("over_show")),
                "held_failed": st.get("held_failed"),
                "items": [{k: i.get(k) for k in
                           ("id", "name", "available", "missing", "reason",
                            "length_s")}
                          for i in st.get("announcements") or []],
                "playing": st.get("playing")}

    def _ann_refresh(self, st=None):
        """The view, from the service's own status (which takes its lock
        and asks the audio system for the device): only ever called off
        the status and deck-input paths (the view thread, attaching, and a
        press's own route). Never raises."""
        ann = self._announce
        if ann is None:
            return
        try:
            v = self._ann_view_from(st if st is not None else ann.status())
        except Exception as e:                   # noqa: BLE001
            # Not a fact about what plays: stale, so nothing reads it as
            # "nothing is playing" (final review of #129).
            v = {"configured": True, "ok": False, "stale": True,
                 "error": f"Announcement status unavailable: it could not "
                          f"be read ({type(e).__name__}: {e}).",
                 "items": [], "playing": None}
        self._ann_cache = (self.clock(), v)

    def announce_view(self):
        """The rack screen's and the Stream Deck's view of the three
        announcements: each one ready, or "recording missing", or why not;
        the output device; what is playing and whether it Held the
        schedule; a Hold whose announcement then failed. The last snapshot
        the view thread made: never the service's lock, never the audio
        system, on this path. Display only; never raises."""
        if self._announce is None:
            return {"configured": False, "why": self.ANNOUNCE_OFF}
        c = self._ann_cache
        if c is None:
            return {"configured": True, "ok": False, "stale": True,
                    "error": "Announcement status unavailable: still being "
                             "read.", "items": [], "playing": None}
        age = max(0.0, self.clock() - c[0])
        v = dict(c[1], age_s=round(age, 1))
        if age > ANNOUNCE_STALE_S:
            # The view thread has not refreshed it (a hung audio query, a
            # stuck lock): never a stale PLAYING or ready (review of PR
            # #129, second round, 7). Stop stays pressable.
            v.update(ok=False, stale=True, playing=None, held_failed=None,
                     error=f"Announcement status unavailable: not read for "
                           f"{age:.0f} s.")
        return v

    def announce_hold(self, sched):
        """The hold_requester web.serve gives the announcements: the
        scheduler's hold_for_announcement (which, under its own lock and
        after its own tick, holds nothing while a show is running), then,
        only when the schedule really is on Hold, what the operator's own
        Hold does for safety at once: live flame programming
        cut, every laser disarmed (press(); review of PR
        #129, second round, 3). A running show is never touched."""
        def hold(who, screen, detail=None):
            refusal, epoch = sched.hold_for_announcement(who, screen,
                                                         detail=detail)
            if refusal:
                return refusal, epoch
            # The state checked and the cuts made under the scheduler's
            # own lock (re-entrant; none of them waits): a Start now
            # landing between the Hold and here leaves a running show
            # untouched (delta review of #129, 3).
            locked = getattr(sched, "_locked", None)
            held = False
            with (locked() if locked is not None
                  else contextlib.nullcontext()):
                m = getattr(sched, "machine", None)
                if m is not None and m.state == "HOLD":
                    held = True
                    why = (f"{who or 'someone'} held the schedule for an "
                           f"announcement on the {screen}")
                    self.purge_cut_now()
                    self.timed_purge_cut(why, who, screen)
                    self.live_flame_cut(why, who, screen)
                    self._lasers_disarm_now(who, screen, "announcement")
            if held:
                # Programming playback on the show audio (playhead.py,
                # #142): the operator's Hold is its Pause, so the music
                # freezes rather than play on under the announcement. The
                # same hook the Hold press uses, outside the scheduler's
                # lock. A scheduled show is never this (programming()).
                self._announce_pauses_programming(who, screen)
            return refusal, epoch
        return hold

    def _announce_pauses_programming(self, who, screen):
        """Pause Programming playback for an announcement's Hold, as the
        Hold press does (remote.press, playhead.hold_press). Never
        raises: the announcement still plays if the pause fails, and the
        journal says so."""
        ph = getattr(self, "playhead", None)
        try:
            if ph is None or not (self.programming()[0] and ph.active()):
                return
        except Exception:                        # noqa: BLE001
            return
        try:
            said = ph.hold_press(who, screen)
            fault = False
        except Exception as e:                   # noqa: BLE001
            said = (f"Programming playback did NOT pause "
                    f"({type(e).__name__}: {e}). Press Pause on the "
                    f"Programming screen.")
            fault = True
        try:
            self._journal(who, screen, "hold", "fault" if fault else "done",
                          f"An announcement held the schedule on the "
                          f"{screen}. {said}", fault=fault)
        except Exception:                        # noqa: BLE001
            pass

    def _ann_press_begin(self, name):
        """The laser arm told a Hold-like press is under way (a Play), or
        None. Never raises."""
        la = getattr(self.morning, "laser_arm", None) \
            if name == "announce-play" else None
        if la is None:
            return None
        try:
            la.press_begin()
            return la
        except Exception:                        # noqa: BLE001
            return None

    @staticmethod
    def _ann_press_end(la):
        if la is None:
            return
        try:
            la.press_end()
        except Exception:                        # noqa: BLE001
            pass

    def announce_post(self, name, body, ctx):
        """POST announce-play {"id"} and announce-stop: one press each, from
        the show machine (the rack screen, or the Stream Deck process, which
        names itself and its chosen operator) or, since 2026-11-29, a
        signed-in device on the show network (the phone page; the role
        matrix's show row gates a Play before this is reached). Who is the signed-in person,
        the deck's operator, or the surface itself. Every refusal is a
        sentence; nothing here ever disarms, stops or latches anything, and
        Stop ends only the announcement's audio (the schedule's Hold, if it
        held one, stays until Resume)."""
        ann = self.announce
        if ann is None:
            return 409, {"error": self.ANNOUNCE_OFF + " Nothing was "
                                                      "changed."}
        who, screen, surface = self._actor(ctx, body)
        if not who:
            who, surface = screen, True
        if name == "announce-play":
            # A Play acts on what the page shows (which recordings are
            # there, what is playing): refused on a stale page, like Start
            # now. Stop only takes something away and is never refused.
            why = self._stale(body)
            if why:
                return 409, {"error": why, "stale": True}
        # A Play may put the schedule on Hold, and a Hold disarms every
        # laser: the laser arm is told a Hold-like press is under way before
        # any work and until its answer is made, exactly as for the
        # operator's own Hold (press(); review of PR #87, P2-2), so an arm
        # confirmed in that window is refused.
        arm = self._ann_press_begin(name)
        try:
            if name == "announce-play":
                st = ann.play(str(body.get("id") or ""), who, screen,
                              surface=surface)
                p = st.get("playing") or {}
                text = (f"{p.get('name') or 'The announcement'} was sent: "
                        f"{sent_words(p.get('sent'))}. "
                        + ("The schedule is held for it; press Resume when "
                           "you are ready to carry on."
                           if p.get("held_schedule") else
                           p.get("note") or
                           "It plays over the show; nothing was paused or "
                           "stopped."))
            else:
                st = ann.stop(who, screen, surface=surface)
                text = ("The announcement was stopped. Nothing else was "
                        "changed.")
        except ValueError as e:
            self._ann_refresh()
            return 409, {"error": str(e), "announce": self.announce_view()}
        except Exception as e:                   # noqa: BLE001
            self._ann_refresh()
            return 500, {"error": f"The announcement press failed "
                                  f"({type(e).__name__}: {e}). Nothing "
                                  f"else was changed."}
        finally:
            self._ann_press_end(arm)
        self._ann_refresh(st if isinstance(st, dict) else None)
        return 200, {"ok": True, "text": text,
                     "announce": self.announce_view()}

    def announce_outputs(self):
        """GET announce-outputs: the picker's list, every output on this PC
        with its audio system and channel count, and which one is picked
        (Jeff's field report, 2026-10-28, item 10). The show machine only.
        Display only: picking is announce-output."""
        ann = self.announce
        if ann is None:
            return 409, {"error": self.ANNOUNCE_OFF}
        try:
            outs = ann.outputs()
        except ValueError as e:
            return 409, {"error": str(e)}
        except Exception as e:                   # noqa: BLE001
            return 500, {"error": f"The outputs could not be listed "
                                  f"({type(e).__name__}: {e})."}
        return 200, {"outputs": outs, "device": ann.device_name or "",
                     "hostapi": ann.options.get("hostapi")}

    def announce_output(self, body, ctx):
        """POST announce-output {"device": name, "hostapi": name or null}:
        the announcement's own output, used while the show audio is not
        running, saved to ltcplay_announce.json and used at once. The show
        machine only (LOCAL_ONLY), Settings permission (users.py), the
        same as the other settings here. "" clears it."""
        ann = self.announce
        if ann is None:
            return 409, {"error": self.ANNOUNCE_OFF + " Nothing was "
                                                      "changed."}
        who = ctx.user or "unsigned"
        try:
            text = ann.save_device(body.get("device"), body.get("hostapi"),
                                   who=who, screen=ctx.screen)
        except ValueError as e:
            return 409, {"error": str(e)}
        except OSError as e:
            return 500, {"error": f"ltcplay_announce.json could not be "
                                  f"written ({e}). Nothing was changed."}
        self._ann_refresh()
        return 200, {"ok": True, "text": text,
                     "announce": self.announce_view()}

    def announce_test_tone(self, ctx):
        """POST announce-test-tone: 1 s of a soft 440 Hz at -20 dBFS through
        the route and output an announcement would use now (Jeff's field
        report, 2026-10-28), so the route is checked with no recording.
        The show machine only (LOCAL_ONLY), Settings permission; never
        during a show; never Holds anything."""
        ann = self.announce
        if ann is None:
            return 409, {"error": self.ANNOUNCE_OFF + " Nothing was "
                                                      "changed."}
        who = ctx.user or "unsigned"
        try:
            st = ann.test_tone(who, ctx.screen or "Rack screen")
        except ValueError as e:
            self._ann_refresh()
            return 409, {"error": str(e), "announce": self.announce_view()}
        except Exception as e:                   # noqa: BLE001
            self._ann_refresh()
            return 500, {"error": f"The test tone failed ({type(e).__name__}"
                                  f": {e}). Nothing else was changed."}
        self._ann_refresh(st)
        p = st.get("playing") or {}
        return 200, {"ok": True,
                     "text": f"Test tone sent: {sent_words(p.get('sent'))}. "
                             f"Listen for it; nothing was held.",
                     "announce": self.announce_view()}

    # -- pre-show audio (preshow_audio.py, Jeff 2026-11-12) -------------------
    PRESHOW_OFF = ("Pre-show audio needs the announcements and the schedule "
                   "running in this engine.")

    def preshow_audio_view(self):
        """The Schedule tab's Pre-show audio card. Memory only; never
        raises."""
        pa = self.preshow_audio
        if pa is None:
            return {"available": False, "on": False, "why": self.PRESHOW_OFF}
        try:
            return pa.view()
        except Exception as e:                   # noqa: BLE001
            return {"available": True, "on": False,
                    "error": f"{type(e).__name__}: {e}"}

    def preshow_audio_get(self, ctx):
        """GET preshow-audio: the card, the chosen file read again, and the
        files to choose from (the WAV files the announcements know), with
        their paths. The show machine only, and the same Settings
        permission as its POST: no file path goes to anyone else."""
        pa = self.preshow_audio
        if pa is None:
            return 409, {"error": self.PRESHOW_OFF}
        u = getattr(self, "users", None)
        if self.users_active():
            me = getattr(ctx, "session", None) or {}
            if not u.may(me.get("role"), "settings"):
                return 403, {"error": "Pre-show audio is set by someone "
                                      "signed in who may change Settings."}
        try:
            pa.recheck()
            return 200, dict(pa.view(), file=pa.file or "",
                             choices=pa.choices())
        except Exception as e:                   # noqa: BLE001
            return 500, {"error": f"The files could not be listed "
                                  f"({type(e).__name__}: {e})."}

    def preshow_audio_post(self, body, ctx):
        """POST preshow-audio {"on": true or false, "file": path}: saved to
        ltcplay_preshow_audio.json and used at once. The show machine only
        (LOCAL_ONLY), Settings permission (users.py)."""
        pa = self.preshow_audio
        if pa is None:
            return 409, {"error": self.PRESHOW_OFF + " Nothing was changed."}
        who = ctx.user or "unsigned"
        screen = ctx.screen or "Rack screen"
        try:
            text = pa.save(body.get("on"), body.get("file"), who=who,
                           screen=screen)
        except ValueError as e:
            return 409, {"error": str(e), "preshow_audio": pa.view()}
        except OSError as e:
            return 500, {"error": f"The pre-show audio setting could not be "
                                  f"saved ({e}). Nothing was changed."}
        self._journal(who, screen, "pre-show audio", "saved",
                      f"{who} set pre-show audio on the {screen}. {text}")
        return 200, {"ok": True, "text": text, "preshow_audio": pa.view()}

    # -- the Booth speaker card (boothcard.py, Jeff 2026-11-19) -------------
    BOOTH_STATES_REFUSED = ("SHOW", "PAUSED", "HOLD")

    def _booth_sd(self):
        sd = self.booth_sd
        if sd is None:
            sd = getattr(self.alerts.booth, "_sd", None)
        if sd is None:
            from . import boothaudio
            sd = boothaudio._import_sounddevice()
        return sd

    def _booth_block_on_disk(self):
        """(the booth_alert block as ltcplay_remote.json has it now, or
        None, and the file's path), or ValueError with a plain sentence."""
        path = os.path.join(self.folder or settings_folder(), SETTINGS_FILE)
        if not os.path.exists(path):
            return None, path
        try:
            with open(path, encoding="utf-8-sig") as fh:
                doc = json.load(fh)
        except (OSError, ValueError) as e:
            raise ValueError(f"{path} could not be read ({e}). Nothing was "
                             f"changed.")
        if not isinstance(doc, dict):
            raise ValueError(f"{path} is not a settings object. Nothing was "
                             f"changed.")
        return doc.get("booth_alert"), path

    # The engine's restart sentences (show_busy_reason, restart_refusal),
    # said for a booth speaker press: the reason kept, the "then restart"
    # part told as what the operator pressed (integration of #279 and #280).
    BOOTH_RESTART_WORDS = (
        ("Restart the engine between shows", "{Act} between shows"),
        ("Restart the engine only after", "{Act} only after"),
        ("a restart is known to be safe in", "this is known to be safe in"),
        ("before you restart.", "before you {act}."),
        ("then restart.", "then {act}."),
        ("Whether the engine may restart could not be checked",
         "Whether you may {act} could not be checked"),
    )

    def _booth_words(self, why, act):
        """A restart refusal's sentence said for the booth speaker press
        `act` ("change the booth speaker", "play the Test note"): the same
        reason and what to do, never "restart". A sentence still about a
        restart is left out, and the operator is told to try between
        shows."""
        why = str(why or "")
        for a, b in self.BOOTH_RESTART_WORDS:
            why = why.replace(a, b.format(act=act, Act=act[:1].upper()
                                          + act[1:]))
        if "restart" not in why.lower():
            return why
        keep = [x for x in re.split(r"(?<=\.)\s+", why)
                if x and "restart" not in x.lower()]
        return " ".join(keep + [f"{act[:1].upper() + act[1:]} between "
                                f"shows, with show control off."])

    def _booth_show_refusal(self, act="change the booth speaker"):
        """Why the booth speaker may not be changed (or its Test note
        played: `act`) now, or "": while a show is live or running, a Hold
        included, show control on or a show file starting, or when that
        cannot be read (fails closed). The true reason, from
        show_busy_reason, said for this press."""
        Act = act[:1].upper() + act[1:]
        left = ("the booth speaker was left as it is"
                if act == "change the booth speaker" else
                f"you may not {act} now")
        try:
            why = self.show_busy_reason()
            if why:
                return self._booth_words(why, act)
            if self.schedule is not None:
                st = self._show_live_state()
                if st is None:
                    return f"The show's state could not be read, so {left}."
                if st in self.BOOTH_STATES_REFUSED:
                    return (f"A show is live or on Hold. {Act} between "
                            f"shows.")
        except Exception as e:                   # noqa: BLE001
            return (f"The show's state could not be read "
                    f"({type(e).__name__}), so {left}.")
        return ""

    def _booth_test_refusal(self):
        """Why the Test note may not play now, or "": everything that
        refuses Reload engine (a show running, an announcement, a flame
        group armed or not known, live flame, the Fireball page, a purge, a
        laser test or arm), a Hold, the hazer test, cleaning or the fuel
        pump, said as a Test note's refusal, never a restart's. Fails
        closed."""
        act = "play the Test note"
        why = self._booth_show_refusal(act)
        if why:
            return why
        why = self.restart_refusal()
        if why:
            return self._booth_words(why, act)
        try:
            ht = self.hazer_test
            if ht is not None and ht.on():
                return "The hazer test is on. Turn it off first."
            cl = self.cleaning
            if cl is not None and cl.active():
                return "Wave flamer cleaning is running. Stop it first."
            pm = self.pump
            if pm is not None and pm.on():
                return "The fuel pump is on. Turn it off first."
        except Exception as e:                   # noqa: BLE001
            return (f"Whether a test is on could not be checked "
                    f"({type(e).__name__}).")
        return ""

    def _booth_reserved(self, outs):
        """boothcard.Reserved: the outputs a booth note must never play on
        (cold review of #280, P2-1). The announcements' show_outputs (Main
        L/R unless their file says otherwise) and every stem's and the
        timecode's outputs on each show audio device, from the running
        show and every show file in the show folder; outputs 1 and 2 of
        the announcements' own output. This PC's default output is unsure
        (MadMapper's show audio plays there), and so is every device when
        the show folder or a show file's audio cannot be read. Never
        raises: anything not known is unsure."""
        from . import boothcard
        res = boothcard.Reserved()
        try:
            ann = self.announce
            show_outs = (1, 2)
            if ann is not None:
                show_outs = tuple((getattr(ann, "options", None) or {})
                                  .get("show_outputs") or (1, 2))
                own = getattr(ann, "device_name", "") or ""
                if own:
                    res.add(own, (1, 2), "the announcements' own output")
            why_show = "the show audio"
            why_ann = "the announcements (on the show audio)"

            def add_audio(acfg):
                chans = set()
                for cue in (getattr(acfg, "cues", None) or {}).values():
                    for st in getattr(cue, "stems", None) or ():
                        chans |= set(getattr(st, "channels", None) or ())
                ltc = getattr(acfg, "ltc_output", None)
                if ltc:
                    chans.add(ltc)
                res.add(acfg.device, sorted(chans), why_show)
                res.add(acfg.device, show_outs, why_ann)
            sess = getattr(self.control, "session", None)
            clk = getattr(sess, "clock", None) if sess is not None else None
            if getattr(clk, "source", None) == "audio_master":
                acfg = getattr(clk, "audio", None)
                if acfg is not None:
                    add_audio(acfg)
                else:
                    res.everywhere = ("the running show's audio could not "
                                      "be read")
            folder = self._show_folder()
            if not folder or not os.path.isdir(folder):
                res.everywhere = res.everywhere or (
                    "no show folder is set here, so the show audio is not "
                    "known")
            else:
                import glob
                from .clock import ClockConfig
                for path in sorted(glob.glob(os.path.join(
                        glob.escape(folder), "*.json"))):
                    try:
                        with open(path, encoding="utf-8-sig") as fh:
                            doc = json.load(fh)
                    except (OSError, ValueError):
                        continue
                    if not (isinstance(doc, dict) and
                            isinstance(doc.get("cues"), list)):
                        continue
                    ck = doc.get("clock")
                    if not (isinstance(ck, dict) and
                            ck.get("source") == "audio_master"):
                        continue
                    try:
                        add_audio(ClockConfig.parse(ck, path).audio)
                    except Exception:            # noqa: BLE001
                        res.everywhere = res.everywhere or (
                            f"{os.path.basename(path)} names show audio "
                            f"that could not be read")
            for d in outs or ():
                if d.get("default"):
                    res.unknown(d.get("name"),
                                "it is this PC's default output, where "
                                "MadMapper's show audio plays")
        except Exception as e:                   # noqa: BLE001
            res.everywhere = (f"the show audio could not be checked "
                              f"({type(e).__name__})")
        return res

    def booth_speaker_view(self):
        """The card: what the file says, the outputs to pick from, the check
        line and the revision a save sends back. Never raises."""
        from . import boothaudio, boothcard
        out = {"device": "", "hostapi": "", "channels": [], "outputs": [],
               "rev": None, "applies": "now",
               "max_note_s": boothaudio.MAX_NOTE_S}
        try:
            block, _path = self._booth_block_on_disk()
            out["rev"] = boothcard.revision(block)
            cfg = boothaudio.parse_config(block)
            out.update(device=cfg["device"], hostapi=cfg["hostapi"],
                       channels=list(cfg["channels"]) if cfg["device"]
                       else [])
        except ValueError as e:
            out["error"] = str(e)
        sd = None
        res = None
        try:
            from . import announce
            sd = self._booth_sd()
            if sd is None:
                out["outputs_error"] = ("sounddevice is not installed here, "
                                        "so the outputs cannot be listed.")
            else:
                outs = announce.list_outputs(sd)
                res = self._booth_reserved(outs)
                out["outputs"] = boothcard.choices(
                    outs, out["device"], out["hostapi"], res)
        except Exception as e:                   # noqa: BLE001
            out["outputs_error"] = (f"The audio system could not list its "
                                    f"outputs ({type(e).__name__}: {e}).")
        out["line"] = boothcard.line(self.alerts.booth, sd)
        out["confirm_words"] = boothcard.CONFIRM_WORDS
        if res is not None and out["device"]:
            # A setting written by hand on an output the show uses: said.
            taken, _u = res.for_device(out["device"])
            bad = [c for c in out["channels"] if c in taken]
            if bad:
                out["line"] = {"ok": False, "text": (
                    out["line"]["text"] + f" Output {bad[0]} is in use by "
                    f"{taken[bad[0]]}: pick another channel and Save.")}
        why = self._booth_show_refusal()
        out["locked"] = why
        return out

    def booth_speaker_get(self, ctx):
        """GET booth-speaker: the card. The show PC only, and the Settings
        row, as its POST: the outputs of this PC go to nobody else."""
        if self.users_active():
            me = getattr(ctx, "session", None) or {}
            if not self.users.may(me.get("role"), "settings"):
                return 403, {"error": "The booth speaker is set by someone "
                                      "signed in who may change Settings.",
                             "role_refused": True}
        return 200, self.booth_speaker_view()

    def booth_speaker_post(self, body, ctx):
        """POST booth-speaker {"action": "save", "device", "hostapi",
        "channels": [a] or [a, b], "rev"} or {"action": "test"}. The show
        PC only (LOCAL_ONLY), the Settings row (users.py)."""
        action = body.get("action")
        if action == "save":
            return self.booth_speaker_save(body, ctx)
        if action == "test":
            return self.booth_speaker_test(ctx)
        return 400, {"error": "action has to be save or test. Nothing was "
                              "changed."}

    def booth_speaker_save(self, body, ctx):
        """Save the booth speaker's device and channels to the booth_alert
        block of ltcplay_remote.json (save_settings: every other key and
        the block's own files and response_s kept, checked by parse_config
        before anything is written, written whole), then put a new booth
        player in place of the old one at once. Refused while a show is
        live, a Hold, or a note playing; a page that read an older setting
        is refused, never saved over."""
        from . import announce, boothaudio, boothcard
        who = ctx.user or "unsigned"
        screen = ctx.screen or "Rack screen"
        if not self._booth_lock.acquire(timeout=5.0):
            return 409, {"error": "Another booth speaker change is under "
                                  "way. Nothing was changed."}
        try:
            why = self._booth_show_refusal()
            if why:
                return 409, {"error": f"{why} Nothing was changed.",
                             "booth": self.booth_speaker_view()}
            try:
                old_block, path = self._booth_block_on_disk()
            except ValueError as e:
                return 409, {"error": str(e)}
            if body.get("rev") != boothcard.revision(old_block):
                return 409, {"error": "The booth speaker was changed "
                                      "somewhere else since this page read "
                                      "it. The card shows the new setting "
                                      "now; pick again. Nothing was "
                                      "changed.",
                             "booth": self.booth_speaker_view()}
            try:
                old = boothaudio.parse_config(old_block)
            except ValueError as e:
                return 409, {"error": f"{e} Fix it in the file first. "
                                      f"Nothing was changed."}
            device = body.get("device")
            if device is None:
                device = ""
            sd = self._booth_sd()
            outs = []
            if isinstance(device, str) and device.strip():
                if sd is None:
                    return 409, {"error": "sounddevice is not installed "
                                          "here, so the outputs cannot be "
                                          "checked. Nothing was changed."}
                try:
                    outs = announce.list_outputs(sd)
                except Exception as e:           # noqa: BLE001
                    return 409, {"error": f"The audio system could not "
                                          f"list its outputs ({e}). Nothing "
                                          f"was changed."}
            confirm = body.get("confirm") is True
            try:
                name, host, chans = boothcard.validate(
                    outs, device, body.get("hostapi"), body.get("channels"),
                    reserved=self._booth_reserved(outs) if outs else None,
                    confirm=confirm)
            except ValueError as e:
                return 409, {"error": str(e)}
            block = dict(old_block) if isinstance(old_block, dict) else {}
            block["device"] = name
            if name:
                block["channels"] = list(chans)
            else:
                block["channels"] = list(old["channels"])
            if host:
                block["hostapi"] = host
            else:
                block.pop("hostapi", None)
            try:
                new_cfg = boothaudio.parse_config(block)
            except ValueError as e:
                return 409, {"error": f"{e} Nothing was changed."}
            player = self.alerts.booth
            if player is not None and hasattr(player, "retire") and \
                    not player.retire():
                return 409, {"error": "A booth note is playing. Save again "
                                      "when it has finished. Nothing was "
                                      "changed."}
            cw = self.config_watch
            behind = True
            try:
                behind = cw is None or cw.engine_behind(path)
            except Exception:                    # noqa: BLE001
                behind = True
            # The old player is retired above: whatever fails from here on,
            # it plays again unless the new one is in its place (cold review
            # of #280, P3-2), so the alerts are never left silent.
            swapped = False
            try:
                try:
                    save_settings(self.folder, booth_alert=block)
                except (ValueError, OSError) as e:
                    return 409, {"error": f"{e} Nothing was changed."}
                new = boothaudio.BoothPlayer(
                    block, sd=self.booth_sd,
                    journal=getattr(player, "_journal", None),
                    folders=boothaudio.note_folders(
                        self.folder or settings_folder()))
                self.alerts.booth = new
                swapped = True
            finally:
                if not swapped and player is not None and \
                        hasattr(player, "unretire"):
                    player.unretire()
            if cw is not None and not behind:
                try:
                    cw.refresh(path)
                except Exception:                # noqa: BLE001
                    pass

            def said(cfg):
                if not cfg["device"]:
                    return "off"
                return (f"{cfg['device']}, "
                        f"{boothaudio.outputs_words(cfg['channels'])}")
            text = ("Booth speaker saved: " + said(new_cfg) + ". In use now."
                    if name else "Booth speaker off. No booth notes play.")
            checked = (" They ticked that they checked the channel is free "
                       "on the mixer." if confirm and name else "")
            self._journal(who, screen, "booth speaker", "saved",
                          f"{who} changed the booth speaker on the {screen} "
                          f"from {said(old)} to {said(new_cfg)}.{checked}")
            # The audit log too: who, which screen, the old and the new
            # device and channels. Nothing else from the file.
            log = getattr(self, "audit", None)
            if log is not None:
                try:
                    log.event(user=who, surface="web",
                              action="booth-speaker changed",
                              target=f"from {said(old)} to {said(new_cfg)}",
                              result="accepted", source=screen)
                except Exception:                # noqa: BLE001
                    pass
            return 200, {"ok": True, "text": text,
                         "booth": self.booth_speaker_view()}
        finally:
            self._booth_lock.release()

    def booth_speaker_test(self, ctx):
        """The Test note: booth_test.wav through the booth player in use,
        its device and channels only. Never the PA, never the show audio;
        refused while a show is live or running, a Hold, a flame group
        armed or not known, a purge or a test on, or no booth speaker."""
        who = ctx.user or "unsigned"
        screen = ctx.screen or "Rack screen"
        player = self.alerts.booth
        if player is None or not getattr(player, "enabled", False):
            return 409, {"error": "The booth speaker is not set. Pick a "
                                  "device and a channel, then Save. Nothing "
                                  "was played."}
        why = self._booth_test_refusal()
        if why:
            return 409, {"error": f"{why} Nothing was played."}
        if getattr(player, "playing", 0):
            return 409, {"error": "A booth note is playing. Try again when "
                                  "it has finished. Nothing was played."}
        if not self._booth_lock.acquire(timeout=5.0):
            return 409, {"error": "The booth speaker is being changed. "
                                  "Nothing was played."}
        try:
            ok, text = player.play("test")
        finally:
            self._booth_lock.release()
        self._journal(who, screen, "booth speaker",
                      "test" if ok else "test refused",
                      f"{who} pressed Test note on the {screen}: {text}",
                      fault=not ok)
        if not ok:
            return 409, {"error": text}
        return 200, {"ok": True, "text": text}

    # -- presses -----------------------------------------------------------
    def _stale(self, body):
        """A sentence when the page's status is too old for this press."""
        try:
            seen = float(body.get("seen"))
        except (TypeError, ValueError):
            return ("The page has not shown a status yet. Wait for it to "
                    "connect, then press again. Nothing was changed.")
        age = self.wall() - seen / 1000.0
        if age > FRESH_S or age < -FRESH_S:
            return (f"The page was showing a status {age:.1f} s old, so "
                    f"this press was refused. Wait for it to reconnect, "
                    f"then press again. Nothing was changed.")
        return None

    def press(self, name, body, ctx):
        """A show control press. A Hold or a Stop tells the laser arm it is
        under way before ANY other work and until its answer is made (review
        of PR #87, P2-2; Stop since 2026-10-30): an arm confirmed in that
        window, before the scheduler's Hold is set, is refused. There is no
        Abort (Jeff, 2026-10-30): Stop does everything it did."""
        arm = getattr(self.morning, "laser_arm", None) \
            if name in ("hold", "stop", "run-off") else None
        if arm is not None:
            try:
                arm.press_begin()
            except Exception:                    # noqa: BLE001
                arm = None
        try:
            return self._press(name, body, ctx)
        finally:
            if arm is not None:
                try:
                    arm.press_end()
                except Exception:                # noqa: BLE001
                    pass

    def _press(self, name, body, ctx):
        # The press's place in line, taken before anything else (a disarm,
        # a laser blank, a lock), so work done first never reorders them.
        stamp = getattr(self.schedule, "stamp_press", None)
        pressed = stamp() if stamp is not None else None
        who, screen, surface = self._actor(ctx, body)
        if name == "stop":
            # Only takes risk away: never refused for a stale page or a
            # missing confirm, from any surface (review of #144, F7).
            return self.stop_press(who, screen)
        if name == "run-off":
            # Run off (2026-10-30): the Stop, then playback stops. Its
            # role is the show row's (users.REMOTE_ROUTES), never a stale
            # page's refusal: it only takes things away.
            return self.run_off(who, screen)
        if name in FRESH_ROUTES:
            why = self._stale(body)
            if why:
                self._journal(who, screen, name, "refused",
                              f"{who or 'Someone'}'s {name} on the {screen} "
                              f"was refused. {why}")
                return 409, {"error": why, "stale": True}
        starting = name in ("resume", "start-now", "start-at-cue")
        if starting:
            # From here until the press is answered no new test starts
            # (Jeff, 2026-11-14): Start now can wait here for the show
            # audio and the rig check while the schedule is still on Hold.
            self._start_begin()
        try:
            return self._press_after_start(name, body, ctx, who, screen,
                                           surface, pressed, starting)
        finally:
            if starting:
                self._start_end()

    def _press_after_start(self, name, body, ctx, who, screen, surface,
                           pressed, starting):
        tests_said = ""
        if starting:
            # Every operator test off first (Jeff, 2026-11-14): a test
            # may run on Hold, even mid show, and must not outlive it into
            # a show. At the press, before the scheduler; only takes risk
            # away, so a press refused below still ends them.
            _what = {"resume": "Resume", "start-now": "Start now",
                     "start-at-cue": "Start at a cue"}[name]
            # A Stop or Hold after this press wins (purge_off_before_start).
            seq0 = getattr(self, "_halt_seq", 0)
            tests_said = self.tests_off_for_show(
                _what, who, screen)
            # The groups the purge armed, confirmed off by flamesafe before
            # the scheduler is asked; else refused, the show left held.
            why = self.purge_off_before_start(_what, who, screen, seq0=seq0)
            if why:
                return 409, {"ok": False, "error": why, "text": why,
                             "tests_off": tests_said}
        if name in ("start-now", "start-at-cue"):
            why = self.programming_playback_refusal()
            if why:
                _lbl = ("Start now" if name == "start-now" else
                        "Start at a cue")
                self._journal(who, screen, name, "refused",
                              f"{who or 'Someone'}'s {_lbl} on the "
                              f"{screen} was refused. {why}")
                return 409, {"ok": False, "error": why, "text": why}
        if name in ("hold", "start-now", "start-at-cue"):
            # A timed purge ends at the press too (Jeff, 2026-10-29), from
            # every surface, before the confirm check: it only takes risk
            # away. The flame link's purge frame is cleared on this thread.
            _lbl = {"hold": "Hold", "start-now": "Start now",
                    "start-at-cue": "Start at a cue"}[name]
            self.timed_purge_cut(f"{who or 'someone'} pressed {_lbl} on the "
                                 f"{screen}", who, screen)
            # Live flame programming ends at the press, from every surface,
            # before the confirm check and before the scheduler: it only
            # takes risk away. Only the flame link's program slot is shut
            # here (cheap, no disk, no wait: review of PR #96, P3-3); the
            # journal line, the audit line and the disarm of every group go
            # on a thread of their own, after the lasers below.
            self.live_flame_cut(f"{who or 'someone'} pressed {name} on the "
                                f"{screen}", who, screen)
        if name == "hold":
            # Every laser disarmed at the press too (Jeff, 2026-10-22,
            # ruling 3), from every surface, before the confirm check and
            # before the scheduler: only the arm's state changes on this
            # thread; the blank and BEYOND's DisableLaserOutput go on the
            # arm's own sender, so nothing here waits on BEYOND.
            self._lasers_disarm_now(who, screen, name)
            # A start waiting for the purge's groups never outlives a Hold
            # pressed meanwhile (purge_off_before_start): Hold wins.
            self._halt_seq = getattr(self, "_halt_seq", 0) + 1
            # The hazer test ends at a Hold press too (Jeff, 2026-11-14): a
            # Hold no longer refuses it, so the press itself takes it off,
            # as it does the timed purge. Only the link's cut here.
            self.hazer_test_cut(f"{who or 'someone'} pressed Hold on the "
                                f"{screen}", who, screen)
            # And the momentary purge, its selection with it (#266 with
            # #269, Jeff 2026-11-14): a Hold no longer refuses a purge tap,
            # so the press itself ends any purge selected or firing; the
            # deck sees no group wanted and disarms, and nothing arms again
            # without a fresh tap.
            _purge = getattr(self.morning, "purge", None)
            if _purge is not None:
                try:
                    _purge.clear(f"{who or 'someone'} pressed Hold on the "
                                 f"{screen}")
                except Exception:                # noqa: BLE001
                    pass
        if name in CONFIRM_ROUTES and body.get("confirmed") is not True:
            why = "Confirm it on the page first. Nothing was changed."
            self._journal(who, screen, name, "refused",
                          f"{who or 'Someone'}'s {name} on the {screen} was "
                          f"refused. {why}")
            return 400, {"error": why}
        if name == "disarm-all":
            # No screen hold survives a disarm, whoever pressed it and
            # whether or not it goes on to be accepted.
            self.cancel_holds(f"{who or 'someone'} pressed {name} on the "
                              f"{screen}")
        if name == "disarm-all":
            # Disarm all flame groups (2026-10-23): the purge selection is
            # cleared first (in memory only), so the deck cannot want a
            # purge group again right after the disarm; then the disarm;
            # the laser calibration tests end only after it, off its path.
            m = self.morning
            purge = getattr(m, "purge", None)
            if purge is not None:
                try:
                    purge.clear(f"Disarm all flame groups pressed by "
                                f"{who or screen or 'someone'}")
                except Exception:
                    pass
            out = self.disarm_all(who, screen)
            tests = getattr(m, "lasers", None)
            if tests is not None:
                try:
                    tests.all_off("Disarm all flame groups pressed")
                except Exception:
                    pass
            return out
        # Programming playback on the show audio (review of #142): Hold is
        # its Pause (Stop, stop_press, stops it), after every disarm above,
        # and no Start now goes over it. A scheduled show is never this
        # (programming() refuses it, and active() is only the very cue
        # Play from started).
        ph = self.playhead if name == "hold" else None
        if ph is not None and not (self.programming()[0] and ph.active()):
            ph = None
        if ph is not None:                          # hold
            # Jeff's ruling: Hold is a schedule pause. The schedule's own
            # Hold first (so the next show does not start until Resume),
            # and its conductor step let land; then the Programming Pause,
            # so the music freezes (the schedule's Hold alone only takes
            # the rig out of the show). Continue does not lift the
            # schedule's Hold; Resume does.
            svc = self.schedule
            m = getattr(svc, "machine", None)
            sched = ""
            # A Start now waiting for the show audio never outlives a Hold
            # (#144), whatever state the schedule is in.
            cancel = getattr(svc, "cancel_start_wait", None)
            if cancel is not None:
                try:
                    cancel(f"Hold was pressed on the {screen}")
                except Exception:                   # noqa: BLE001
                    pass
            if svc is not None and getattr(m, "state", None) in ("IDLE",
                                                                 "STANDBY"):
                try:
                    r = svc.operator_press("hold", who, screen,
                                           pressed=pressed, surface=surface)
                    sched = str(r.get("text") or "")
                except ValueError as e:
                    sched = str(e)
                flush = getattr(svc, "flush_conductor", None)
                if flush is not None:
                    try:
                        flush(2.0)
                    except Exception:               # noqa: BLE001
                        pass
                ph.settle_conductor()
            try:
                said = ph.hold_press(who, screen)
            except Exception as e:                  # noqa: BLE001
                self._journal(who, screen, "hold", "refused",
                              f"{who or 'Someone'}'s Hold on the {screen} "
                              f"was refused. {e}")
                return 409, {"ok": False, "error": str(e), "text": str(e)}
            said = f"{sched} {said}".strip()
            self._journal(who, screen, "hold", "done",
                          f"{who or 'Someone'} pressed Hold on the "
                          f"{screen}. {said}")
            return 200, {"ok": True, "text": said}
        if name in TRANSPORT_ROUTES:
            why = self.programming_move_refusal(name, body, ctx)
            if why:
                self._journal(who, screen, name, "refused",
                              f"{who or 'Someone'}'s {name} on the {screen} "
                              f"was refused. {why}")
                return 403, {"error": why}
            return self.transport(name, body, who, screen)
        svc = self.schedule
        if svc is None:
            return 409, {"error": "There is no scheduler running in this "
                                  "engine, so there is no show to press "
                                  "this on. Nothing was changed."}
        try:
            # surface: the press names the surface, not a person on the
            # operator list (Jeff, 2026-10-07). Every other rule the
            # scheduler has for these presses still applies.
            if name == "start-at-cue":
                start_at, why = self.start_at_cue(body)
                if why:
                    text = (f"Start at a cue was refused: {why} Nothing was "
                            f"started.")
                    self._journal(who, screen, name, "refused",
                                  f"{who or 'Someone'}'s Start at a cue on "
                                  f"the {screen} was refused. {text}")
                    return 409, {"ok": False, "error": text, "text": text}
                r = svc.operator_press("start-now", who, screen,
                                       confirmed=body.get("confirmed") is True,
                                       surface=surface, start_at=start_at)
            else:
                r = svc.operator_press(name, who, screen,
                                       confirmed=body.get("confirmed") is True,
                                       surface=surface)
                if name == "resume":
                    r = self._resume_health(r, who, screen)
        except ValueError as e:
            return 400, {"error": str(e)}
        if tests_said and isinstance(r, dict):
            r = dict(r, tests_off=tests_said,
                     text=f"{tests_said} {r.get('text') or ''}".strip())
        return (200 if r.get("ok") else 409), r

    def _night_still_on(self):
        """Why End of night is not for now, or "": a show live, or one
        still to come tonight. Anything not known counts as live."""
        try:
            if self.show_live_refusal():
                return END_OF_NIGHT_LIVE
            m = getattr(self.schedule, "machine", None)
            if m is not None and m.waiting():
                return END_OF_NIGHT_TO_COME
        except Exception:                        # noqa: BLE001
            return END_OF_NIGHT_LIVE
        return ""

    def end_of_night_offered(self, ctx, held):
        """True while End of night would do something from this screen:
        with users set up, someone signed in on it; with none, only an
        idle look to end; never while a show is live or still to come
        tonight. Never raises."""
        try:
            if self._night_still_on():
                return False
            if self.users_active():
                return bool(getattr(ctx, "session", None))
            return bool(held)
        except Exception:                        # noqa: BLE001
            return False

    def end_of_night_press(self, who, screen, body, ctx=None):
        """POST end-of-night {"confirmed": true}: the schedule's held idle
        look ends, when one is held (schedule_service.Service.
        end_of_night), and everyone is signed out everywhere
        (users.Users.end_all), the person who pressed it too; each
        one's timed purge, pump, hazer test and hold to arm is cut here,
        as a sign out cuts it. Then show control goes off
        (_end_of_night_run_off). Journaled with who. (code, body)."""
        def refuse(code, why):
            self._journal(who, screen, "end of night", "refused",
                          f"{who or 'Someone'}'s End of night on the "
                          f"{screen} was refused. {why}")
            return code, {"ok": False, "error": why, "text": why}
        if body.get("confirmed") is not True:
            return refuse(400, END_OF_NIGHT_CONFIRM)
        users_on = self.users_active()       # asked once
        if users_on and not getattr(ctx, "session", None):
            return refuse(403, END_OF_NIGHT_SIGN_IN)
        live = self._night_still_on()
        if live:
            return refuse(409, live)
        svc = self.schedule
        text = ""
        state = getattr(getattr(svc, "machine", None), "state", None)
        fn = getattr(svc, "end_of_night", None)
        held = getattr(getattr(svc, "machine", None), "held_look", False)
        if held or not users_on:
            # With no users there is nobody to sign out: only the look,
            # and its own refusal when none is held, as before.
            if fn is None:
                why = ("There is no scheduler running in this engine, so "
                       "there is no idle look to end. Nothing was changed.")
                return 409, {"ok": False, "error": why, "text": why}
            try:
                r = fn(who, screen)
            except Exception as e:               # noqa: BLE001
                why = (f"End of night did NOT go ({type(e).__name__}: {e}). "
                       f"Press Stop to take the pixels dark. Nobody was "
                       f"signed out.")
                self._journal(who, screen, "end of night", "fault", why,
                              fault=True)
                return 500, {"ok": False, "error": why, "text": why}
            if r.get("ok"):
                text, state = str(r.get("text") or ""), r.get("state")
            elif not users_on:
                return 409, {"ok": False, "error": r.get("text"),
                             "text": r.get("text")}
            # Users on, and the look turned out not to be held after all:
            # everyone is still signed out below.
        if not users_on:
            off, off_ok = self._end_of_night_run_off(who, screen)
            return 200, {"ok": True, "state": state, "signed_out": 0,
                         "show_control_off": off_ok,
                         "text": f"{text or 'End of night.'} {off}".strip()}
        why = (f"End of night, pressed by {who or 'someone'} on the "
               f"{screen}")
        try:
            gone = self.users.end_all(why)
        except Exception as e:                   # noqa: BLE001
            said = (f"{text} Signing everyone out did NOT go "
                    f"({type(e).__name__}).").strip()
            self._journal(who, screen, "end of night", "fault", said,
                          fault=True)
            return 500, {"ok": False, "error": said, "text": said}
        # What a sign out cuts, cut now for everyone (each has its own
        # check on every send as the belt): no hold to arm, timed purge,
        # pump run or hazer test outlives the sign-in that started it.
        for cut in ([lambda: self.cancel_holds(why)] + [
                f for g in gone for f in (
                    lambda g=g: self.timed_purge_cut(
                        why, g["name"], g["source"], token=g["token"]),
                    lambda g=g: self.pump_after_signout(
                        why, g["name"], g["source"], g["token"]),
                    lambda g=g: self.hazer_test.end_for_token(
                        g["token"], why, g["name"], g["source"])
                    if self.hazer_test is not None else None)]):
            try:
                cut()
            except Exception:                    # noqa: BLE001
                pass
        # ... and show control goes off (Jeff, 2026-12-04): the night is
        # over, so nothing is left able to reach the rig.
        off, off_ok = self._end_of_night_run_off(who, screen)
        said = f"Everyone is signed out. {off}"
        self._journal(who, screen, "end of night",
                      "done" if off_ok else "fault",
                      f"{who or 'Someone'} pressed End of night on the "
                      f"{screen}. {said}", fault=not off_ok)
        return 200, {"ok": True, "state": state, "signed_out": len(gone),
                     "show_control_off": off_ok,
                     "text": f"{text} {said}".strip()}

    def _end_of_night_run_off(self, who, screen):
        """End of night's last step: Show control off (run_off: every Stop
        step, then playback stops, and no Hold is put on). (sentence, ok).
        Never raises: End of night has already ended the look and signed
        everyone out, and says plainly when this step did not go."""
        try:
            code, out = self.run_off(who, screen)
        except Exception as e:                   # noqa: BLE001
            return (f"Show control did NOT turn off ({type(e).__name__}). "
                    f"Turn it off on the show PC."), False
        if code == 200 and out.get("run_on") is False:
            return "Show control is off.", True
        return ("Show control did NOT turn off cleanly"
                + (f" ({out.get('error')})" if out.get("error") else "")
                + ". Check it on the show PC."), False

    # -- Start at a cue (play_from.py part 2) -----------------------------
    def start_at_cue(self, body):
        """(start_at, "") or (None, why) for POST start-at-cue {"show",
        "cue_id", "tc"}: the saved cue of the show file that is RUNNING,
        looked up by its id in ltcplay_play_from.json. The page's "show"
        and "tc", when given, must still be what is running and what is
        saved (a list retimed or a show changed since the page read it is
        refused, never guessed). Show mode only: Programming has its own
        Play from. Sends nothing, starts nothing."""
        from . import play_from as pf_mod
        s = getattr(self.control, "session", None)
        if s is None or not getattr(s, "running", False):
            return None, ("no show file is running. Turn show control on "
                          "first (Show mode).")
        if self._rehearsal_run(s):
            # Asked of the run itself, live show or not: the runner asks
            # this again at the start (start_at_check).
            return None, ("it is for Show mode. In Programming, use Play "
                          "from on the Programming screen.")
        file = os.path.basename(str(getattr(s, "timeline_path", "") or ""))
        show = body.get("show")
        if show is not None and show != file:
            return None, (f"this screen shows the cues of {show}, but "
                          f"{file} is running. Reload and choose again.")
        try:
            doc, err = self.play_from_store().load()
        except Exception as e:                   # noqa: BLE001
            doc, err = None, f"the play-from cues could not be read " \
                             f"({type(e).__name__})"
        if err:
            return None, err.rstrip(".") + "."
        entry = pf_mod.entry_of(doc, file)
        cue = pf_mod.find_cue(entry, body.get("cue_id"))
        if cue is None:
            return None, (f"that cue is not in the saved list for {file} "
                          f"(it may have been deleted). Reload and choose "
                          f"again.")
        if "tc" in body and body.get("tc") != cue["tc"]:
            return None, (f"the cue {cue['name']} is at {cue['tc']} now, "
                          f"not {body.get('tc')}: it was changed since this "
                          f"screen read it. Reload and choose again.")
        if "lead_in_s" in body and body.get("lead_in_s") != cue["lead_in_s"]:
            return None, (f"the cue {cue['name']} has a {cue['lead_in_s']} s "
                          f"lead-in now, not {body.get('lead_in_s')} s: it "
                          f"was changed since this screen read it. Reload "
                          f"and choose again.")
        # Past the end of the show audio (a render made shorter since the
        # list was saved): refused here, before the video goes black or a
        # show is counted (review A of #201). The running clock's own
        # length of the show cue's audio, as step 1 checks it on a save.
        try:
            got = s.clock.show_lengths(entry.get("cue") or "")
            audio_s = float(got["audio_s"]) if got else None
        except Exception:                        # noqa: BLE001
            audio_s = None
        if audio_s is not None and \
                pf_mod.parse_tc(cue["tc"]) / pf_mod.FPS >= audio_s:
            return None, (f"the cue {cue['name']} at {cue['tc']} is past "
                          f"the end of the show audio, which is "
                          f"{pf_mod.tc_text(int(audio_s * pf_mod.FPS))} "
                          f"long now. Retime or delete it on 2.0 Settings.")
        return {"cue": dict(cue), "show_cue": entry.get("cue") or "",
                "file": file}, ""

    def start_at_check(self, start_at):
        """(the cue as saved NOW, "") or (None, why), for a start at a cue
        that is about to happen (Continue anyway, the show runner): every
        refusal of start_at_cue again (Show mode, the show file running,
        the cue file, the cue by its id, past the audio's end), and the
        cue must still have the name, time and lead-in it was chosen with,
        for the same show cue. A cue retimed, renamed or deleted since is
        refused, never started at its old point (review A of #201).
        Never raises."""
        try:
            want = start_at["cue"]
            fresh, why = self.start_at_cue({"show": start_at.get("file"),
                                            "cue_id": want.get("id")})
        except Exception as e:                   # noqa: BLE001
            return None, (f"the cue to start at could not be checked "
                          f"({type(e).__name__}).")
        if why:
            return None, why
        got = fresh["cue"]
        changed = [w for w, k in (("name", "name"), ("time", "tc"),
                                  ("lead-in", "lead_in_s"))
                   if got.get(k) != want.get(k)]
        if changed:
            return None, (f"the cue {want.get('name')} was changed since it "
                          f"was chosen ({', '.join(changed)}). Choose it "
                          f"again.")
        if str(fresh.get("show_cue") or "").lower() != \
                str(start_at.get("show_cue") or "").lower():
            return None, ("the cue list was saved again for another show "
                          "cue since the cue was chosen. Choose it again.")
        return fresh, ""

    def resume_offer(self, show):
        """Resume's offer for `show` (a show file): where the last show
        that was stopped part way stopped, and the cue at or before it
        (play_from.resume_offer), so the scene starts fresh. None when no
        stopped show of that file is known. Display only."""
        from . import play_from as pf_mod
        run = getattr(self.schedule, "performer", None)
        at = getattr(run, "stopped_at", None)
        if not isinstance(at, dict) or at.get("file") != show:
            return None
        # Tonight's stop only (review A of #201): a stop from an earlier
        # night is never offered.
        m = getattr(self.schedule, "machine", None)
        if m is None or at.get("night") != str(getattr(m, "date", "")):
            return None
        try:
            doc, err = self.play_from_store().load()
            entry = pf_mod.entry_of(doc, show)
            if err or (entry.get("cue") and at.get("cue") and
                       str(entry["cue"]).lower() !=
                       str(at["cue"]).lower()):
                return None
            cue = pf_mod.resume_offer(entry["cues"], at["frame"])
            return {"show": at.get("show"),
                    "stopped_at": pf_mod.tc_text(at["frame"]),
                    "cue": cue}
        except Exception:                        # noqa: BLE001
            return None

    # -- programming-session transport ----------------------------------
    LIVE_STATES = ("SHOW", "PAUSED")
    PROGRAMMING_PLAYING = ("Stop the Programming playback first (Stop the "
                           "show audio on the Programming screen). Nothing "
                           "was started.")

    def programming_playback_refusal(self):
        """The sentence that refuses Start now and Run while Programming
        playback is on (playhead.py), or Fireball practice is open, or "".
        Asked under the scheduler's lock (start_veto): attribute reads
        only for practice, never a lock."""
        pr = self.fireball_practice
        if pr is not None and pr.blocking:
            return pr.refusal()
        try:
            on = self.programming()[0] and self.playhead.active()
        except Exception:                           # noqa: BLE001
            on = False
        return self.PROGRAMMING_PLAYING if on else ""

    def programming(self):
        """(True, "") in a programming session, else (False, why)."""
        svc = self.schedule
        if svc is not None:
            m = getattr(svc, "machine", None)
            if m is not None and m.state in self.LIVE_STATES:
                return False, ("A scheduled show is live. Only Stop, Hold "
                               "and Resume work during a show; scrubbing is "
                               "for programming sessions.")
        s = getattr(self.control, "session", None)
        p = getattr(s, "player", None)
        if s is None or not s.running or p is None:
            return False, ("Nothing is playing. To scrub, on the show "
                           "machine choose Programming on the Show file "
                           "card and press Start rehearsal.")
        if not self._rehearsal_run(s):
            return False, ("This show was started in Show mode. Scrubbing "
                           "only works in Programming: turn show control "
                           "off, choose Programming on the Show file card, "
                           "then Start rehearsal.")
        return True, ""

    def _rehearsal_run(self, s):
        """True when the running session `s` is a Programming run (no
        output, Run's own "hold", or a rehearsal conductor), whether or
        not a show is live."""
        p = getattr(s, "player", None)
        cond = getattr(self.schedule, "conductor", None)
        # A show whose clock is this machine has its player's on_lost set
        # to "hold" whatever was asked (Session.open), so there the Run's
        # own choice decides: Programming asks for "hold" (re-review of
        # #142, P1 b). Any other show, the player's own, as always.
        clk = getattr(s, "clock", None)
        if getattr(clk, "master", False) is True and \
                hasattr(s, "on_lost_arg"):
            asked = getattr(s, "on_lost_arg", None) == "hold"
        else:
            asked = getattr(p, "on_lost", "") == "hold"
        return bool(getattr(s, "no_output", False)
                    or asked
                    or getattr(cond, "mode", None) == "rehearsal")

    def transport(self, name, body, who, screen):
        ok, why = self.programming()
        label = who or "Someone"
        if not ok:
            self._journal(who, screen, name, "refused",
                          f"{label}'s {name} on the {screen} was refused. "
                          f"{why}")
            return 409, {"error": why}
        # The wave flamer cleaning (it may run with a show file loaded,
        # Jeff 2026-11-29): nothing plays while it runs or has just
        # ended, so the show's flame cues never meet its armed group
        # (cold review of 2026-12-02, P1-3). What stops or quiets a play
        # is never refused: Pause, Follow (it stops the show audio and
        # zeroes the flame cues), the loop off, the marks.
        if name in ("play-from", "jump", "continue") or \
                (name == "loop" and body.get("on") is True):
            cl = getattr(self, "cleaning", None)
            try:
                busy = cl is not None and bool(
                    cl.start_wait_group(CLEANING_END_RECENT_S))
            except Exception:                    # noqa: BLE001
                busy = True
            if busy:
                why = ("The wave flamer cleaning is running or has just "
                       "stopped. Stop it, wait a moment, then play.")
                self._journal(who, screen, name, "refused",
                              f"{label}'s {name} on the {screen} was "
                              f"refused. {why}")
                return 409, {"error": why}
        c = self.control
        p = c.session.player
        tl = c.session.tl
        # The show audio as the one playhead (playhead.py, Jeff
        # 2026-10-28): audio, timecode, video, pixels, flame cues and
        # lasers follow it through the show's own paths. Otherwise (GPL, a
        # show following timecode) the free run below, as before.
        ph = self.playhead
        if not ph.applies():
            ph = None
        # The Fireball page works at any time (Jeff, 2026-10-30): a
        # Programming Play from or Loop is never refused because a Fireball
        # channel is on (round-4 review); the page's frame is not the show's
        # and a landing drops only the show's values (flamelink.py).

        def here():
            if ph is not None:
                at = ph.here()
                if at is None:
                    raise ValueError("There is no show time yet. Play from "
                                     "a timecode first.")
                return at
            if p.freerun_paused_at is not None:
                return p.freerun_paused_at
            tc = p.tc_seconds
            if tc is None or tc < 0:
                raise ValueError("There is no show time to start from yet. "
                                 "Play from a timecode first.")
            return tc

        def ensure_freerun():
            if p.freerun_epoch is None:
                c.go(tl.format(here()))

        try:
            if name == "play-from":
                at = str(body.get("at") or "").strip()
                if not at:
                    raise ValueError(PLAY_FROM_EMPTY)
                if ph is not None:
                    pos = ph.resolve(at)
                    said = (f"played from "
                            f"{tl.format(ph.play_from(pos, who, screen))} "
                            f"on the show audio")
                else:
                    r = c.go(at)
                    said = f"played from {r['at']}"
            elif name == "jump":
                try:
                    secs = float(body.get("seconds"))
                except (TypeError, ValueError):
                    raise ValueError("Jump by a number of seconds.")
                if not (-JUMP_MAX_S <= secs <= JUMP_MAX_S) or secs == 0:
                    raise ValueError(f"Jump by up to {JUMP_MAX_S:g} s either "
                                     f"way.")
                if ph is not None:
                    at = ph.jump(secs)
                else:
                    ensure_freerun()
                    at = p.nudge(secs)
                said = f"jumped {secs:+g} s to {tl.format(at)}"
            elif name == "pause" and ph is not None:
                # The Programming screen's Pause keeps armed lasers armed
                # (Jeff, 2026-11-06), only while this is a Programming
                # session and the playback is the one Play from started:
                # asked again by the playhead at the press itself, with
                # its own active() check (a Hold that disarms otherwise).
                at, why = ph.pause_or_why(
                    who, screen,
                    keep_lasers_if=lambda: self.programming()[0])
                said = (f"not paused at {tl.format(at)}: {why}" if why
                        else f"paused at {tl.format(at)}")
            elif name == "continue" and ph is not None:
                at = ph.cont(who, screen)
                said = f"continued from {tl.format(at)}"
            elif name == "pause":
                ensure_freerun()
                at = p.freerun_pause(True)
                said = f"paused at {tl.format(at)}"
            elif name == "continue":
                ensure_freerun()
                at = p.freerun_pause(False)
                said = f"continued from {tl.format(at)}"
            elif name in ("mark-a", "mark-b"):
                at = here()
                self.marks[name[-1]] = at
                said = f"set mark {name[-1].upper()} at {tl.format(at)}"
            elif name == "loop":
                if body.get("on") is True:
                    a, b = self.marks["a"], self.marks["b"]
                    if a is None or b is None:
                        raise ValueError("Set mark A and mark B first.")
                    if ph is not None:
                        ph.loop(a, b, who, screen)
                    else:
                        p.set_loop(a, b)
                    if ph is None and p.freerun_epoch is None:
                        c.go(tl.format(a))
                    said = (f"turned the loop on, {tl.format(a)} to "
                            f"{tl.format(b)}")
                else:
                    if ph is not None:
                        ph.loop(None, None)
                    else:
                        p.set_loop(None, None)
                    said = "turned the loop off"
            elif ph is not None:                    # follow
                ph.follow(who, screen)
                said = "stopped the show audio"
            else:                                   # follow
                c.release()
                said = "handed the show back to the timecode"
        except ValueError as e:
            self._journal(who, screen, name, "refused",
                          f"{label}'s {name} on the {screen} was refused. "
                          f"{e}")
            return 400, {"error": str(e)}
        except Exception as e:                      # SessionError and kin
            self._journal(who, screen, name, "refused",
                          f"{label}'s {name} on the {screen} was refused. "
                          f"{e}")
            return 400, {"error": str(e)}
        text = f"{label} {said} on the {screen} (programming session)."
        self._journal(who, screen, name, "done", text)
        return 200, {"ok": True, "text": text}

    def _transport_view(self):
        s = getattr(self.control, "session", None)
        p = getattr(s, "player", None)
        ok, why = self.programming()
        out = {"programming": ok, "why": why, "freerun": False,
               "paused": False, "loop": None, "marks": {}}
        if p is None or s is None:
            return out
        tl = s.tl
        out["freerun"] = p.freerun_epoch is not None
        out["paused"] = p.freerun_paused_at is not None
        out["loop"] = ([tl.format(p.loop[0]), tl.format(p.loop[1])]
                       if p.loop else None)
        out["marks"] = {k: (tl.format(v) if v is not None else None)
                        for k, v in self.marks.items()}
        ph = self.playhead
        ph.seen()            # an operator page is open: the watchdog's beat
        v = ph.view() if ph.applies() else None
        if v is not None:
            # The show audio is the playhead (playhead.py).
            out.update(playhead="show_audio", playing=v["playing"],
                       paused=v["paused"], loop=v["loop"], freerun=False)
        return out

    # -- arming from a screen (its own PR) ---------------------------------
    def arming_enabled(self):
        try:
            return load_settings(self.folder)["screen_arming"] is True
        except (ValueError, OSError):
            return False              # a broken settings file: off

    def _group_index(self, body):
        """(index, name) of the flame group the page named, from the names
        flamesafe itself reports, or ValueError."""
        fs = self.flame_status
        names = []
        if fs is not None:
            names = [g["name"] for g in fs.view()["groups"]]
        g = body.get("group")
        if isinstance(g, int) and not isinstance(g, bool) and \
                0 <= g < len(names):
            return g, names[g]
        for i, n in enumerate(names):
            if isinstance(g, str) and n.lower() == g.strip().lower():
                return i, n
        raise ValueError("That is not a flame group flamesafe reports.")

    def arm_refusal(self, gname, device):
        """Why a screen hold on `gname` from `device` would arm nothing
        right now, in a sentence for the page, or "". Each is something
        the Stream Deck or flamesafe refuses anyway; the engine says it
        before a hold that cannot work fills its bar. Checked on the first
        press and on every heartbeat."""
        why = self.live_flame_arm_refusal(gname)
        if why:
            return why
        # A show whose flames a Continue anyway left off: the flame link
        # is checked again before a hold is let through
        # (fire_ice.ShowRunner.arm_refusal; set by web.serve).
        off = getattr(self, "flames_off_refusal", None)
        if off is not None:
            why = off()
            if why:
                return why
        seen = self._deck_seen
        if seen is None or self.clock() - seen > self.DECK_QUIET_S:
            return (f"The Stream Deck program has not read this engine in "
                    f"the last {self.DECK_QUIET_S:g} s, and it is what arms "
                    f"a group from a screen. Look at the Deck chip at the "
                    f"top. Nothing was armed.")
        m = self.morning
        if m is not None:
            try:
                arranging = m.device_arranging(device)
            except Exception as e:                   # noqa: BLE001
                return (f"Whether {device} is in Arrange mode could not be "
                        f"read ({type(e).__name__}), so nothing arms from "
                        f"it. Nothing was armed.")
            if arranging:
                return (f"{device} is in Arrange mode on the Startup "
                        f"page: nothing arms from it until Save "
                        f"layout or Cancel there (a page that has closed "
                        f"lets go by itself within 2 s).")
            try:
                locked = m.group_locked_out(gname)
            except Exception:                        # noqa: BLE001
                locked = False      # flamesafe still holds a locked group
            if locked:
                return (f"Every machine in {gname} is locked out on the "
                        f"Startup page, so flamesafe will not "
                        f"arm it. Unlock one there first.")
        return ""

    def hold_live(self, h, now=None):
        """True while screen arm hold `h` is live: its last beat within
        ARM_BEAT_GAP_S, or ARM_FIRST_GAP_S while it has had no beat since
        its press. The one answer to "is someone holding to arm" for the
        engine, the Stream Deck's fresh, the status and the cleaning."""
        if not isinstance(h, dict):
            return False
        if now is None:
            now = self.clock()
        try:
            bound = ARM_FIRST_GAP_S if not int(h.get("beats") or 0) \
                else ARM_BEAT_GAP_S
            return now - float(h["beat"]) <= bound
        except (KeyError, TypeError, ValueError):
            return False

    @staticmethod
    def _hold_held(h):
        """What a hold has proved toward SCREEN_HOLD_S: the gaps between
        the beats received, each counted ARM_BEAT_CREDIT_S at most, and
        never more than beats received x ARM_BEAT_PERIOD_S (see
        ARM_BEAT_PERIOD_S). The one reader of a hold's progress: a record
        without the counts (an older shape) has proved nothing."""
        try:
            credit = float(h.get("held") or 0.0)
            beats = int(h.get("beats") or 0)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, min(credit, max(0, beats) * ARM_BEAT_PERIOD_S))

    def _arm_cut_since(self, i, seen_s):
        """True when every hold, or group i's, was cut (a Stop, a Hold, a
        disarm, arming off) after the status `seen_s` was served, inside
        ARM_PAGE_FRESH_S of now: a press sent before the cut and landing
        after it, on a slow link, never starts a hold. How long ago is
        the monotonic clock's (round 2 of the cold review of #303, N4: a
        wall clock stepped back after the cut never turns the mark off);
        before or after is the wall clock's, as served_at is. So a step
        back AFTER the cut refuses a press it need not (2.5 s at most),
        but a step back BETWEEN the status being served and the cut
        stamps the cut earlier than that status, and a press from before
        the Stop can then start a hold (round 3 of the cold review). Not a
        regression (the 1 s age rule before 2026-11-24 let the same press
        through for a 0.5 s step), accepted: a hold started so still needs
        10 more beats with the finger down before anything arms."""
        mono = self.clock()
        with self._arm_lock:
            cuts = (self._arm_cut.get("all"), self._arm_cut.get(i))
        # served_at is whole milliseconds: one served in the cut's own
        # millisecond is not before it.
        return any(c is not None and 0 <= mono - c[0] <= ARM_PAGE_FRESH_S
                   and seen_s + 0.001 < c[1] for c in cuts)

    def _drop_hold(self, i, token=None):
        with self._arm_lock:
            h = self._holds.get(i)
            if h is not None and (token is None or h["token"] == token):
                del self._holds[i]
                return h
        return None

    def cancel_holds(self, why, device=None):
        """Every screen arm hold let go, at once (an Abort, a Hold, a
        disarm), or with `device` only that device's own (a sign-out). The
        deck sees them gone on its next read."""
        with self._arm_lock:
            if device is None:
                gone, self._holds = self._holds, {}
                self._arm_cut["all"] = (self.clock(), self.wall())
            else:
                gone = {i: h for i, h in self._holds.items()
                        if h["token"] == device}
                for i in gone:
                    del self._holds[i]
        for h in gone.values():
            self._journal(h["who"], h["device"], "arm hold", "cancelled",
                          f"{h['who']}'s hold to arm group {h['group']} on "
                          f"the {h['device']} was let go: {why}.")
        return len(gone)

    def arm_hold(self, body, ctx):
        """The page's hold to arm one group: the first call starts it, and
        the page repeats it every 100 ms while the finger stays down. Each
        call checks everything again; any check that fails lets go."""
        if not self.arming_enabled():
            # First, before anything else is looked at (review of PR #43,
            # P0-4): with screen arming switched off nothing about a hold
            # is accepted, whoever asks.
            return 403, {"error": ARMING_OFF, "let_go": True,
                         "arming_off": True}
        # The hold belongs to the surface it came from: one device, one
        # hold, and another device cannot carry it on. With users on it is
        # the signed-in user's, by name (the web layer refused it already
        # for nobody signed in), so the Stream Deck's journal names them.
        who, device = ctx.device, ctx.screen
        if self.users_active():
            who = self.signed_in_name(ctx, body)
        token = ctx.device
        try:
            i, gname = self._group_index(body)
        except ValueError as e:
            return 400, {"error": str(e)}

        def refuse(code, why):
            h = self._drop_hold(i, token)
            if h is not None or body.get("hold_id") is None:
                self._journal(who, device, "arm hold", "refused",
                              f"{who}'s hold to arm {gname} on the "
                              f"{device} was refused. {why}")
            return code, {"error": why, "let_go": True}
        try:
            seen = float(body.get("seen"))
        except (TypeError, ValueError):
            seen = None
        if seen is None or \
                abs(self.wall() - seen / 1000.0) > ARM_PAGE_FRESH_S:
            return refuse(409, f"The page's status is more than "
                               f"{ARM_PAGE_FRESH_S:g} s old. Wait for it "
                               f"to be live, then hold again.")
        if self._arm_cut_since(i, seen / 1000.0):
            return refuse(409, ARM_CUT)
        fl = self.flame_status.view() if self.flame_status else None
        if not fl or fl["stale"] or fl["age_ms"] is None or \
                fl["age_ms"] > ARM_FRESH_S * 1000:
            return refuse(409, "flamesafe has not reported in the last "
                               "second, so its real armed state is not "
                               "known. Nothing can arm from here until it "
                               "does.")
        g = fl["groups"][i]
        if g["armed"] == "armed" or g["wanted"]:
            if body.get("hold_id") is not None:
                # This device's own hold, and the group is now asked for.
                # Credited to the hold only when the Stream Deck said it
                # armed the group from THIS hold (deck-input `taken`;
                # review of PR #90, P3-1): a deck key or the Morning page
                # may have armed it meanwhile. The deck's word follows
                # flamesafe's status by a read or two, so it is waited
                # for up to TAKEN_WAIT_S; then the hold ends without credit.
                now = self.clock()
                with self._arm_lock:
                    h = self._holds.get(i)
                    mine = (h is not None and h["token"] == token and
                            h["id"] == body.get("hold_id"))
                    took = mine and \
                        self._deck_refused.get(h["id"]) == "taken"
                    wait = False
                    if mine and not took:
                        h.setdefault("wanted_at", now)
                        wait = now - h["wanted_at"] < TAKEN_WAIT_S
                        if wait:
                            h["beat"] = now
                    if mine and not wait:
                        del self._holds[i]
                        self._deck_refused.pop(h["id"], None)
                if mine and wait:
                    return 200, {"ok": True, "hold_id": h["id"],
                                 "held_s": round(self._hold_held(h), 3),
                                 "needs_s": SCREEN_HOLD_S}
                if mine:
                    if took:
                        text = (f"{gname} is asked for: the Stream Deck took "
                                f"the hold and set it. flamesafe's lamp shows "
                                f"when it is armed.")
                        what = (f"{who}'s hold to arm {gname} on the "
                                f"{device} was taken by the Stream Deck "
                                f"after {self._hold_held(h):.1f} s.")
                    else:
                        text = (f"{gname} is asked for. flamesafe's lamp "
                                f"shows when it is armed.")
                        what = (f"{who}'s hold to arm {gname} on the "
                                f"{device} ended: the group was asked for "
                                f"without the Stream Deck saying this hold "
                                f"did it.")
                    self._journal(who, device, "arm hold",
                                  "taken" if took else "ended", what)
                    return 200, {"ok": True, "armed": True, "taken": took,
                                 "hold_id": h["id"], "text": text,
                                 "held_s": round(self._hold_held(h), 3),
                                 "needs_s": SCREEN_HOLD_S}
            return refuse(409, f"{gname} is already armed or asked for.")
        why = self.arm_refusal(gname, ctx.device)
        if why:
            return refuse(409, why)
        now = self.clock()
        if body.get("hold_id") is not None:
            with self._arm_lock:
                code = self._deck_refused.get(body.get("hold_id"))
            if code is not None and code != "taken":
                # The Stream Deck would not take this hold (its own rules,
                # streamdeck.Controller.screen_pass): said, and let go. The
                # code rides along for the page's own words (2026-10-26).
                c, b = refuse(409, DECK_REFUSALS[code].format(g=gname))
                b["code"] = code
                return c, b
            # A heartbeat for a hold already under way. If that hold is not
            # the live one any more (a gap longer than ARM_BEAT_GAP_S, an
            # Abort, a disarm, a restart), it is over: a hold that was
            # interrupted never carries on, the finger has to come up and
            # go down again. A live one is credited with the gap since its
            # last beat, never more than ARM_BEAT_CREDIT_S of it.
            with self._arm_lock:
                h = self._holds.get(i)
                live = (h is not None and h["token"] == token and
                        h["id"] == body.get("hold_id") and
                        self.hold_live(h, now) and
                        "wanted_at" not in h)
                if live:
                    # `now` was read before the lock: a beat answered out
                    # of order never moves the last beat back.
                    h["held"] = float(h.get("held") or 0.0) + max(
                        0.0, min(now - h["beat"], ARM_BEAT_CREDIT_S))
                    h["beats"] = int(h.get("beats") or 0) + 1
                    h["beat"] = max(h["beat"], now)
                    return 200, {"ok": True, "hold_id": h["id"],
                                 "held_s": round(self._hold_held(h), 3),
                                 "needs_s": SCREEN_HOLD_S}
            if h is not None and h["token"] == token and \
                    h["id"] == body.get("hold_id") and "wanted_at" in h:
                return refuse(409, f"{gname} was asked for and then let go "
                                   f"again during this hold. Lift your "
                                   f"finger and hold again.")
            return refuse(409, "The hold was interrupted. Lift your finger "
                               "and hold again.")
        with self._arm_lock:
            h = self._holds.get(i)
            # A live hold is nobody else's to take over or restart: not
            # another device's, and with no sign-in not another tab's on
            # the same device either (Jeff, 2026-10-07). Only one hold at a
            # time, and a new one starts only once it has gone: another
            # device's while it is live (ARM_BEAT_GAP_S). The same
            # device's only while it is beating (ARM_BEAT_CREDIT_S): its
            # own press after a lift can land before its let go on a slow
            # link, and must not be refused for 1.5 s. That replaces the
            # hold in its gap (said in the journal); the new one starts
            # from nothing, with a new id the deck starts again on.
            replaced = None
            if self.hold_live(h, now) and \
                    (h["token"] != token or
                     now - h["beat"] <= ARM_BEAT_CREDIT_S):
                theirs = h["who"]
                h = "busy"
            else:
                if self.hold_live(h, now):
                    replaced = h
                self._hold_ids += 1
                h = {"token": token, "who": who, "device": device,
                     "group": gname, "start": now, "beat": now,
                     "held": 0.0, "beats": 0, "id": self._hold_ids}
                self._holds[i] = h
        if h == "busy":
            why = (f"{theirs} is already holding {gname}. Only one hold at "
                   f"a time.")
            self._journal(who, device, "arm hold", "refused",
                          f"{who}'s hold to arm {gname} on the {device} was "
                          f"refused. {why}")
            return 409, {"error": why, "let_go": True}
        if replaced is not None:
            self._journal(who, device, "arm hold", "replaced",
                          f"{replaced['who']}'s hold to arm {gname} on the "
                          f"{replaced['device']} was let go: a new press "
                          f"from the same {device} came while it was in a "
                          f"gap.")
        self._journal(who, device, "arm hold", "started",
                      f"{who} started holding to arm {gname} on the "
                      f"{device}. The Stream Deck arms it only if the hold "
                      f"lasts {SCREEN_HOLD_S:g} s and every rule allows it.")
        return 200, {"ok": True, "hold_id": h["id"], "held_s": 0.0,
                     "needs_s": SCREEN_HOLD_S}

    def arm_release(self, body, ctx):
        try:
            i, gname = self._group_index(body)
        except ValueError:
            return 200, {"ok": True}
        h = self._drop_hold(i, ctx.device)
        if h is not None:
            held = self._hold_held(h)
            self._journal(h["who"], h["device"], "arm hold", "let go",
                          f"{h['who']} let go of {gname} on the "
                          f"{h['device']} after {held:.1f} s.")
        return 200, {"ok": True}

    # -- tap, then confirm, to arm (confirmarm.py, Jeff 2026-11-27) --------
    def confirm_arm_refusal(self, i, gname, ctx, seen, since=None):
        """Why a tap to arm group i could not become a hold right now, in
        a sentence, or "". Everything arm_hold checks before it starts a
        hold, asked at the Arm tap and again at the Confirm; arm_hold then
        checks it all once more on every beat. `since` (the engine's
        clock at the Arm tap): a Stop, a Hold or a disarm that cut holds
        after it refuses the Confirm, whatever the page has read since."""
        if not self.arming_enabled():
            return ARMING_OFF
        try:
            seen = float(seen)
        except (TypeError, ValueError):
            seen = None
        if seen is None or \
                abs(self.wall() - seen / 1000.0) > ARM_PAGE_FRESH_S:
            return (f"The page's status is more than {ARM_PAGE_FRESH_S:g} s "
                    f"old. Wait for it to be live, then tap Arm again.")
        cut = self._arm_cut_since(i, seen / 1000.0)
        if not cut and since is not None:
            with self._arm_lock:
                cuts = (self._arm_cut.get("all"), self._arm_cut.get(i))
            cut = any(c is not None and c[0] >= since for c in cuts)
        if cut:
            return CONFIRM_ARM_CUT
        fl = self.flame_status.view() if self.flame_status else None
        if not fl or fl["stale"] or fl["age_ms"] is None or \
                fl["age_ms"] > ARM_FRESH_S * 1000:
            return ("flamesafe has not reported in the last second, so its "
                    "real armed state is not known. Nothing can arm from "
                    "here until it does.")
        g = fl["groups"][i]
        if g["armed"] == "armed" or g["wanted"]:
            return f"{gname} is already armed or asked for."
        why = self.arm_refusal(gname, ctx.device)
        if why:
            return why
        with self._arm_lock:
            h = self._holds.get(i)
            if self.hold_live(h):
                return (f"{h['who']} is already holding {gname}. Only one "
                        f"hold at a time.")
        return ""

    def confirm_arming(self):
        """The engine's one confirmarm.ConfirmArm, built on first use."""
        ca = self.confirm_arm
        if ca is None:
            from . import confirmarm

            def release(i, token):
                self._drop_hold(i, token)

            def session_live(ctx):
                # With users on, the sign-in of the Confirm must still
                # stand: signing out ends it (as for the cleaning).
                if not self.users_active():
                    return True
                token = getattr(ctx, "token", "")
                return bool(token) and \
                    self.users.session(token) is not None
            def cut_since(i, since):
                with self._arm_lock:
                    cuts = (self._arm_cut.get("all"), self._arm_cut.get(i))
                return any(c is not None and c[0] >= since for c in cuts)

            def asked(i):
                fl = self.flame_status.view() if self.flame_status else None
                try:
                    g = fl["groups"][i]
                except (TypeError, KeyError, IndexError):
                    return False
                return g.get("armed") == "armed" or bool(g.get("wanted"))
            with self._confirm_arm_lock:
                # One only: two first taps at once never build two.
                if self.confirm_arm is None:
                    self.confirm_arm = confirmarm.ConfirmArm(
                        self.arm_hold, release, self.confirm_arm_refusal,
                        session_live=session_live, cut_since=cut_since,
                        asked=asked, journal=self._journal,
                        clock=self.clock, wall=self.wall,
                        threaded=self.confirm_arm_threaded)
                ca = self.confirm_arm
        return ca

    def _confirm_arm_actor(self, body, ctx):
        """(who, screen, i, gname) as arm_hold names them, or ValueError."""
        who, device = ctx.device, ctx.screen
        if self.users_active():
            who = self.signed_in_name(ctx, body)
        i, gname = self._group_index(body)
        return who, device, i, gname

    def arm_request(self, body, ctx):
        """The Arm tap: every rule checked, a one-use ticket answered.
        Nothing is armed or held."""
        if not self.arming_enabled():
            return 403, {"error": ARMING_OFF, "arming_off": True}
        try:
            who, device, i, gname = self._confirm_arm_actor(body, ctx)
        except ValueError as e:
            return 400, {"error": str(e)}
        return self.confirm_arming().request(i, gname, ctx, who, device,
                                             body.get("seen"))

    def arm_confirm(self, body, ctx):
        """The Confirm tap: the ticket, the same device and person, every
        rule again, then the engine holds the group's key itself."""
        if not self.arming_enabled():
            return 403, {"error": ARMING_OFF, "arming_off": True}
        try:
            who, device, i, gname = self._confirm_arm_actor(body, ctx)
        except ValueError as e:
            return 400, {"error": str(e)}
        return self.confirm_arming().confirm(i, gname, ctx, who, device,
                                             body.get("seen"),
                                             body.get("ticket"))

    # -- the phone page's master DISARM ------------------------------------
    def master_mode(self):
        """What the master DISARM does besides the flames: the three
        switches, read at most once a second. Missing or unreadable: hazers
        and lasers on, Stop off. Never raises, and never waits on a save
        or another read under way (a slow disk): then the last value
        read, or hazers and lasers on (third review, B-P1-2)."""
        c = self._master_mode
        now = self.clock()
        if c is not None and 0 <= now - c[0] < 1.0:
            return dict(c[1])
        if not self._master_lock.acquire(timeout=0.05):
            c = self._master_mode or self._master_last
            return dict(c[1]) if c is not None else \
                dict(PHONE_MASTER_DEFAULT)
        try:
            c = self._master_mode
            if c is not None and 0 <= now - c[0] < 1.0:
                return dict(c[1])
            try:
                v = master_switches(load_settings(self.folder)
                                    ["phone_master_disarm"])
            except Exception:                        # noqa: BLE001
                v = dict(PHONE_MASTER_DEFAULT)
            self._master_mode = self._master_last = (now, v)
            return dict(v)
        finally:
            self._master_lock.release()

    def master_disarm(self, body, ctx):
        """Every step of the master DISARM, each through its own route
        with all its rules, in one request. The flames always, and FIRST,
        before anything is read: no setting and no file stands between
        the press and the flame disarm. Never stops at a step that
        failed: each one is tried, and the answer names any that failed.
        A step for something this engine does not have (no hazers, no
        Startup page) is not a failure; the flame step not being there
        is. A press that took longer than MASTER_STOP_FRESH_S to arrive
        (the page says how old it is) still disarms everything, and does
        not stop a show that may have started since."""
        done, failed, skipped = [], [], []

        def step(name, extra, what):
            try:
                code, out, _h = self.post("/api/remote/" + name,
                                          dict(extra, seen=body.get("seen")),
                                          ctx)
            except Exception as e:                   # noqa: BLE001
                code, out = 500, {"error": f"it could not be done "
                                           f"({type(e).__name__})."}
            out = out if isinstance(out, dict) else {}
            if code == 404 and name != "disarm-all":
                return                   # not in this engine
            said = str(out.get("error") or out.get("text") or "")
            if 200 <= code < 300 and not out.get("error"):
                done.append(what)
            else:
                failed.append(f"{what}: {said or 'refused'}")
        step("disarm-all", {}, "Flames")
        try:
            mode = self.master_mode()
        except Exception:                            # noqa: BLE001
            mode = dict(PHONE_MASTER_DEFAULT)
        if mode["hazers"]:
            step("hazers-off", {}, "Hazers")
        if mode["lasers"]:
            step("laser-arm", {"all": True, "on": False}, "Lasers")
        if mode["stop"]:
            age = self._press_age_s(body)
            if age > MASTER_STOP_FRESH_S:
                skipped.append(f"Stop: this press took "
                               f"{'over 999' if age > 999 else int(age)} s "
                               f"to arrive, so the show was not stopped. "
                               f"Press Stop.")
            else:
                step("stop", {}, "Stop")
        who, screen, _surface = self._actor(ctx, body)
        on = ["flames"] + [k for k in ("hazers", "lasers", "stop")
                           if mode[k]]
        if failed:
            why = ("NOT ALL DISARMED. " + " ".join(failed + skipped) +
                   " Check every lamp, and use Stop.")
            try:
                self._journal(who, screen, "master disarm", "fault",
                              f"{who or 'Someone'}'s master DISARM on the "
                              f"{screen} ({', '.join(on)}): {why}",
                              fault=True)
            except Exception:                        # noqa: BLE001
                pass
            return 500, {"ok": False, "mode": mode, "done": done,
                         "failed": failed, "skipped": skipped, "error": why}
        text = "Disarm sent: " + ", ".join(done) + "."
        if skipped:
            text += " " + " ".join(skipped)
        try:
            self._journal(who, screen, "master disarm", "done",
                          f"{who or 'Someone'} pressed the master DISARM on "
                          f"the {screen} ({', '.join(on)}). {text}")
        except Exception:                            # noqa: BLE001
            pass
        return 200, {"ok": True, "mode": mode, "done": done,
                     "skipped": skipped, "text": text}

    def _press_age_s(self, body):
        """How old a press is when it arrives, in seconds: the larger of
        what the page says (age_ms, counted from the tap; a phone asleep
        stops counting) and how long ago the status it was pressed on was
        served (seen, this engine's own clock, so time in flight counts
        too). Anything that is not a plain number is 0: a press that
        says nothing is fresh. Never raises."""
        best = 0.0
        try:
            a = body.get("age_ms")
            if isinstance(a, (int, float)) and not isinstance(a, bool) \
                    and math.isfinite(a) and a > 0:
                best = a / 1000.0
            sn = body.get("seen")
            if isinstance(sn, (int, float)) and not isinstance(sn, bool) \
                    and math.isfinite(sn) and sn > 0:
                best = max(best, self.wall() - sn / 1000.0)
        except Exception:                            # noqa: BLE001
            pass
        return best

    def master_mode_locked(self):
        """Why the master DISARM's meaning may not be changed right now,
        or "": a show playing (the schedule's, or the show clock playing
        a cue with no schedule or in Programming), or anything armed,
        asked for or not known. Anything that cannot be read counts as
        armed."""
        try:
            if self.show_live_refusal():
                return "A show is playing."
            fl = self.flame_status.view() if self.flame_status else None
            if fl is not None and any(
                    g.get("armed") != "disarmed" or g.get("wanted")
                    for g in fl.get("groups") or []):
                return "A flame group is armed or not known."
            hz = self.hazers
            if hz is not None and any(
                    h.get("armed") for h in hz.view().get("hazers") or []):
                return "A hazer is armed."
            m = self.morning
            if m is not None and m.laser_arm.armed_ids():
                return "A laser is armed."
        except Exception as e:                       # noqa: BLE001
            return f"The rig's state could not be read ({type(e).__name__})."
        return ""

    def master_mode_set(self, body, ctx):
        """Change one or more of the three switches. The flames are not
        one of them: a body that names them is refused. With no users set
        up (the role matrix then lets every press through) only the show
        PC itself may change it. One change at a time, and the answer is
        what the next press does."""
        want = {k: body[k] for k in ("hazers", "lasers", "stop")
                if k in body}
        if not want or "flames" in body or any(
                v is not True and v is not False for v in want.values()):
            return 400, {"error": "Say hazers, lasers or stop, each true or "
                                  "false. The flames are always disarmed. "
                                  "Nothing was changed."}
        if not self.users_active() and not getattr(ctx, "local", False):
            return 403, {"error": "With no users set up, the master DISARM "
                                  "is changed on the show PC only. Nothing "
                                  "was changed."}
        locked = ("The master DISARM is changed only with no show playing "
                  "and nothing armed. Nothing was changed.")
        who, screen, _surface = self._actor(ctx, body)
        with self._master_lock:
            why = self.master_mode_locked()
            if why:
                return 409, {"error": f"{why} {locked}"}
            self._master_mode = None
            old = self.master_mode()
            new = dict(old, **want)
            def now_reads():
                # What the file holds after a save that raised (it can
                # raise after writing): read again, never assumed.
                self._master_mode = None
                try:
                    return master_switches(load_settings(self.folder)
                                           ["phone_master_disarm"])
                except Exception:                    # noqa: BLE001
                    return dict(PHONE_MASTER_DEFAULT)

            def said(mode):
                return ", ".join(["flames"] + [
                    k for k in ("hazers", "lasers", "stop") if mode[k]])
            try:
                save_settings(self.folder, phone_master_disarm=new)
            except (ValueError, OSError) as e:
                got = now_reads()
                if got == old:
                    return 409, {"error": f"Not changed: {e}",
                                 "mode": got}
                why = (f"The master DISARM could not be saved cleanly "
                       f"({e}). It now does: {said(got)}.")
                self._journal(who, screen, "master disarm mode", "fault",
                              why, fault=True)
                return 500, {"ok": False, "error": why, "mode": got}
            self._master_mode = self._master_last = (self.clock(),
                                                     dict(new))
            # Something armed while it was being saved: put it back.
            why = self.master_mode_locked()
            if why:
                try:
                    save_settings(self.folder, phone_master_disarm=old)
                    self._master_mode = self._master_last = (
                        self.clock(), dict(old))
                    return 409, {"error": f"{why} {locked}"}
                except (ValueError, OSError) as e:
                    got = now_reads()
                    if got == old:
                        return 409, {"error": f"{why} {locked}"}
                    # Not put back: said as the fault it is, never as a
                    # plain change (third review, B-P1-1).
                    bad = (f"{why} The master DISARM was changed while "
                           f"that happened and could NOT be put back "
                           f"({e}). It now does: {said(got)}. Check it "
                           f"before relying on it.")
                    self._journal(who, screen, "master disarm mode",
                                  "fault", bad, fault=True)
                    return 500, {"ok": False, "error": bad, "mode": got}
        on = ["flames"] + [k for k in ("hazers", "lasers", "stop") if new[k]]
        text = (f"{who} set the phone page's master DISARM on the {screen}: "
                f"{', '.join(on)}.")
        self._journal(who, screen, "master disarm mode", "done", text)
        return 200, {"ok": True, "mode": new, "text": text}

    # -- tap, then confirm, for a timed purge (confirmpurge.py) -------------
    def purge_confirm_refusal(self, ctx, ids, seconds, seen):
        """(why, whole seconds): why a tap to purge these machines for this
        long could not go ahead right now, or "". What can be known before
        anything is selected; purge-select and purge-timed then apply
        every rule of their own, on every step."""
        from . import morning as morning_mod
        m = self.morning
        if m is None:
            return "The Startup page is not set up in this engine.", None
        if not self.purge_enabled(ctx.local):
            return ("Arming a purge from here is switched off "
                    "(purge_arming, and from the show network "
                    "screen_arming, in ltcplay_remote.json)."), None
        try:
            deck_alive = self.clock() - (self._deck_seen or -1e9) <= \
                self.DECK_QUIET_S
        except Exception:                            # noqa: BLE001
            deck_alive = False
        if not deck_alive:
            return ("The Stream Deck program has not read this engine in "
                    "the last 2 s, and it is what arms a group for the "
                    "purge. Nothing was armed."), None
        ts = self.timed_purge_settings()
        if ts["error"]:
            return f"No timed purge: {ts['error']}", None
        secs, swhy = morning_mod.timed_seconds(seconds, ts["max_s"])
        if swhy:
            return swhy, None
        if not isinstance(ids, list) or not ids or len(ids) > 64 or \
                not all(isinstance(x, str) and x for x in ids) or \
                len(set(ids)) != len(ids):
            return "Name the machines to purge. Nothing was changed.", None
        unknown = [x for x in ids if x not in m.cfg.by_id]
        if unknown:
            return (f"There is no machine called {unknown[0]}. Nothing was "
                    f"changed."), None
        for x in ids:
            mach = m.cfg.by_id[x]
            if m.lockout.is_locked("machine", x):
                return (f"{mach.name} is locked out. Unlock it, or leave "
                        f"it out. Nothing was changed."), None
        # This screen's last tap on a machine (a purge just ended or
        # stopped counts) starts the purge's own 2 s double tap window:
        # said here, in its own words, before a ticket is given (second
        # review of #310, P2-2).
        try:
            now = m.purge._clock()
            wait = max((morning_mod.TAP_IGNORE_S - (now - t)
                        for x in ids
                        for t in [m.purge._taps.get((ctx.device, x))]
                        if t is not None and
                        0 <= now - t < morning_mod.TAP_IGNORE_S),
                       default=0.0)
        except Exception:                            # noqa: BLE001
            wait = 0.0
        if wait > 0:
            return (f"A purge on this screen ended under "
                    f"{morning_mod.TAP_IGNORE_S:g} s ago. Wait a moment, "
                    f"then tap Purge again. Nothing was changed."), None
            never = m.cfg.purge_refusal(mach)
            if never:
                return f"{mach.name}: {never}", None
        try:
            seen_ok = abs(self.wall() - float(seen) / 1000.0) <= 1.0
        except (TypeError, ValueError):
            seen_ok = False
        why = m.purge._refusal(ctx.device, seen_ok)
        if why:
            return why, None
        try:
            why = m.fire_arrange_refusal() or ""
        except Exception as e:                       # noqa: BLE001
            why = (f"Arrange mode could not be read ({type(e).__name__}). "
                   f"Nothing was changed.")
        if why:
            return why, None
        if m.device_arranging(ctx.device):
            return (f"{ctx.device} is in Arrange mode on the Startup page. "
                    f"Nothing was changed."), None
        p = m.purge
        with p._lock:
            busy = bool(p.selected) or p.fire is not None or \
                p.timed_hold is not None
            owner = p.owner
        if busy:
            return ((f"{owner} has a purge selected or running. "
                     if owner else "A purge is selected or running. ") +
                    "One purge at a time: Clear it first."), None
        why = self.timed_purge_blockers(None)
        if why:
            return f"No timed purge: {why}", None
        return "", secs

    def confirm_purging(self):
        """The engine's one confirmpurge.ConfirmPurge, built on first use."""
        cp = self.confirm_purge
        if cp is None:
            from . import confirmpurge

            def armed(ids):
                m = self.morning
                fl = self.flame_status.view() if self.flame_status else None
                if m is None or not fl or fl["stale"] or \
                        fl["age_ms"] is None or \
                        fl["age_ms"] > ARM_FRESH_S * 1000:
                    return False
                on = {g["name"] for g in fl["groups"]
                      if g.get("armed") == "armed"}
                try:
                    return all(m.cfg.by_id[x].group in on for x in ids)
                except KeyError:
                    return False

            def selected(ids, device):
                # Exactly the ticket's machines, this device's: one added
                # or taken off by anyone ends the run (the cold review of
                # #310: a machine added after Confirm was fired too).
                m = self.morning
                if m is None:
                    return False
                with m.purge._lock:
                    return m.purge.owner == device and \
                        set(ids) == set(m.purge.selected)

            def clear(device, why):
                # The system's clear (a page that closed), never an
                # operator's Clear: the purge's groups stay remembered
                # until flamesafe reports them off, so a show start still
                # waits for that (#266, #269). Only this device's own.
                m = self.morning
                if m is None:
                    return
                with m.purge._lock:
                    mine = m.purge.owner == device
                if mine:
                    m.purge.clear(why)

            def stop(why):
                m = self.morning
                if m is not None:
                    m.purge.stop(why)

            def running():
                m = self.morning
                return m is not None and m.purge.timed_running()

            def last():
                m = self.morning
                return getattr(m.purge, "timed_last", "") if m else ""

            def session_live(ctx):
                # Still signed in, and still allowed to arm: the
                # watcher's own steps never pass the web layer's role
                # check, so it is asked here on every pass.
                if not self.users_active():
                    return True
                # session_check never waits on the users' lock (a
                # password hash runs under it): Stop purge waits on this
                # watcher's lock, so the watcher waits on nothing. Busy:
                # asked again on the next pass, 0.1 s on.
                token = getattr(ctx, "token", "")
                how, s = self.users.session_check(token) if token \
                    else ("gone", None)
                if how in ("busy", "off"):
                    return True
                return s is not None and \
                    self.users.may(s.get("role"), "arm") is True
            with self._confirm_arm_lock:
                if self.confirm_purge is None:
                    self.confirm_purge = confirmpurge.ConfirmPurge(
                        self.morning_post, self.purge_confirm_refusal,
                        armed, selected, running, clear=clear, stop=stop,
                        last=last,
                        session_live=session_live, journal=self._journal,
                        clock=self.clock, wall=self.wall,
                        threaded=self.confirm_purge_threaded,
                        cut_mark=self.purge_cut_mark)
                cp = self.confirm_purge
        return cp

    def purge_cut_mark(self):
        """A value that changes at every Stop and Hold (_halt_seq) and at
        every Disarm, of all groups or of one (_arm_cut): confirmpurge
        voids a Purge tap, and a run that has not fired, across any of
        them. A plain read."""
        with self._arm_lock:
            cuts = tuple(sorted((str(k), v[0])
                                for k, v in self._arm_cut.items()))
        # And the presses that are none of those here: the show PC page's
        # own Stop, an announcement's Hold, an operator's Clear
        # (purge_cut_now), and a group that went from armed to not at
        # flamesafe (a disarm on the Stream Deck's own key).
        return (getattr(self, "_halt_seq", 0), cuts,
                getattr(self, "_purge_cuts", 0),
                getattr(self.flame_status, "offs", 0))

    def purge_cut_now(self):
        """A press that must void a pending Purge tap and end a confirmed
        purge that has not fired, and is not a Stop, Hold or Disarm of
        this module's own. Never raises."""
        try:
            self._purge_cuts = getattr(self, "_purge_cuts", 0) + 1
        except Exception:                        # noqa: BLE001
            pass

    def _confirm_purge_actor(self, body, ctx):
        who, device = ctx.device, ctx.screen
        if self.users_active():
            who = self.signed_in_name(ctx, body)
        return who, device

    def purge_request(self, body, ctx):
        """The Purge tap: the rules checked, a one-use ticket answered.
        Nothing is selected, armed or fired."""
        who, device = self._confirm_purge_actor(body, ctx)
        return self.confirm_purging().request(
            ctx, who, device, body.get("machines"), body.get("seconds"),
            body.get("group") if isinstance(body.get("group"), str) else "",
            body.get("seen"))

    def purge_confirm(self, body, ctx):
        """The Confirm tap: the ticket, the same device and person, the
        rules again, then the engine runs the whole timed purge."""
        who, device = self._confirm_purge_actor(body, ctx)
        return self.confirm_purging().confirm(ctx, who, device,
                                              body.get("ticket"),
                                              body.get("seen"))

    def group_disarm(self, body, ctx, confirm=True):
        """Disarm one group: handed to the Stream Deck process, which owns
        the arm link, as an instant tap of that group's key. Never waits
        on a fresh page, and never gated by a role or a sign-in.

        The same rule as Disarm all flame groups (2026-10-29): the answer
        says what is known, never only "sent".
          - the Stream Deck program has not read this engine within
            PLAIN_DECK_FRESH_S, or flamesafe's status is not reaching this
            engine (nothing could confirm it): the forced disarm at once,
            sent before anything is written to disk (as Abort's
            _disarm_now);
          - else flamesafe must report the group off and not wanted, in a
            fresh status received GROUP_DISARM_SETTLE_S or more after the
            deck read the disarm, within PLAIN_CONFIRM_S: "confirmed";
            else the forced disarm then.
        The forced disarm is the show's flames_disarm_all, the flame
        link's disarm_all (the Abort's; the link has no one-group
        disarm): every group needs Arm again, every hazer goes off, and
        the show's flames stay at zero until Hold then Resume or a new
        run. Said so in the answer, journaled as a fault, with a flames
        alert. `confirm` False (the wave flamer cleaning, which confirms
        with its own Disarm all fallback) answers once the disarm is
        handed over, as before."""
        try:
            i, gname = self._group_index(body)
        except ValueError as e:
            return 400, {"error": str(e)}
        who, device, _surface = self._actor(ctx, body)
        if not self.arming_enabled():
            # The Stream Deck reads a screen's per-group disarm only while
            # screen arming is on (review of PR #43, P0-4): said, never
            # "sent" to nobody.
            why = ("Disarming one group from a screen goes through the "
                   "Stream Deck's screen link, which is off with screen "
                   "arming. Use Disarm all flame groups, or the group's key "
                   "on the Stream Deck. Nothing was changed.")
            self._journal(who, device, "disarm", "refused",
                          f"{who or 'Someone'}'s Disarm {gname} on the "
                          f"{device} was refused. {why}")
            return 409, {"error": why}
        seen = self._deck_seen
        deck_fresh = (seen is not None and
                      self.clock() - seen <= PLAIN_DECK_FRESH_S)
        status_fresh = self._flame_status_fresh()
        reads0 = self._deck_reads
        # A timed purge firing this group ends at the press, before the
        # deck has read the disarm (Jeff, 2026-10-29).
        self.timed_purge_cut(f"{who or 'someone'} pressed Disarm {gname} "
                             f"on the {device}", who, device, group=gname)
        self._drop_hold(i)
        with self._arm_lock:
            self._arm_cut[i] = (self.clock(), self.wall())
            self._disarm_ids += 1
            self._disarms.append({"id": self._disarm_ids, "group": i,
                                  "name": gname, "who": who,
                                  "device": device})
        forced = None
        if confirm and not deck_fresh:
            forced = ("Deck did not answer",
                      f"the Stream Deck program has not read this engine in "
                      f"the last {PLAIN_DECK_FRESH_S:g} s, and it is what "
                      f"carries a group's Disarm")
        elif confirm and not status_fresh:
            forced = ("No word from flamesafe",
                      "flamesafe's status is not reaching this engine, so "
                      "nothing can confirm the Disarm")
        if forced is not None:
            # The disarm first, the disk after (Abort's _disarm_now).
            sent = self._group_force_send(who, device, gname, forced[1])
        self._journal(who, device, "disarm", "sent",
                      f"{who or 'Someone'} pressed Disarm {gname} on the "
                      f"{device}. Sent to the Stream Deck, which owns the "
                      f"arm link; flamesafe's lamp shows when it is off.")
        if not confirm:
            return 200, {"ok": True, "text": f"Disarm {gname} sent."}
        if forced is not None:
            return self._group_disarm_said(who, device, gname, forced, sent)
        if self._group_seen_off(i, gname, reads0):
            text = f"Disarm {gname} confirmed: flamesafe reports it off."
            self._journal(who, device, "disarm", "confirmed",
                          f"{who or 'Someone'}'s Disarm {gname} on the "
                          f"{device} is confirmed: flamesafe reports it off "
                          f"and not asked for.")
            return 200, {"ok": True, "confirmed": True, "text": text}
        late = ("Not confirmed",
                f"flamesafe did not report {gname} off within "
                f"{PLAIN_CONFIRM_S:g} s of the Disarm")
        sent = self._group_force_send(who, device, gname, late[1])
        return self._group_disarm_said(who, device, gname, late, sent)

    def _flame_status_fresh(self):
        """True when flamesafe's status reaches this engine (a fresh
        view). Never raises."""
        try:
            v = self.flame_status.view()
            return bool(v) and not v.get("stale")
        except Exception:                        # noqa: BLE001
            return False

    def _group_seen_off(self, i, gname, reads0):
        """True once a fresh flamesafe status, received at least
        GROUP_DISARM_SETTLE_S after the deck read deck-input again (its
        read count past `reads0`), reports group `i` (still named
        `gname`) disarmed and not wanted; False when none has by
        PLAIN_CONFIRM_S. Never raises."""
        fs = self.flame_status
        end = time.monotonic() + PLAIN_CONFIRM_S
        read_at = None
        for _step in range(int(PLAIN_CONFIRM_S / GROUP_DISARM_STEP_S) + 1):
            try:
                if read_at is None and self._deck_reads > reads0:
                    read_at = fs.clock()
                got = fs.last_at
                if read_at is not None and got is not None and \
                        got - read_at >= GROUP_DISARM_SETTLE_S:
                    v = fs.view()
                    g = (v.get("groups") or [])[i]
                    if not v.get("stale") and g.get("name") == gname and \
                            g.get("armed") == "disarmed" and \
                            not g.get("wanted"):
                        return True
            except Exception:                    # noqa: BLE001
                pass
            if time.monotonic() >= end:
                break
            try:
                self._pause(GROUP_DISARM_STEP_S)
            except Exception:                    # noqa: BLE001
                break
        return False

    def _group_force_send(self, who, device, gname, why):
        """The forced disarm of a per-group Disarm: the show's
        flames_disarm_all (the flame link's disarm_all, the Abort's: every
        group, a fresh arm cycle, every hazer off, the show's flames at
        zero until Hold then Resume or a new run; the link has no
        one-group disarm). (ok, its sentence). Nothing journaled here.
        Never raises."""
        label = who or "An unnamed operator"
        fn = self._disarm_fn()
        if fn is None:
            return False, ("no flame link is connected in this engine, so "
                           "nothing could be sent")
        try:
            r = fn(f"{label} pressed Disarm {gname} on the {device} "
                   f"({why}: every group disarmed the Stop way)")
            return (bool(getattr(r, "ok", False)),
                    str(getattr(r, "sentence", "") or "").strip())
        except Exception as e:                   # noqa: BLE001
            return False, f"{type(e).__name__}: {e}"

    def _group_disarm_said(self, who, device, gname, cause, sent):
        """The answer, journal line (a fault) and flames alert for a
        per-group Disarm that was forced (`cause` is (lead, why), `sent`
        is _group_force_send's (ok, sentence)). Says what the forced
        disarm does, and "sent", never "disarmed": only flamesafe's
        status can say that."""
        label = who or "An unnamed operator"
        lead, why = cause
        ok, said = sent
        # A headline, bullets, the rest behind More (Jeff, 2026-11-11).
        # The first line is the footer's short line.
        if ok:
            alert = (f"{lead}: ALL groups disarm sent.\n"
                     f"- Disarm sent to every group. Hazers off.\n"
                     f"- Flames stay zero until Hold then Resume.\n"
                     f"- Do: Arm each group again to fire.\n"
                     f"\n"
                     f"More: Disarm {gname} "
                     f"forced ({why}): the flame link has no one-group "
                     f"disarm, so the Stop's disarm was sent to every "
                     f"flame group, every hazer is off, and the show's "
                     f"flames stay at zero until Hold then Resume or a new "
                     f"run. Each group needs Arm again (let go, then hold) "
                     f"before it can fire. {said}").strip()
        else:
            alert = (f"Disarm {gname} COULD NOT be confirmed.\n"
                     f"- {gname} may still be armed.\n"
                     f"- Do: Press Stop, or use the Stream Deck.\n"
                     f"\n"
                     f"More: Disarm {gname} COULD NOT be confirmed: {why}, "
                     f"and the forced disarm did not go out either "
                     f"({said or 'no answer'}). {gname} may still be "
                     f"armed: press Stop, or disarm at the Stream Deck.")
        self._journal(who, device, "disarm", "forced" if ok else "fault",
                      f"{label} pressed Disarm {gname} on the {device}. "
                      f"{alert}", fault=True)
        try:
            self.alerts.raise_("flames", alert)
        except Exception:                        # noqa: BLE001
            pass
        if ok:
            return 200, {"ok": True, "confirmed": False, "forced": True,
                         "text": alert}
        return 409, {"ok": False, "confirmed": False, "forced": False,
                     "error": alert}

    def deck_input(self, query=""):
        """What the Stream Deck process reads, 20 times a second: the
        fresh holds (with the held time the engine has heartbeats for) and
        the per-group disarms. Its query may carry usb_ms, the deck's
        worst USB key image write of the last minute (2026-10-21), for the
        rack screen; nothing here acts on it."""
        now = self.clock()
        self._deck_seen = now
        self._deck_reads += 1
        self._start_wait_sweep()
        self.users_file_check()
        self._deck_usb_ms = deck_usb_ms(query)
        self._deck_usb_fail = deck_usb_fail(query)
        self._deck_layout_default = deck_layout_default(query)
        self._deck_nokey = deck_nokey(query)
        self._deck_hw = deck_hw(query)
        self._deck_arm_ms = deck_arm_ms(query)
        self._deck_rearm = deck_rearm(query) + (now,)
        refused = deck_refused(query)
        taken = deck_taken(query)
        enabled = self.arming_enabled()
        holds = []
        with self._arm_lock:
            for i, h in list(self._holds.items()):
                age = now - h["beat"]
                if age > 2 * ARM_BEAT_GAP_S:
                    del self._holds[i]          # long gone; tidy up
                    continue
                holds.append({"group": i, "id": h["id"],
                              "held_s": round(self._hold_held(h), 3),
                              "fresh": self.hold_live(h, now),
                              "who": h["who"], "device": h["device"]})
            # What the deck would not take, kept for the hold's next
            # heartbeat to say (only for holds still here).
            live_ids = {h["id"] for h in self._holds.values()}
            for hid, code in refused:
                if hid in live_ids:
                    self._deck_refused[hid] = code
            for hid in taken:
                if hid in live_ids:
                    self._deck_refused[hid] = "taken"
            for hid in [k for k in self._deck_refused if k not in live_ids]:
                del self._deck_refused[hid]
            disarms = list(self._disarms)
        self._apply_pulse()
        # The open alerts too: the deck relights a key as ACK while one is
        # open, and any key press acknowledges (alerts.py).
        out = {"enabled": enabled, "holds": holds if enabled else [],
               "disarms": disarms, "alerts": self.alerts.view()}
        # The rig check under way (preroll.py): the Start key says so.
        # Display only.
        pv = self.preroll_view()
        out["preroll"] = bool(pv) and pv.get("state") in ("queued",
                                                          "checking")
        # The announcements, for the deck's page 2 keys (display only).
        av = self.announce_view()
        out["announce"] = {
            "configured": bool(av.get("configured")),
            "stale": bool(av.get("stale")),
            "ok": av.get("ok") is not False,
            # Whether a press can play now: through the show audio, or
            # on the announcement's own output (announce.route_check).
            "device_ok": bool(av.get("route_ok")),
            "ready": {i["id"]: bool(i.get("available"))
                      for i in av.get("items") or []},
            "missing": {i["id"]: bool(i.get("missing"))
                        for i in av.get("items") or []},
            "playing": (av.get("playing") or {}).get("id")}
        # The hazers (hazers.py), for the deck's page 3 keys (display only).
        hz = self.hazers
        if hz is not None:
            try:
                names = hz.names()
                if names:
                    out["hazers"] = {"names": names,
                                     "on": sorted(hz.on()),
                                     # The hazer test running: the deck's
                                     # keys say HAZE TEST, never DISARMED.
                                     "test": self._ht_names(),
                                     "down": hz.down(),
                                     "paused": hz.show() == "held"}
            except Exception:                    # noqa: BLE001
                pass
        # Who is signed in on this machine (users.py): the deck shows it
        # and acts as them.
        uv = self.user_view_for_deck()
        if uv is not None:
            out["user"] = uv
        # Whether live flame programming is on, or Programming playback with
        # the show's flame cues following it: the deck counts either as
        # running, so key 0 is Stop (STOP ALL), never FIRE (review of #130,
        # low items, 3).
        # Not known (a view that raises, answers with an error, or does not
        # say "on"): None, which the deck reads as on, so Stop wins (review
        # of #132, 4). On wins over not known.
        live = False
        for view in (self.live_flame_view, self.programming_flames_view):
            try:
                v = view()
            except Exception:                    # noqa: BLE001
                v = None
            if isinstance(v, dict) and v.get("on") is True:
                live = True
            elif not isinstance(v, dict) or "error" in v or \
                    not isinstance(v.get("on"), bool):
                if live is False:
                    live = None
        # The wave flamer cleaning running, paused or being held counts as
        # running too, so the deck's key 0 is Stop (cleaning.py).
        cl = self.cleaning
        if cl is not None:
            try:
                if cl.active():
                    live = True
            except Exception:                    # noqa: BLE001
                live = None if live is False else live
        out["flames_live"] = live
        # The Morning and Shutdown page (morning.py): whether it is open
        # (the deck re-maps itself while it is), the groups the purge
        # selection needs armed, and the locks. The deck arms a purge
        # group only while the engine says purge arming is on.
        m = self.morning
        if m is not None:
            try:
                mv = m.deck_view()
            except Exception as e:                   # noqa: BLE001
                mv = {"open": False, "purge": {"wanted_groups": [],
                                               "selected": 0, "firing": False},
                      "locks": {}, "error": f"{type(e).__name__}: {e}"}
            mv["purge_enabled"] = self.purge_enabled(local=True)
            out["morning"] = mv
        return out

    # -- the Morning and Shutdown page (morning.py) --------------------------
    def purge_enabled(self, local):
        """May a purge be armed from here? purge_arming (default on) for
        the machine itself; a device on the show network also needs
        screen_arming, the switch every other arming from the network has
        (MORNING.md, T9). A broken settings file: off."""
        try:
            rs = load_settings(self.folder)
        except (ValueError, OSError):
            return False
        if rs["purge_arming"] is not True:
            return False
        return bool(local) or rs["screen_arming"] is True

    def may_act_from(self, local):
        """May a device UNLOCK a machine or turn a laser test ON from here?
        The show machine itself always; a device on the show network only
        with screen_arming (review of PR #68, P2-4 and P2-5: the two things
        on this page that raise risk from the network are gated like
        arming). Locking stays open to every device: it only lowers risk."""
        if local:
            return True
        try:
            rs = load_settings(self.folder)
        except (ValueError, OSError):
            return False
        return rs["screen_arming"] is True

    def _morning_journal(self, text, action="morning", outcome="done",
                         who="", screen="", fault=False, **_kw):
        self._journal(who or "system", screen or "engine", action, outcome,
                      text, fault=fault)

    # -- live flame programming (flameprog.py) ------------------------------
    def live_flame_settings_path(self):
        return os.path.join(self.folder, SETTINGS_FILE)

    def live_flame_blockers(self):
        """Why the engine forbids live flame programming right now (entry
        and every watch pass), in a sentence, or "": a show live or held,
        an Abort standing, the show clock playing, Run pressed, flamesafe
        not reporting, the flame link not sending, a purge selected."""
        why = self.show_live_refusal()
        if why:
            return why
        svc = self.schedule
        m = getattr(svc, "machine", None)
        state = getattr(m, "state", None)
        if state in ("HOLD", "PAUSED"):
            return "a Hold is standing; Resume first"
        s = getattr(self.control, "session", None)
        if s is not None and getattr(s, "running", False):
            return ("show control is on (a show file is running), so the "
                    "show may send flame cues; turn show control off first "
                    "(End rehearsal in a rehearsal)")
        try:
            cs = self.control.state() or {}
        except Exception:                        # noqa: BLE001
            cs = {}
        if cs.get("running") or cs.get("starting"):
            return ("show control is on (a show file is running); turn "
                    "show control off first (End rehearsal in a rehearsal)")
        fs = self.flame_status
        fl = fs.view() if fs is not None else None
        if not fl or fl.get("stale"):
            return ("flamesafe has not reported in the last second, so its "
                    "link and armed groups are not known")
        lf = self.live_flame
        link = lf.link() if lf is not None and hasattr(lf, "link") else None
        if link is not None:
            try:
                sender = link.sender_state()
            except Exception:                    # noqa: BLE001
                sender = "unknown"
            if sender not in ("running",):
                return (f"the flame link to flamesafe is not sending "
                        f"({sender})")
            if getattr(link, "lock_alarm", ""):
                return f"the flame link has an alarm: {link.lock_alarm}"
            if link.purge_active():
                return "a purge is firing on the Morning and Shutdown page"
        mo = self.morning
        pg = getattr(mo, "purge", None) if mo is not None else None
        if pg is not None and pg.selected:
            return ("machines are selected for a purge on the Morning and "
                    "Shutdown page; clear the purge selection first")
        # The fuel pump (re-review A of #188, N1): at the start only (the
        # mode not yet on; begin() asks this after marking itself
        # starting), never on a watch pass, so a pump can never end a
        # running session (and with it, by its disarm, the pump).
        if lf is None or not getattr(lf, "on", False):
            why = self.live_flame_pump_refusal()
            if why:
                return why
        return ""

    def live_flame_armed_groups(self):
        """The flame groups flamesafe reports armed (or asked for), or None
        when its status is not fresh."""
        fs = self.flame_status
        fl = fs.view() if fs is not None else None
        if not fl or fl.get("stale"):
            return None
        # Armed, or being armed (wanted: the Stream Deck is asking for it,
        # flamesafe's "held" while it waits): review of PR #96, P3-1. A
        # second group is seen before flamesafe can arm it.
        return [g["name"] for g in fl.get("groups") or []
                if g.get("armed") == "armed" or g.get("wanted")]

    def live_flame_arm_refusal(self, gname):
        """With live flame programming on and one group at a time: a hold
        on a second group is refused, named. "" otherwise."""
        lf = self.live_flame
        if lf is None or not lf.on:
            return ""
        s = lf.settings
        if s is None or not s.one_group:
            return ""
        armed = self.live_flame_armed_groups()
        if armed is None:
            return ("Live flame programming is on and flamesafe's armed "
                    "groups are not known, so nothing arms from here.")
        others = [n for n in armed if n != gname]
        if others:
            return (f"Live flame programming is on and {others[0]} is "
                    f"already armed: one flame group at a time. Disarm it "
                    f"first.")
        return ""

    def live_flame_cut(self, reason, who="", screen=""):
        """At an Abort, Hold or Start now press: the program slot shut now
        (LiveFlame.cut), and the rest of ending it (journal, audit, the
        disarm of every group) on a thread of its own. Never raises, never
        waits."""
        lf = self.live_flame
        if lf is None:
            return False
        try:
            if not lf.cut(reason):
                return False
            threading.Thread(target=lf.end, args=(reason,),
                             kwargs={"who": who, "screen": screen,
                                     "system": not who},
                             daemon=True,
                             name="ltcplay-live-flame-end").start()
            return True
        except Exception:                        # noqa: BLE001
            return False

    def live_flame_end(self, reason, who="", screen=""):
        """End live flame programming now, if it is on (D2: every flame
        group disarmed). Never raises."""
        lf = self.live_flame
        if lf is None:
            return False
        try:
            return lf.end(reason, who=who, screen=screen,
                          system=not who)
        except Exception:                        # noqa: BLE001
            return False

    def live_flame_view(self):
        lf = self.live_flame
        if lf is None:
            return {"available": False, "on": False,
                    "why": "Live flame programming needs the Fire & Ice "
                           "engine with a flame link."}
        try:
            v = lf.view()
        except Exception as e:                   # noqa: BLE001
            return {"available": True, "on": False,
                    "error": f"{type(e).__name__}: {e}"}
        v["available"] = True
        return v

    def live_flame_post(self, body, ctx):
        """POST live-flame {"on": true, "confirmed": true} or {"on":
        false}. ON: the show machine itself only, confirmed, and every
        engine check (flameprog.LiveFlame.begin); the role matrix's
        Settings row is checked by web.py before this (users.classify).
        Anything but the JSON word true is OFF, from any surface, signed in
        or not."""
        who = ctx.user or ""
        screen = ctx.screen if ctx.local else ctx.device
        lf = self.live_flame
        on = body.get("on") is True
        if not on:
            if lf is None or not lf.on:
                return 200, {"ok": True, "on": False,
                             "text": "Live flame programming is off."}
            lf.end(f"{who or 'someone signed out'} turned it off on the "
                   f"{screen}", who=who or "unsigned", screen=screen,
                   system=False)
            return 200, {"ok": True, "on": False,
                         "text": "Live flame programming is OFF. Every "
                                 "flame group was sent a disarm."}
        if lf is None:
            return 409, {"error": "Live flame programming needs the Fire & "
                                  "Ice engine with a flame link. Nothing "
                                  "was changed."}
        if not ctx.local:
            self._journal(who or ctx.device, ctx.device, "live flame",
                          "refused",
                          f"Live flame programming ON from {ctx.device} was "
                          f"refused: only on the show machine itself.")
            return 403, {"error": "Live flame programming is turned on on "
                                  "the show machine itself, not from here. "
                                  "Nothing was changed."}
        # The fuel pump (2026-10-30, review B of #188, F3): live flame
        # programming ends with a disarm to every flame group, which turns
        # the pump off too; a Hold or Start now ends it. So it does not
        # start while the pump runs: Hold must never end the pump (Jeff:
        # "Off on Stop, NOT Hold"). This is the early, plain answer; the
        # check that decides is live_flame_blockers, run inside begin()
        # after it is marked starting, and pump_blocker refuses the pump
        # while live flame programming is on OR starting, with the pump's
        # run reserved before that look (re-review A of #188, N1): one of
        # the two always sees the other.
        why = self.live_flame_pump_refusal()
        if why:
            self._journal(who or "unsigned", screen, "live flame", "refused",
                          f"Live flame programming ON on the {screen} was "
                          f"refused: {why}")
            return 409, {"error": why}
        if body.get("confirmed") is not True:
            return 400, {"error": "Confirm it on the page first. Nothing "
                                  "was changed."}
        ok, text = lf.begin(who or "unsigned", screen)
        if not ok:
            return 409, {"error": text}
        return 200, {"ok": True, "on": True, "text": text}

    # -- the show's flame cues in Programming (playhead.py) -----------------
    def programming_flames_follow(self):
        """True when the show's flame cues follow the Programming transport
        here: this engine has a flame link (Fire & Ice) and the running
        show plays from the show audio (playhead.py), so Play from, Back,
        Ahead, Continue and the loop decide when flames fire. Fails
        closed: True when it cannot be told."""
        try:
            if getattr(self.flame_cues, "link", None) is None:
                return False
            ph = self.playhead
            return ph is not None and bool(ph.applies())
        except Exception:                        # noqa: BLE001
            return True

    def programming_flames_view(self):
        """For the status and the deck: "available" with a flame link in
        this engine, "follows" while the running show's flame cues follow
        the Programming transport, "on" while Programming playback is
        playing with them following, "line" the Programming screen's
        sentence. Never raises."""
        out = {"available": False, "follows": False, "on": False,
               "line": PROGRAMMING_FLAMES_LINE}
        try:
            out["available"] = \
                getattr(self.flame_cues, "link", None) is not None
            out["follows"] = bool(out["available"] and
                                  self.programming_flames_follow())
            ph = self.playhead
            out["on"] = bool(out["follows"] and ph is not None and
                             ph.active())
        except Exception as e:                   # noqa: BLE001
            out["error"] = f"{type(e).__name__}: {e}"
            out.pop("on", None)
        return out

    # The transport presses that move the position and so decide when
    # flames fire while the show's flame cues follow the transport (Jeff's
    # decision on review of #117, P1-2, kept when the switch went), and
    # those that change what a later move plays (the loop either way, the
    # marks: second review, P2-3). Pause and Follow only stop it.
    PROGRAMMING_MOVES = ("play-from", "jump", "continue", "loop", "mark-a",
                         "mark-b")
    PROGRAMMING_MOVE_REFUSED = ("Flames follow the show here; move the "
                                "position from the show PC or sign in as "
                                "an admin. Nothing was changed.")

    def programming_move_refusal(self, name, body, ctx):
        """While the show's flame cues follow the Programming transport
        (programming_flames_follow), a press that moves the position or
        changes what plays (Play from, Jump, Continue, the loop on or off,
        mark A, mark B) needs the show machine itself or someone signed in
        with the Settings permission; "" when it may go ahead. Fails
        closed."""
        if name not in self.PROGRAMMING_MOVES or \
                getattr(ctx, "local", False):
            return ""
        if not self.programming_flames_follow():
            return ""
        try:
            from . import users as users_mod
            u = self.users
            role = (getattr(ctx, "session", None) or {}).get("role")
            if u is not None and u.active() and role is not None and \
                    users_mod.allowed(u.matrix(), role, "settings"):
                return ""
        except Exception:                        # noqa: BLE001
            pass
        return self.PROGRAMMING_MOVE_REFUSED

    # -- the hazers (hazers.py) ----------------------------------------------
    def hazers_cut(self, reason, who="", screen=""):
        """Abort or Stop: every hazer OFF at the flame link now, the journal
        and audit lines on a thread of their own. Never raises, never
        waits."""
        hz = self.hazers
        self._risk_cut("hazers")
        if hz is None:
            return False
        try:
            # Which were armed, read before the cut clears them, so the
            # journal line and last_off name them (reviewer B, 1).
            was = hz.cut()
            threading.Thread(target=hz.all_off, args=(reason,),
                             kwargs={"who": who, "screen": screen,
                                     "system": not who, "was": was},
                             daemon=True, name="ltcplay-hazers-off").start()
            return True
        except Exception:                        # noqa: BLE001
            return False

    def _risk_cut(self, kind):
        """Something of `kind` was taken away now: "all" (a Stop),
        "hazers", "lasers" (a Hold's disarm included) or "lasertest". Kept
        on both clocks. A Hold leaves the hazers armed, so it is no cut to
        them. Never raises."""
        try:
            self._risk_cuts[kind] = (self.clock(), self.wall())
        except Exception:                        # noqa: BLE001
            pass

    def _risk_observe(self):
        """What is armed now against what was armed when this last
        looked: a hazer, a laser or a laser test that was on and is not
        is a cut, however it went off (a press, the Stream Deck, the
        conductor's Hold or Stop, the laser arm's own watch, the flame
        link's disarm, the night closing). Looked at on every status
        served and before every arm is judged, so no path that disarms
        has to remember to say so. A state that cannot be read counts as
        a cut. Never raises."""
        try:
            with self._risk_lock:
                # The PC's clock was set (it moved against the clock that
                # never steps): `seen` and a cut can no longer be put in
                # order, so everything pressed before now is cut once.
                try:
                    off = self.wall() - self.clock()
                    was_off = self._risk_prev.get("clock")
                    if was_off is not None and abs(off - was_off) > 0.05:
                        self._risk_cut("all")
                    self._risk_prev["clock"] = off
                except Exception:                # noqa: BLE001
                    self._risk_cut("all")
                now = {}
                try:
                    m = self.morning
                    now["lasers"] = frozenset(
                        m.laser_arm.armed_ids()) if m is not None else \
                        frozenset()
                    now["lasertest"] = frozenset(
                        list(getattr(m.lasers, "on", None) or ())) \
                        if m is not None else frozenset()
                except Exception:                # noqa: BLE001
                    now["lasers"] = now["lasertest"] = None
                try:
                    # the flame link's own set, which cannot raise
                    hz = self.hazers
                    now["hazers"] = frozenset(hz.on()) \
                        if hz is not None else frozenset()
                except Exception:                # noqa: BLE001
                    now["hazers"] = None
                for kind, cur in now.items():
                    was = self._risk_prev.get(kind, frozenset())
                    if cur is None or was - cur:
                        self._risk_cut(kind)
                    if cur is not None:
                        # a look that could not read keeps what the last
                        # good one saw, so the next still sees it go off
                        self._risk_prev[kind] = cur
        except Exception:                        # noqa: BLE001
            pass

    def risk_cut_since(self, kinds, seen):
        """True when a Stop, or something of one of `kinds` going off, came
        after the status a press says it was made on (`seen`, the wall
        clock ms that status was served at). Judged by age, the cut's on
        the clock that never steps: a PC clock set back or forward after
        a cut refuses nothing for longer than it should. A press that
        says nothing, or no finite number: False. Anything that cannot be
        judged: True (refused)."""
        try:
            if isinstance(seen, bool) or not isinstance(seen, (int, float)) \
                    or not math.isfinite(seen):
                return False
            self._risk_observe()
            kinds = (kinds,) if isinstance(kinds, str) else tuple(kinds)
            seen_age = self.wall() * 1000.0 - seen
            if seen_age < -1.0:
                # a status from this clock's future: the PC's clock was set
                # back while the press was in flight. Not judged: refused.
                return True
            now = self.clock()
            for k, (mono, _wall) in list(self._risk_cuts.items()):
                if k != "all" and k not in kinds:
                    continue
                # the cut is newer than the status by a millisecond or
                # more: a press made on the very status that showed it is
                # a fresh press
                if (now - mono) * 1000.0 < seen_age - 1.0:
                    return True
            return False
        except Exception:                        # noqa: BLE001
            return True

    def arm_after_cut(self, ctx, kinds, seen):
        """ARM_AFTER_CUT, or "", for an arm from `ctx`. Only a press from
        the network is judged: a request is delayed in flight there, never
        on this machine itself (its own screen, and the Stream Deck
        program, whose `seen` is its own press time)."""
        if getattr(ctx, "local", False):
            return ""
        return ARM_AFTER_CUT if self.risk_cut_since(kinds, seen) else ""

    def hazer_post(self, name, body, ctx):
        """POST hazer {"hazer": name, "on": true|false} (arm or disarm),
        hazers-off, and hazer-level {"hazer": name or "all", "haze": 0 to
        100, "fan": 0 to 100}. Arming and levels are arm presses
        (users.classify, checked by web.py first) and, from the show
        network, need screen_arming (may_act_from); a disarm and Hazers off
        are never refused. (code, body)."""
        hz = self.hazers
        if hz is None:
            return 404, {"error": "There are no hazers in this engine."}
        who, device, _surface = self._actor(ctx, body)
        def late():
            # after every check of its own, just before it would arm
            why = self.arm_after_cut(ctx, "hazers", body.get("seen"))
            if why:
                self._journal(who, device, name, "refused",
                              f"{who or 'Someone'}'s hazer arm from the "
                              f"{device} was refused. {why}")
            return why
        if name == "hazers-off" or (name == "hazer" and
                                    body.get("on") is not True):
            # the press itself is a cut, armed or not: a disarm that found
            # nothing armed still outranks an arm pressed before it
            self._risk_cut("hazers")
        if name == "hazers-off":
            ht = self.hazer_test
            testing = self._ht_running()
            hz.all_off(f"{who or 'someone'} pressed Hazers off on the "
                       f"{device}", who=who, screen=device, system=False)
            if ht is not None:
                # all_off ended it; once more here, the belt.
                ht.stop(f"{who or 'someone'} pressed Hazers off on the "
                        f"{device}", who=who, screen=device, system=False)
            text = "Every hazer is DISARMED."
            if testing:
                text += " Hazer test OFF."
            return 200, {"ok": True, "text": text}
        if name == "hazers-arm-all":
            # Arm all hazers (2026-11-11): the same screen_arming rule as
            # arming one; each hazer then through Hazers.set, every refusal
            # of arming one applying to each.
            if not self.may_act_from(ctx.local):
                why = ("Arming hazers from a device on the show network "
                       "needs screen_arming (on the show machine itself: "
                       "Programming, Arming from a screen, Turn on). "
                       "Nothing was changed.")
                self._journal(who, device, name, "refused",
                              f"{who or 'Someone'}'s Arm all hazers from "
                              f"the {device} was refused. {why}")
                return 403, {"error": why}
            if late():
                return 409, {"error": ARM_AFTER_CUT,
                             "code": "arm_after_cut"}
            ok, text, armed, missed = hz.arm_all(who=who, screen=device)
            out = {"ok": ok, "text": text, "armed": armed,
                   "not_armed": [{"name": n, "why": w} for n, w in missed]}
            if not armed:
                out["error"] = text
                return 409, out
            return 200, out
        hname = body.get("hazer")
        names = hz.names()
        if isinstance(hname, int) and not isinstance(hname, bool) and \
                0 <= hname < len(names):
            hname = names[hname]
        if not isinstance(hname, str) or (
                hname not in names and
                not (name == "hazer-level" and hname == "all")):
            return 400, {"error": "That is not a hazer in flamesafe's "
                                  "config. Nothing was changed."}
        on = body.get("on") is True or name == "hazer-level"
        if on and not self.may_act_from(ctx.local):
            what = ("Setting hazer levels" if name == "hazer-level"
                    else "Arming a hazer")
            why = (f"{what} from a device on the show network needs "
                   f"screen_arming (on the show machine itself: "
                   f"Programming, Arming from a screen, Turn on). Nothing "
                   f"was changed.")
            self._journal(who, device, name, "refused",
                          f"{who or 'Someone'}'s {name} for {hname} from the "
                          f"{device} was refused. {why}")
            return 403, {"error": why}
        if name == "hazer-level":
            haze, fan = body.get("haze"), body.get("fan")
            if "preset" in body:
                # A preset is the engine's own pair of numbers, never the
                # page's: Haze and Fan together.
                pre = self.hazer_presets().get(body.get("preset")) \
                    if isinstance(body.get("preset"), str) else None
                if pre is None:
                    return 400, {"error": "That is not a hazer preset "
                                          "(low, med or high). Nothing "
                                          "was changed."}
                haze, fan = pre["haze"], pre["fan"]
            ok, text = hz.set_levels(hname, haze, fan, who=who,
                                     screen=device)
            if not ok:
                return 400, {"error": text}
            return 200, {"ok": True, "text": text}
        if on and late():
            return 409, {"error": ARM_AFTER_CUT, "code": "arm_after_cut"}
        ok, text = hz.set(hname, on, who=who, screen=device)
        if not ok:
            return 409, {"error": text}
        return 200, {"ok": True, "text": text}

    # -- house lights (houselights.py) -----------------------------------------
    def house_post(self, name, body, ctx):
        """POST house-lights {"mode": "up"|"down"|"auto"} and
        house-lights-settings {"on_halt": "up"|"stay"|"dark",
        "on_show_control_off": "keep"|"dark"}. Permission is checked by
        web.py first (users.classify). (code, body)."""
        house = self.house
        if house is None:
            return 404, {"error": "There are no house lights in this "
                                  "engine."}
        who, device, _surface = self._actor(ctx, body)
        if name == "house-lights":
            ok, text = house.press(body.get("mode"), who=who, screen=device)
            if not ok:
                return 409, {"error": text}
            return 200, {"ok": True, "text": text, "house": house.view()}
        ok, text = house.save_settings(body, who=who, screen=device)
        if not ok:
            return 400, {"error": text}
        return 200, {"ok": True, "text": text, "house": house.view()}

    # -- the hazer test (hazertest.py) ----------------------------------------
    # -- operator notes (notes.py) --------------------------------------------
    def _notes(self):
        n = getattr(self, "_notes_store", None)
        if n is None:
            from . import notes as notes_mod
            n = self._notes_store = notes_mod.Notes(self.folder, self.wall)
        return n

    def note_add(self, body, ctx):
        """POST note-add {"text"}: one note more, stamped with the engine's
        time, the signed-in person and the screen; journaled. Never edits
        or removes one. Nothing else changes."""
        who, screen, _surface = self._actor(ctx, body)
        try:
            note = self._notes().add((body or {}).get("text"), who, screen)
        except ValueError as e:
            return 400, {"error": str(e)}
        except OSError as e:
            return 500, {"error": f"The note could not be saved ({e}). "
                                  f"Nothing was saved."}
        try:
            self._journal(who or screen, screen, "note", "saved",
                          f"Note from {who or screen} on the {screen}: "
                          f"{note['text']}")
        except Exception:                        # noqa: BLE001
            pass
        return 200, {"ok": True, "note": note, "text": "Note saved."}

    def hazer_test_cut(self, reason, who="", screen=""):
        """Stop or Abort: the hazer test OFF at the flame link now, the
        journal and audit lines on a thread of their own. Never raises,
        never waits."""
        ht = self.hazer_test
        if ht is None:
            return False
        try:
            was = ht.cut()
            threading.Thread(target=ht.off, args=(reason,),
                             kwargs={"who": who, "screen": screen,
                                     "system": not who, "was": was},
                             daemon=True, name="ltcplay-hazer-test-off").start()
            return True
        except Exception:                        # noqa: BLE001
            return False

    def hazer_test_show_busy(self):
        """Why a show owns the hazers now (the hazer test is refused, and
        one running ends), or "": only while a show is actively playing
        (Jeff, 2026-11-29: "It's not supposed to lock out if show control
        is running. It's supposed to lock out only if a show is actively
        playing"). That is the scheduled show playing (SHOW), the show
        clock playing a cue (a show file's cue outside the schedule), and
        the seconds a show is starting or a Stop is being carried out.
        Show control merely being on, between shows, refuses nothing; nor
        does a Hold (between shows, after a Stop, or a show paused mid
        show) or no schedule at all. A test that is running ends when a
        show starts playing (this is asked on every beat of it), and
        Resume ends it first (tests_off_for_show). Fails closed."""
        try:
            # Read here, not through hazer_show_state (which reads an error
            # as idle): an error is busy (fail closed).
            st = self._ht_state()
            if st == "playing":
                return "a show is playing, and the show drives the hazers"
            if getattr(self.schedule, "halting",
                       lambda: False)() is True:
                return "Stop is under way"
            why = self.start_underway()
            if why:
                return why
            clock = self._ht_clock()
            if clock == "playing":
                return "a show is playing, and the show drives the hazers"
            if clock == "unknown":
                return ("show control is on with a show file that follows "
                        "incoming timecode, so a show can play at any "
                        "moment; turn show control off first")
            try:
                starting = (self.control.state() or {}).get("starting")
            except Exception:                    # noqa: BLE001
                # Fail closed: not known is busy.
                return ("show control's state could not be read, so the "
                        "test is refused")
            if starting:
                return "a show file is starting; wait for it"
        except Exception as e:                   # noqa: BLE001
            return f"the engine's state could not be read ({type(e).__name__})"
        return ""

    def _on_hold_for_tests(self):
        """True only while the schedule is on Hold (HOLD between shows or
        after a Stop, PAUSED when Hold was pressed in a show) and the show
        clock is not playing a cue: then show control's being on does not
        refuse the timed purge or the hazer test (Jeff, 2026-11-14: "with
        a show held ... the operator should be able to test anything").
        False on any error (fail closed: the show control rules apply).
        Plain reads, no locks."""
        try:
            m = getattr(self.schedule, "machine", None)
            if getattr(m, "state", None) not in ("HOLD", "PAUSED"):
                return False
            s = getattr(self.control, "session", None)
            clk = getattr(s, "clock", None) if s is not None else None
            return not (clk is not None and getattr(clk, "playing", False))
        except Exception:                        # noqa: BLE001
            return False

    def _ht_state(self):
        """The scheduled show for the hazer test: "playing" (SHOW) or
        "idle"; raises when it cannot be read. Hold (HOLD between shows or
        after a Stop, PAUSED mid show) and no schedule loaded at all are
        "idle" (Jeff, 2026-11-14: the operator may test anything then, as
        with flames; no show drives the hazers on Hold, hazers.py)."""
        m = getattr(self.schedule, "machine", None)
        if m is None:
            return "idle"
        state = m.state
        if state == "SHOW":
            return "playing"
        return "idle"

    def hazer_test_gate(self):
        """The flame link's per-frame gate for the hazer test: True only
        with no show playing (the scheduled show, or the show clock
        playing a cue). Show control being on, between shows, does not
        shut it (Jeff, 2026-11-29). Plain reads, no locks. False on any
        error."""
        try:
            if self._ht_state() != "idle":
                return False
            if self._ht_clock() != "idle":
                return False
            return True
        except Exception:                        # noqa: BLE001
            return False

    def _ht_clock(self):
        """Is show control's show file playing, for the hazer test:
        "playing", "idle" or "unknown". Only a show clock that says so
        (the audio master's `playing`) is believed. A session running a
        show file with no clock, or one that follows incoming timecode,
        cannot say whether a show plays, so off a Hold it is "unknown"
        and the test is refused as before 2026-11-29 (cold review of
        #323, P1). Plain reads, no locks; raises on an error (the callers
        fail closed)."""
        s = getattr(self.control, "session", None)
        if s is None:
            return "idle"
        clk = getattr(s, "clock", None)
        p = getattr(clk, "playing", None) if clk is not None else None
        if p is True:
            return "playing"
        if p is False:
            return "idle"
        if getattr(s, "running", False) and not self._on_hold_for_tests():
            return "unknown"
        return "idle"

    def hazer_test_signed_out(self, token, who):
        """As pump_signed_out, for the hazer test. Never raises."""
        try:
            why = self.pump_signed_out(token, who)
        except Exception:                        # noqa: BLE001
            return "the sign-in could not be checked"
        return why.replace("turn the fuel pump on", "run the hazer test") \
            .replace("pump turned off", "hazer test turned off")

    def hazer_test_post(self, body, ctx):
        """POST hazer-test {"on": true, "hazers": [names] or "all", "run":
        "<press id>", "seen": ms} (the Purge page's On and All on),
        {"beat": "<press id>"} from the page that started it, or anything
        else: OFF (for "hazers" when it names some, else every hazer;
        All off), never refused. ON and the beat are arm presses
        (users.classify, checked by web.py first). (code, body)."""
        ht = self.hazer_test
        if ht is None:
            who, device, _surface = self._actor(ctx, body)
            self._journal(who, device, "hazer-test", "refused",
                          f"{who or 'Someone'}'s hazer test from the "
                          f"{device}: there are no hazers in this engine.")
            return 404, {"error": "There are no hazers in this engine."}
        who, device, _surface = self._actor(ctx, body)
        on = body.get("on") is True
        beat = body.get("beat")
        if not on and not isinstance(beat, str):
            why = (f"{who or 'someone'} pressed Off on the {device}")
            sel = body.get("hazers")
            if isinstance(sel, list) and sel:
                ok, text = ht.stop_names(sel, why, who=who, screen=device)
                return 200, {"ok": True, "text": text}
            ht.stop(why, who=who, screen=device, system=False)
            return 200, {"ok": True, "text": "Every hazer OFF."}
        if not self.may_act_from(ctx.local):
            why = ("Hazers not turned on: this device may not turn hazers "
                   "on. Turn them on at the show PC. Nothing was changed.")
            self._journal(who, device, "hazer-test", "refused",
                          f"{who or 'Someone'}'s hazer test from the "
                          f"{device} was refused. {why}")
            return 403, {"error": why}
        if not on:
            ok, text = ht.beat(beat, body.get("page"))
            return (200 if ok else 409), ({"ok": True, "text": text} if ok
                                          else {"error": text})
        if self.users_active() and not (getattr(ctx, "token", None) or ""):
            why = ("The hazer test needs a sign-in on this screen. Sign in, "
                   "then press again.")
            self._journal(who, device, "hazer-test", "refused",
                          f"{who or 'Someone'}'s hazer test from the "
                          f"{device} was refused. {why}")
            return 403, {"error": why}
        try:
            seen = float(body.get("seen"))
        except (TypeError, ValueError):
            seen = None
        if seen is None or seen != seen or \
                abs(self.wall() - seen / 1000.0) > ARM_FRESH_S:
            why = ("Hazer test not started: this screen's status was old. "
                   "Wait for it to be live, then press again.")
            self._journal(who, device, "hazer-test", "refused",
                          f"{who or 'Someone'}'s hazer test from the "
                          f"{device} was refused. {why}")
            return 409, {"error": why}
        sel = body.get("hazers")
        if sel == "all":
            sel = ht.names()
        ok, text = ht.start(sel, who=who, screen=device,
                            run=body.get("run"),
                            token=getattr(ctx, "token", "") or "",
                            page=body.get("page"))
        if not ok:
            return 409, {"error": text}
        return 200, {"ok": True, "text": text}

    def _ht_names(self):
        """The hazers the hazer test runs now, for the deck's keys; every
        hazer when that cannot be read (never a plain DISARMED by
        mistake)."""
        ht = self.hazer_test
        try:
            return sorted(ht.running()) if ht is not None else []
        except Exception:                        # noqa: BLE001
            try:
                return sorted(self.hazers.names())
            except Exception:                    # noqa: BLE001
                return []

    def _ht_running(self):
        ht = self.hazer_test
        try:
            return ht is not None and (ht.run is not None or ht.on())
        except Exception:                        # noqa: BLE001
            return True

    def hazer_test_view(self):
        """The status's "hazer_test", or None with no hazers. Fails
        closed: an error is OFF."""
        ht = self.hazer_test
        if ht is None:
            return None
        try:
            return ht.view()
        except Exception as e:                   # noqa: BLE001
            try:
                ht.stop(f"its state could not be read ({type(e).__name__})")
            except Exception:                    # noqa: BLE001
                pass
            return {"available": True, "on": False, "state": "unknown",
                    "error": type(e).__name__}

    # -- play-from cues (play_from.py): the cue list per show file ----------
    def play_from_store(self):
        """The play-from cue list's file in the settings folder: ONE Store
        per engine, made on first use under a lock (two first requests at
        once would otherwise each make their own, with their own file lock,
        and overwrite each other). A new audit log is handed to it, never a
        new store. Sends nothing."""
        with _PFC_STORE_LOCK:
            st = getattr(self, "_pfc_store", None)
            if st is None:
                from . import play_from as pf_mod

                def _journal(who, screen, outcome, text, fault=False):
                    self._journal(who or "system", screen or "engine",
                                  "play-from cues", outcome, text,
                                  fault=fault)
                st = self._pfc_store = pf_mod.Store(
                    self.folder, journal=_journal,
                    audit=getattr(self, "audit", None), wall=self.wall)
            st.audit = getattr(self, "audit", None)
            return st

    def play_from_show_info(self, show):
        """(the show's own cue, its AUDIO's length in seconds, "") for a
        show file in the show folder, opened as the Check button opens one
        (nothing sent, nothing played), or (None, None, why). The audio's
        length, not the show's: the show audio clock cannot start past the
        end of its audio, however long the lights or the video run."""
        ctl = self.control
        folder = getattr(ctl, "folder", None)
        name = os.path.basename(str(show or ""))
        if not folder or not name or name != show:
            return None, None, f"{show!r} is not a show file"
        # Spelled exactly as the folder lists it: on a disk that does not
        # tell case apart (Windows, macOS) "show.json" would open
        # "Show.json" too and make a second list for the same show.
        if name not in self.play_from_show_files():
            return None, None, f"{name} is not in the show folder"
        path = os.path.join(folder, name)
        from . import clock as clock_mod
        from .session import Session
        kw = dict(getattr(ctl, "defaults", None) or {})
        kw.update(no_output=True, no_log=True, sd=getattr(ctl, "_sd", None))
        s = None
        cue = got = None
        try:
            s = Session(path, **kw)
            s.open()
            cue = clock_mod.show_cue_of(s.clock, s.tl)
            if cue is not None:
                got = s.clock.show_lengths(cue)
        except Exception as e:                       # noqa: BLE001
            return None, None, (f"{name} could not be opened "
                                f"({type(e).__name__}: {e})")
        finally:
            if s is not None:
                try:
                    s.stop()
                except Exception:                    # noqa: BLE001
                    pass
        if cue is None or not got or not got.get("audio_s"):
            return None, None, (f"{name} does not play from the show "
                                f"audio, so it has no show cue to play "
                                f"from")
        return cue, float(got["audio_s"]), ""

    def play_from_show_files(self):
        """The file names in the show folder, exactly as it lists them
        (a set; empty when there is no folder)."""
        folder = getattr(self.control, "folder", None)
        try:
            return {n for n in os.listdir(folder)
                    if os.path.isfile(os.path.join(folder, n))} \
                if folder else set()
        except OSError:
            return set()

    def play_from_get(self, query, ctx):
        """GET play-from-cues[?show=<file>]: the file's revision, its error
        and the rules, the lists whose show file is gone, and with ?show=
        that show's cues, its own cue and audio length, a note when the
        audio changed since the save, and whether this person may save
        (and why not). Anyone signed in may read; with no users set up, the
        show machine itself reads it, as the other Settings do. (code,
        body)."""
        import urllib.parse
        me = getattr(ctx, "session", None) or {}
        u = self.users
        no_users = u is None or not u.active()
        if not (me.get("name") and not no_users) and \
                not (no_users and ctx.local):
            return 403, {"error": "Sign in to read the play-from cues."}
        show = (urllib.parse.parse_qs(query or "").get("show") or [None])[0]
        from . import play_from as pf_mod
        try:
            out = self.play_from_store().view(show)
        except Exception as e:                       # noqa: BLE001
            return 500, {"error": f"The play-from cues could not be read "
                                  f"({type(e).__name__})."}
        if no_users:
            out["may_edit"] = False
            out["edit_why"] = ("Saving needs a signed-in admin. Set up "
                               "users first (Users, in 1.0).")
        elif not u.may(me.get("role"), "settings"):
            out["may_edit"] = False
            out["edit_why"] = (f"Only someone with Settings (admins) "
                               f"saves; {me.get('name')} reads only.")
        elif not self.may_act_from(ctx.local):
            out["may_edit"] = False
            out["edit_why"] = ("Saving from the show network needs Arming "
                               "from a screen on.")
        else:
            out["may_edit"], out["edit_why"] = True, ""
        here = self.play_from_show_files()
        out["missing"] = [n for n in out["shows"] if n not in here]
        if show is not None:
            cue, length, why = self.play_from_show_info(show)
            out.update(cue=cue, audio_len_s=length, show_problem=why,
                       audio_note=pf_mod.audio_note(out["entry"], length))
            # Start at a cue (part 2): Resume's offer, the cue before where
            # the last stopped show of this file stopped. Display only.
            out["resume"] = self.resume_offer(show)
        return 200, out

    def play_from_save(self, body, ctx):
        """POST play-from-cues-save {"show", "rev", "cues": [{"id" (kept
        from the list read; none for a new cue), "name", "tc", "lead_in_s",
        "note"}]}: the Settings row (users.classify, checked by web.py
        first, and again here), a signed-in person, from the show network
        screen_arming too. The show's own cue and audio length are worked
        out here, never taken from the page. Saved with a revision check,
        history, a journal line and an audit event. Sends nothing, starts
        nothing. (code, body)."""
        from . import users as users_mod
        from . import play_from as pf_mod
        body = body if isinstance(body, dict) else {}
        who, device, _surface = self._actor(ctx, body)
        me = getattr(ctx, "session", None) or {}
        u = self.users
        st = self.play_from_store()
        show = body.get("show")

        def refused(code, why):
            text = f"Not saved: {why} Nothing was changed."
            st.refused(who, device, show, text)
            return code, {"error": text}
        if u is None or not u.active() or not me.get("name"):
            return refused(403, "editing the play-from cues needs a "
                                "signed-in admin.")
        if not u.may(me.get("role"), "settings"):
            return refused(403, f"{me.get('name')} may not: "
                                f"{users_mod.perm_label('settings')}.")
        if not self.may_act_from(ctx.local):
            return refused(403, "editing the play-from cues from a device "
                                "on the show network needs screen_arming "
                                "(on the show machine itself: Programming, "
                                "Arming from a screen, Turn on).")
        if body.get("restore") is True:
            # Put the last saved copy back (the file is missing or cannot
            # be read): every show's list, as it was last saved.
            ok, text, _doc = st.restore(body.get("rev"), who=who,
                                        screen=device)
            if not ok:
                return 409, {"error": text + " Nothing was changed.",
                             "stale": pf_mod.STALE_WORDS in text,
                             "replace_needed": False}
            return 200, {"ok": True, "text": text}
        if not isinstance(show, str):
            return refused(400, "choose a show file.")
        cue, length, why = self.play_from_show_info(show)
        if why:
            return refused(409, why[0].upper() + why[1:] + ".")
        ok, text, entry = st.save(show, cue, length, body.get("cues"),
                                  body.get("rev"), who=who, screen=device,
                                  replace=body.get("replace") is True)
        if not ok:
            return 409, {"error": text + " Nothing was changed.",
                         "stale": pf_mod.STALE_WORDS in text,
                         "replace_needed": pf_mod.REPLACE_WORDS in text}
        return 200, {"ok": True, "text": text, "entry": entry}
    # -- the fuel pump (fuelpump.py) ------------------------------------------
    def pump_cut(self, reason, who="", screen=""):
        """Stop or Abort: the fuel pump OFF at the flame link now, the
        journal and audit lines on a thread of their own. Never raises,
        never waits."""
        pm = self.pump
        if pm is None:
            return False
        try:
            was = pm.cut()
            threading.Thread(target=pm.off, args=(reason,),
                             kwargs={"who": who, "screen": screen,
                                     "system": not who, "was": was},
                             daemon=True, name="ltcplay-pump-off").start()
            return True
        except Exception:                        # noqa: BLE001
            return False

    def pump_signout(self, why, who, screen, token):
        """Sign out: the fuel pump run this sign-in started turns off now.
        Never raises."""
        pm = self.pump
        if pm is None or not token:
            return False
        try:
            return pm.end_for_token(token, why, who=who, screen=screen)
        except Exception:                        # noqa: BLE001
            return False

    PUMP_USERS_BUSY_S = 3.0

    def pump_signed_out(self, token, who):
        """For the pump: why the sign-in that started (or is starting) a
        run no longer lets it run, or "". Only while there are users
        (users.py); no sign-in at all is "signed out", as for a timed
        purge. Never waits on the users lock (a password hash runs under
        it): a busy lock is read as "still signed in" for up to
        PUMP_USERS_BUSY_S, then ends it. A users file that cannot be read
        is said as that, never as a sign-out. A role that may no longer
        arm (a demotion) ends it too. Never raises."""
        u = getattr(self, "users", None)
        if u is None:
            return ""
        nobody = who or "the person who started it"
        try:
            state, s = u.session_check(token)
        except Exception:                        # noqa: BLE001
            state, s = "broken", None
        if state == "off":
            return ""
        if state == "busy":
            now = self.clock()
            since = self._pump_users_busy.setdefault(token, now)
            if now - since > self.PUMP_USERS_BUSY_S:
                return ("could not confirm the sign-in (the users file was "
                        "busy too long); pump turned off")
            return ""
        self._pump_users_busy.pop(token, None)
        if not token and state != "broken":
            return f"{nobody} signed out"
        if state == "broken":
            return ("could not confirm the sign-in (users file unreadable); "
                    "pump turned off")
        if state != "ok" or s is None:
            return f"{nobody} signed out"
        role = s.get("role")
        try:
            may = self.users.may(role, "arm")
        except Exception:                        # noqa: BLE001
            may = False
        if not may:
            return (f"{nobody} may no longer turn the fuel pump on (their "
                    f"role is now {role or 'none'})")
        return ""

    def pump_after_signout(self, why, who, screen, token):
        """A Sign out was carried out: the pump's run ends now if it was
        this sign-in's, or if its own sign-in has just ended with it (a
        sign-out on the show PC ends every sign-in made there), naming the
        person who signed out. Never raises."""
        pm = self.pump
        if pm is None:
            return False
        try:
            if token and pm.end_for_token(token, why, who=who,
                                          screen=screen):
                return True
            run = pm._live_run()
            if run is None or not run.get("token"):
                return False
            state, _s = self.users.session_check(run["token"])
            if state == "gone":
                starter = run.get("who") or "the person who started it"
                return pm.end_for_token(
                    run["token"], f"{why}, which ended {starter}'s "
                    f"sign-in too" if starter != who else why,
                    who=who, screen=screen)
        except Exception:                        # noqa: BLE001
            pass
        return False

    def pump_settings(self):
        """The fuel pump's run times on this show machine: the screens'
        default (always 5:00, capped by the longest), the longest, the
        shortest and
        the most an admin may set, from ltcplay_remote.json; "error" when
        that file cannot be read (then the pump is not turned on)."""
        out = {"default_s": PUMP_DEFAULT_S, "max_s": PUMP_MAX_DEFAULT_S,
               "min_s": PUMP_MIN_S, "limit_s": PUMP_MAX_LIMIT_S,
               "error": ""}
        try:
            rs = load_settings(self.folder)
        except (ValueError, OSError) as e:
            out["error"] = str(e)
            return out
        out["max_s"] = rs["pump_max_s"]
        # Jeff (2026-10-30): 5 minutes unless Andy sets another run time
        # before he turns it on; never a remembered one.
        out["default_s"] = min(PUMP_DEFAULT_S, rs["pump_max_s"])
        return out

    def pump_post(self, body, ctx):
        """POST fuel-pump {"on": true, "seconds": N, "run": "<press id>"}
        or {"on": false}. ON is an arm press (users.classify, checked by
        web.py first) and, from the show network, needs screen_arming
        (may_act_from); anything but the JSON word true turns it OFF, is
        never refused and never starts it. (code, body)."""
        pm = self.pump
        if pm is None:
            return 404, {"error": "There is no fuel pump in this engine."}
        who, device, _surface = self._actor(ctx, body)
        on = body.get("on") is True
        if not on:
            ok, text = pm.set(False, who=who, screen=device)
            return 200, {"ok": True, "text": text}
        if not self.may_act_from(ctx.local):
            why = ("Turning the fuel pump on from a device on the show "
                   "network needs screen_arming (on the show machine "
                   "itself: Programming, Arming from a screen, Turn on). "
                   "Nothing was changed.")
            self._journal(who, device, "fuel-pump", "refused",
                          f"{who or 'Someone'}'s fuel pump ON from the "
                          f"{device} was refused. {why}")
            return 403, {"error": why}
        # A sign-in on this screen (cold review A of #195, 3): the run is
        # tied to it, and signing out stops it. With users, an ON from no
        # sign-in (the Stream Deck, a page with no session) is refused.
        if self.users_active() and not (getattr(ctx, "token", "") or ""):
            why = ("Turning the fuel pump on needs a sign-in on this screen "
                   "(signing out stops it). Sign in, then press again.")
            self._journal(who, device, "fuel-pump", "refused",
                          f"{who or 'Someone'}'s fuel pump ON from the "
                          f"{device} was refused. {why}")
            return 403, {"error": why}
        # The press's own age (final delta review of #189): an ON sent from
        # a status more than ARM_FRESH_S old (or none) is refused, as an
        # arm hold is, so a request that stalled on weak Wi-Fi and lands
        # after a Pump off or a Stop can never start the pump then.
        try:
            seen = float(body.get("seen"))
        except (TypeError, ValueError):
            seen = None
        if seen is None or seen != seen or \
                abs(self.wall() - seen / 1000.0) > ARM_FRESH_S:
            why = ("Fuel pump NOT turned on.\n"
                   "Wait for the screen to be live, then press again.\n"
                   "\n"
                   "More: the press came from a screen whose status was "
                   "more than 1 s old (or said nothing of its age), so it "
                   "may be from before a Pump off or a Stop.")
            self._journal(who, device, "fuel-pump", "refused",
                          f"{who or 'Someone'}'s fuel pump ON from the "
                          f"{device} was refused. {why}")
            return 409, {"error": why}
        ps = self.pump_settings()
        if ps["error"]:
            return 409, {"error": f"The fuel pump was not turned on: "
                                  f"{ps['error']}"}
        ok, text = pm.set(True, who=who, screen=device,
                          seconds=body.get("seconds"), run=body.get("run"),
                          max_s=ps["max_s"],
                          token=getattr(ctx, "token", "") or "")
        if not ok:
            return 409, {"error": text}
        return 200, {"ok": True, "text": text}

    def pump_view(self, fl):
        """The status's "pump": fuelpump.FuelPump.view with this show
        machine's run times, or None with no pump in this engine. Never
        raises."""
        pm = self.pump
        if pm is None:
            return None
        try:
            v = pm.view(fl)
            ps = self.pump_settings()
            v.update(default_s=ps["default_s"], max_s=ps["max_s"],
                     min_s=ps["min_s"], settings_error=ps["error"])
            return v
        except Exception as e:                   # noqa: BLE001
            return {"available": False,
                    "down": f"{type(e).__name__}: {e}"}
    # -- the fireball timeline (fireball_timeline.py) -------------------------
    def fireball_timeline_store(self):
        """The fireball timeline's file in the settings folder (one Store
        per engine, made on first use). Sends nothing."""
        st = getattr(self, "_fbtl_store", None)
        if st is not None:
            # The audit log may be set up after the store was made: the
            # same store (its listeners kept), the current audit log.
            st.audit = getattr(self, "audit", None)
        else:
            from . import fireball_timeline as fbtl

            def _journal(who, screen, outcome, text, fault=False):
                self._journal(who or "system", screen or "engine",
                              "fireball timeline", outcome, text,
                              fault=fault)
            st = self._fbtl_store = fbtl.Store(
                self.folder, journal=_journal,
                audit=getattr(self, "audit", None), wall=self.wall)
        return st

    def fireball_show_name(self, show):
        """(the show file's own name as the show folder spells it, "") or
        (None, why). Windows and macOS folders ignore case (and Windows
        trailing dots and spaces), but the engine finds a show's timeline
        by the name the playing session has, which is the folder's own
        spelling: a timeline is always saved under that spelling (review
        of #187: "show.json" was saved, "Show.json" played, and the show
        fell back to its FSEQ)."""
        folder = getattr(self.control, "folder", None)
        name = os.path.basename(str(show or ""))
        if not folder or not name or name != show:
            return None, f"{show!r} is not a show file"
        try:
            entries = [e for e in os.listdir(folder)
                       if os.path.isfile(os.path.join(folder, e))]
        except OSError as e:
            return None, f"the show folder could not be read ({e})"
        if name in entries:
            return name, ""
        from . import fireball_timeline as fbtl
        same = [e for e in entries
                if fbtl.show_key(e) == fbtl.show_key(name)]
        if len(same) == 1:
            return same[0], ""
        if len(same) > 1:
            return None, (f"{name} matches more than one show file "
                          f"({', '.join(sorted(same))}); rename one")
        return None, f"{name} is not in the show folder"

    def fireball_show_info(self, show):
        """(the show's own cue, its length in seconds, "") for a show file
        in the show folder, opened as the Check button opens one (nothing
        sent, nothing played), or (None, None, why). `show` must be the
        folder's own spelling (fireball_show_name)."""
        ctl = self.control
        folder = getattr(ctl, "folder", None)
        name, why = self.fireball_show_name(show)
        if why:
            return None, None, why
        path = os.path.join(folder, name)
        from . import clock as clock_mod
        from .session import Session
        kw = dict(getattr(ctl, "defaults", None) or {})
        kw.update(no_output=True, no_log=True, sd=getattr(ctl, "_sd", None))
        s = None
        try:
            s = Session(path, **kw)
            s.open()
            cue = clock_mod.show_cue_of(s.clock, s.tl)
            length = clock_mod.show_len_of(s.clock, s.tl)
        except Exception as e:                       # noqa: BLE001
            return None, None, (f"{name} could not be opened "
                                f"({type(e).__name__}: {e})")
        finally:
            if s is not None:
                try:
                    s.stop()
                except Exception:                    # noqa: BLE001
                    pass
        if cue is None or not length:
            return None, None, (f"{name} does not play from the show "
                                f"audio, so it has no show cue to time the "
                                f"fireball against")
        return cue, float(length), ""

    def fireball_timeline_get(self, query=""):
        """GET fireball-timeline[?show=<file>]: the file's revision, its
        error, every show's entry, and with ?show= that show's entry, its
        own cue and length, and whether an edit is refused now. Anyone may
        read it. (code, body)."""
        import urllib.parse
        show = (urllib.parse.parse_qs(query or "").get("show") or [None])[0]
        try:
            out = self.fireball_timeline_store().view(show)
        except Exception as e:                       # noqa: BLE001
            return 500, {"error": f"The fireball timeline could not be "
                                  f"read ({type(e).__name__})."}
        if show is not None:
            real, _why = self.fireball_show_name(show)
            if real and real != show:
                # The folder's own spelling: the entry the engine uses.
                show = real
                out = self.fireball_timeline_store().view(show)
            cue, length, why = self.fireball_show_info(show)
            out.update(cue=cue, show_len_s=length, show_problem=why)
        return 200, out

    # -- Fireball practice (fireball_practice.py) ----------------------------
    def fireball_practice_route_refusal(self, name, body):
        """The sentence that refuses a POST while Fireball practice is
        open, or "". Attribute reads only."""
        pr = self.fireball_practice
        if pr is None or not pr.blocking:
            return ""
        body = body if isinstance(body, dict) else {}
        if name in PRACTICE_REFUSED_ROUTES:
            return pr.refusal()
        if name == "live-flame" and body.get("on") is True:
            return pr.refusal()
        if name == "cleaning-beat" and body.get("hold") is True:
            return pr.refusal()
        return ""

    def _practice_may(self, ctx, what):
        """"" when this request may open practice or Step (Jeff,
        2026-11-08): anyone with the Show and Arm rows, on any screen, an
        operator on an iPad too; asked at every press. Programming's
        narrower rule for moving the playhead (programming_move_refusal:
        the show PC or an admin) is not asked here and stays for every
        other move. With sign-in switched off: the show PC only."""
        from . import users as users_mod
        local = bool(getattr(ctx, "local", False))
        if not self.users_active():
            if local:
                return ""
            return (f"{what} is done on the show PC while sign-in is off. "
                    f"Nothing was changed.")
        role = (getattr(ctx, "session", None) or {}).get("role")
        try:
            u = self.users
            mx = u.matrix()
            rows = all(users_mod.allowed(mx, role, p)
                       for p in ("show", "arm"))
        except Exception:                        # noqa: BLE001
            return (f"{what} was refused: the sign-in could not be "
                    f"checked. Nothing was changed.")
        if not rows:
            return (f"{what} needs the Show and Arm permissions. Nothing was "
                    f"changed.")
        return ""

    def fireball_practice_get(self, ctx):
        pr = self.fireball_practice
        if pr is None:
            return 404, {"error": "Fireball practice is not set up in this "
                                  "engine."}
        from . import fireball as fireball_mod
        v = pr.view(fireball_mod._owner(ctx))
        v["served_at"] = int(self.wall() * 1000)
        return 200, v

    def fireball_practice_post(self, body, ctx):
        """POST fireball-practice {"action": "open" (with "mode": "live" or
        "dry"), "step" (with "lead_in_s"), "beat" or "done"}."""
        from . import fireball as fireball_mod
        from . import fireball_practice as fp
        pr = self.fireball_practice
        if pr is None:
            return 404, {"error": "Fireball practice is not set up in this "
                                  "engine."}
        who, screen, _s = self._actor(ctx, body)
        action = body.get("action")
        owner = fireball_mod._owner(ctx)
        if action == "done":
            return 200, {"ok": True, "text": pr.done(who, screen)}
        if action == "beat":
            ok, why = pr.beat(owner)
            return (200 if ok else 409), {"ok": ok, "text": why}
        if action not in ("open", "step"):
            return 400, {"error": "action is open, step, beat or done."}
        what = "Opening Fireball practice" if action == "open" else "Step"
        why = self._practice_may(ctx, what)
        if why:
            self._journal(who, screen, "fireball practice", "refused", why)
            return 403, {"ok": False, "error": why, "text": why}
        try:
            if action == "open":
                text = pr.open(body.get("mode"), owner, who, screen)
            else:
                lead = body.get("lead_in_s", fp.LEAD_IN_DEFAULT_S)
                text = pr.step(owner, who, screen, lead)
        except fp.Refused as e:
            self._journal(who, screen, "fireball practice", "refused",
                          str(e))
            return 409, {"ok": False, "error": str(e), "text": str(e)}
        return 200, {"ok": True, "text": text}

    def fireball_charge_empty(self, body, ctx):
        """POST fireball-charge-empty: an admin confirms the fuel and air
        tanks the record does not know are empty (Tanks are empty on the
        Fireball page). The Settings row, a signed-in person, from the
        show network screen_arming too. (code, body)."""
        from . import users as users_mod
        who, device, _surface = self._actor(ctx, body)
        me = getattr(ctx, "session", None) or {}
        u = self.users
        tr = self.fireball_charge
        if tr is None:
            return 404, {"error": "The fireball charge record is not running "
                                  "in this engine."}
        why = ""
        if u is None or not me.get("name") or not u.active():
            why = "confirming the tanks are empty needs a signed-in admin."
        elif not u.may(me.get("role"), "settings"):
            why = (f"{me.get('name')} may not: "
                   f"{users_mod.perm_label('settings')}.")
        elif not self.may_act_from(ctx.local):
            why = ("confirming the tanks are empty from a device on the "
                   "show network needs screen_arming.")
        if why:
            self._journal(who, device, "fireball charge", "refused",
                          f"{who or 'Someone'}'s Tanks are empty on the "
                          f"{device} was refused. {why}")
            return 403, {"error": f"Not changed: {why}"}
        ok, text = tr.confirm_empty(who, device)
        if not ok:
            return 409, {"error": text}
        return 200, {"ok": True, "text": text}

    def fireball_timeline_save(self, body, ctx):
        """POST fireball-timeline-save {"show", "rev", "source": "fseq" or
        "timeline", "stages": [{"stage", "start", "dur_s"}]}: the Settings
        row (users.classify, checked by web.py first, and again here), a
        signed-in person, from the show network screen_arming too. Allowed
        during a show (Jeff, 2026-10-30: editing is restricted by who, not
        by when); how a running show takes a new revision is the engine's
        (a later change). The show's own cue and length are worked out
        here, never taken from the page. Saved with a revision check,
        history, a journal line and an audit event. Sends nothing.
        (code, body)."""
        from . import users as users_mod
        who, device, _surface = self._actor(ctx, body)
        me = getattr(ctx, "session", None) or {}
        u = self.users
        st = self.fireball_timeline_store()
        show = body.get("show")

        def refused(code, why):
            text = f"Not saved: {why} Nothing was changed."
            self._journal(who, device, "fireball timeline", "refused",
                          f"{who or 'Someone'}'s fireball timeline save for "
                          f"{show!r} on the {device} was refused. {why}")
            st._audit(who, device, str(show)[:200], "refused", why)
            return code, {"error": text}
        if u is None or not u.active() or not me.get("name"):
            return refused(403, "editing the fireball timeline needs a "
                                "signed-in admin.")
        if not u.may(me.get("role"), "settings"):
            return refused(403, f"{me.get('name')} may not: "
                                f"{users_mod.perm_label('settings')}.")
        if not self.may_act_from(ctx.local):
            return refused(403, "editing the fireball timeline from a "
                                "device on the show network needs "
                                "screen_arming (on the show machine itself: "
                                "Programming, Arming from a screen, Turn "
                                "on).")
        if not isinstance(show, str):
            return refused(400, "choose a show file.")
        real, why = self.fireball_show_name(show)
        if why:
            return refused(409, why[0].upper() + why[1:] + ".")
        show = real
        cue, length, why = self.fireball_show_info(show)
        if why:
            return refused(409, why[0].upper() + why[1:] + ".")
        ok, text, entry = st.save(
            show, cue, length, body.get("source"), body.get("stages"),
            body.get("rev"), who=who, screen=device,
            replace_unreadable=body.get("replace_unreadable") is True)
        if not ok:
            return 409, {"error": text + " Nothing was changed."
                         if "Nothing" not in text else text}
        # Saved; a shot whose Valve would never run is said (review of
        # #201: a Valve Open needs its Igniter to have gone out first).
        from . import fireball_timeline as fbtl_mod
        warn = fbtl_mod.lead_warning((entry or {}).get("stages") or ())
        if warn:
            text = f"{text} Note: {warn}"
            self._journal(who or "system", device or "engine",
                          "fireball timeline", "warning",
                          f"Fireball timeline for {show}: {warn}",
                          fault=True)
        return 200, {"ok": True, "text": text, "entry": entry,
                     "warning": warn}

    def hazer_presets(self):
        """The hazer presets, {"low" | "med" | "high": {"haze", "fan"}} in
        percent: the settings file's, or the defaults when it cannot be
        read. Never raises."""
        try:
            return dict(load_settings(self.folder)["hazer_presets"])
        except Exception:                        # noqa: BLE001
            return {k: dict(d) for k, d in HAZER_PRESETS_DEFAULT.items()}

    def hazers_view(self, fl):
        """The status's "hazers": hazers.Hazers.view, and the display only
        "hazers" alert while flamesafe's list and this engine's differ.
        None with no hazers in this engine. Never raises."""
        hz = self.hazers
        if hz is None:
            return None
        try:
            v = hz.view(fl)
        except Exception as e:                   # noqa: BLE001
            return {"available": False, "hazers": [],
                    "down": f"{type(e).__name__}: {e}"}
        try:
            # The presets and which one each hazer is on now (its Haze and
            # Fan both equal to a preset's), for the pages' three buttons.
            pre = self.hazer_presets()
            v["presets"] = [{"id": k, "name": HAZER_PRESET_NAMES[k],
                             "haze": pre[k]["haze"], "fan": pre[k]["fan"]}
                            for k in HAZER_PRESET_IDS]
            for h in v.get("hazers") or []:
                h["preset"] = next(
                    (k for k in HAZER_PRESET_IDS
                     if h.get("haze_pct") == pre[k]["haze"] and
                     h.get("fan_pct") == pre[k]["fan"]), None)
        except Exception:                        # noqa: BLE001
            v["presets"] = []
        try:
            mine = sorted((n, list(sl)) for n, sl in hz.slots().items())
            theirs = hz.flamesafe_list(fl)
            agree = None if theirs is None else sorted(theirs) == mine
            v["agree"] = agree
            self._hazers_alert(agree, mine, theirs)
        except Exception:                        # noqa: BLE001
            pass
        return v

    def hazer_show_state(self):
        """The hazers' gate (hazers.Hazers show_state): "playing" while the
        scheduled show is in SHOW, "held" on Hold (HOLD or PAUSED), else
        "idle" (between shows, the rig check, Programming). Never
        raises."""
        try:
            m = getattr(self.schedule, "machine", None)
            st = getattr(m, "state", None)
        except Exception:                        # noqa: BLE001
            return "idle"
        if st == "SHOW":
            return "playing"
        if st in ("HOLD", "PAUSED"):
            return "held"
        return "idle"

    def hazer_blocker(self):
        """Why no hazer may be armed now beyond hazers.py's own checks, or
        "": live flame programming on (its end sends the Abort's disarm to
        flamesafe, which disarms every hazer; reviewer B, 3)."""
        lf = getattr(self, "live_flame", None)
        if lf is not None and getattr(lf, "on", False):
            return ("live flame programming is on, and turning it off "
                    "disarms every hazer. Turn it off first.")
        return ""

    def pump_night_state(self):
        """The scheduler's state for the fuel pump's end of night
        (fuelpump.NIGHT_CLOSING and NIGHT_OVER), or None. Never raises."""
        try:
            return getattr(getattr(self.schedule, "machine", None), "state",
                           None)
        except Exception:                        # noqa: BLE001
            return None

    def live_flame_pump_refusal(self):
        """Why live flame programming may not start because of the fuel
        pump, or "": the pump is on (its end, or a Hold or Start now ending
        it, would turn the pump off). Fails closed. Never raises."""
        pm = self.pump
        if pm is None:
            return ""
        try:
            on = pm.run is not None or pm.on()
        except Exception:                        # noqa: BLE001
            on = True
        if on:
            return ("The fuel pump is on, and live flame programming ends "
                    "with a disarm that turns the pump off (a Hold would "
                    "end it too). Press Pump off first, or wait for its "
                    "time to end. Nothing was changed.")
        return ""

    def pump_blocker(self):
        """Why the fuel pump may not be turned ON now beyond fuelpump.py's
        own checks, or "": live flame programming on, or being turned on
        (its end sends the Abort's disarm to flamesafe, which turns the
        pump off; re-review A of #188, N1). Asked again by fuelpump.py with
        its run already reserved, so a begin() racing it is always seen by
        one side or the other."""
        lf = getattr(self, "live_flame", None)
        programming = lf is not None and (getattr(lf, "on", False) or
                                          getattr(lf, "_starting", False))
        if programming and not getattr(lf, "on", False):
            return ("live flame programming is starting, and turning it "
                    "off turns the fuel pump off. Turn it off first, or "
                    "wait for it to start and turn it off.")
        if programming:
            return ("live flame programming is on, and turning it off "
                    "turns the fuel pump off. Turn it off first.")
        return ""

    @staticmethod
    def hazers_mismatch_text(mine, theirs, path):
        def words(v):
            return "; ".join(f"{n} {', '.join(str(x) for x in sl)}"
                             for n, sl in v) if v else "none"
        return (f"Hazers do not match: flamesafe has {words(theirs)} and "
                f"LTC Player has {words(mine)} (LTC Player read "
                f"{path or 'flamesafe config'} when it started). Until they "
                f"match no hazer can be switched on here. Check that both "
                f"read the same flamesafe.json, then restart flamesafe and "
                f"LTC Player. Stop, Hold and Disarm all work as usual "
                f"meanwhile.")

    def _hazers_alert(self, agree, mine, theirs):
        """Raise once per new mismatch sentence; clear the one raised here
        once the lists agree. Not known: nothing changes. Display only."""
        if agree is None:
            return
        with self._hz_lock:
            if agree:
                aid, self._hz_alert_id = self._hz_alert_id, None
                was, self._hz_said = self._hz_said, None
                if was is None:
                    return
                self._journal("system", "engine", "hazers", "match",
                              "Hazers match again: flamesafe and LTC Player "
                              "have the same list.")
                if aid is not None and any(
                        a.id == aid for a in self.alerts.open()):
                    self.alerts.clear(action="Confirm", id=aid,
                                      who="LTC Player", screen="engine")
                return
            src = self.flame_aim
            path = "" if src is None else str(src[1] or "")
            text = self.hazers_mismatch_text(mine, theirs, path)
            if text == self._hz_said:
                return
            self._hz_said = text
            try:
                a = self.alerts.raise_("hazers", text)
                self._hz_alert_id = getattr(a, "id", None)
            except Exception:                    # noqa: BLE001
                self._journal("system", "engine", "hazers", "differ", text,
                              fault=True)

    def morning_live_refusal(self):
        """The Morning page's live_check: show_live_refusal, and while live
        flame programming is on nothing fires from that page (one source
        of fire values at a time)."""
        why = self.show_live_refusal()
        if why:
            return why
        lf = self.live_flame
        if lf is not None and lf.on:
            return ("live flame programming is on; nothing fires from this "
                    "page until it is off")
        return ""

    def morning_test_refusal(self):
        """The Morning page's live_check (web.py): morning_live_refusal,
        except that a show paused mid show (PAUSED, Hold pressed during
        it) is not live here (Jeff, 2026-11-14: the operator tests
        anything while the show is on Hold). The show clock playing a cue
        and live flame programming still refuse. Resume ends every test
        first (tests_off_for_show)."""
        svc = self.schedule
        try:
            if getattr(svc, "halting", lambda: False)() is True:
                return "Stop is under way; nothing fires from this page now"
        except Exception:                        # noqa: BLE001
            return "whether Stop is under way could not be read"
        why = self.start_underway()
        if why:
            return why
        m = getattr(svc, "machine", None)
        if getattr(m, "state", None) != "PAUSED":
            return self.morning_live_refusal()
        s = getattr(self.control, "session", None)
        clk = getattr(s, "clock", None) if s is not None else None
        if clk is not None and getattr(clk, "playing", False):
            return ("the show clock is playing a cue; nothing fires from "
                    "this page meanwhile")
        lf = self.live_flame
        if lf is not None and getattr(lf, "on", False) is not False:
            return ("live flame programming is on; nothing fires from this "
                    "page until it is off")
        return ""

    def start_underway(self):
        """A sentence while a Resume, Start now, Start at a cue or Continue
        anyway is being handled (its wait for the show audio and its rig
        check included), else "": no new operator test starts then."""
        if getattr(self, "_starts", 0):
            return ("a show is starting (Resume or Start now is under way); "
                    "no test starts now")
        return ""

    def _start_begin(self):
        # Presses run on separate server threads: the count changes only
        # under its own small lock, never held while anything waits.
        with _STARTS_LOCK:
            self._starts = getattr(self, "_starts", 0) + 1

    def _start_end(self):
        with _STARTS_LOCK:
            self._starts = max(0, getattr(self, "_starts", 0) - 1)

    def tests_off_before_rig_up(self, label):
        """schedule_service.Service.before_rig_up: on the conductor's line,
        right before a show start or a Resume is sent, every operator test
        still on goes off (tests_off_for_show), whatever started it, and
        the groups the purge armed are waited for (purge_off_before_start,
        at most PURGE_START_CONFIRM_S, and only when there are any). The
        conductor's line cannot refuse a start (a scheduled start, or a
        tap that raced a press): one flamesafe does not confirm off is
        said at once, as a flames alert and a journal fault."""
        said = self.tests_off_for_show(
            label, "", "engine",
            why=f"the show is starting ({label}): every test off first")
        m = getattr(self, "morning", None)
        try:
            names = sorted(m.purge.purge_groups()) if m is not None else []
        except Exception:                        # noqa: BLE001
            names = []
        Remote._cleaning_start_wait(self)
        cleaned = sorted(getattr(self, "_start_wait_groups", ()) or ())
        whose = "purge's groups" if names or not cleaned else \
            "wave flamer cleaning's group"
        names = sorted(set(names) | set(cleaned))
        why = self.purge_off_before_start(label, "", "engine")
        if why:
            try:
                self.alerts.raise_(
                    "flames", f"{label}: flamesafe did not confirm the "
                              f"{whose} ({', '.join(names)}) off "
                              f"before the show started; it started "
                              f"anyway. Check those flame groups now.")
            except Exception:                    # noqa: BLE001
                pass
        return said

    def _cleaning_start_wait(self):
        """The wave flamer cleaning's group joins the groups a start waits
        for while a cleaning runs or ended a moment ago, WHATEVER ended it
        (its watcher seeing the show go live, its own Stop pressed just
        before Start now: cold review of 2026-12-02, P1-1). A name is
        never let go by time: only flamesafe reporting the group off
        does it (the start's own wait, or _start_wait_sweep).
        Never raises: a cleaning that cannot be read is waited for."""
        cl = getattr(self, "cleaning", None)
        name = ""
        if cl is not None:
            try:
                name = cl.start_wait_group(CLEANING_END_RECENT_S) or ""
            except Exception:                    # noqa: BLE001
                name = str((getattr(cl, "group", None) or {}).get("name")
                           or "")
        if not name:
            return
        fs = getattr(self, "flame_status", None)
        try:
            at = fs.clock()
        except Exception:                        # noqa: BLE001
            at = None
        with _START_WAIT_LOCK:
            cur = set(getattr(self, "_start_wait_groups", ()) or ())
            cur.add(name)
            self._start_wait_groups = cur
            self._start_wait_at = at

    def _start_wait_sweep(self):
        """A group a start was left waiting for (flamesafe did not confirm
        it off in time) is let go the moment a fresh flamesafe status,
        received GROUP_DISARM_SETTLE_S or more after it was last added,
        reports it disarmed and not wanted: armed again after that, it is
        the operator's, as for any show, and refuses no start. Never by
        time (second cold review of 2026-12-02, P1-A). Called on every
        status and Stream Deck read. Never raises."""
        try:
            if not getattr(self, "_start_wait_groups", None):
                return
            fs = self.flame_status
            # The time first, then the status: a newer status arriving
            # between the two reads can only make this one look older.
            got = fs.last_at
            v = fs.view()
            with _START_WAIT_LOCK:
                cur = set(getattr(self, "_start_wait_groups", ()) or ())
                at0 = getattr(self, "_start_wait_at", None)
                if not cur or not v or v.get("stale") or got is None or \
                        at0 is None or got - at0 < GROUP_DISARM_SETTLE_S:
                    return
                by = {g.get("name"): g for g in v.get("groups") or []}
                self._start_wait_groups = {
                    n for n in cur
                    if not ((by.get(n) or {}).get("armed") == "disarmed"
                            and not (by.get(n) or {}).get("wanted"))}
        except Exception:                        # noqa: BLE001
            pass

    def purge_off_before_start(self, what, who="", screen="", seq0=None):  # noqa: C901
        """"" once every group the purge asked to arm (morning.Purge.
        purge_groups) is confirmed off, within PURGE_START_CONFIRM_S: by
        flamesafe (disarmed and not wanted, in a fresh status received
        GROUP_DISARM_SETTLE_S or more after this call), or, while
        flamesafe's status is not reaching this engine, by the Stream Deck
        reading the cleared purge twice (it disarms a purge group the
        moment the purge stops wanting it; journaled as a fault). Else the
        sentence that refuses the start, naming the cause and the way out.
        Called after tests_off_for_show has cleared the purge (#266 with
        #269, Jeff 2026-11-14: no test outlives the Hold into the show).
        `seq0`: the Stop and Hold count when the start was pressed; a Stop
        or Hold since ends the wait and refuses the start (Stop and Hold
        always win). Nothing to wait for: "" at once."""
        def halted():
            return seq0 is not None and getattr(self, "_halt_seq", 0) != seq0

        def refuse(why):
            try:
                self._journal(who or "system", screen or "engine", "purge",
                              "refused", f"{what}: {why}", fault=True)
            except Exception:                    # noqa: BLE001
                pass
            return why
        stopped = (f"Stop or Hold was pressed while {what} waited for the "
                   f"purge's groups, so nothing was started. Stop and Hold "
                   f"always win.")
        if halted():
            return refuse(stopped)
        m = getattr(self, "morning", None)
        purge = getattr(m, "purge", None) if m is not None else None
        try:
            groups = purge.purge_groups() if purge is not None else set()
        except Exception:                        # noqa: BLE001
            groups = set()
        # The wave flamer cleaning a show start ended (tests_off_for_show)
        # armed its group by a hold, not through the purge: it is waited
        # for the same way, by flamesafe only (the Stream Deck's read of
        # a cleared purge says nothing about it). Its name is kept until
        # flamesafe reports it off, so a second press after a refusal
        # waits again (second cold review of #328, P1), whichever press
        # ended the cleaning.
        Remote._cleaning_start_wait(self)
        with _START_WAIT_LOCK:
            extra = set(getattr(self, "_start_wait_groups", ()) or ())
        groups = set(groups) | extra
        if not groups:
            return ""
        fs = self.flame_status
        try:
            at0 = fs.clock()
        except Exception:                        # noqa: BLE001
            at0 = None
        reads0 = getattr(self, "_deck_reads", 0)
        stale = False
        end = time.monotonic() + PURGE_START_CONFIRM_S
        for _step in range(int(PURGE_START_CONFIRM_S /
                               GROUP_DISARM_STEP_S) + 1):
            if halted():
                return refuse(stopped)
            try:
                got = fs.last_at          # before the status, as above
                v = fs.view()
                stale = not v or bool(v.get("stale"))
                if not stale and at0 is not None and got is not None and \
                        got - at0 >= GROUP_DISARM_SETTLE_S:
                    by = {g.get("name"): g for g in v.get("groups") or []}
                    if all((by.get(n) or {}).get("armed") == "disarmed" and
                           not (by.get(n) or {}).get("wanted")
                           for n in groups):
                        if purge is not None:
                            purge.purge_groups_forget(groups)
                        with _START_WAIT_LOCK:
                            self._start_wait_groups = set(getattr(
                                self, "_start_wait_groups", ())) - extra
                        return ""
                if stale and not extra and \
                        getattr(self, "_deck_reads", 0) - reads0 >= 2:
                    purge.purge_groups_forget(groups)
                    try:
                        self._journal(
                            who or "system", screen or "engine", "purge",
                            "deck", f"{what}: flamesafe is not answering, "
                            f"so it could not confirm the purge's groups "
                            f"({', '.join(sorted(groups))}) off. The Stream "
                            f"Deck has read the cleared purge, and lets a "
                            f"purge group go the moment it is not wanted.",
                            fault=True)
                    except Exception:            # noqa: BLE001
                        pass
                    return ""
            except Exception:                    # noqa: BLE001
                pass
            if time.monotonic() >= end:
                break
            try:
                self._pause(GROUP_DISARM_STEP_S)
            except Exception:                    # noqa: BLE001
                break
        if halted():
            return refuse(stopped)
        names = ", ".join(sorted(groups))
        if extra:
            return refuse(f"The wave flamer cleaning was stopped, but "
                          f"flamesafe has not reported {names} off. Disarm "
                          f"the flame groups, then try again: the start "
                          f"goes once flamesafe reports them off. The show "
                          f"stays held.")
        if stale:
            return refuse(f"flamesafe is not answering and the Stream Deck "
                          f"is not reading this engine, so nothing can "
                          f"confirm the purge's groups ({names}) off. Press "
                          f"Clear on the Purge step, then try again. The "
                          f"show stays held.")
        return refuse(f"{PURGE_STILL_ARMED} flamesafe has not reported "
                      f"{names} off. The show stays held.")

    def tests_off_for_show(self, what, who="", screen="", why=None):
        """Every operator test off before a show may drive the rig again
        (Jeff, 2026-11-14): Resume, Start now, Start at a cue and Continue
        anyway. Tests may run on Hold, even mid show, so they end here,
        at the press, before the scheduler is asked: the momentary purge,
        the timed purge, the hazer test and every laser calibration test.
        Lasers ARMED stay armed (Jeff's ruling). One plain sentence naming
        what ended, journaled, or "" when nothing was on. Never raises."""
        if why is None:
            why = f"{who or 'someone'} pressed {what} on the {screen}"
        ended = []
        m = self.morning
        purge = getattr(m, "purge", None) if m is not None else None
        try:
            timed = purge is not None and purge.timed_running()
        except Exception:                        # noqa: BLE001
            timed = True
        if timed:
            self.timed_purge_cut(why, who, screen)
            ended.append("the timed purge")
        try:
            if purge is not None and purge.fire is not None:
                purge.stop(why)
                ended.append("the purge")
        except Exception:                        # noqa: BLE001
            pass
        try:
            # The momentary purge's selection too (#266 with #269): a purge
            # selected on Hold must not keep its groups wanted into the
            # show; after the start only a fresh tap arms. Named once.
            if purge is not None and getattr(purge, "selected", None):
                purge.clear(why)
                if "the purge" not in ended and not timed:
                    ended.append("the purge")
        except Exception:                        # noqa: BLE001
            pass
        ht = self.hazer_test
        try:
            hz_on = ht is not None and bool(ht.running() or ht.run)
        except Exception:                        # noqa: BLE001
            hz_on = True
        if hz_on and self.hazer_test_cut(why, who, screen):
            ended.append("the hazer test")
        lt = getattr(m, "lasers", None) if m is not None else None
        try:
            if lt is not None and lt.on and lt.all_off(why):
                ended.append("the laser tests")
        except Exception:                        # noqa: BLE001
            pass
        # The wave flamer cleaning (Jeff, 2026-11-29: it may run with show
        # control on, so a show start ends it here): its Abort path, which
        # never waits (the frame dropped at once, the stop and its disarm
        # on a thread of their own).
        cl = getattr(self, "cleaning", None)
        try:
            cl_on = cl is not None and bool(cl.active())
        except Exception:                        # noqa: BLE001
            cl_on = True
        if cl_on:
            # Its group is waited for like the purge's before the show
            # goes (purge_off_before_start; cold review of #328, P1-1).
            try:
                name = cl.end_for_show(why)
                if name:
                    with _START_WAIT_LOCK:
                        self._start_wait_groups = set(getattr(
                            self, "_start_wait_groups", ())) | {name}
                        try:
                            self._start_wait_at = self.flame_status.clock()
                        except Exception:        # noqa: BLE001
                            self._start_wait_at = None
                ended.append("the wave flamer cleaning")
            except Exception:                    # noqa: BLE001
                pass
        if not ended:
            return ""
        text = (f"Tests turned off for {what}: "
                f"{', '.join(ended)}.")
        try:
            self._journal(who, screen, "tests-off", "done",
                          f"{text} ({why}).")
        except Exception:                        # noqa: BLE001
            pass
        return text

    def show_live_refusal(self):
        """Why nothing may fire from the Morning page right now: a show
        live (SHOW or PAUSED), or the show clock playing a cue. "" when a purge may go (between shows, nothing playing)."""
        svc = self.schedule
        m = getattr(svc, "machine", None)
        state = getattr(m, "state", None)
        if state in ("SHOW", "PAUSED"):
            return (f"a scheduled show is live ({state}); nothing fires from "
                    f"this page until it has ended")
        s = getattr(self.control, "session", None)
        clk = getattr(s, "clock", None) if s is not None else None
        if clk is not None and getattr(clk, "playing", False):
            return "the show clock is playing a cue; nothing fires from this page meanwhile"
        return ""

    def morning_get(self, name, query, ctx):
        m = self.morning
        if m is None:
            return 404, {"error": "The Startup page is not "
                                  "set up in this engine (it needs the Fire "
                                  "& Ice scheduler)."}
        if name == "morning":
            v = m.full_view(ctx.device)
            v["purge_enabled"] = self.purge_enabled(ctx.local)
            # The timed purge: its numbers here, and this page's own view
            # of it (its start hold is this page load's, by window).
            v["timed_settings"] = self.timed_purge_settings()
            pg = getattr(m, "purge", None)
            if pg is not None and hasattr(pg, "timed_view"):
                v["timed"] = pg.timed_view(self._page_owner(ctx))
            v["checks"] = self.engine_checks()
            v["served_at"] = int(self.wall() * 1000)
            return 200, v
        import urllib.parse
        q = urllib.parse.parse_qs(query or "")
        if name == "checklist-pdf":
            date = (q.get("date") or [m.checklist.show_date()])[0]
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
                return 400, {"error": "date has to be YYYY-MM-DD."}
            data = m.checklist.pdf_for_date(date)
            return (200, data, "application/pdf",
                    {"Content-Disposition":
                     f'attachment; filename="checklist_{date}.pdf"'})
        if name == "checklist-export":
            frm = (q.get("from") or [None])[0]
            to = (q.get("to") or [None])[0]
            for d in (frm, to):
                if d is not None and not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
                    return 400, {"error": "from and to have to be "
                                          "YYYY-MM-DD."}
            fname, data = m.checklist.export_zip(frm, to)
            return (200, data, "application/zip",
                    {"Content-Disposition": f'attachment; filename="{fname}"'})
        return 404, {"error": "no such thing here"}

    def open_beyond(self, body, ctx):
        """POST open-beyond: BEYOND's window to the front of the show PC
        (windowfront.py). The show machine itself only, no show live and
        no Abort standing; signed in or not. Moves a window, nothing more:
        nothing is ever sent to BEYOND."""
        who, screen, _surface = self._actor(ctx, body)
        if not ctx.local:
            return 403, {"error": "Open BEYOND works on the show machine "
                                  "itself, where BEYOND's window is. "
                                  "Nothing was done."}
        why = self.show_live_refusal() or self._open_beyond_state() or \
            self.rig_busy()
        if why:
            return 409, {"error": f"Open BEYOND is not allowed now: {why}."}
        fn = self.open_beyond_fn
        if fn is None:
            # On a worker thread with a 3 s limit, one press at a time
            # (review of PR #125, P2-2).
            from . import windowfront
            fn = windowfront.OPENER
            # The supervisor's rack screen keeper leaves BEYOND in front
            # after this press (showwindows.RackKeeper).
            from . import appdata, showwindows
            if appdata.WINDOWS:
                showwindows.stamp_opened(appdata.folder())
        try:
            ok, text = fn(self.beyond_host)
        except Exception as e:                   # noqa: BLE001
            ok, text = False, (f"BEYOND could not be brought forward "
                               f"({type(e).__name__}). Open it from the "
                               f"taskbar.")
        self._journal(who, screen, "open-beyond",
                      "done" if ok else "refused",
                      f"Open BEYOND pressed by {who or 'someone'} on the "
                      f"{screen or 'show machine'}: {text}")
        return (200 if ok else 409), ({"ok": True, "text": text} if ok
                                      else {"error": text})

    def _open_beyond_state(self):
        """Why Open BEYOND may not go in this scheduler state, or "": on
        Hold (or the conductor holding), and between shows (STANDBY), when
        the rack screen has to stay in front (review of PR #125, P2-3)."""
        svc = self.schedule
        m = getattr(svc, "machine", None)
        state = getattr(m, "state", None)
        if state == "HOLD" or getattr(getattr(svc, "conductor", None),
                                      "_look", None) == "HELD":
            return "the show is on Hold; the rack screen stays in front"
        if state == "STANDBY":
            return ("the night is between shows (STANDBY); the rack screen "
                    "stays in front until the last show is over")
        return ""

    def rig_busy(self, armed=False):
        """What is going on at the rig that a window in front of the rack
        screen, or a sign-out, must not cut into, as a sentence, or "": a
        screen's hold to arm, a purge selected or firing; with `armed`
        (the sign-out), also a laser calibration test on, any laser armed
        and any flame group flamesafe reports armed or wanted (the Stream
        Deck's holds show there). Open BEYOND asks without `armed`: it is
        meant to be pressed while the calibration test is on. Fails closed: a state that cannot be read is
        busy. Plain reads (review of PR #125, P2-3 and P2-5)."""
        try:
            with self._arm_lock:
                if self._holds:
                    return "a hold to arm a flame group is in progress"
            m = self.morning
            if m is not None:
                if m.purge.fire is not None:
                    return "a purge is firing"
                if m.purge.selected:
                    return "machines are armed for a purge"
                if armed and m.lasers.on:
                    # Not for Open BEYOND: bringing BEYOND forward while
                    # the calibration test is on is the point of it (Jeff,
                    # 2026-10-26). The sign-out waits for it.
                    return "a laser calibration test is on"
                if armed and m.laser_arm.armed_ids():
                    return "a laser is armed"
            fs = self.flame_status
            if armed and fs is not None:
                v = fs.view()
                if not v.get("stale"):
                    for g in v.get("groups") or []:
                        if g.get("armed") == "armed" or g.get("wanted"):
                            return f"flame group {g.get('name')} is armed"
        except Exception as e:                   # noqa: BLE001
            return f"the rig's state could not be read ({type(e).__name__})"
        return ""

    def morning_post(self, name, body, ctx):
        if name == "open-beyond":
            return self.open_beyond(body, ctx)
        m = self.morning
        if m is None:
            return 404, {"error": "The Startup page is not "
                                  "set up in this engine."}
        who, screen, _surface = self._actor(ctx, body)
        device = ctx.device
        if name == "purge-clear":
            # An operator's Clear voids a Purge tap still waiting for its
            # Confirm (third review, A-P1-2).
            self.purge_cut_now()
        if name == "purge-stop":
            # A tap-and-confirm purge (confirmpurge.py) has no finger to
            # lift: Stop purge, from any screen, ends it at any step,
            # before a flame as well as during one, whoever owns the
            # selection (the cold review of #310, P0). First, before the
            # owner rule can refuse the press.
            cp = self.confirm_purge
            if cp is not None and cp.cancel(
                    f"Stop purge was pressed on the {screen}."):
                # Said from what is true now, never assumed (second
                # review, P2-3).
                _p = getattr(m, "purge", None)
                _left = list(getattr(_p, "selected", None) or [])
                _on = bool(_p is not None and _p.timed_running())
                if _left or _on:
                    why = ("Stop purge did NOT clear everything"
                           + (": the purge is still running" if _on else "")
                           + (f": still selected: {', '.join(_left)}"
                              if _left else "")
                           + ". Press Stop.")
                    return 500, {"ok": False, "error": why, "text": why}
                return 200, {"ok": True, "text": "Purge stopped. Nothing "
                                                 "more is fired, and the "
                                                 "selection is cleared."}
        try:
            seen = float(body.get("seen"))
            seen_ok = abs(self.wall() - seen / 1000.0) <= 1.0
        except (TypeError, ValueError):
            seen_ok = False
        if name == "morning-open" and not self.purge_enabled(ctx.local):
            # A device that may not purge from here reads the page but does
            # not hold it "open": the deck re-maps itself and the purge
            # selection lives only for devices that may arm one (review of
            # PR #68, P2-8). Its Arrange mode still counts: a lock, an
            # unlock or a laser test from it is held back while it arranges
            # (adversarial review of PR #73, finding 2).
            m.open_beat(device, arranging=body.get("arranging") is True,
                        inst=body.get("inst"), seq=body.get("seq"),
                        mark_open=False)
            return 200, {"ok": True, "open": False, "view_only": True,
                         "arranging": m.device_arranging(device)}
        # A purge fire is gated by what it DOES, never by whether "on" is
        # there: only a body users.purge_fire_wanted() says starts or
        # carries on a press needs the purge arming switch; every other
        # purge-fire body is a release, which morning.py turns into a stop
        # and which therefore goes whatever the switch says.
        timed_start = name == "purge-timed" and body.get("hold") is True
        if m.purge.timed_running() and (timed_start or (
                name == "purge-fire" and users_mod.purge_fire_wanted(body))):
            # A second purge press while a timed purge runs only ends it
            # (Purge.fire_beat, Purge.timed_beat): no switch, deck or
            # settings check may hold back a stop (review of #172).
            # end_only: if the purge ends between this look and the press,
            # the press is refused, never taken as a fresh one past the
            # switches (re-review of #172).
            if name == "purge-fire":
                return m.post(name, body, device, who, screen, seen_ok,
                              ctx.local, end_only=True)
            return m.post(name, body, device, who, screen, seen_ok,
                          ctx.local, owner=self._page_owner(ctx),
                          token=getattr(ctx, "token", "") or "",
                          end_only=True)
        if name == "purge-select" and body.get("on") is not False:
            # A tap on units already selected when no arm can happen from
            # here (purge arming off, the Stream Deck program not reading):
            # it takes them off (Jeff, 2026-11-14: deselecting is always
            # possible), never refused.
            try:
                deck_age = self.clock() - (self._deck_seen or -1e9)
            except Exception:
                deck_age = 1e9
            why = "" if self.purge_enabled(ctx.local) else \
                "Arming a purge from here is switched off."
            if not why and not deck_age <= self.DECK_QUIET_S:
                why = ("The Stream Deck program has not read this engine in "
                       "the last 2 s, and it is what arms a group.")
            ids = body.get("machines") if isinstance(
                body.get("machines"), list) else [body.get("machine")]
            sel = list(m.purge.selected)
            if why and ids and all(str(i) in sel for i in ids) and \
                    self.purge_enabled(ctx.local) and \
                    deck_age <= self.DECK_QUIET_S + PURGE_TRANSIENT_S:
                # The deck quiet only briefly (third review of #269): the
                # units are kept, try again in a moment; quiet for longer,
                # the tap takes them off (below).
                return 409, {"error": f"{why} The selection is kept; try "
                                      f"again in a moment.", "brief": True,
                             "selected": sel}
            if why and ids and all(str(i) in sel for i in ids):
                code, out = m.post(name, dict(body, on=False), device, who,
                                   screen, seen_ok, ctx.local)
                if code == 200:
                    out = dict(out, off=True, text=f"Taken off the purge: "
                               f"it cannot be armed now. {why}")
                return code, out
        if timed_start or \
                (name == "purge-select" and body.get("on") is not False) or \
                (name == "purge-fire" and users_mod.purge_fire_wanted(body)):
            if not self.purge_enabled(ctx.local):
                return 403, {"error": "Arming a purge from here is switched "
                                      "off (purge_arming, and from the show "
                                      "network screen_arming, in "
                                      "ltcplay_remote.json).",
                             "let_go": True}
        if name in ("laser-arm", "laser-test") and body.get("on") is not True:
            # the press itself is a cut, armed or not
            self._risk_cut("lasers" if name == "laser-arm" else "lasertest")
        if ((name == "lock" and body.get("on") is False) or
                (name == "laser-test" and body.get("on") is True) or
                (name == "laser-arm" and body.get("on") is True)) and \
                not self.may_act_from(ctx.local):
            return 403, {"error": ("Unlocking" if name == "lock" else
                                   "Arming a laser" if name == "laser-arm"
                                   else "Turning a laser test on") +
                         " from a device on the show network needs "
                         "screen_arming true in ltcplay_remote.json. Do it on "
                         "the show machine itself."}
        if name in ("laser-arm", "laser-test") and body.get("on") is True:
            _why = self.arm_after_cut(
                ctx, ("lasers", "lasertest") if name == "laser-test"
                else "lasers", body.get("seen"))
            if _why:
                self._journal(who, screen, name, "refused",
                              f"{who or 'Someone'}'s {name} from the "
                              f"{screen} was refused. {_why}")
                return 409, {"error": _why, "code": "arm_after_cut"}
        if (name == "purge-select" and body.get("on") is not False) or \
                timed_start:
            try:
                deck_alive = self.clock() - (self._deck_seen or -1e9) <= \
                    self.DECK_QUIET_S
            except Exception:
                deck_alive = False
            if not deck_alive:
                return 409, {"error": "The Stream Deck program has not read "
                                      "this engine in the last 2 s, and it "
                                      "is what arms a group for the purge. "
                                      "Nothing was armed.", "cut": True}
        if name == "purge-timed":
            ts = self.timed_purge_settings()
            if timed_start and ts["error"]:
                return 409, {"error": f"No timed purge: {ts['error']}",
                             "cut": True}
            code, out = m.post(name, body, device, who, screen, seen_ok,
                               ctx.local, owner=self._page_owner(ctx),
                               token=getattr(ctx, "token", "") or "",
                               max_s=ts["max_s"])
            if code == 200 and out.get("started") is True:
                # The duration started last is this show PC's default next
                # time. After the start, never before it: a slow disk never
                # delays a purge, and a failed save changes nothing.
                try:
                    if load_settings(self.folder)["purge_timed_s"] != \
                            out.get("seconds"):
                        save_settings(self.folder,
                                      purge_timed_s=out.get("seconds"))
                except (ValueError, OSError, TypeError):
                    pass
            return code, out
        return m.post(name, body, device, who, screen, seen_ok, ctx.local)

    @staticmethod
    def _page_owner(ctx):
        """(device, window): one page load, as the cleaning and the
        Fireball page tell screens apart."""
        return (ctx.device, str(getattr(ctx, "window", "") or "")[:64])

    def timed_purge_settings(self):
        """The timed purge's numbers on this show machine: the presets, the
        page's default (the last started here) and the longest, from
        ltcplay_remote.json; "error" when that file cannot be read (then no
        timed purge starts)."""
        out = {"presets": list(TIMED_PRESETS_S), "default_s": TIMED_DEFAULT_S,
               "max_s": TIMED_MAX_DEFAULT_S, "min_s": TIMED_MIN_S,
               "limit_s": TIMED_MAX_LIMIT_S, "hold_s": SCREEN_HOLD_S,
               "error": ""}
        try:
            rs = load_settings(self.folder)
        except (ValueError, OSError) as e:
            out["error"] = str(e)
            return out
        out["max_s"] = rs["purge_timed_max_s"]
        out["default_s"] = min(rs["purge_timed_s"], rs["purge_timed_max_s"])
        return out

    def timed_purge_blockers(self, t):
        """morning.Purge's engine checks for a timed purge, at its start
        (`t` None) and on every send while it runs: Stop under way, a
        show playing or starting (never show control merely being on),
        the flame link not sending or alarmed, and
        (running) the starter's sign-in gone. "" or why. A show live is
        the Morning page's own check (show_live_refusal). Plain reads;
        fails closed."""
        try:
            svc = self.schedule
            # The schedule's Hold (a Stop's too) is no blocker (Jeff,
            # 2026-11-14: the operator tests anything on Hold); the Hold
            # press ends a running one (timed_purge_cut at the press).
            if getattr(svc, "halting", lambda: False)() is True:
                return "Stop is under way."
            if self.start_underway():
                return "a show is starting (Resume or Start now is under way)."
            # Show control being on refuses nothing (Jeff, 2026-11-29:
            # "Everything that can be tested or purged needs to work when
            # show control is on. The only refusal is if a show is
            # actually running"): only a show playing does. That is the
            # scheduled show (SHOW), the show clock playing a cue, a show
            # file starting, and a running show file that cannot say
            # whether it plays (it follows incoming timecode: _ht_clock).
            if getattr(getattr(svc, "machine", None), "state", None) == \
                    "SHOW":
                return ("A show is playing, and the show file owns the "
                        "flame channels.")
            clock = self._ht_clock()
            if clock == "playing":
                return ("A show is playing (the show clock is playing a "
                        "cue), and the show file owns the flame channels.")
            if clock == "unknown":
                return ("Show control is on with a show file that follows "
                        "incoming timecode, so a show can play at any "
                        "moment; turn show control off first.")
            try:
                starting = (self.control.state() or {}).get("starting")
            except Exception:                    # noqa: BLE001
                return ("Show control's state could not be read, so the "
                        "timed purge is refused.")
            if starting:
                return "A show file is starting; wait for it."
            m = self.morning
            link = m._link_get() if m is not None else None
            if link is not None:
                try:
                    sender = link.sender_state()
                except Exception:                # noqa: BLE001
                    sender = "unknown"
                if sender != "running":
                    return (f"the flame link to flamesafe is not sending "
                            f"({sender}).")
                if getattr(link, "lock_alarm", ""):
                    return f"the flame link has an alarm: {link.lock_alarm}"
            if t is not None:
                # The Stream Deck program is what keeps the purge's groups
                # armed and the operator's own disarm path: once it stops
                # reading the engine, a timed purge ends (review of #172,
                # S1). The start has its own check (morning_post).
                seen = self._deck_seen
                if seen is None or self.clock() - seen > self.DECK_QUIET_S:
                    return (f"the Stream Deck program stopped reading this "
                            f"engine ({self.DECK_QUIET_S:g} s with nothing)")
            if t is not None and self.users_active():
                token = t.get("token") or ""
                if not token or self.users.session(token) is None:
                    return (f"{t.get('who') or 'the person who started it'} "
                            f"signed out")
        except Exception as e:                   # noqa: BLE001
            return f"the engine's state could not be read ({type(e).__name__})."
        return ""

    FIREBALL_USERS_BUSY_S = 1.0

    def fireball_signed_out(self, token, who):
        """For the Fireball page's run (round-5 review B 2, the fuel pump's
        rule, its own words): why the sign-in that pressed may no longer
        hold a Fireball channel, or "". Signed out (also after the last
        show), removed, or a role that may no longer arm. Never waits on
        the users lock: busy is "still signed in" for up to
        FIREBALL_USERS_BUSY_S. Never raises."""
        u = getattr(self, "users", None)
        if u is None:
            return ""
        nobody = who or "the person who pressed"
        try:
            state, s = u.session_check(token)
        except Exception:                        # noqa: BLE001
            state, s = "broken", None
        if state == "off":
            return ""
        busy = getattr(self, "_fb_users_busy", None)
        if busy is None:
            busy = self._fb_users_busy = {}
        if state == "busy":
            now = self.clock()
            # [busy since, last looked at]: the second moves on every look
            # (round-8 review 3), so an entry still being checked is never
            # taken for an old one.
            ent = busy.get(token)
            if ent is None:
                ent = busy[token] = [now, now]
            ent[1] = now
            if now - ent[0] > self.FIREBALL_USERS_BUSY_S:
                return "the sign-in could not be confirmed (the users file "\
                       "was busy too long)"
            return ""
        busy.pop(token, None)
        if state == "broken":
            return "the sign-in could not be confirmed (the users file "\
                   "cannot be read)"
        if state != "ok" or s is None or not token:
            return f"{nobody} signed out"
        role = s.get("role")
        try:
            may = self.users.may(role, "arm")
        except Exception:                        # noqa: BLE001
            may = False
        if not may:
            return (f"{nobody} may no longer use the Fireball controls "
                    f"(their role is now {role or 'none'})")
        return ""

    FIREBALL_BUSY_KEEP_S = 120.0

    def fireball_run_ended(self, token):
        """A Fireball run ended. The "users lock busy" time kept for its
        sign-in is NOT dropped here (round-7 review 8: that gave every new
        press a fresh grace, so an unconfirmable sign-in fired in bursts);
        it goes when a check succeeds, or when nobody has looked at that
        sign-in for FIREBALL_BUSY_KEEP_S."""
        busy = getattr(self, "_fb_users_busy", None)
        if busy:
            now = self.clock()
            for t in [t for t, ent in busy.items()
                      if now - ent[1] > self.FIREBALL_BUSY_KEEP_S]:
                busy.pop(t, None)

    def fireball_signout_cut(self, why, ctx):
        """A sign-out that ended a session: the Fireball page's run that
        sign-in started, or that user started on this screen, or (on the
        show machine itself, where every sign-in made there ended) any run
        started there, is cut now (round-5 review F5, the fuel pump's
        rule). Never raises."""
        fb = self.fireball
        if fb is None:
            return False
        try:
            return fb.cut_signed_out(
                why, token=getattr(ctx, "token", "") or "",
                user=ctx.user or "", device=ctx.device,
                local=bool(ctx.local), who=ctx.user or "",
                screen=ctx.device)
        except Exception:                        # noqa: BLE001
            return False

    def timed_purge_cut(self, why, who="", screen="", token=None,
                        group=None):
        """End a running timed purge at once (a Hold, Start now, Run, Stop,
        a disarm of one of its groups, its starter signing out): every slot
        it fired back to zero and a journal line saying why. Never raises,
        never waits."""
        m = self.morning
        purge = getattr(m, "purge", None) if m is not None else None
        if purge is None:
            return False
        try:
            return purge.timed_end(why, device=screen or None, token=token,
                                   group=group)
        except Exception:                        # noqa: BLE001
            return False

    def _disarm_fn(self):
        if self._flame_disarm is not None:
            return self._flame_disarm
        cond = getattr(self.schedule, "conductor", None)
        show = getattr(cond, "show", None)
        fn = getattr(show, "flames_disarm_all", None)
        return fn

    def _disarm_now(self, who, screen, what):
        """(ok, sentence) of the flame link's disarm_all, called at once on
        this thread: no lock taken, nothing journaled, no disk touched.
        ok is None when no flame link is connected in this engine."""
        fn = self._disarm_fn()
        # the flame link's disarm takes every hazer off too
        self._risk_cut("hazers")
        if fn is None:
            return None, ("No flame link is connected in this engine, so no "
                          "disarm could be sent from here. Disarm from the "
                          "Stream Deck.")
        label = who or "An unnamed operator"
        try:
            r = fn(f"{label} pressed {what} on the {screen}")
            ok = bool(getattr(r, "ok", False))
            said = str(getattr(r, "sentence", "") or "").strip()
        except Exception as e:
            ok, said = False, f"{type(e).__name__}: {e}"
        if ok:
            return True, (f"Every flame group: {said}" if said else
                          "Every flame group: a disarm was sent.")
        return False, (f"The disarm of every flame group did NOT go out "
                       f"({said}). Disarm from the Stream Deck.")

    def _lasers_disarm_now(self, who, screen, what):
        """Every laser disarmed (morning.Morning.lasers_disarm_now), on this
        thread, at once. Never raises; nothing when there is no Morning
        page (and so no laser arm) in this engine."""
        m = self.morning
        self._risk_cut("lasers")
        fn = getattr(m, "lasers_disarm_now", None)
        if fn is None:
            return
        label = who or "An unnamed operator"
        if what == "announcement":
            # Said as the announcement it was, not as a Hold press (delta
            # review of #129, 8).
            text = (f"An announcement played by {label} on the {screen} "
                    f"held the schedule")
        else:
            text = f"Hold pressed by {label} on the {screen}"
        try:
            fn(text, who, screen)
        except Exception:                        # noqa: BLE001
            pass

    def signout_backstop(self):
        """For users.Users.backstop (Jeff, 2026-11-28): the wall clock
        seconds of the latest SIGNOUT_BACKSTOP_HOUR (4 AM) in the show's
        time zone that ended a night with shows on the schedule: the
        night of the date before, or shows of its own date that were
        over by then (a night written after midnight). Looked for over
        the last SIGNOUT_BACKSTOP_DAYS, so one held back past a dark
        day's 4 AM is not forgotten. A dark day's 4 AM is never it:
        nobody is signed out by one. None when there is none.

        None too with no schedule or one that cannot be read, while a
        show is live, paused, on Hold or still to come tonight, while the
        show clock plays, and while anything is going on at the rig
        (rig_busy with armed: a hold to arm, a purge, a laser test, an
        armed laser or flame group): it waits until that is clear, and
        then still signs out everyone from before that 4 AM. Plain reads,
        never a lock."""
        svc = self.schedule
        rule = getattr(svc, "rule", None)
        if rule is None:
            return None
        try:
            import datetime as _dt
            from . import schedule as sch
            tz = getattr(rule, "tz", None) or sch.zone(rule.timezone)
            now = _dt.datetime.fromtimestamp(self.wall(), tz)
            m = getattr(svc, "machine", None)
            cond = getattr(svc, "conductor", None)
            if self.show_live_refusal() or \
                    getattr(m, "state", None) in ("SHOW", "PAUSED",
                                                  "HOLD") or \
                    getattr(cond, "_look", None) == "HELD" or \
                    getattr(m, "running", 0):
                return None
            if m is not None and m.waiting():
                return None
            if self.rig_busy(armed=True):
                return None
            for back in range(SIGNOUT_BACKSTOP_DAYS):
                day = now.date() - _dt.timedelta(days=back)
                at = _dt.datetime.combine(
                    day, _dt.time(SIGNOUT_BACKSTOP_HOUR), tzinfo=tz)
                if at > now:
                    continue
                if sch._night_span(rule, day - _dt.timedelta(days=1))[0] \
                        is not None:
                    return at.timestamp()
                own_end = sch._night_span(rule, day)[1]
                if own_end is not None and own_end <= at:
                    return at.timestamp()
            return None
        except Exception:                        # noqa: BLE001
            return None

    def laser_arm_blockers(self, look=None, light=False):
        """Why no laser may be armed right now, or "": a conductor hold
        that is not the schedule's Hold or a show paused by it (a
        Programming Pause), and the night closing. On Hold (the
        schedule's HOLD, a Stop's too, and a show paused mid show,
        PAUSED) and with no schedule at all a laser MAY be armed (Jeff,
        2026-11-14: lasers and hazers like flames, the operator tests
        anything); `light` True (laser_enable_blockers) adds them back as
        reasons the lasers may not be LIT, so an arm there never lights
        anything by itself: BEYOND's laser output stays off until a show
        plays again. Lasers so armed stay armed through Resume (Jeff,
        2026-11-14) and light through the laser gate when the show plays. Plain reads, never a lock:
        the laser gate asks this. `look`: the conductor's look already
        read (laser_enable_blockers), else read here."""
        svc = self.schedule
        m = getattr(svc, "machine", None)
        cond = getattr(svc, "conductor", None)
        if look is None:
            look = getattr(cond, "_look", None)
        if m is None and look in ("HELD", "DARK") and \
                self._programming_paused():
            # A Programming Pause refuses a new arm with no schedule too.
            return PROGRAMMING_PAUSE_ARM
        if m is None:
            if light:
                return ("the show state is not known (no schedule is "
                        "loaded), so the lasers stay dark")
            return ""
        state = getattr(m, "state", None)
        if look in ("HELD", "DARK") and (state not in ("HOLD", "PAUSED") or
                                         self._programming_paused()):
            return (PROGRAMMING_PAUSE_ARM if self._programming_paused()
                    else "the show is held dark by the show conductor; arm "
                         "once the show plays again")
        if light and state in ("HOLD", "PAUSED"):
            return ("the show is on Hold, so the lasers stay dark until a "
                    "show plays after Resume")
        if state == "CLOSING":
            return "the night is closing"
        return ""

    def _programming_paused(self):
        """True while Programming playback started by Play from is paused
        (its Continue would light armed lasers), whatever the schedule's
        state: a new laser arm stays refused then (Jeff, 2026-11-14). An
        error reads as paused (fail closed). Plain reads."""
        ph = getattr(self, "playhead", None)
        prog = getattr(self, "programming", None)
        if ph is None or prog is None:
            return False
        try:
            return bool(prog()[0] and ph.active())
        except Exception:                        # noqa: BLE001
            return True

    def laser_enable_blockers(self):
        """Why the lasers may not be LIT right now (laserarm.LaserArm's
        enable_blockers, through morning.py), or "": laser_arm_blockers,
        except that a Programming Pause that kept the lasers armed (Jeff,
        2026-11-06; conductor.hold with disarm_lasers False) is not a Hold
        here, so the arm's watcher leaves armed lasers armed through it. A
        NEW arm is still refused during that Pause (laser_arm_blockers is
        the arm's refusal, unchanged). Never raises: an error is a
        blocker. Plain reads, never a lock."""
        svc = self.schedule
        m = getattr(svc, "machine", None)
        if m is None:
            return self.laser_arm_blockers(light=True)
        cond = getattr(svc, "conductor", None)
        # The conductor's look and its keep as ONE read (look_and_keep),
        # never the look and then the keep (cold review of #223, M2).
        try:
            snap = cond.look_and_keep()
            look, keep = snap[0], snap[1] is True
        except Exception:                           # noqa: BLE001
            look, keep = getattr(cond, "_look", None), False
        state = getattr(m, "state", None)
        why = self.laser_arm_blockers(look=look, light=True)
        if not why:
            return why
        try:
            if self._programming_pause_keeps_lasers(state, look, keep):
                return ""
        except Exception:                           # noqa: BLE001
            pass
        return why

    def _programming_pause_keeps_lasers(self, state, look, keep):
        """True only while `look` (the conductor's, read once with `keep`)
        is a Programming Pause's HELD that kept the lasers armed, the
        schedule is not on Hold, paused or closing, and the Programming
        playback Play from started is still the one on the show audio."""
        if state in ("PAUSED", "HOLD", "CLOSING"):
            return False
        if look != "HELD":
            return False
        if keep is not True:
            return False
        ph = getattr(self, "playhead", None)
        return bool(self.programming()[0] and ph is not None and
                    ph.active())

    def programming_lasers_refusal(self):
        """None while Programming playback may light the lasers (Jeff,
        2026-11-06; fire_ice.attach's programming_lasers, asked only when
        the show's own laser gate says no), else why not. The laser arm is
        asked after this, as for a show. Also the Programming playhead's
        guard (playhead.py): lasers lit while this says no are blanked.
        Never raises; plain reads, never a lock."""
        try:
            ok, why = self.programming()
            if not ok:
                return why or "this is not a Programming session"
            ph = getattr(self, "playhead", None)
            if ph is None or not ph.active():
                return ("no Programming playback started by Play from is "
                        "playing")
            m = getattr(self.schedule, "machine", None)
            state = getattr(m, "state", None)
            if state not in PROGRAMMING_LASER_STATES:
                return (f"the show state is {state or 'unknown'}, and "
                        f"Programming lights the lasers only before or "
                        f"after the night (IDLE, OFF, BOOT)")
            tests = getattr(getattr(self, "morning", None), "lasers", None)
            if tests is not None and getattr(tests, "on", None):
                return "a laser calibration test is on"
            return None
        except Exception as e:                      # noqa: BLE001
            return (f"Programming could not be asked "
                    f"({type(e).__name__}: {e})")

    def _lasers_dark_now(self, what="Stop pressed on a screen"):
        """(ok or None, sentence): the conductor's laser blank, on this
        thread, at once. None when no conductor is attached."""
        cond = getattr(self.schedule, "conductor", None)
        fn = getattr(cond, "lasers_dark_now", None)
        if fn is None:
            return None, ""
        try:
            r = fn(what)
            ok = bool(getattr(r, "ok", False))
        except Exception as e:
            return False, (f"The laser blank did NOT go out at the press "
                           f"({type(e).__name__}: {e}).")
        return ok, ("Lasers blanked at the press." if ok else
                    "The laser blank did NOT go out at the press.")

    def stop_press(self, who, screen):
        """Stop pressed on a screen, the rack screen or an iPad (Jeff,
        2026-10-28; 2026-10-30): exactly the Stream Deck's Stop, with every
        guarantee an Abort had. halt() (every flame group and laser
        disarmed and blanked at the press, nothing fired, the fireball,
        cleaning, purge, laser tests and Programming playback ended, a live
        show ended through the conductor's urgent Stop and faded to dark,
        and the schedule put on Hold; nothing latched), and the fade let
        run. Run is left ON (Jeff, 2026-10-30: "Stop shouldn't turn off
        Run"); Resume releases the Hold. Only an engine with no scheduler
        at all (Run is then the show itself) still stops playback.
        (code, answer) in /api/stop's shape: {"flames", "lasers",
        "lasers_blank", "show", "hold", "programming", "failed",
        "stopped", "run_on"}, with "error" when a step failed. Never
        raises."""
        svc = self.schedule
        begin = getattr(svc, "halt_begin", None)
        if begin is not None:
            begin()
        try:
            return self._stop_press(who, screen, run_off=svc is None)
        finally:
            end = getattr(svc, "halt_end", None)
            if end is not None:
                end()

    def run_off(self, who, screen):
        """Show control off (Run off, 2026-10-30): the whole Stop (halt)
        first, then playback stops, so show control is off. Everything a
        Stop does EXCEPT put the schedule on Hold (Jeff, 2026-11-19: "Show
        Control Off should do everything it does now except put the
        schedule on Hold"): a live show still ends, but the night carries
        on, and a show whose time comes while show control is off is
        refused by the show runner (nothing reaches the rig)."""
        svc = self.schedule
        begin = getattr(svc, "halt_begin", None)
        if begin is not None:
            begin("Show control off was pressed")
        try:
            return self._stop_press(who, screen, run_off=True,
                                    hold=False)
        finally:
            end = getattr(svc, "halt_end", None)
            if end is not None:
                end()

    def _stop_press(self, who, screen, run_off=False, hold=True):
        # A screen's Stop is a double tap (pressed); the deck's is held.
        # hold False: Show control off, no Hold (run_off).
        h = self.halt(who, screen, how="pressed", hold=hold)
        self.wait_stop_window(h, STOP_FADE_WAIT_S)
        out = {k: h[k] for k in ("flames", "lasers", "lasers_blank", "show",
                                 "hold", "programming")
               if h.get(k) is not None}
        out["failed"] = list(h.get("failed") or [])
        if run_off:
            try:
                out["stopped"] = bool(self.control.stop())
            except Exception as e:               # noqa: BLE001
                out["stopped"] = False
                out["failed"].append("playback stop")
                out["error"] = f"{type(e).__name__}: {e}"
            out["run_on"] = False
            halt_bad = list(out["failed"])
            if not hold and self._show_control_still_on():
                # Show control off asked for no Hold because show control
                # goes off. It did not (stop raised, or answered without
                # letting the show file go): the Stop's Hold after all, so
                # no show starts by itself (cold review A of #277).
                self._halt_schedule(out, who, screen, hold=True,
                                    because="for Show control off, which "
                                            "did not turn show control off")
                out["run_on"] = True
                out["stopped"] = False
                if "playback stop" not in out["failed"]:
                    out["failed"].append("playback stop")
                self._journal(who, screen, "stop", "fault",
                              self._run_off_not_off_words(who, screen, out),
                              fault=True)
            elif not hold:
                label = who or "An unnamed operator"
                stopped = "playback stop" not in out["failed"]
                if not out["stopped"] and stopped:
                    head = (f"{label}'s Show control off on the {screen}: "
                            f"show control was already off, and the "
                            f"schedule was not put on Hold (a Hold already "
                            f"on stays on).")
                else:
                    head = (f"{label}'s Show control off on the {screen}: "
                            f"show control is off, and the schedule was "
                            f"not put on Hold (a Hold already on stays "
                            f"on).")
                tail = ""
                if not stopped:
                    tail += (" Stopping playback did NOT work cleanly; the "
                             "show file was let go.")
                if halt_bad:
                    tail += (f" The halt did not complete: "
                             f"{', '.join(halt_bad)} did NOT work (the line "
                             f"before this one says what did).")
                bad = bool(tail)
                self._journal(who, screen, "stop",
                              "fault" if bad else "done", head + tail,
                              fault=bad)
        else:
            # Stop never turns Run off (Jeff, 2026-10-30).
            out["stopped"] = True
            out["run_on"] = True
        try:
            self.control._state_cache = None
        except Exception:                        # noqa: BLE001
            pass
        if out["failed"] and "error" not in out and not hold:
            out["error"] = ("Show control off did not complete: " +
                            ", ".join(out["failed"]) + " did NOT work.")
        if out["failed"] and "error" not in out:
            out["error"] = ("Stop did not complete: " +
                            ", ".join(out["failed"]) + " did NOT work.")
        return (500 if "error" in out else 200), out

    def _run_off_not_off_words(self, who, screen, out):
        """The journal line when Show control off did not turn show
        control off, true to what the Stop's Hold step answered: held,
        nothing to hold now (the night closing or over: the Stop's Hold
        stands for later), or the Hold failed too."""
        label = who or "An unnamed operator"
        head = (f"{label}'s Show control off on the {screen}: show "
                f"control did NOT turn off")
        h = out.get("hold") or {}
        state = getattr(getattr(self.schedule, "machine", None), "state",
                        None)
        if "hold" in out["failed"] or h.get("ok") is False:
            why = str(h.get("text") or "it did not answer")
            return (f"{head}, and the schedule could NOT be put on Hold "
                    f"either ({why}). Press Stop, then turn show control "
                    f"off again.")
        if state == "HOLD":
            return (f"{head}, so the schedule was put on Hold as a Stop "
                    f"puts it. Turn show control off again.")
        said = str(h.get("text") or "").strip()
        return (f"{head}, so the Stop's Hold was asked for instead"
                + (f": {said}" if said else ".")
                + " Turn show control off again.")

    def _show_control_still_on(self):
        """True while a show file still runs after control.stop() (it
        raised before it let go of the session). Never raises."""
        try:
            sess = getattr(self.control, "session", None)
            return sess is not None and bool(getattr(sess, "running",
                                                     False))
        except Exception:                        # noqa: BLE001
            return True

    def halt(self, who, screen, how="held", hold=True):
        """Stop, a complete halt of everything (Jeff, 2026-10-26), during a
        scheduled show too, with every guarantee a screen's Abort had (Jeff,
        2026-10-30), in the Abort's order, WITHOUT the Abort latch. Every
        Stop comes here: a screen's double tap, an iPad, the Stream Deck's
        hold (web.py). Each step runs whatever the one before it did, and
        none raises:

          0. the laser arm told a press is under way, before ANY other work
             (as press("abort") does), so no laser arms until the answer;
          1. every flame group disarmed through the flame link (the flame
             half of an Abort, _disarm_now), before anything else;
          2. a timed purge and live flame programming cut, the hazers off;
          3. every laser disarmed and blanked at once (_lasers_dark_now,
             its answer reported as "lasers_blank"), so BEYOND is blank
             before any video or audio fade starts;
          4. every screen arm hold let go, the purge selection cleared, the
             fireball and the cleaning cut at once (Morning.stop_hooks,
             the hooks an Abort runs), the laser tests ended;
          5. Programming playback stopped (Abort's playhead stop), since
             Run is no longer turned off by a Stop;
          6. the scheduler: a live show ends (STOP_SHOW: the conductor's
             urgent Stop, Abort's sequence, and the schedule on Hold while
             a show is still to come); between shows the schedule goes on
             Hold ("stop-hold"). Run is never touched. A show that ended
             by itself meanwhile is not a failure, nor is a night already
             closing or over (there is nothing to hold).

        hold False is Show control off (run_off; Jeff, 2026-11-19): every
        step above in the same order, but step 6 puts NO Hold on the
        schedule (a live show still ends; a Hold already standing is left
        as it is), and the journal says show control was turned off.

        {"flames", "lasers", "lasers_blank", "show", "show_ended", "hold",
        "programming", "failed"}: each step's {"ok"/"disarmed", "text"}
        (None when there is nothing of it in this engine) and the names of
        the steps that failed."""
        label = who or "An unnamed operator"
        hold = hold is not False
        what = "Stop" if hold else "Show control off"
        # A start waiting for the purge's groups never outlives a Stop
        # (purge_off_before_start): Stop wins.
        self._risk_cut("all")
        self._halt_seq = getattr(self, "_halt_seq", 0) + 1
        out = {"flames": None, "lasers": None, "lasers_blank": None,
               "show": None, "show_ended": False, "hold": None,
               "programming": None, "failed": []}
        m = self.morning
        arm = getattr(m, "laser_arm", None)
        if arm is not None:
            try:
                arm.press_begin()
            except Exception:                    # noqa: BLE001
                arm = None
        try:
            # A Start now waiting for the show audio never outlives a Stop
            # (review of #144, F2).
            cancel = getattr(self.schedule, "cancel_start_wait", None)
            if cancel is not None:
                try:
                    cancel(f"{what} was pressed on the {screen}")
                except Exception:                # noqa: BLE001
                    pass
            # 1. The flames first, every time (the Abort's rule).
            try:
                f_ok, f_text = self._disarm_now(who, screen, what)
            except Exception as e:               # noqa: BLE001
                f_ok, f_text = False, f"{type(e).__name__}: {e}"
            if f_ok is not None:
                out["flames"] = {"disarmed": bool(f_ok), "text": f_text}
                if not f_ok:
                    out["failed"].append("flames")
            # Where the show was, for Resume's offer (play_from.py part 2;
            # review B of #201): taken now, after the flames and before
            # anything stops the show audio, which forgets a held frame.
            # Memory only, never waits.
            note = getattr(getattr(self.schedule, "performer", None),
                           "note_stop", None)
            if note is not None:
                try:
                    note()
                except Exception:                # noqa: BLE001
                    pass
            # 2. Live flame programming, cut as an Abort cuts it (review of
            # #130, second pass, 3).
            why = (f"{label} {how} Stop on the {screen}" if hold else
                   f"{label} turned show control off on the {screen}")
            self.timed_purge_cut(why, who, screen)
            for name in ("live_flame_cut",):
                fn = getattr(self, name, None)
                try:
                    if fn is not None:
                        fn(why, who, screen)
                except Exception:                # noqa: BLE001
                    pass
            # The hazers OFF too (Jeff, 2026-10-29: Stop is a complete
            # halt). The flame link's disarm_all in step 1 did it at the
            # link already; this is the belt, and the journal line.
            self.hazers_cut(why, who, screen)
            # The fuel pump OFF too (Jeff, 2026-10-30: "it should be
            # affected by the stop button"); step 1's disarm_all did it at
            # the link already.
            self.pump_cut(why, who, screen)
            # The hazer test OFF too (2026-11-11); step 1's disarm_all did
            # it at the link already.
            self.hazer_test_cut(why, who, screen)
            # 3. Every laser: disarmed on the arm, and blanked at once.
            fn = getattr(m, "lasers_disarm_now", None)
            if fn is not None:
                try:
                    r = fn(f"Stop held by {label} on the {screen}" if hold
                           else f"Show control turned off by {label} on "
                                f"the {screen}", who, screen)
                    if isinstance(r, tuple) and len(r) == 2:
                        l_ok, l_text = r
                    else:
                        l_ok = getattr(r, "ok", True)
                        l_text = getattr(r, "sentence", "")
                    l_ok = bool(l_ok)
                    l_text = str(l_text or "Every laser: a disarm was sent.")
                except Exception as e:           # noqa: BLE001
                    l_ok, l_text = False, (f"The laser disarm did NOT go "
                                           f"out ({type(e).__name__}: {e}).")
                out["lasers"] = {"disarmed": l_ok, "text": l_text}
                if not l_ok:
                    out["failed"].append("lasers")
            try:
                b_ok, b_text = self._lasers_dark_now(
                    f"Stop held on the {screen}" if hold else
                    f"Show control turned off on the {screen}")
            except Exception as e:               # noqa: BLE001
                b_ok, b_text = False, (f"The laser blank did NOT go out "
                                       f"({type(e).__name__}: {e}).")
            if b_ok is not None:
                out["lasers_blank"] = {"ok": bool(b_ok), "text": b_text}
                if not b_ok:
                    out["failed"].append("laser blank")
            # 3b. The conductor's Stop, asked at once, whatever the
            # scheduler is doing (cold review of #191 round 3, F1, F3):
            # Abort's sequence, so any look still up (a show, the idle or
            # intermission look, after a Hold, while closing) goes dark.
            # Never behind the scheduler's lock or tonight's save: on a
            # thread of its own, waited for URGENT_WAIT_S here (the
            # conductor's own lock may be busy), and the halt stays open
            # until it has been taken (F4, _stop_press). The scheduler's
            # own Stop, below, finds it under way (a re-blank only).
            out["_cond_done"] = self._conductor_stop_now(who, screen)
            # 4. What an Abort clears: screen holds, the purge, the
            # fireball and the cleaning (at once, not when their watchers
            # next see the flame link's zero), the laser tests.
            try:
                self.cancel_holds(f"{who or 'someone'} {how} {what} on the "
                                  f"{screen}")
            except Exception:                    # noqa: BLE001
                pass
            for obj, meth, args in (
                    (getattr(m, "purge", None), "clear",
                     (f"Stop held by {who or screen or 'someone'}" if hold
                      else f"Show control turned off by "
                           f"{who or screen or 'someone'}",)),
                    (m, "stop_hooks", (who, screen) if hold else
                     (who, screen, "Show control off")),
                    (getattr(m, "lasers", None), "all_off",
                     ("Stop held" if hold else "Show control turned off",))):
                fn = getattr(obj, meth, None)
                try:
                    if fn is not None:
                        fn(*args)
                except Exception:                # noqa: BLE001
                    pass
            # 5. Programming playback: Run is no longer turned off by a
            # Stop, so the playback is stopped here (Abort's playhead stop).
            self._halt_programming(out, who, screen)
            # 6. The scheduler: the show ended, and the schedule held.
            self._halt_schedule(out, who, screen, hold=hold)
        finally:
            if arm is not None:
                try:
                    arm.press_end()
                except Exception:                # noqa: BLE001
                    pass
        parts = [x["text"] for x in (out["flames"], out["lasers"],
                                     out["lasers_blank"]) if x is not None]
        if not hold:
            # Show control off: the halt's own line now, before show
            # control is turned off (a wedged audio device could keep that
            # from ever returning); _stop_press writes the outcome after.
            bad = ", ".join(out["failed"])
            self._journal(who, screen, "stop", "done" if not bad else "fault",
                          f"{label} pressed Show control off on the "
                          f"{screen}: "
                          + ("everything a Stop stops is stopped. "
                             if not bad else
                             "everything a Stop stops was asked to stop. ")
                          + " ".join(parts)
                          + (f" These did NOT work: {bad}." if bad else "")
                          + " Turning show control off next.",
                          fault=bool(bad))
            return out
        bad = ", ".join(out["failed"])
        self._journal(who, screen, "stop", "fault" if bad else "done",
                      f"{label} {how} Stop on the {screen}: a complete "
                      f"halt. "
                      + " ".join(parts)
                      + (f" These did NOT work: {bad}." if bad else ""),
                      fault=bool(bad))
        return out

    def wait_stop_window(self, h, total_s):
        """After the halt, inside its halt_begin/halt_end (so Start now,
        Resume and Run stay refused): ONE deadline of `total_s` for
        everything (final review of #191, G2): the conductor taking the
        Stop, the scheduler's conductor calls made (a live show ended), and
        a threaded conductor's fade over. Past the deadline the press
        answers anyway; a Start now then still waits for the fade, or is
        refused while it runs (Service._stop_still_fading). Never raises."""
        end = time.monotonic() + total_s

        def left():
            return max(0.0, end - time.monotonic())
        done = h.get("_cond_done") if isinstance(h, dict) else None
        try:
            if done is not None:
                done.wait(left())
            svc = self.schedule
            if isinstance(h, dict) and h.get("show_ended") and \
                    svc is not None:
                svc.flush_conductor(left())
            cond = getattr(svc, "conductor", None)
            if (done is not None or (isinstance(h, dict) and
                                     h.get("show_ended"))) and \
                    cond is not None and getattr(cond, "threaded", False):
                cond.wait_idle(left())
        except Exception:                        # noqa: BLE001
            pass

    # How long the press waits for the conductor to take its Stop before
    # carrying on (the scheduler's urgent line uses the same 0.25 s).
    COND_STOP_WAIT_S = 0.25

    def _conductor_stop_now(self, who, screen):
        """Conductor.stop on a thread of its own, waited for at most
        COND_STOP_WAIT_S. Returns an Event set once it has answered (or
        None with no conductor). Never raises."""
        cond = getattr(self.schedule, "conductor", None)
        fn = getattr(cond, "stop", None)
        if fn is None:
            return None
        done = threading.Event()

        def go():
            try:
                fn(who or "", screen or "")
            except Exception:                    # noqa: BLE001
                pass
            finally:
                done.set()
        threading.Thread(target=go, daemon=True,
                         name="ltcplay-stop-conductor").start()
        done.wait(self.COND_STOP_WAIT_S)
        return done

    def _halt_programming(self, out, who, screen):
        """halt() step 5: Programming playback stopped, if it is on."""
        ph = self.playhead
        try:
            on = ph is not None and self.programming()[0] and ph.active()
        except Exception:                        # noqa: BLE001
            on = ph is not None
        if not on:
            return
        try:
            said = ph.abort_press(who, screen)
            ok = True
        except Exception as e:                   # noqa: BLE001
            ok, said = False, (f"Programming playback did NOT stop "
                               f"({type(e).__name__}: {e}). Press Stop "
                               f"the show audio, or turn show control off.")
        out["programming"] = {"ok": ok, "text": str(said or "")}
        if not ok:
            out["failed"].append("programming playback")

    # The scheduler states a Stop ends a show in, and holds in.
    HALT_LIVE = ("SHOW", "PAUSED")
    HALT_HOLDS = ("IDLE", "STANDBY")

    def _halt_schedule(self, out, who, screen, hold=True, because=""):
        """halt() step 6. A live show: STOP_SHOW (the show ends; the
        schedule is held while a show is still to come). Between shows:
        the schedule's Hold, said as the Stop. Already on Hold: nothing
        more. The night closing or over: nothing to hold. If the state
        moved under the press (a show started or ended as it landed), the
        step is asked once more of the state it moved to. hold False (Show
        control off): the scheduler is asked for no Hold at all. Only a
        scheduler without halt_schedule (the fallback below, a test's
        stand-in; the engine's scheduler always has it) still ends a live
        show on Hold there: operator_press("stop-show") has no way to ask
        for no Hold."""
        svc = self.schedule
        if svc is None:
            return
        one = getattr(svc, "halt_schedule", None)
        if one is not None and not hold:
            try:
                live = getattr(getattr(svc, "machine", None), "state",
                               None) in self.HALT_LIVE
            except Exception:                    # noqa: BLE001
                live = True
            try:
                r = one(who, screen, "", hold=False)
                ok, text = bool(r.get("ok")), str(r.get("text") or "")
                kind = r.get("kind")
            except Exception as e:               # noqa: BLE001
                ok, text = False, f"{type(e).__name__}: {e}"
                kind = "stop" if live else None
            if kind == "stop":
                out["show"] = {"ok": ok, "text": text}
                out["show_ended"] = ok
                if not ok:
                    out["failed"].append("show")
            elif kind == "held":
                # A Hold that stood before: kept, and said.
                out["hold"] = {"ok": ok, "text": text}
            elif not ok:
                out["failed"].append("schedule")
            return
        if one is not None:
            # The scheduler decides and applies it in one locked step with
            # no tick first (cold review of #191, A-F1): a show coming due
            # at the press is held, never started and then paused, and a
            # show already running is ended through the conductor's Stop.
            try:
                r = one(who, screen,
                        f"pressed Stop {because + ' ' if because else ''}"
                        f"on the {screen or 'screen'}, so the "
                        f"schedule is on Hold")
                ok, text = bool(r.get("ok")), str(r.get("text") or "")
                kind = r.get("kind")
            except Exception as e:               # noqa: BLE001
                ok, text, kind = False, f"{type(e).__name__}: {e}", "hold"
            if kind == "stop":
                out["show"] = {"ok": ok, "text": text}
                out["show_ended"] = ok
                if not ok:
                    out["failed"].append("show")
                elif r.get("state") == "HOLD":
                    out["hold"] = {"ok": True, "text": ""}
            elif kind in ("hold", "held", "carried"):
                # "carried": nothing to hold right now (the last show, the
                # night closing or over), but the Stop's Hold stands, and
                # the answer says so (round 3 of the cold review).
                out["hold"] = {"ok": ok, "text": text}
                if not ok:
                    out["failed"].append("hold")
            return
        for _attempt in (1, 2):
            state = getattr(getattr(svc, "machine", None), "state", None)
            if state in self.HALT_LIVE:
                try:
                    r = svc.operator_press("stop-show", who, screen,
                                           confirmed=True)
                    s_ok, s_text = bool(r.get("ok")), str(r.get("text")
                                                          or "")
                except Exception as e:           # noqa: BLE001
                    s_ok, s_text = False, f"{type(e).__name__}: {e}"
                now_state = getattr(getattr(svc, "machine", None), "state",
                                    None)
                if not s_ok and now_state not in self.HALT_LIVE:
                    if _attempt == 1 and now_state in self.HALT_HOLDS:
                        continue
                    # The show ended by itself while Stop was on its way
                    # (third review of #130, 8): nothing left to stop.
                    s_ok, s_text = True, ("The show had already ended, so "
                                          "there was no show to stop.")
                else:
                    out["show_ended"] = s_ok
                out["show"] = {"ok": s_ok, "text": s_text}
                if not s_ok:
                    out["failed"].append("show")
                if now_state == "HOLD":
                    out["hold"] = {"ok": True, "text": ""}
                return
            if state in self.HALT_HOLDS and not hold:
                return                    # Show control off: no Hold
            if state in self.HALT_HOLDS:
                try:
                    r = svc.operator_press(
                        "stop-hold", who, screen, confirmed=True,
                        detail=f"pressed Stop on the {screen or 'screen'}, "
                               f"so the schedule is on Hold")
                    h_ok, h_text = bool(r.get("ok")), str(r.get("text")
                                                          or "")
                except Exception as e:           # noqa: BLE001
                    h_ok, h_text = False, f"{type(e).__name__}: {e}"
                now_state = getattr(getattr(svc, "machine", None), "state",
                                    None)
                if not h_ok and now_state in self.HALT_LIVE and \
                        _attempt == 1:
                    continue              # a show started as Stop landed
                if not h_ok and now_state in ("HOLD", "PAUSED", "CLOSING",
                                              "OFF"):
                    h_ok = True           # nothing left to hold
                out["hold"] = {"ok": h_ok, "text": h_text}
                if not h_ok:
                    out["failed"].append("hold")
                return
            if state == "HOLD":
                out["hold"] = {"ok": True, "text": "The schedule was "
                               "already on Hold; it stays on Hold until "
                               "Resume."}
            return

    def disarm_all_because(self, why):
        """Every flame group disarmed by the engine itself, with why
        (fire_ice.ShowRunner: a show that runs with its flames left off,
        Jeff 2026-12-08: a lamp must not read armed for something that
        cannot play). The Rack screen's Disarm all flame groups, pressed
        by LTC Player: a plain disarm through the Stream Deck, or the
        forced one when that cannot be trusted to land."""
        self._journal("LTC Player", "engine", "disarm all", "engine",
                      f"LTC Player disarms every flame group: {why}.",
                      fault=True)
        return self.disarm_all("LTC Player", "engine")

    def disarm_all(self, who, screen):
        """Disarm all flame groups: a PLAIN disarm (Jeff, 2026-10-23), the
        same thing a group's own Disarm is, for every group at once: handed
        to the Stream Deck process, which owns the arm link, as an instant
        tap of each group's key (wanted false). flamesafe disarms on the
        next arm frame, and a group is armed again by an ordinary hold:
        no Abort latch and no forced arm cycle (only the show's Abort and
        a fault force one, CONTRACT.md "Disarm every group").

        Safety first, always: never gated by a role, a sign-in, Arrange,
        screen arming or a lockout, never waits on a fresh page or a show,
        and never touches the lasers. When the plain disarm cannot be
        trusted to land, the flame link's disarm_all goes instead (the
        Abort's disarm, which forces a fresh arm cycle) and the page says
        so:
          - the Stream Deck program has not read this engine within
            PLAIN_DECK_FRESH_S, or flamesafe names no groups: at once;
          - flamesafe has not reported every group that was armed or
            wanted at the press as off and not wanted within
            PLAIN_CONFIRM_S: then, journaled as a fault, with an alert."""
        label = who or "An unnamed operator"
        names, watch = self._plain_disarm_groups()
        seen = self._deck_seen
        deck_fresh = (seen is not None and
                      self.clock() - seen <= PLAIN_DECK_FRESH_S)
        if not names or not deck_fresh:
            why = ("flamesafe names no flame groups to this engine"
                   if not names else
                   "the Stream Deck program is not reading this engine, "
                   "and it is what carries a plain disarm")
            return self._disarm_all_forced(who, screen, why)
        self._drop_holds_all()
        with self._arm_lock:
            for i, gname in enumerate(names):
                self._disarm_ids += 1
                self._disarms.append({"id": self._disarm_ids, "group": i,
                                      "name": gname, "who": who,
                                      "device": screen, "all": True})
            self._plain_gen += 1
            gen = self._plain_gen
        text = (f"{label} pressed Disarm all flame groups on the {screen}. "
                f"Every group was sent a plain disarm through the Stream "
                f"Deck, which owns the arm link; flamesafe's lamps show each "
                f"one off. A plain disarm needs no reset: hold a group's Arm "
                f"to arm it again.")
        self._journal(who, screen, "disarm all", "sent", text)
        try:
            self._later(PLAIN_CONFIRM_S,
                        lambda: self.confirm_plain_disarm(gen, who, screen,
                                                          watch))
        except Exception:                        # noqa: BLE001
            # No way to check it later: the forced disarm now, never a
            # disarm left unconfirmed.
            self.confirm_plain_disarm(gen, who, screen, None)
        return 200, {"ok": True, "plain": True, "text": text}

    def _plain_disarm_groups(self):
        """(group names flamesafe reports, the indices to confirm off):
        every group armed or wanted in a fresh status, or every group
        when the status is stale. Never raises."""
        fs = self.flame_status
        try:
            v = fs.view() if fs is not None else None
        except Exception:                        # noqa: BLE001
            v = None
        if not v:
            return [], set()
        groups = v.get("groups") or []
        names = [str(g.get("name", "")) for g in groups]
        if v.get("stale"):
            return names, set(range(len(names)))
        return names, {i for i, g in enumerate(groups)
                       if g.get("armed") != "disarmed" or g.get("wanted")}

    def _drop_holds_all(self):
        with self._arm_lock:
            self._holds.clear()
            self._arm_cut["all"] = (self.clock(), self.wall())

    @staticmethod
    def _timer(seconds, fn):
        t = threading.Timer(seconds, fn)
        t.daemon = True
        t.start()

    def confirm_plain_disarm(self, gen, who, screen, watch):
        """PLAIN_CONFIRM_S after a plain Disarm all flame groups: every
        group in `watch` must read off and not wanted in a fresh flamesafe
        status, else the flame link's disarm_all goes now (the forced
        disarm, a fresh arm cycle), journaled as a fault with an alert.
        `watch` None: forced at once. A newer Disarm all supersedes this
        one. Never raises."""
        with self._arm_lock:
            if gen != self._plain_gen:
                return None
        left = None
        if watch is not None:
            try:
                v = self.flame_status.view()
                if not v.get("stale"):
                    gs = v.get("groups") or []
                    left = [gs[i]["name"] for i in sorted(watch)
                            if i < len(gs) and
                            (gs[i].get("armed") != "disarmed" or
                             gs[i].get("wanted"))]
            except Exception:                    # noqa: BLE001
                left = None
        if left == []:
            self._journal(who or "system", screen or "engine", "disarm all",
                          "confirmed", "Disarm all flame groups: flamesafe "
                          "reports every group off.")
            return True
        why = (f"flamesafe still reported {', '.join(left)} on "
               f"{PLAIN_CONFIRM_S:g} s after the plain disarm" if left else
               f"flamesafe did not confirm every group off within "
               f"{PLAIN_CONFIRM_S:g} s of the plain disarm")
        code, out = self._disarm_all_forced(who, screen, why)
        if out.get("ok"):
            text = (f"Disarm all flame groups was not confirmed: {why}. "
                    f"Every group was sent the disarm Stop uses, so each "
                    f"needs Arm again (let go, then hold) before it can "
                    f"fire. {out.get('text') or ''}")
        else:
            # Review of PR #97, P2-4: never say off when it may not be.
            text = (f"Disarm all flame groups COULD NOT be confirmed: {why}, "
                    f"and the Stop's disarm did not go out either "
                    f"({out.get('error') or out.get('text') or 'no answer'})."
                    f" A group may still be armed: press Stop, or disarm "
                    f"at the Stream Deck.")
        try:
            self.alerts.raise_("flames", text=text)
        except Exception:                        # noqa: BLE001
            self._journal(who or "system", screen or "engine",
                          "disarm all", "fault", text, fault=True)
        return False

    def _disarm_all_forced(self, who, screen, why):
        """The flame link's disarm_all (the Abort's disarm, which forces a
        fresh arm cycle), for when a plain disarm cannot be trusted."""
        fn = self._disarm_fn()
        label = who or "An unnamed operator"
        if fn is None:
            text = (f"{label} pressed Disarm all flame groups on the "
                    f"{screen}, but {why}, and no flame link is connected "
                    f"in this engine, so nothing could be sent. Disarm from "
                    f"the Stream Deck.")
            self._journal(who, screen, "disarm all", "fault", text,
                          fault=True)
            return 409, {"ok": False, "error": text}
        try:
            r = fn(f"{label} pressed Disarm all flame groups on the "
                   f"{screen} ({why}: disarmed the Stop way)")
            ok = bool(getattr(r, "ok", False))
            said = str(getattr(r, "sentence", "") or "")
        except Exception as e:
            ok, said = False, f"{type(e).__name__}: {e}"
        text = (f"{label} pressed Disarm all flame groups on the {screen}. "
                f"A plain disarm could not go ({why}), so every group was "
                f"disarmed the way Stop does it: each needs Arm again (let "
                f"go, then hold) before it can fire. {said}").strip()
        self._journal(who, screen, "disarm all", "done" if ok else "fault",
                      text, fault=not ok)
        return (200 if ok else 409), {"ok": ok, "plain": False,
                                      "text": text}

    # -- status ------------------------------------------------------------
    DECK_QUIET_S = 2.0

    def cues_fault(self):
        """The flame cues' CUES FAULT for the screens: the refusal now in
        force, else a render older than the layout found at show load
        (FlameCues.faults_now). "" when none. Never raises."""
        c = self.flame_cues
        try:
            now = getattr(c, "faults_now", None)
            return str((now() if now is not None
                        else getattr(c, "fault", "")) or "")
        except Exception:                        # noqa: BLE001
            return ""

    def aim_view(self, fl):
        """The aim slots (2026-10-28), display only: each group of `fl` (a
        FlameStatus view) with aim slots on either side gets "aim": its
        slots, flamesafe's list (None from an older flamesafe), this
        engine's (None without a flame link), "loaded" (both the same and
        not empty), and the values asked for and sent on those slots in
        flamesafe's last fresh frame (None while stale). Returns the whole
        picture, and raises an "aim" alert (display only: alerts.
        DISPLAY_ONLY) while the two lists differ (cleared once they
        agree). Nothing here is sent anywhere, and it
        never touches Stop, Hold, Abort or a disarm. Never raises."""
        try:
            return self._aim_view(fl or {})
        except Exception:                        # noqa: BLE001
            return {"ltcplay": None, "flamesafe": None, "path": "",
                    "agree": None}

    def _aim_view(self, fl):
        src = self.flame_aim
        mine = (None if src is None
                else sorted(int(x) for x in (src[0] or ())))
        path = "" if src is None else str(src[1] or "")
        groups = fl.get("groups") or []
        live = bool(fl.get("connected") and not fl.get("stale"))
        theirs = None
        if live and groups and all(isinstance(g.get("aim_slots"), list)
                                   for g in groups):
            theirs = sorted({int(a) for g in groups for a in g["aim_slots"]})
        for g in groups:
            fire = g.get("fire_slots") or []
            fs = g.get("aim_slots")
            fs = sorted(fs) if isinstance(fs, list) else None
            lt = None if mine is None else [x for x in mine if x in fire]
            slots = sorted(set(fs or ()) | set(lt or ()))
            if not slots:
                continue

            def at(vals):
                if not live or not isinstance(vals, list) or \
                        len(vals) != len(fire):
                    return None
                return [vals[fire.index(x)] for x in slots]
            g["aim"] = {"slots": slots, "flamesafe": fs, "ltcplay": lt,
                        "loaded": bool(fs) and fs == lt,
                        "asked": at(g.get("commanded_fire")),
                        "sent": at(g.get("sent_fire"))}
        agree = None if theirs is None or mine is None else theirs == mine
        self._aim_alert(agree, mine, theirs, path)
        return {"ltcplay": mine, "flamesafe": theirs, "path": path,
                "agree": agree}

    @staticmethod
    def aim_mismatch_text(mine, theirs, path):
        """The alert's sentence while the lists differ: what each has, the
        file this engine read, and what to do."""
        def words(v):
            return ", ".join(str(x) for x in v) if v else "none"
        # A headline, bullets and the lists behind More (Jeff,
        # 2026-11-11: less prose); the rack screen's Details shows the
        # lines (opText), every other reader one line.
        return (f"Wave flamer aim lists differ.\n"
                f"- Do: Tell Jeff.\n"
                f"- Why: A wave flamer may stay at 0.\n"
                f"- Stop, Hold and Disarm all still work.\n"
                f"\n"
                f"More: Aim slots do not match: flamesafe has "
                f"{words(theirs)} and LTC Player has {words(mine)} (LTC "
                f"Player read {path or 'flamesafe config'} when it "
                f"started). Until they match a wave flamer's angle can stay "
                f"at 0, its end stop. Put the aim list in the flamesafe.json "
                f"flamesafe uses, check that LTC Player reads that same "
                f"file, then quit LTC Player and start it again so both "
                f"read it afresh.")

    def _aim_alert(self, agree, mine, theirs, path):
        """Raise once per new mismatch sentence; clear the one raised here
        once the lists agree. Not known (no fresh frame, an older
        flamesafe, no flame link): nothing changes."""
        if agree is None:
            return
        with self._aim_lock:
            if agree:
                aid, self._aim_alert_id = self._aim_alert_id, None
                was, self._aim_said = self._aim_said, None
                if was is None:
                    return
                self._journal("system", "engine", "aim slots", "match",
                              f"Aim slots match again: flamesafe and LTC "
                              f"Player both have "
                              f"{', '.join(str(x) for x in mine) or 'none'}.")
                # Only this alert's own id: the "aim" kind is raised
                # nowhere else.
                if aid is not None and any(
                        a.id == aid for a in self.alerts.open()):
                    self.alerts.clear(id=aid, action="Confirm",
                                      who="LTC Player", screen="engine")
                return
            text = self.aim_mismatch_text(mine, theirs, path)
            if text == self._aim_said:
                return
            self._aim_said = text
            try:
                a = self.alerts.raise_("aim", text)
                self._aim_alert_id = getattr(a, "id", None)
            except Exception:                    # noqa: BLE001
                self._journal("system", "engine", "aim slots", "differ",
                              text, fault=True)

    def render_fault_alert(self, text):
        """FlameCues.on_render_fault (web.serve): a render older than the
        layout, found at show load, is a flames alert on every screen and
        a booth note, not a journal line nobody reads (soak 2026-10-21).
        FlameCues calls this once for each new sentence."""
        try:
            self.alerts.raise_("flames", text)
        except Exception:                        # noqa: BLE001
            pass

    def show_folder_problem(self):
        """show_folder_mismatch for this engine and showpc.json (read at
        most every 10 s; off the show PC there is none). Journaled once
        for each new sentence. Never raises."""
        try:
            doc = self._settings_json(SHOWPC_FILE, "showpc", 10.0)
            text = show_folder_mismatch(self._show_folder(),
                                        doc.get("show_folder"))
        except Exception:                        # noqa: BLE001
            text = ""
        if text and text != getattr(self, "_folder_said", ""):
            self._journal("system", "engine", "show folder", "mismatch",
                          text, fault=True)
        self._folder_said = text
        return text

    def _time_service(self):
        now = self.clock()
        got = getattr(self, "_w32time", None)
        if got is not None and now - got[1] < TIME_SERVICE_READ_S:
            return got[0]
        st = windows_time_service(getattr(self, "_sc_run", None),
                                  getattr(self, "_sc_windows", None))
        self._w32time = (st, now)
        return st

    def engine_checks(self):
        """The Morning page's engine checks, worked out at most every
        CHECKS_READ_S: [{"id", "level" ("ok", "warn", "bad", "unknown"),
        "title", "text"}]. Display only. Never raises."""
        now = self.clock()
        got = getattr(self, "_checks", None)
        if got is not None and now - got[1] < CHECKS_READ_S:
            return got[0]
        out = []
        if hasattr(self.flame_cues, "faults_now"):
            try:
                from . import fire_ice as fi
                faults = fi.show_folder_render_faults(self._show_folder())
                running = self.cues_fault()
                if running and running not in faults:
                    faults.insert(0, running)
            except Exception as e:               # noqa: BLE001
                faults = [f"The renders could not be checked: "
                          f"{type(e).__name__}: {e}"]
            out.append({"id": "renders", "title": "Flame cue renders",
                        "level": "bad" if faults else "ok",
                        # One block per show file, each with its own
                        # headline (Jeff, 2026-11-11: less prose).
                        "text": "\n\n".join(faults) if faults else
                        "Every show file's renders are newer than its "
                        "xlights_networks.xml, so their flame cues can "
                        "play."})
        try:
            cc = getattr(self.schedule, "clock_check", None) or {}
            level, text = judge_pc_clock(cc.get("offset_s"),
                                         self._time_service())
        except Exception as e:                   # noqa: BLE001
            level, text = "unknown", f"The clock check failed: {e}"
        out.append({"id": "clock", "title": "This PC's clock",
                    "level": level, "text": text})
        out.append(self._artnet_check())
        folder = self._show_folder()
        problem = self.show_folder_problem()
        out.append({"id": "show_folder", "title": "Show folder served",
                    "level": "bad" if problem else "ok",
                    "text": problem or f"This engine serves {folder}."})
        self._checks = (out, now)
        return out

    def artnet_faults(self):
        """artnodes.folder_faults for the show folder, worked out at most
        every CHECKS_READ_S: ([(level, sentence)], show files looked at).
        Never raises."""
        now = self.clock()
        active = self._active_show_files()
        got = getattr(self, "_artnet", None)
        # A newly loaded show is judged at once (review of PR #97, P2-1),
        # not on the next CHECKS_READ_S.
        if got is not None and now - got[1] < CHECKS_READ_S and \
                got[2] == active:
            return got[0]
        try:
            from . import artnodes
            adapters = getattr(self, "_artnet_adapters",
                               artnodes.adapter_addresses)
            res = artnodes.folder_faults(
                self._show_folder(), adapters(),
                getattr(self, "_artnet_probe", artnodes.bind_probe),
                getattr(self, "_artnet_windows", None), active=active)
        except Exception as e:                   # noqa: BLE001
            res = ([("warn", f"The Art-Net receivers could not be checked: "
                             f"{type(e).__name__}: {e}")], 0)
        self._artnet = (res, now, active)
        return res

    # Written by the first build of #97 at every Run; no longer read: a
    # show last Run is not the selection (second review of #97, P2-a).
    LAST_SHOW_FILE = "ltcplay_last_show.json"

    SELECTED_SHOW_FILE = "ltcplay_selected_show.json"
    SELECTED_READ_S = 2.0

    def _active_show_files(self):
        """The show file in use, for the Art-Net receiver check (Jeff,
        2026-10-23: an unused soak_show.json was a live fault), as a set of
        one name: the one loaded now, else the one last Run in this
        engine, else the one the Programming screen's show picker has
        selected (SELECTED_SHOW_FILE in the settings folder: written by the
        picker and by every Run, so it is the show Run will run), while
        that file is still in the show folder. None when no show is loaded
        or selected: then every show file is checked as a fault, each
        named (second review of PR #97, P2-a: a show last Run is not
        assumed to be tonight's unless the picker says so). The selection
        file is read at most every SELECTED_READ_S (P3-4). Never
        raises."""
        name = None
        try:
            s = getattr(self.control, "session", None)
            p = getattr(s, "timeline_path", None) or getattr(s, "path",
                                                             None)
            name = os.path.basename(str(p)) if p else None
            if not name:
                last = getattr(self.control, "last_timeline", None)
                name = os.path.basename(str(last)) if last else None
        except Exception:                        # noqa: BLE001
            name = None
        if name:
            if name != self._selected_show():
                self._save_selected_show(name)
            return {name}
        sel = self._selected_show()
        return {sel} if sel else None

    def _show_file_has_house_lights(self):
        """True when the show file in use (_active_show_files: the one
        running, else the last Run, else the picker's) has a house_lights
        block that loads. Read again only when the file changes. Never
        raises."""
        try:
            names = self._active_show_files()
            if not names or len(names) != 1:
                return False
            path = os.path.join(self._show_folder(), next(iter(names)))
            mtime = os.path.getmtime(path)
            got = getattr(self, "_house_file_cache", None)
            if got is not None and got[0] == (path, mtime):
                return got[1]
            from .houselights import HouseConfig
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
            yes = False
            if isinstance(doc, dict) and "house_lights" in doc:
                HouseConfig.parse(doc["house_lights"])
                yes = True
        except Exception:                        # noqa: BLE001
            return False
        self._house_file_cache = ((path, mtime), yes)
        return yes

    def _selected_show(self):
        """The picker's selection (or the last Run), if that show file is
        still in the show folder, else None. Cached SELECTED_READ_S."""
        now = self.clock()
        pend = getattr(self, "_sel_pending", None)
        if pend:
            return pend        # chosen, its write still on its way
        got = getattr(self, "_sel_cache", None)
        if got is not None and now - got[1] < self.SELECTED_READ_S:
            return got[0]
        sel = None
        try:
            with open(os.path.join(self.folder, self.SELECTED_SHOW_FILE),
                      encoding="utf-8") as fh:
                was = os.path.basename(str(json.load(fh).get("show") or ""))
            if was and os.path.isfile(os.path.join(self._show_folder(),
                                                   was)):
                sel = was
        except (OSError, ValueError, AttributeError):
            sel = None
        self._sel_cache = (sel, now)
        return sel

    def _save_selected_show(self, name):
        """`name` is the show in use from now on: known at once, and
        written to SELECTED_SHOW_FILE on a thread of its own, so a stalled
        disk never holds up the request that chose it (Run's reply, a
        status poll, the picker; review of #102, P2-c). Never raises."""
        self._sel_cache = (name, self.clock())
        self._sel_pending = name
        self._sel_idle.clear()
        try:
            threading.Thread(target=self._selection_writer, daemon=True,
                             name="ltcplay-show-select").start()
        except RuntimeError:
            self._selection_writer()

    def _selection_writer(self):
        with self._sel_lock:
            name = self._sel_pending
            if name is not None:
                self._write_selection_file(name)
            if self._sel_pending == name:
                self._sel_pending = None
                self._sel_idle.set()

    def _write_selection_file(self, name):
        """One whole file or none: a temp file beside it, then one
        os.replace. Never raises."""
        path = os.path.join(self.folder, self.SELECTED_SHOW_FILE)
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"show": name}, fh)
            os.replace(tmp, path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def selection_written(self, timeout=5.0):
        """True once no selection write is waiting (tests)."""
        return self._sel_idle.wait(timeout)

    def select_show(self, body):
        """POST show-select {"file"}: the Programming screen's show picker
        changed (the show machine only). Display and checks only: nothing
        runs until Run."""
        f = os.path.basename(str((body or {}).get("file") or ""))
        try:
            names = [t.get("file") for t in self.control.timelines()]
        except Exception:                        # noqa: BLE001
            names = []
        if not f or f not in names:
            return 400, {"error": "That is not a show file in the show "
                                  "folder. Nothing was changed."}
        self._save_selected_show(f)
        self._artnet = None
        self._checks = None
        return 200, {"ok": True, "selected": f}

    def _artnet_check(self):
        """The Morning page's Art-Net receivers card."""
        faults, seen = self.artnet_faults()
        if self._artnet_unchosen(seen) and \
                any(lv != "note" for lv, _t in faults):
            # No show in use and more than one show file (2026-10-24):
            # what was found is said, amber, and is not a fault.
            return {"id": "artnet", "title": "Art-Net timecode receivers",
                    "level": "warn",
                    "text": self.AMBIGUOUS + " ".join(t for _lv, t in faults)}
        notes = [t for lv, t in faults if lv == "note"]
        faults = [(lv, t) for lv, t in faults if lv != "note"]
        levels = {lv for lv, _t in faults}
        level = "bad" if "bad" in levels else \
            "warn" if levels else "ok"
        if faults:
            text = " ".join(t for _lv, t in faults)
        elif notes:
            text = ("No Art-Net timecode receiver fault in the show in "
                    "use.")
        elif seen:
            text = ("Every Art-Net timecode receiver in the show files has "
                    "its own address, and each one is on this PC.")
        else:
            text = ("No show file in the folder names Art-Net timecode "
                    "receivers (clock.artnet.nodes).")
        if notes:
            text += " Other show files, not checked as faults: " + \
                " ".join(notes)
        return {"id": "artnet", "title": "Art-Net timecode receivers",
                "level": level, "text": text}

    AMBIGUOUS = ("No show is loaded, turned on or picked yet, so no show "
                 "file is judged as a fault: what the check found in them is "
                 "a note. Pick the show on the Show file card (or turn show "
                 "control on with it) and that one is checked. ")

    def _artnet_unchosen(self, seen):
        """True when the last check judged no show file in use (none
        loaded, Run or picked) and there is more than one show file. Then
        nothing found is a FAULT or an alert (Jeff, 2026-10-24: after a
        restart an unused soak_show.json was a red FAULT on the rack
        screen): it is one collapsed note on the rack screen
        (artnet_note) and an amber line on the Morning card. The show
        actually being run is loaded, so it is always judged as a fault;
        so is the only show file in the folder."""
        got = getattr(self, "_artnet", None)
        active = got[2] if got is not None else None
        return active is None and seen > 1

    def artnet_note(self):
        """The rack screen's one collapsed note while no show is in use
        (_artnet_unchosen): AMBIGUOUS and what was found, or "". Never
        raises."""
        try:
            faults, seen = self.artnet_faults()
            found = [t for lv, t in faults if lv in ("bad", "warn")]
            if found and self._artnet_unchosen(seen):
                return "Art-Net receivers, a note: " + self.AMBIGUOUS + \
                    " ".join(found)
        except Exception:                        # noqa: BLE001
            pass
        return ""

    def note_run(self, path):
        """Run started `path` (web.py's /api/start, once the show is open):
        it is the show in use from now on, written to SELECTED_SHOW_FILE
        at once, so a restart judges it even if no status was asked for
        between the Run and the restart (2026-10-24). Never raises."""
        try:
            name = os.path.basename(str(path or ""))
            if name:
                self._save_selected_show(name)
                self._artnet = None
        except Exception:                        # noqa: BLE001
            pass

    def artnet_alert(self):
        """A timecode alert on every screen (the rack screen's strip, the
        booth note) for the Art-Net receiver faults ("bad" only: two
        receivers on one address, or a node address not on this PC), once
        for each new sentence. Warnings stay on the Morning card. Never
        raises; never blocks a show."""
        try:
            faults, seen = self.artnet_faults()
            text = " ".join(t for lv, t in faults if lv == "bad")
            if self._artnet_unchosen(seen):
                text = ""         # a note on the rack screen, not an alert
            if text and text != getattr(self, "_artnet_said", ""):
                self.alerts.raise_("timecode", text)
            self._artnet_said = text
        except Exception:                        # noqa: BLE001
            pass

    def beyond_link(self):
        """beyondwatch.BeyondWatch.state() while a BEYOND watch runs in
        this engine (Fire & Ice with BEYOND configured), else None.
        Display only; never raises."""
        w = self.beyond_watch
        if w is None:
            return None
        try:
            return w.state()
        except Exception as e:                   # noqa: BLE001
            return {"link": "unknown", "age_s": None,
                    "why": f"the BEYOND watch failed: {type(e).__name__}"}

    def madmapper_link(self, playing=False):
        """madmapperwatch.MadMapperWatch.state() while a MadMapper watch
        runs in this engine (Fire & Ice with MadMapper configured), with
        "heartbeat" and "heartbeat_why" added when the show file has a
        heartbeat block (madmapperwatch.heartbeat_view), else None.
        `playing`: a show's video should be moving. Display only; never
        raises."""
        w = self.madmapper_watch
        if w is None:
            return None
        try:
            st = dict(w.state())
        except Exception as e:                   # noqa: BLE001
            st = {"link": "unknown", "age_s": None,
                  "why": f"the MadMapper watch failed: {type(e).__name__}"}
        from . import madmapperwatch as mmw
        hb = mmw.heartbeat_view(self.madmapper_heartbeat,
                                self.madmapper_heartbeat_cfg, playing,
                                getattr(self.control, "session", None))
        if hb is not None:
            st["heartbeat"] = hb["heartbeat"]
            st["heartbeat_why"] = hb["why"]
            # What MadMapper's heartbeat track must end at, and what it
            # ends at now once measured (Jeff, 2026-10-28, item 14).
            st["heartbeat_track"] = hb.get("track")
            st["heartbeat_track_wrong"] = hb.get("track_wrong") or False
        return st

    @staticmethod
    def _video_moving(cs, snap):
        """A show is playing and the conductor's look is PLAYING: only then
        is MadMapper's heartbeat expected (silence on Hold, between shows
        and at intermission is normal: madmapper.py, bench B3)."""
        return bool((cs or {}).get("running")) and \
            (snap or {}).get("look") == "PLAYING"

    def madmapper_link_changed(self, link, why):
        """The MadMapper watch's word changed (its own thread): journaled,
        and a lost link is an alert on every screen, once per loss, only
        when MadMapper was seen running and then was not, exactly as
        BEYOND's (beyond_link_changed). Not running from the start is the
        lamp and a journal line, no alert."""
        if link == "up":
            self._madmapper_was_up = True
        if link == "lost" and not getattr(self, "_madmapper_was_up", False):
            self._journal("system", "engine", "video", "link lost",
                          f"MadMapper: {why}. The Video lamp reads "
                          f"MadMapper NOT RUNNING until it is running.",
                          fault=True)
        elif link == "lost":
            self._madmapper_was_up = False
            text = (f"MadMapper was running and is not any more ({why}). "
                    f"Nothing sent to it lands, so the Video lamp reads "
                    f"MadMapper NOT RUNNING until it is back. Start "
                    f"MadMapper and its project again.")
            try:
                self.alerts.raise_("video", text)
            except Exception:                    # noqa: BLE001
                self._journal("system", "engine", "video", "link lost",
                              text, fault=True)
        elif link == "up" and \
                getattr(self, "_madmapper_said", None) == "lost":
            self._journal("system", "engine", "video", "link back",
                          "MadMapper is running again on this PC.")
        self._madmapper_said = link

    def _video_lamp(self, add, out, cond, snap, cs):
        """The Video lamp (Jeff, 2026-10-26): whether MadMapper is running,
        before any show plays, from the MadMapper watch; what was last sent
        to it once a command went through. A link check, never a picture
        check. Display only."""
        applied = (snap or {}).get("applied") or {}
        v = applied.get("video")
        mm = self.madmapper_link(self._video_moving(cs, snap))
        try:
            sent = int(getattr(cond, "_ver", {}).get("video") or 0) > 0
        except Exception:                        # noqa: BLE001
            sent = False
        last = "" if v is None or str(v) == "unknown" else str(v).lower()
        detail = f"Last sent to MadMapper: {last}. " if last else (
            "Nothing has been sent to MadMapper yet. " if not sent else
            "The last command to MadMapper is not confirmed yet. ")
        why = ""
        if cond is None or v is None:
            add("Video", "off", "none")
            return
        if mm is not None and mm["link"] == "lost":
            add("Video", "bad", "MadMapper NOT RUNNING")
        elif mm is not None and mm["link"] == "up":
            hb = mm.get("heartbeat")
            if hb == "silent":
                add("Video", "warn", "MadMapper running, no heartbeat")
            elif mm.get("heartbeat_track_wrong"):
                add("Video", "warn", f"MadMapper running, "
                    f"{mm['heartbeat_track_wrong']}")
            elif not last and sent:
                add("Video", "warn",
                    "MadMapper running, last command not confirmed")
            else:
                word = "MadMapper running"
                if hb == "ok":
                    word += ", heartbeat OK"
                if last:
                    word += f", {last}"
                add("Video", "ok", word)
            if mm.get("heartbeat_why"):
                why = mm["heartbeat_why"][0].upper() + \
                    mm["heartbeat_why"][1:] + ". "
            if mm.get("heartbeat_track"):
                why += mm["heartbeat_track"][0].upper() + \
                    mm["heartbeat_track"][1:] + ". "
        elif last:
            add("Video", "ok", last)
        elif sent:
            add("Video", "warn", "last command not confirmed")
        else:
            add("Video", "off", "not sent yet")
        link_why = ""
        if mm is not None:
            w = str(mm.get("why") or "")
            link_why = (w[:1].upper() + w[1:] + ". ") if w else ""
        up = mm is not None and mm["link"] == "up"
        out[-1]["title"] = link_why + why + detail + (
            MADMAPPER_LAMP_TITLE if up else MADMAPPER_LINK_TITLE)

    def _lasers_ver(self, cond):
        """The conductor's lasers record count (it moves on every laser
        command it records), or None. Display only."""
        try:
            return getattr(cond, "_ver", {}).get("lasers")
        except Exception:                        # noqa: BLE001
            return None

    def _lit_since_loss(self, cond):
        """None when BEYOND has not been lost; False while the conductor
        has recorded no laser command since; True once it has."""
        at = getattr(self, "_beyond_lost_ver", None)
        if at is None:
            return None
        if at[0] == "pending":
            return False                # lost, and not back up yet
        now = self._lasers_ver(cond)
        if now is None or now == at[0]:
            return False
        self._beyond_lost_ver = None
        return True

    def beyond_link_changed(self, link, why):
        """The BEYOND watch's word changed (its own thread): journaled,
        and a lost link is an alert on every screen, once per loss: only
        when BEYOND was seen running and then was not (it exited or
        crashed). Not running from the start is the lamp and a journal
        line, no alert: BEYOND is often started after this engine."""
        if link == "up":
            self._beyond_was_up = True
            at = getattr(self, "_beyond_lost_ver", None)
            if at is not None and at[0] == "pending":
                # Counted from when BEYOND is back (second review of #97,
                # P2-b): a laser command sent while it was gone reached
                # nobody, so only one recorded after this counts.
                cond = getattr(self.schedule, "conductor", None)
                self._beyond_lost_ver = (self._lasers_ver(cond),)
        if link == "lost":
            self._beyond_lost_ver = ("pending",)
            self._beyond_gone_disarm()
        if link == "lost" and not getattr(self, "_beyond_was_up", False):
            self._journal("system", "engine", "lasers", "link lost",
                          f"BEYOND: {why}. The Lasers lamp reads LINK LOST "
                          f"until it is running.", fault=True)
        elif link == "lost":
            # Seen running since the last loss, whatever came between
            # (up, unknown, lost is a loss too: review of PR #97, P3).
            self._beyond_was_up = False
            from . import beyondwatch as _bw
            text = (f"BEYOND restarted. Every laser was disarmed. Arm "
                    f"them again."
                    if why == _bw.RESTARTED else
                    f"BEYOND was running and is not any more ({why}). "
                    f"Nothing sent to it lands, so the Lasers lamp reads "
                    f"LINK LOST until it is back. Start BEYOND and its show again; the lasers are "
                    f"not lit by this program meanwhile. Every laser was "
                    f"disarmed. Arm them again once BEYOND is back.")
            try:
                self.alerts.raise_("lasers", text)
            except Exception:                    # noqa: BLE001
                self._journal("system", "engine", "lasers", "link lost",
                              text, fault=True)
        elif link == "up" and getattr(self, "_beyond_said", None) == "lost":
            self._journal("system", "engine", "lasers", "link back",
                          "BEYOND is running again on this PC.")
        self._beyond_said = link

    def _beyond_gone_disarm(self):
        """BEYOND is not running, or was started again (show PC,
        2026-12-07: BEYOND was closed and reopened with every laser
        armed here; the new BEYOND had its laser output off and was never
        sent EnableLaserOutput, while the Laser arm lamp read ARMED for
        five minutes). Every laser is disarmed, as an engine start does,
        so the lamp is true and a person arms again, which sends
        EnableLaserOutput to the BEYOND now running. Never raises."""
        try:
            fn = getattr(self.morning, "lasers_disarm_now", None)
            if fn is not None:
                fn("BEYOND stopped or restarted. Arm the lasers again once "
                   "it is running", "LTC Player", "engine")
        except Exception:                        # noqa: BLE001
            pass

    def laser_fault(self):
        """beyondtc.NOT_SET_UP while the conductor's laser blanking has no
        OSC target, else "". Display only; never raises."""
        try:
            cond = getattr(self.schedule, "conductor", None)
            b = getattr(getattr(cond, "devices", None), "beyond", None)
            return str(getattr(b, "fault", "") or "")
        except Exception:
            return ""

    def show_control_on(self, cs):
        """True only while Run is in force. With a scheduler's Run gate
        (fire_ice wires one: show._session() is not None, the same gate
        that holds the scheduler back, Service._run_pressed), it is True
        only while a show file is running AND the gate says pressed; a
        show file that is only starting reads False, because the gate
        reads not pressed until the session runs. Only with no gate (no
        scheduler, or run_gate None) does a show file that is starting
        count as on, as one running does. The rack screen reads this one
        boolean to know whether Run is on, never the engine's sentences.
        Anything not known (no answer, a gate that raises or answers
        anything but True) is False: off, never on. Never raises."""
        try:
            if not (cs.get("running") or cs.get("starting")):
                return False
            gate = getattr(self.schedule, "run_gate", None) \
                if self.schedule is not None else None
            if gate is None:
                return True
            return gate() is True
        except Exception:                        # noqa: BLE001
            return False

    def disk_view(self):
        """{"state": "low" | "critical", "text"} while the supervisor says
        the disk is low (its disk-low.txt), else None. Never raises."""
        now = self.clock()
        cached, at = self._disk
        if at and now - at < DISK_READ_S:
            return cached
        view = None
        try:
            with open(self.disk_file, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            state = (lines[0].strip().lower() if lines else "")
            text = " ".join(l.strip() for l in lines[1:] if l.strip())
            if state in ("low", "critical") and text:
                view = {"state": state, "text": text}
        except OSError:
            view = None
        except Exception:                        # noqa: BLE001
            view = None
        self._disk = (view, now)
        return view

    # -- first run and setup (this machine only) -----------------------------
    def _settings_json(self, name, cache_key, every_s=PROGRAMS_READ_S):
        """A JSON object file in the settings folder, read at most every
        `every_s` seconds; {} when it is not there or not an object. Never
        raises."""
        now = self.clock()
        cache = getattr(self, "_json_cache", None)
        if cache is None:
            cache = self._json_cache = {}
        doc, at = cache.get(cache_key, ({}, 0.0))
        if at and now - at < every_s:
            return doc
        try:
            with open(os.path.join(settings_folder(), name),
                      encoding="utf-8-sig") as fh:
                doc = json.load(fh)
            if not isinstance(doc, dict):
                doc = {}
        except Exception:                        # noqa: BLE001
            doc = {}
        cache[cache_key] = (doc, now)
        return doc

    def programs_view(self):
        """The Windows supervisor's word on its three programs
        (programs.json: {"flamesafe": {"running": bool, "why": ""}, ...},
        written on every change), or {} off the show PC. Never raises."""
        return self._settings_json(PROGRAMS_FILE, "programs")

    def deck_view(self):
        """The Stream Deck program, as this engine sees it, in a sentence
        a person can act on: whether it has been heard (its deck-input
        reads), and if not, why not, from the supervisor's word when there
        is one (Jeff, 2026-10-17: "the Stream Deck never connected")."""
        seen = self._deck_seen
        if seen is not None:
            age = self.clock() - seen
            if age <= self.DECK_QUIET_S:
                usb = self._deck_usb_ms
                fails = self._deck_usb_fail
                if fails:
                    return {"heard": True, "age_s": round(age, 1),
                            "usb_worst_ms": usb, "usb_failed": fails,
                            "text": (f"The Stream Deck did not take {fails} "
                                     f"key image write(s) over USB in the "
                                     f"last minute, so a key may show an "
                                     f"older face until a resend goes "
                                     f"through. A press acts on the face the "
                                     f"deck last really showed. Arming, "
                                     f"disarming and Stop do not wait on "
                                     f"it.")}
                return {"heard": True, "age_s": round(age, 1),
                        "usb_worst_ms": usb,
                        "text": (f"The Stream Deck's keys are slow to "
                                 f"update: writing them over USB took "
                                 f"{usb / 1000.0:.1f} s in the last minute. "
                                 f"Arming, disarming and Stop do not wait "
                                 f"on it. A busy machine (a big file copy, "
                                 f"a USB hub) is the usual cause."
                                 if usb is not None and
                                 usb >= DECK_USB_SLOW_MS else "")}
            return {"heard": False, "age_s": round(age, 1),
                    "text": (f"The Stream Deck program was last heard "
                             f"{age:.0f} s ago; LTC Player starts it again "
                             f"within seconds if it stopped. Its log is "
                             f"deck.log in the settings folder.")}
        pr = (self.programs_view().get("deck") or {})
        why = str(pr.get("why") or "").strip()
        if why:
            text = (f"The Stream Deck program is not running: {why} So "
                    f"nothing has looked for the Stream Deck hardware yet.")
        elif pr.get("running"):
            text = ("The Stream Deck program is running but has not reached "
                    "this engine yet. If this stays, its log (deck.log in "
                    "the settings folder) says what it found.")
        else:
            text = ("The Stream Deck program has never reached this engine. "
                    "On the show PC, LTC Player starts it only when "
                    "flamesafe's config file exists (showpc.json, "
                    "flamesafe_config) and show_mode is fire_ice; its "
                    "supervisor.log says which. The Stream Deck hardware "
                    "itself is looked for by that program, not by this one.")
        return {"heard": False, "age_s": None, "text": text}

    def _show_folder(self):
        return str(getattr(self.control, "folder", "") or "")

    @staticmethod
    def _renders_in(folder):
        """How many .fseq renders are in `folder` (0 when it cannot be
        read): the same list Make a show file uses."""
        from . import timeline as timeline_mod
        return len(timeline_mod.fseq_names(folder))

    def _show_files(self):
        """The show files the Programming screen's Run picker would offer."""
        try:
            tls = self.control.timelines()
        except Exception:                        # noqa: BLE001
            return 0
        return len([t for t in tls if not t.get("error")])

    def _show_file_errors(self):
        """["file: why"] for the show files in the folder that do not load
        (at most 3), for the no-show-file line (review of #113, P2-b)."""
        try:
            tls = self.control.timelines()
        except Exception:                        # noqa: BLE001
            return []
        return [f"{t.get('file') or t.get('name')}: {t.get('error')}"
                for t in tls if t.get("error")][:3]

    def _schedule_path(self):
        """The scheduler's own file, or where one would go (the same name
        schedule_service.RULE_FILE has, spelled here so a GPL engine, which
        never loads the scheduler, does not load it for this)."""
        svc = self.schedule
        p = getattr(svc, "path", None)
        if p:
            return str(p)
        return os.path.join(settings_folder(), "ltcplay_schedule.json")

    def _show_live(self):
        return self._show_live_state() in self.LIVE_STATES

    def _show_live_state(self):
        try:
            return self.schedule.state_view().get("state")
        except Exception:                        # noqa: BLE001
            return None

    def setup_view(self):
        """What a fresh install has and lacks, for the getting-started card
        and the Programming screen: the show folder and its show files,
        the schedule file and whether the scheduler loaded it, flamesafe
        and the Stream Deck as this engine sees them, and which files the
        supervisor wrote as examples at first run. Display only."""
        folder = self._show_folder()
        files = self._show_files()
        svc = self.schedule
        sched_path = self._schedule_path()
        sched_ok = svc is not None and getattr(svc, "rule", None) is not None
        first = self._settings_json(FIRST_RUN_FILE, "first_run", 30.0)
        written = first.get("written") or {}
        try:
            fl = self.flame_status.view() if self.flame_status else None
        except Exception:                        # noqa: BLE001
            fl = None
        fs_connected = bool(fl and fl.get("connected") and not fl.get("stale"))
        return {"show_folder": folder,
                "show_folder_problem": self.show_folder_problem(),
                "show_folder_exists": bool(folder) and os.path.isdir(folder),
                "show_files": files,
                "show_file_errors": self._show_file_errors() if not files
                else [],
                # The renders a show file could be made from (Make a show
                # file), counted only while there is no show file.
                "show_folder_renders": self._renders_in(folder) if not files
                else None,
                "schedule_path": sched_path,
                "schedule_exists": os.path.isfile(sched_path),
                "schedule_ok": bool(sched_ok),
                "schedule_error": str(getattr(svc, "error", "") or ""),
                "schedule_attached": svc is not None,
                "example_schedule": bool(written.get("schedule")),
                "example_flamesafe": bool(written.get("flamesafe")),
                "flamesafe_config": os.environ.get(FLAMESAFE_ENV, ""),
                "flamesafe_connected": fs_connected,
                "deck_heard": self.deck_view()["heard"],
                "settings_folder": settings_folder(),
                "kiosk_closable": bool(appdata.WINDOWS),
                "ready": files > 0 and bool(sched_ok)}

    def schedule_file_view(self):
        """GET schedule-file: the file as it is (or the example's times to
        start from), its path, and the scheduler's word on it."""
        path = self._schedule_path()
        exists = os.path.isfile(path)
        doc, err = None, ""
        if exists:
            try:
                with open(path, encoding="utf-8-sig") as fh:
                    doc = json.load(fh)
                if not isinstance(doc, dict):
                    doc, err = None, "the file is not a schedule object"
            except (OSError, ValueError) as e:
                doc, err = None, str(e)
        if doc is None:
            doc = self.example_schedule()
        svc_err = str(getattr(self.schedule, "error", "") or "")
        return {"path": path, "exists": exists, "doc": doc,
                "error": err or svc_err}

    @staticmethod
    def example_schedule():
        """ltcplay_schedule.example.json's times, the starting point for a
        new file; a built-in copy if the example is not shipped."""
        here = os.path.dirname(os.path.abspath(__file__))
        try:
            with open(os.path.join(here, "ltcplay_schedule.example.json"),
                      encoding="utf-8-sig") as fh:
                doc = json.load(fh)
            if isinstance(doc, dict):
                return doc
        except (OSError, ValueError):
            pass
        return {"timezone": "America/Denver",
                "season": {"first_date": "2026-11-14",
                           "last_date": "2027-01-02"},
                "weekly": {"fri": {"first_start": "17:30",
                                   "interval_min": 20, "last_end": "22:00"},
                           "sat": {"first_start": "17:00",
                                   "interval_min": 20, "last_end": "22:00"}},
                "exceptions": {}, "show_len_s": 440, "guard_s": 120,
                "late_grace_s": 120}

    def save_schedule_file(self, body):
        """POST schedule-file {"doc": {...}}: checked by the scheduler's
        own parser first (every refusal is its sentence), written whole,
        then loaded by the running scheduler. Refused while a show is live:
        the night's list is not rebuilt under a running show."""
        doc = body.get("doc")
        if not isinstance(doc, dict):
            return 400, {"error": "Send the schedule as an object."}
        if self.schedule is None:
            # A GPL engine never loads the scheduler, not even to check a
            # file for it.
            return 409, {"error": "There is no scheduler in this engine, so "
                                  "there is no schedule to edit here."}
        # One save at a time, written, loaded and answered whole: two
        # screens saving at once never interleave (review of PR #180).
        with _SCHEDULE_SAVE_LOCK:
            return self._save_schedule_file(doc)

    def _save_schedule_file(self, doc):
        if self._show_live():
            return 409, {"error": "A show is live. Save the schedule between "
                                  "shows. Nothing was changed."}
        try:
            from . import schedule as sch
            rule = sch.parse_rule(doc)
        except Exception as e:                   # RuleError and kin
            problems = getattr(e, "problems", None)
            why = "; ".join(str(p) for p in problems) if problems else str(e)
            return 400, {"error": f"Not saved: {why}"}
        path = self._schedule_path()
        try:
            _write_json(path, doc)
        except OSError as e:
            return 500, {"error": f"Could not write {path}: {e}"}
        svc = self.schedule
        loaded = ""
        if svc is not None and hasattr(svc, "reload"):
            try:
                # Tonight's list is rebuilt at once, even on a night that
                # had closed, and the answer says what it now holds (Jeff,
                # Pico, 2026-10-29: "has loaded it" while nothing was
                # planned).
                svc.reload()
                err = str(getattr(svc, "error", "") or "")
                words = getattr(svc, "tonight_words", None)
                if err:
                    loaded = f" The scheduler could not load it: {err}"
                elif callable(words):
                    loaded = " " + str(words())
                else:
                    loaded = " The scheduler has loaded it."
            except Exception as e:               # noqa: BLE001
                loaded = f" The scheduler could not reload it: {e}"
        cw = self.config_watch
        if cw is not None and svc is not None and hasattr(svc, "reload"):
            # Read again just now: what is on disk is the engine's copy.
            cw.refresh(path)
        # Jeff, 2026-10-30: "Don't restrict the schedule in any way." What
        # used to refuse a save is said here, and the save stands.
        # rule_warnings never raises: a failure is itself a warning.
        warns = list(sch.rule_warnings(rule))
        warned = (" Warnings, saved anyway: " + " ".join(warns)) \
            if warns else ""
        # The answer as a headline, what tonight holds, each warning a
        # bullet, the path behind More (Jeff, 2026-11-11: less prose).
        answer = ("Schedule saved.\n" + loaded.strip() + "\n" +
                  ("Warnings, saved anyway:\n" +
                   "".join(f"- {w}\n" for w in warns) if warns else "") +
                  f"\nMore: saved to {path}.")
        self._journal("", "Rack screen", "schedule file", "saved",
                      f"The schedule file {path} was saved from the "
                      f"Programming screen.{loaded}{warned}")
        return 200, {"ok": True, "text": answer,
                     "doc": doc, "path": path, "warnings": warns}

    def open_folder(self, body):
        """POST open-folder {"which": "show" | "settings"}: the folder
        opened in the file manager of this machine."""
        which = str(body.get("which") or "")
        if which == "show":
            path = self._show_folder()
        elif which == "settings":
            path = settings_folder()
        else:
            return 400, {"error": "which has to be show or settings."}
        if not path or not os.path.isdir(path):
            return 404, {"error": f"{path or 'that folder'} does not exist "
                                  f"on this machine yet."}
        opener = getattr(self, "_opener", None) or _open_in_file_manager
        try:
            opener(path)
        except Exception as e:                   # noqa: BLE001
            return 500, {"error": f"Could not open {path}: {e}"}
        front = (" in Explorer and brought it to the front. If you do not "
                 "see it, it is on the taskbar." if os.name == "nt" else ".")
        return 200, {"ok": True, "text": f"Opened {path}{front}"}

    def set_show_folder(self, body):
        """POST show-folder {"path": ...}: the show PC's showpc.json
        show_folder, then a restart request the supervisor acts on (and
        refuses during a show). Off the show PC the folder is the engine's
        --folder, so this says how instead of pretending."""
        path = str(body.get("path") or "").strip().strip('"')
        if not path or not os.path.isabs(path):
            return 400, {"error": "Type the folder's full path, like "
                                  "C:\\Users\\show\\Documents\\LTC Shows."}
        if not os.path.isdir(path):
            return 400, {"error": f"{path} is not a folder on this machine. "
                                  f"Make it first, then try again."}
        if self._show_live():
            return 409, {"error": "A show is live. Change the show folder "
                                  "between shows. Nothing was changed."}
        showpc = os.path.join(settings_folder(), SHOWPC_FILE)
        if not os.path.isfile(showpc):
            return 409, {"error": f"On this machine the show folder is given "
                                  f"when ltcplay is started (its --folder), "
                                  f"not here. The engine is using "
                                  f"{self._show_folder()}."}
        try:
            with open(showpc, encoding="utf-8-sig") as fh:
                doc = json.load(fh)
            if not isinstance(doc, dict):
                raise ValueError("not a settings object")
            doc["show_folder"] = path
            _write_json(showpc, doc)
            with open(os.path.join(settings_folder(), RESTART_ENGINE_FILE),
                      "w", encoding="utf-8") as fh:
                fh.write(f"show folder {time.time():.3f}\n")
        except (OSError, ValueError) as e:
            return 500, {"error": f"Could not save the show folder: {e}"}
        self._journal("", "Rack screen", "show folder", "saved",
                      f"The show folder was set to {path} from the "
                      f"Programming screen; LTC Player restarts the engine "
                      f"to use it.")
        return 200, {"ok": True, "text": f"Saved. LTC Player restarts the "
                     f"show engine now to use {path} (it refuses while a "
                     f"show is running). This page reconnects by itself."}

    # One new show file at a time: a double press makes one file, not two.
    _new_show_lock = threading.Lock()

    def _new_show_refusal(self):
        """(code, sentence) when a show file may not be made now, else
        None: a scheduled show live, or a show file running or starting."""
        if self._show_live():
            return 409, ("A scheduled show is live. Make the show file "
                         "between shows. Nothing was written.")
        c = self.control
        sess = getattr(c, "session", None)
        if getattr(c, "_starting", False) or \
                (sess is not None and getattr(sess, "running", False)):
            return 409, ("A show file is running. Turn show control off "
                         "first (End rehearsal in a rehearsal), then make "
                         "the new show file. Nothing was written.")
        return None

    def new_show_file(self, body):
        """POST show-file-new: a starter show file for the renders in the
        folder this engine serves, laid out by the same timeline.starter()
        as `ltc init` (cli.make_show_file): one cue per .fseq, back to back
        from 01:00:00:00. Unlike `ltc init` it writes into the show folder,
        not beside the launcher, and starts from the renders' rate guess
        (cli.renders_rate) rather than a fixed 30 fps. Written as a NEW file where the Show file
        chooser lists show files, never over one, and chosen there.
        Refused while a show file is running or a scheduled show is live,
        asked again just before the write and before the choice. The
        renders are only read."""
        folder = self._show_folder()
        no = self._new_show_refusal()
        if no:
            return no[0], {"error": no[1]}
        if not folder:
            return 409, {"error": "This engine serves no show folder. "
                                  "Nothing was written."}
        from .cli import INIT_START, make_show_file

        class _Refused(Exception):
            pass

        def _still_may():
            got = self._new_show_refusal()
            if got:
                raise _Refused(got)
        if not self._new_show_lock.acquire(blocking=False):
            return 409, {"error": "A show file is being made already. "
                                  "Nothing more was written."}
        try:
            try:
                made = make_show_file(folder, folder,
                                      before_write=_still_may)
            except _Refused as e:
                code, why = e.args[0]
                return code, {"error": why}
            except ValueError as e:
                return 400, {"error": str(e)}
            except OSError as e:
                return 500, {"error": f"Could not write the show file in "
                                      f"{folder}: {e}. Nothing was "
                                      f"written."}
        finally:
            self._new_show_lock.release()
        name = made["file"]
        n = made["cues"]
        text = (f"Made {name} with {n} cue{'' if n == 1 else 's'}, one for "
                f"each render (.fseq) in {made['folder']}, back to back "
                f"from {INIT_START}. The renders were not changed. "
                f"{made['rate_note']} The \"Check the show file\" button "
                f"does not hear the timecode. Read the rate in the "
                f"timecode source's own settings; once a show file is "
                f"running, the Show file card on the Programming screen "
                f"says when the "
                f"timecode coming in runs at another rate than the show "
                f"file's.")
        if made["skipped"]:
            text += (f" Left out because they could not be read: "
                     f"{', '.join(made['skipped'][:5])}"
                     f"{', ...' if len(made['skipped']) > 5 else ''}.")
        if not made["map"]:
            text += (" There is no xlights_networks.xml in the folder yet, "
                     "so Check will say there is no controller map: export "
                     "it from xLights into this folder.")
        nxt = (f"Next: open {name} in the show folder with Notepad and set "
               f"each cue's \"tc\" to the timecode that render starts at "
               f"in your show (the order is alphabetical until you change "
               f"it), and \"fps\" to the timecode's rate. Then press "
               f"Check the show file, then Start rehearsal in Programming "
               f"mode. Nothing reaches the rig until show control is on.")
        late = self._new_show_refusal()
        if late:
            # Something started while the file was written: it is kept,
            # and not chosen under a running or live show.
            text += (f" It was not chosen in the Show file chooser: "
                     f"{late[1].split('. ')[0]}.")
        else:
            self._save_selected_show(name)
            self._artnet = None
            self._checks = None
        self._journal("", "Rack screen", "show file", "made",
                      f"{name} was made from the renders in "
                      f"{made['folder']} ({n} cues) on the Programming "
                      f"screen.")
        return 200, {"ok": True, "file": name, "cues": n,
                     "folder": made["folder"], "fps": made["fps"],
                     "chosen": not late, "text": text, "next": nxt}

    def screen(self, body):
        """POST screen {"action": "close"}: a request the Windows
        supervisor acts on, closing the rack screen window it opened. The
        engine, the show and the rig are not touched."""
        if str(body.get("action") or "") != "close":
            return 400, {"error": "action has to be close."}
        try:
            with open(os.path.join(settings_folder(), SCREEN_CLOSE_FILE),
                      "w", encoding="utf-8") as fh:
                fh.write(f"close {time.time():.3f}\n")
        except OSError as e:
            return 500, {"error": f"Could not ask: {e}. Press Alt+F4."}
        return 200, {"ok": True, "text": "Asked LTC Player to close this "
                     "window. The show engine keeps running. If the window "
                     "stays, press Alt+F4."}

    # -- settings changed on disk (configwatch.py, 2026-10-28) -------------
    def config_journal(self, text):
        """The watch's journal line."""
        self._journal("system", "engine", "settings files", "changed", text)

    def programs_now(self):
        """programs.json read afresh (not the status's 3 s cache), for the
        watch's own thread: a restarted program is seen within one check."""
        return self._settings_json(PROGRAMS_FILE, "programs_cfgwatch", 0.0)

    def show_busy_for_reload(self):
        """True while a show is live, or a show file runs or is starting
        (show_busy_reason says which)."""
        return bool(self.show_busy_reason())

    def show_busy_reason(self):
        """Why a show keeps the engine from restarting now, in a sentence
        that says what to do, or "" (2026-11-19). The scheduler first: a
        show running (SHOW) or held mid-run (PAUSED, or a HOLD that still
        names a running show) refuses; the schedule on Hold with no show
        running does not. A schedule that cannot be read, or a state not
        in RESTART_OK_STATES, refuses (fail closed). Then this engine's own
        playback: a show file starting, or running (show control on, or a
        rehearsal), refuses, since a restart would cut it."""
        svc = self.schedule
        if svc is not None:
            try:
                v = svc.state_view() or {}
                st = v.get("state")
                running = v.get("running")
            except Exception as e:               # noqa: BLE001
                return (f"The schedule could not be read "
                        f"({type(e).__name__}), so it is not known that no "
                        f"show is running. Try again in a moment.")
            if st == "SHOW":
                return ("A show is running. Restart the engine between "
                        "shows, after it ends.")
            if st == "PAUSED" or (st == "HOLD" and running):
                return ("A show is held mid-run. Restart the engine only "
                        "after that show has ended.")
            if st is None and v.get("ok") is False:
                pass        # no schedule loaded: it can run nothing
            elif st not in RESTART_OK_STATES:
                return (f"The schedule's state ({st}) is not one a restart "
                        f"is known to be safe in. Try again in a moment.")
        c = self.control
        sess = getattr(c, "session", None)
        if getattr(c, "_starting", False):
            return ("A show file is starting. Wait, then turn show control "
                    "off before you restart.")
        if sess is not None and getattr(sess, "running", False):
            if svc is None:
                return "A show file is playing. Stop it first, then restart."
            if self._rehearsal_run(sess):
                return ("A rehearsal is on. Press End rehearsal first, "
                        "then restart.")
            return ("Show control is on. Turn show control off first "
                    "(Show ctrl off), then restart.")
        return ""

    def reload_engine_refusal(self):
        """Why the rack screen's Reload engine may not be pressed now, or
        None: only on the show PC (the supervisor restarts the engine), and
        only when restart_refusal() finds nothing."""
        why = self._supervisor_refusal()
        return why or self.restart_refusal() or None

    def _supervisor_refusal(self):
        if not os.path.isfile(os.path.join(settings_folder(), SHOWPC_FILE)):
            return ("This engine is not run by LTC Player's supervisor. "
                    "Quit it and start it again.")
        return ""

    def restart_check(self):
        """GET restart-check, on this machine only: {"refusal"} for the
        Windows supervisor right before it stops the engine (restart_
        refusal: "" when it may), and for the rack screen's Restart the
        engine and Reload engine, "page" (reload_engine_refusal's sentence,
        or "") and "engine" (ENGINE_ID, so the page can tell the engine
        restarted). The supervisor reads "refusal" only."""
        why = self.restart_refusal()
        return {"refusal": why,
                "page": self._supervisor_refusal() or why,
                "engine": ENGINE_ID}

    def restart_refusal(self):
        """Why this engine may not be restarted now, in a sentence, or "".
        Fails closed (2026-10-28): anything not known refuses. Asked by
        Reload engine, and again by the Windows supervisor right before it
        stops the engine (GET restart-check), for every restart-engine
        request. Never raises."""
        try:
            return self._restart_refusal()
        except Exception as e:                   # noqa: BLE001
            return (f"Whether the engine may restart could not be checked "
                    f"({type(e).__name__}). Try again in a moment.")

    def _restart_refusal(self):
        why = self.show_busy_reason()
        if why:
            return why
        ann = getattr(self, "announce", None)
        if ann is not None and getattr(ann, "playing", None) is not None:
            return "An announcement is playing. Wait for it to end."
        fs = self.flame_status
        if fs is None:
            return ("flamesafe's status is not connected to this engine, so "
                    "it is not known that every flame group is disarmed. "
                    "Check that flamesafe is running.")
        v = fs.view() or {}
        groups = v.get("groups") or []
        if v.get("stale") or not groups:
            return ("flamesafe's status is not seen, so it is not known "
                    "that every flame group is disarmed. Check that "
                    "flamesafe is running.")
        if any(g.get("armed") != "disarmed" or g.get("wanted")
               for g in groups):
            return "A flame group is armed. Disarm every group first."
        lf = getattr(self, "live_flame", None)
        if lf is not None and lf.on:
            return "Live flame programming is on. Turn it off first."
        fb = getattr(self, "fireball", None)
        if fb is not None:
            sm = fb.summary() or {}
            if sm.get("on") or sm.get("owner"):
                return "The Fireball page is in use. Press All off first."
        m = getattr(self, "morning", None)
        if m is not None:
            mv = m.status_view() or {}
            if mv.get("purge"):
                return "A purge is selected or firing. Clear it first."
            if mv.get("laser_tests_on"):
                return "A laser test is on. Turn it off first."
            if (mv.get("laser_arm") or {}).get("armed"):
                return "A laser is armed. Disarm the lasers first."
        return ""

    def config_changed_view(self, ctx):
        """The settings notice for the status (configwatch.ConfigWatch.
        view): {"files", "text", "engine_behind"} and, on the rack screen
        while the engine's copy is behind, "reload": {"offered", "why"}.
        Never raises."""
        cw = self.config_watch
        if cw is None:
            return {"files": [], "text": "", "engine_behind": False}
        try:
            v = cw.view()
            if v.get("engine_behind") and ctx.local:
                why = self.reload_engine_refusal()
                # flamesafe's own file: a Reload engine alone does not
                # give it to flamesafe or the deck; the page says so.
                v["reload"] = {"offered": why is None, "why": why or "",
                               "flamesafe": any(
                                   i.get("name") == "flamesafe config"
                                   for i in v.get("files") or [])}
            return v
        except Exception:                        # noqa: BLE001
            return {"files": [], "text": "", "engine_behind": False}

    def reload_engine(self, body):
        """POST reload-engine: the rack screen's Reload engine, offered
        while a settings file changed since the engine read it. A request
        the Windows supervisor acts on (restart-engine, as for a new show
        folder): the engine alone is restarted and reads every settings
        file afresh. flamesafe and the Stream Deck program are not
        touched. Refused unless reload_engine_refusal() is None; the
        supervisor refuses again while a show runs."""
        why = self.reload_engine_refusal()
        if why:
            return 409, {"error": f"Not reloaded: {why} Nothing was "
                                  f"changed."}
        try:
            with open(os.path.join(settings_folder(), RESTART_ENGINE_FILE),
                      "w", encoding="utf-8") as fh:
                fh.write(f"settings changed {time.time():.3f}\n")
        except OSError as e:
            return 500, {"error": f"Could not ask LTC Player: {e}"}
        self._journal("", "Rack screen", "reload engine", "asked",
                      "Reload engine was pressed: LTC Player restarts the "
                      "engine so it reads the changed settings files.")
        return 200, {"ok": True, "engine": ENGINE_ID, "text": (
            "LTC Player restarts the engine now so it reads the settings "
            "files again. This page reconnects by itself. flamesafe and the "
            "Stream Deck program keep running with what they read at their "
            "start: to give them a changed flamesafe.json, stop LTC Player "
            "and start it again.")}

    def setup_post(self, name, body):
        if name == "schedule-file":
            return self.save_schedule_file(body)
        if name == "open-folder":
            return self.open_folder(body)
        if name == "show-folder":
            return self.set_show_folder(body)
        if name == "show-select":
            return self.select_show(body)
        if name == "show-file-new":
            return self.new_show_file(body)
        if name == "reload-engine":
            return self.reload_engine(body)
        return self.screen(body)

    def audio_interface_view(self):
        """audiowatch's view, or None without the watch. Never raises."""
        w = getattr(self, "audio_watch", None)
        if w is None:
            return None
        try:
            return w.view()
        except Exception:                        # noqa: BLE001
            return None

    def deck_chip(self):
        """The Deck chip's colour and word from live truth only
        (DECK_ARM_FRESH_MS): ("ok", "ok") only while the Stream Deck
        program was heard within PLAIN_DECK_FRESH_S, says its USB deck is
        present, and sent an arm frame within DECK_ARM_FRESH_MS. "bad"
        with plain words when the deck is unplugged ("missing"), the
        program is not heard, or the deck sends no arm frames ("not
        arming"); "warn" only while its word is late or not known.
        No alert, and no Acknowledge, is read here: a lamp never changes
        colour because someone saw a banner. Never raises."""
        seen = self._deck_seen
        if seen is None:
            # A rig with flamesafe, or a show PC whose supervisor runs the
            # deck program, expects a deck: not hearing it is a fault.
            # Anywhere else nothing is expected, and the chip is grey.
            try:
                expected = self.flame_status is not None or \
                    "deck" in (self.programs_view() or {})
            except Exception:                    # noqa: BLE001
                expected = True
            return ("bad" if expected else "off"), "not heard"
        try:
            age = self.clock() - seen
        except Exception:                        # noqa: BLE001
            return "warn", "not known"
        if age > self.DECK_QUIET_S:
            return "bad", "not heard"
        hw = self._deck_hw
        if hw is False:
            return "bad", "missing"
        if age > PLAIN_DECK_FRESH_S:
            return "warn", f"late {age:.1f} s"
        if hw is not True:
            # An older deck program that does not say: never green.
            return "warn", "USB not known"
        arm = self._deck_arm_ms
        if arm is None or arm > DECK_ARM_FRESH_MS:
            # Heard, the deck here, and yet no arm frame for longer than
            # flamesafe waits (review of #108, P2-3): its main loop is
            # frozen and the arm link silent, so flamesafe has disarmed and
            # nothing arms from the deck. A fault, said plainly.
            return "bad", "not arming"
        return "ok", "ok"

    def subsystems(self, cs):
        """The rack screen's compact strip: one word per subsystem, and
        "ok", "warn", "bad" or "off". Display only, read from what the
        engine already knows; never raises."""
        out = []

        def add(name, state, word):
            out.append({"name": name, "state": state, "word": word})
        state, word = self.deck_chip()
        usb = self._deck_usb_ms
        if state != "ok":
            # Not live, or not all there: said as it is (deck_chip).
            add("Deck", state, word)
        elif getattr(self, "_deck_layout_default", False):
            # ltcplay_deck.json could not be used: the keys are in the
            # default layout, and the deck's journal says why.
            add("Deck", "warn", "default keys: ltcplay_deck.json not used")
        elif self._deck_usb_fail:
            # Key image writes the deck did not take (review of PR #83,
            # P2-2): its keys may show an older face until a resend goes
            # through. Display only, like USB slow.
            add("Deck", "warn",
                f"USB {self._deck_usb_fail} write(s) failed")
        elif usb is None:
            add("Deck", "ok", "ok")
        elif usb >= DECK_USB_SLOW_MS:
            # The deck's keys are behind (USB writes stalling on a busy
            # machine); its arming and Abort are not (they do not wait on
            # the writes). Said here, and journaled by the deck once per
            # slow spell.
            add("Deck", "warn", f"USB slow {usb / 1000.0:.1f} s")
        else:
            add("Deck", "ok", f"ok, USB {usb} ms")
        try:
            fl = self.flame_status.view() if self.flame_status else None
        except Exception:
            fl = None
        link = self._flame_link()
        if link is not None:
            # Flame frame timing (2026-10-29), in plain words: frames to
            # flamesafe late by more than the limit in the last hour.
            try:
                tv = link.timing_view()
                n = tv.get("late_last_hour", 0)
                hour = tv.get("this_hour") or {}
                if n:
                    add("Flame timing", "warn",
                        f"{n} frame(s) late in the last hour, worst "
                        f"{tv.get('late_last_hour_worst_ms', 0):.0f} ms")
                else:
                    add("Flame timing", "ok",
                        f"on time, worst {hour.get('worst_ms', 0):.0f} ms "
                        f"this hour")
            except Exception:                    # noqa: BLE001
                pass
        if not fl or not fl.get("connected"):
            add("Flamesafe", "off", "not connected")
        elif fl.get("stale"):
            add("Flamesafe", "bad", "no status")
        elif fl.get("fault"):
            add("Flamesafe", "bad", "fault")
        else:
            add("Flamesafe", "ok", "linked")
        audio = ((cs or {}).get("clock") or {}).get("audio")
        watch = self.audio_interface_view()
        # "Show audio" is the show's own interface; the announcements have
        # their own lamp beside it, so the two are never read as one check
        # (Jeff's field report, 2026-10-28, item 10).
        if watch and watch.get("missing"):
            # Before Run: the interface the show file names is not on this
            # PC at all (audiowatch.py). The banner says which.
            add("Show audio", "bad", "not attached")
        elif not isinstance(audio, dict):
            add("Show audio", "off", "none")
        elif audio.get("fault") or not audio.get("connected"):
            add("Show audio", "bad",
                "fault" if audio.get("fault") else "lost")
        else:
            add("Show audio", "ok", "ok")
        av = self.announce_view() if self._announce is not None else None
        if av is not None:
            rt = av.get("route") or {}
            if av.get("stale") or av.get("ok") is False:
                add("Announcements", "bad", "not known" if av.get("stale")
                    else "file problem")
            elif rt.get("ok"):
                dl = [i for i in av.get("items") or []
                      if i.get("id") == "delayed"]
                if dl and not dl[0].get("available"):
                    # Advisory (Jeff, 2026-10-30): nothing plays on the PA
                    # by itself, but the operator's Delayed button cannot
                    # play, so the lamp says so. A warning, never a fault.
                    add("Announcements", "warn",
                        "Delayed recording missing" if dl[0].get("missing")
                        else "Delayed recording cannot play")
                else:
                    add("Announcements", "ok", "on show audio"
                        if rt.get("kind") == "show" else "own output")
            elif rt.get("kind") == "show":
                add("Announcements", "bad", "show audio not open")
            elif not av.get("device_set"):
                add("Announcements", "warn", "pick an output")
            elif "matches" in str(av.get("device_reason") or ""):
                add("Announcements", "warn", "pick one output")
            else:
                add("Announcements", "warn", "output not attached")
        disk = self.disk_view()
        if disk:
            add("Disk", "bad" if disk["state"] == "critical" else "warn",
                disk["state"])
        a = self.audit
        if a is not None:
            # Only while it has a fault: lines lost, or the disk refusing
            # (audit.py). The show is never held back by it.
            try:
                st = a.status()
                if st["fault"] or st["waiting_gap"]:
                    add("Audit", "warn", "not writing")
            except Exception:                    # noqa: BLE001
                add("Audit", "warn", "not writing")
        applied = {}
        snap = {}
        cond = getattr(self.schedule, "conductor", None)
        try:
            snap = cond.snapshot() or {}
            applied = snap.get("applied") or {}
        except Exception:
            applied = {}
        laser_fault = self.laser_fault()
        m = self.morning
        if m is not None and getattr(m, "laser_arm", None) is not None:
            # The laser arm (Jeff, 2026-10-22): shown on every screen.
            try:
                la = m.laser_arm.status_view()
                n, total = len(la["armed"]), la["total"]
                if n == 0:
                    add("Laser arm", "off", "disarmed")
                elif la["output_permitted"]:
                    add("Laser arm", "warn", "ARMED")
                else:
                    add("Laser arm", "warn", f"{n} of {total} armed")
            except Exception:                    # noqa: BLE001
                add("Laser arm", "bad", "not known")
        link = self.beyond_link()
        self._video_lamp(add, out, cond, snap, cs)
        mo = getattr(self, "mm_output", None)
        if mo is not None:
            # MadMapper's video output (showwindows.py, Jeff's field
            # report 2026-10-29): its full-screen window on the projector
            # display, read from Windows. Display only.
            try:
                st, why = mo.state()
            except Exception as e:               # noqa: BLE001
                st, why = "unknown", f"not known: {type(e).__name__}"
            add("MadMapper output", {"on": "ok", "off": "bad"}.get(
                st, "warn"), {"on": "on", "off": "OFF"}.get(st, "not known"))
            out[-1]["title"] = why
        for name, key in (("Lasers", "lasers"),):
            v = applied.get(key)
            if key == "lasers" and laser_fault:
                # Never "ok" or "lit" while nothing can blank them.
                add(name, "bad", "blanking not set up")
            elif key == "lasers" and link is not None and \
                    link["link"] == "lost":
                # BEYOND is not running (2026-10-23: the lamp said lit for
                # hours after it exited): whatever was sent last, nothing
                # lands.
                add(name, "bad", "LINK LOST")
            elif key == "lasers" and cond is not None and \
                    str(v) == "lit":
                # BEYOND never answers: "lit" is only what was sent. With
                # its process seen running it is sent and unconfirmed;
                # with no word on the link at all it is a warning. After
                # BEYOND was lost, the new process has had no unblank
                # until the conductor sends lit again (review of PR #97,
                # P2-2): the conductor's lasers record must have moved.
                if link is not None and link["link"] == "up" and \
                        self._lit_since_loss(cond) is False:
                    add(name, "warn", "BEYOND restarted: dark until lit "
                                      "again")
                elif link is not None and link["link"] == "up":
                    add(name, "ok", "lit, unconfirmed")
                else:
                    add(name, "warn", "lit? link unknown")
                out[-1]["title"] = BEYOND_LAMP_TITLE
            elif cond is None or v is None:
                add(name, "off", "none")
            elif str(v) == "unknown":
                add(name, "warn", "not known")
            else:
                add(name, "ok", str(v).lower())
        since = (cs or {}).get("since_ok")
        if not (cs or {}).get("running"):
            add("Pixels", "off", "stopped")
        elif not isinstance(since, (int, float)) or isinstance(since, bool):
            # No good send yet, or no word on it: never "sending".
            add("Pixels", "warn", "not known")
        elif since > 2.0:
            # Nothing has left this machine for 2 s, counted errors or
            # not (2026-10-26: a sender that stops without an error read
            # "sending"); display.py's own rule for the main screen.
            add("Pixels", "bad", "not sending")
        else:
            add("Pixels", "ok", "sending")
        return out

    def systems_view(self, cs, lamps=None):
        """The 2.0 page's Systems sheet and its header badge (Jeff,
        2026-11-19: "the whole point of this page is for things we can't
        see otherwise, like is BEYOND software even on and talking to us,
        just like MadMapper"). One row per outside program or device this
        rig has: is it there and talking to us. Built from subsystems()
        (the lamps the Resume rig check reads, left as they are) and the
        watches. Not here: the laser arm (the main page shows it). A row
        that cannot be known until a show runs is "idle" (the page says
        "Checked when a show starts"), never "off"; something this rig
        does not have is left out. Display only; never raises."""
        try:
            lamps = self.subsystems(cs) if lamps is None else lamps
        except Exception:                        # noqa: BLE001
            lamps = []
        rows = []

        def add(name, state, word):
            rows.append({"name": name, "state": state, "word": word})

        def lamp(name):
            for x in lamps or ():
                if isinstance(x, dict) and x.get("name") == name:
                    return x
            return None
        cs = cs or {}
        try:
            d = lamp("Deck")
            if d and d.get("state") != "off":
                rows.append(dict(d))
            for name in ("Flame timing",):
                x = lamp(name)
                if x:
                    rows.append(dict(x))
            if self.flame_status is not None:
                x = lamp("Flamesafe") or {}
                if x.get("state") in (None, "off"):
                    add("Flamesafe", "bad", "not connected")
                else:
                    rows.append(dict(x))
            # Show audio: the interface the show file names, from
            # audiowatch before Run; the show clock's own word while a
            # show plays.
            watch = self.audio_interface_view()
            audio = (cs.get("clock") or {}).get("audio")
            if watch and watch.get("missing"):
                add("Show audio", "bad", "not attached")
            elif isinstance(audio, dict):
                x = lamp("Show audio") or {}
                rows.append(dict(x) if x else {"name": "Show audio",
                                                "state": "ok", "word": "ok"})
            elif watch and not watch.get("wanted") and \
                    watch.get("checked_ago_s") is not None:
                pass            # no show here plays on show audio
            elif watch and watch.get("checked_ago_s") is not None and \
                    not watch.get("error") and not watch.get("skipped"):
                add("Show audio", "ok", "attached")
            else:
                add("Show audio", "idle", "checked when a show starts")
            for name in ("Announcements", "Disk", "Audit"):
                x = lamp(name)
                if x:
                    rows.append(dict(x))
            # BEYOND: is its program running on this PC (beyondwatch).
            # BEYOND never answers, so running is all that can be known.
            link = self.beyond_link()
            fault = self.laser_fault()
            if fault:
                add("BEYOND", "bad", "blanking not set up")
            elif link is not None:
                cond = getattr(self.schedule, "conductor", None)
                if link.get("link") == "lost":
                    add("BEYOND", "bad", "not running")
                elif link.get("link") == "up" and \
                        self._lit_since_loss(cond) is False:
                    add("BEYOND", "warn", "BEYOND restarted: dark until lit "
                                          "again")
                elif link.get("link") == "up":
                    add("BEYOND", "ok", "running")
                else:
                    add("BEYOND", "warn", "not known")
                rows[-1]["title"] = str(link.get("why") or "")
            # MadMapper: running (madmapperwatch), its heartbeat while a
            # show plays, and its output window on the projector.
            snap = {}
            try:
                snap = getattr(self.schedule, "conductor",
                               None).snapshot() or {}
            except Exception:                    # noqa: BLE001
                snap = {}
            mm = self.madmapper_link(self._video_moving(cs, snap))
            if mm is not None:
                if mm.get("link") == "lost":
                    add("MadMapper", "bad", "not running")
                elif mm.get("link") == "up":
                    track_wrong = mm.get("heartbeat_track_wrong")
                    if mm.get("heartbeat") == "silent":
                        add("MadMapper", "warn", "no heartbeat")
                    elif track_wrong:
                        add("MadMapper", "warn", "heartbeat track wrong")
                    else:
                        add("MadMapper", "ok", "running")
                else:
                    add("MadMapper", "warn", "not known")
                rows[-1]["title"] = str(mm.get("why") or "")
            else:
                x = lamp("Video")
                if x:
                    rows.append(dict(x, state="idle",
                                     word="checked when a show starts")
                                if x.get("state") == "off" else dict(x))
            x = lamp("MadMapper output")
            if x:
                rows.append(dict(x))
            x = lamp("Pixels") or {}
            if x.get("state") == "off":
                # Pixels go out over UDP and nothing answers: whether
                # they reach the controllers shows only while a show
                # sends them.
                add("Pixels", "idle", "checked when a show starts")
            elif x:
                rows.append(dict(x))
        except Exception as e:                   # noqa: BLE001
            add("Systems", "warn", f"not known: {type(e).__name__}")
        return rows

    def version_line(self):
        """Which LTC Player this is, for the rack screen's header: the
        release it was stamped with and its build id, or that it has been
        edited since (version.status()). Worked out once: the build id
        hashes every file the program ships, which is cheap once and not on
        every poll. Never raises."""
        if self._version is None:
            try:
                self._version = version_mod.status()
            except Exception as e:                  # noqa: BLE001
                self._version = f"version unknown ({type(e).__name__})"
        return self._version

    def _rearm_words(self, fl):
        """Each flame group's `rearm_ms` (ms left in the Stream Deck's
        re-arm refractory window, as of this status) and `purge_refused`
        (the deck refused a purge arm for it: "refractory", or ""), from
        the deck's last read while it is fresh. Display only (Jeff,
        2026-10-26: a quick re-arm after a Disarm sat on "arming" with no
        word why)."""
        left, pref, at = self._deck_rearm
        age = None if at is None else self.clock() - at
        fresh = age is not None and 0 <= age <= DECK_REARM_FRESH_S
        nokey = getattr(self, "_deck_nokey", set())
        for i, g in enumerate(fl.get("groups") or []):
            ms = left.get(i, 0) - int(age * 1000) if fresh else 0
            g["rearm_ms"] = max(0, ms)
            g["purge_refused"] = pref.get(i, "") if fresh else ""
            # Whether the Stream Deck has a key for it (review of #126,
            # P1): False only on the deck's fresh word that it has none.
            g["deck_key"] = not (fresh and i in nokey)

    def users_file_check(self):
        """A users file that is broken, or missing after users were set up
        here, locks every control but the stops and disarms (users.py,
        fail closed; review of PR #143, 2). Said loudly, once for each
        reason: an alert on every screen and the deck, and the journal.
        Asked on every status and deck read. Never raises."""
        u = getattr(self, "users", None)
        if u is None:
            return
        try:
            why = u.broken()
        except Exception:                        # noqa: BLE001
            return
        said = getattr(self, "_users_alert_said", None)
        if not why:
            if said:
                # A good file is back: used at once, and the alert goes.
                self._users_alert_said = None
                try:
                    self.alerts.clear(kind="users", action="Confirm",
                                      who="system", screen="engine")
                except Exception:                # noqa: BLE001
                    pass
            return
        if why == said:
            return
        self._users_alert_said = why
        from . import users as users_mod
        locked = ("Every control is locked except Stop, Hold, "
                  "Acknowledge and every disarm, and nobody can sign in.")
        if getattr(u, "error_kind", "") == "open":
            # There, but held by something: nothing to delete. It is tried
            # again on every read (third review of PR #143, 4).
            # A headline, bullets and the rest behind More (Jeff,
            # 2026-11-11: less prose).
            text = (f"Users file cannot be opened.\n"
                    f"- Only Stop, Hold, Acknowledge, Disarm work.\n"
                    f"- Then: It is used once it opens.\n"
                    f"- Do: If this lasts, check antivirus.\n"
                    f"\n"
                    f"More: The users file cannot be opened just now: "
                    f"{why}. {locked} It is tried again all the time and "
                    f"used the moment it opens, with no restart. Another "
                    f"program may be holding it, such as an antivirus scan: "
                    f"if this lasts, check that program, and that "
                    f"{u.folder} can be read.")
        else:
            text = (f"Users file cannot be used.\n"
                    f"- Only Stop, Hold, Acknowledge, Disarm work.\n"
                    f"- Do: Put a good users file back.\n"
                    f"- Then: It is used at once.\n"
                    f"\n"
                    f"More: The users file cannot be used: {why}. "
                    f"{locked} If a good {users_mod.USERS_FILE} is put back in "
                    f"{u.folder}, it is used at once, with no restart. To "
                    f"start over with no users instead: close LTC Player, "
                    f"remove {users_mod.USERS_FILE} and "
                    f"{users_mod.USERS_MARK} from that folder, and start "
                    f"LTC Player again; then each person chooses a password "
                    f"at the rack screen.")
        try:
            self.alerts.raise_("users", text)
        except Exception:                        # noqa: BLE001
            self._journal("system", "engine", "users", "fault", text,
                          fault=True)

    @staticmethod
    def _tonight_special(svc, tn):
        """{"date", "closed", "words"} when tonight's date is a date
        exception in the schedule the scheduler runs (closed by it, or
        with its own hours), else None. Read only: the rule is the
        scheduler's own loaded copy, and nothing here starts, stops or
        changes a show."""
        try:
            rule = getattr(svc, "rule", None)
            exc = getattr(rule, "exceptions", None)
            day = str((tn or {}).get("date") or "")
            if not isinstance(exc, dict) or not day:
                return None
            from datetime import date as _date
            d = _date.fromisoformat(day)
            if d not in exc:
                return None
            closed = exc[d] is None
            return {"date": day, "closed": closed,
                    "words": ("Closed tonight by a special date." if closed
                              else "Tonight runs special date hours.")}
        except Exception:                        # noqa: BLE001
            return None

    def status(self, ctx):
        self.users_file_check()
        self._risk_observe()
        self._start_wait_sweep()
        out = {"served_at": int(self.wall() * 1000), "fresh_s": FRESH_S,
               "me": self.whoami(ctx), "version": self.version_line()}
        svc = self.schedule
        if svc is None:
            out["schedule"] = {
                "attached": False,
                "end_of_night": self.end_of_night_offered(ctx, False)}
        else:
            try:
                st = svc.state_view(journal=8)
                tn = svc.tonight_view()
                cv = st.get("conductor") or {}
                state = st.get("state")
                out["schedule"] = {
                    "attached": True, "ok": st.get("ok"),
                    "error": st.get("error"), "state": state,
                    "running": st.get("running"),
                    "held": state in ("HOLD", "PAUSED"),
                    "conductor": cv.get("attached", False),
                    "lit": cv.get("lit") is True,
                    "stop_held": cv.get("stop_held") is True,
                    # The idle look held after the last show.
                    "held_look": st.get("held_look") is True,
                    # End of night would be taken from this screen now
                    # (end_of_night_press): the button is there only
                    # while this is true.
                    "end_of_night": self.end_of_night_offered(
                        ctx, st.get("held_look") is True),
                    "trouble": cv.get("trouble"),
                    "next": st.get("next"), "delayed": st.get("delayed"),
                    "dry_run": st.get("dry_run"),
                    "start_blocked": st.get("start_blocked"),
                    "run_warning": st.get("run_warning"),
                    "run_warning_urgent": st.get("run_warning_urgent"),
                    "slots": tn.get("slots", [])}
                # A special date tonight (Jeff, Thanksgiving 2026: the
                # show did not run and nothing said why): closed by one,
                # or its own hours. Said only; it starts nothing.
                out["schedule"]["special"] = self._tonight_special(svc, tn)
                # The night the scheduler is on (its own night rule: up to
                # 2 AM it is still the night before), so the page marks a
                # special date Past by the same rule.
                out["schedule"]["night"] = tn.get("date")
            except Exception as e:
                out["schedule"] = {"attached": True, "ok": False,
                                   "error": f"{type(e).__name__}: {e}"}
        try:
            cs = self.control.state()
            out["show"] = {"running": bool(cs.get("running")),
                           # Run on its way in (web.py _build_state): the
                           # page shows Stop then too (review of #144, F4).
                           "starting": bool(cs.get("starting")),
                           # Is Run in force: the page reads this, never
                           # the engine's sentences (show_control_on).
                           "show_control_on": self.show_control_on(cs),
                           "show": cs.get("show"),
                           "timeline": cs.get("timeline"),
                           "timecode": cs.get("playing") or cs.get("ltc_in"),
                           "state": cs.get("state"),
                           "rate_note": rate_mismatch(cs)}
            cue_now = cs.get("now")
            out["subsystems"] = self.subsystems(cs)
            out["systems"] = self.systems_view(cs, out["subsystems"])
        except Exception as e:
            out["show"] = {"running": False, "show_control_on": False,
                           "error": f"{type(e).__name__}: {e}"}
            cue_now = None
            out["subsystems"] = self.subsystems({})
            out["systems"] = self.systems_view({}, out["subsystems"])
        out["countdown"] = countdown_view(out["schedule"], out["show"],
                                          cue_now)
        out["audio_interface"] = self.audio_interface_view()
        out["disk"] = self.disk_view()
        out["flamesafe_config_error"] = str(self.flamesafe_problem or "")
        out["deck"] = self.deck_view()
        out["programs"] = self.programs_view()
        if ctx.local:
            # The getting-started card: the rack screen's, not the iPad's.
            out["setup"] = self.setup_view()
        try:
            out["transport"] = self._transport_view()
        except Exception as e:
            out["transport"] = {"programming": False,
                                "why": f"{type(e).__name__}: {e}"}
        if self.flame_status is None:
            out["flames"] = {"connected": False, "stale": True, "groups": [],
                             "why": "flamesafe's status is not connected to "
                                    "this engine, so the flame lamps cannot "
                                    "be shown here. Look at the Stream "
                                    "Deck."}
        else:
            out["flames"] = self.flame_status.view()
        out["flames"]["aim"] = self.aim_view(out["flames"])
        self._rearm_words(out["flames"])
        # Review of PR #43, P1-3: the flame cues refused for a reason that
        # is a fault (the render and the layout do not fit, and the like).
        out["flames"]["cues_fault"] = self.cues_fault()
        out["laser_fault"] = self.laser_fault()
        out["live_flame"] = self.live_flame_view()
        out["programming_flames"] = self.programming_flames_view()
        hzv = self.hazers_view(out["flames"])
        if hzv is not None:
            out["hazers"] = hzv
        pmv = self.pump_view(out["flames"])
        if pmv is not None:
            out["pump"] = pmv
        htv = self.hazer_test_view()
        if htv is not None:
            out["hazer_test"] = htv
        house = self.house
        if house is not None:
            # House lights (houselights.py): the row and the settings card.
            try:
                hv = house.view()
                # The row stays on the page whenever the show file in use
                # has house lights, show control on or off (Jeff,
                # 2026-12-20: tiles never move); only "available" says the
                # buttons can act.
                hv["configured"] = bool(hv.get("available")) or \
                    self._show_file_has_house_lights()
                out["house"] = hv
            except Exception as e:               # noqa: BLE001
                out["house"] = {"available": False, "configured": False,
                                "fault": f"{type(e).__name__}: {e}"}
        fbc = self.fireball_charge
        if fbc is not None:
            # The fuel and air tanks (fireball_charge.py): display only.
            try:
                out["fireball_charge"] = fbc.view()
            except Exception as e:               # noqa: BLE001
                out["fireball_charge"] = {
                    "fault": f"{type(e).__name__}: {e}", "text": "",
                    "tanks": {}}
        fbp = self.fireball_practice
        if fbp is not None:
            # Fireball practice (fireball_practice.py): its state, so every
            # screen shows it is open.
            out["fireball_practice"] = {"state": fbp.state,
                                        "mode": fbp.mode,
                                        "ended_why": fbp.ended_why}
        fbq = self.fireball_cues
        if fbq is not None:
            # The fireball timeline's fault and its skips (fireball_cues.py).
            try:
                out["fireball_timeline"] = fbq.view()
            except Exception as e:               # noqa: BLE001
                out["fireball_timeline"] = {
                    "fault": f"{type(e).__name__}: {e}", "messages": []}
        out["beyond_link"] = self.beyond_link()
        try:
            _snap = self.schedule.conductor.snapshot() or {}
        except Exception:                        # noqa: BLE001
            _snap = {}
        out["madmapper_link"] = self.madmapper_link(
            self._video_moving(out["show"], _snap))
        if ctx.local:
            out["selected_show"] = self._selected_show()
        out["show_folder"] = {"served": self._show_folder(),
                              "problem": self.show_folder_problem()}
        out["disarm_connected"] = self._disarm_fn() is not None
        now = self.clock()
        tok = ctx.device
        with self._arm_lock:
            holds = [{"group": i, "who": h["who"], "device": h["device"],
                      "held_s": round(self._hold_held(h), 2),
                      "mine": h["token"] == tok}
                     for i, h in self._holds.items()
                     if self.hold_live(h, now)]
        out["arming"] = {"enabled": self.arming_enabled(),
                         "needs_s": SCREEN_HOLD_S,
                         "fresh_s": ARM_PAGE_FRESH_S,
                         "holds": holds}
        # Tap, then confirm (confirmarm.py): the runs under way or just
        # ended and who is waiting on a Confirm. Display only.
        ca = self.confirm_arm
        out["arming"]["confirm"] = ca.view(tok) if ca is not None else None
        cp = self.confirm_purge
        out["arming"]["purge"] = cp.view(tok) if cp is not None else None
        # The phone page's master DISARM: what it covers on this show
        # machine, and why that may not be changed right now ("" when it
        # may).
        out["phone"] = {"master": self.master_mode(),
                        "master_locked": self.master_mode_locked()}
        self.artnet_alert()
        out["artnet_note"] = self.artnet_note()
        out["config_changed"] = self.config_changed_view(ctx)
        self._apply_pulse()
        out["alerts"] = self.alerts.view()
        booth = getattr(self.alerts.booth, "device_name", "") or ""
        out["booth"] = {"configured": bool(booth), "device": booth,
                        "notes": self._booth_notes()}
        try:
            out["alert_hold"] = self.alert_hold.view()
        except Exception as e:                   # noqa: BLE001
            out["alert_hold"] = {"held": False,
                                 "error": f"{type(e).__name__}: {e}"}
        out["preroll"] = self.preroll_view()
        if ctx.local:
            # Operator announcements: the rack screen's block (announce.py).
            out["announce"] = self.announce_view()
            out["preshow_audio"] = self.preshow_audio_view()
        else:
            # The phone page's SHOW tab (Jeff, 2026-11-29), under its own
            # key so the station page on an iPad draws nothing new.
            out["announce_net"] = self.announce_view()
        # The lock banner and the purge, on every screen (morning.py).
        m = self.morning
        if m is not None:
            try:
                out["morning"] = m.status_view()
            except Exception as e:                   # noqa: BLE001
                out["morning"] = {"error": f"{type(e).__name__}: {e}"}
            out["morning"]["purge_enabled"] = self.purge_enabled(ctx.local)
            out["morning"]["group_machines"] = self.group_machines(
                m, out["morning"])
            out["laser_arm"] = self.rack_laser_view(m, ctx)
        if self.fuel is not None:
            # The Fuel nav button's colour (fuel.py). Display only.
            try:
                out["fuel"] = self.fuel.summary()
            except Exception as e:                   # noqa: BLE001
                out["fuel"] = {"fault": f"{type(e).__name__}: {e}"}
        if self.cleaning is not None:
            # Wave flamer cleaning: every screen's banner and Stop.
            try:
                out["cleaning"] = self.cleaning.summary()
            except Exception as e:                   # noqa: BLE001
                out["cleaning"] = {"available": False, "state": "unknown",
                                   "text": f"{type(e).__name__}: {e}"}
        if self.fireball is not None:
            # The Fireball nav button, and whether a channel is on.
            try:
                out["fireball"] = self.fireball.summary()
            except Exception as e:                   # noqa: BLE001
                out["fireball"] = {"available": False,
                                   "error": f"{type(e).__name__}: {e}"}
        return out

    @staticmethod
    def group_machines(m, sv=None):
        """Each flame group's machines from the Startup page's machine list,
        for the show screen's "armed n of m machines" line (Jeff,
        2026-10-26): {group: {"machines": n, "locked": k, "lock": how}},
        k of them in the lock table; how is "ok" once flamesafe holds
        exactly that table (sv's flamesafe_confirmed), "pending" before,
        "untrusted" under a lock error (second review of #122, P2-3).
        Display only; None when the config could not be read or the list
        cannot be read (the page then shows what it showed before). Never
        raises."""
        try:
            if getattr(m, "config_error", ""):
                return None
            sv = sv or {}
            how = ("untrusted" if sv.get("lock_error") else
                   "ok" if sv.get("flamesafe_confirmed") is True else
                   "pending")
            locked = m.lockout.machines
            out = {}
            for x in m.cfg.machines:
                g = out.setdefault(str(x.group), {"machines": 0, "locked": 0,
                                                  "lock": how})
                g["machines"] += 1
                if x.id in locked:
                    g["locked"] += 1
            return out
        except Exception:                        # noqa: BLE001
            return None

    def rack_laser_view(self, m, ctx):
        """The show screen's LASERS strip (Jeff, 2026-10-22): every laser's
        arm state, the groups, and whether an arm from this screen would
        be refused before anyone confirms it, in words. Display only: the
        laser-arm route decides every press. Never raises."""
        try:
            v = m.laser_arm.view()
        except Exception as e:                   # noqa: BLE001
            return {"error": f"{type(e).__name__}: {e}"}
        v.pop("per_laser_osc", None)
        v["arm_here"] = "" if self.may_act_from(ctx.local) else (
            "arming a laser from a device on the show network needs "
            "screen_arming (on the show machine itself: Programming, "
            "Arming from a screen, Turn on)")
        return v
