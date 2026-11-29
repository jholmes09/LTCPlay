"""The show scheduler: which shows run tonight, and what happens when.

Pure. Nothing in here reads a file, opens a socket, looks at the clock or
starts anything. Time is handed in as `now`; the rule is handed in as a dict
or JSON text; every decision comes back as data: the new state, the effects
somebody else has to perform, and the log events to write. That is what makes
the late rule and the state machine testable second by second without a
single sleep, and it is why a bug in here cannot reach the rig by itself.

The engine DECIDES. It does not ACT. In this build nothing performs the
effects it returns; the MadMapper transport arrives in a later update.

The only thing it looks up is the time zone, through `zoneinfo`, which on
Windows needs the `tzdata` package.

It never looks at flame arm state. Flames are gated by the safety process,
not by the calendar, so there is no arm field, arm event or arm effect here.
This is also Jeff's answer (2026-10-01) to whether the scheduler should wait
for a person to clear a flamesafe latch (a group that disarmed itself, for a
sensor trip or anything else, and needs the arm cycled by hand) before
auto-starting the next scheduled show: it should NOT wait, it starts the
next show anyway. Today that is true only because there is no signal path
at all from flamesafe into this module (see flamesafe/CONTRACT.md and
conductor.py's own note on flames_disarm_all needing a link message that
does not exist yet) -- so there is nothing here FOR this file to hold on.
If a later change ever gives the scheduler a way to see flamesafe's latch
state, it must not use it to hold or block a scheduled show; that would be
a fire-safety behavior change, and it needs Jeff's own review, same as this
decision did.

Contract for PR 3, the code that performs the effects
------------------------------------------------------
Whatever drives this engine and carries out its effects must:

1. Save tonight BEFORE performing anything. After every step whose machine
   changed, write machine_to_doc() to tonight's file (the service does this
   in _apply) and only then perform the Outcome's effects. A crash between
   performing START_SHOW and saving would otherwise restore the slot as
   still to come and, inside the grace window, start the same show twice.
   If the save fails, say so in the journal and still perform the effects:
   a show that runs beats a show that silently does not.
2. Perform the effects in the order given. ZERO_FLAME_CUES is immediate.
   Fades carry their length and consecutive fades run together; whatever
   is listed after them (STOP_CONDUCTOR, INTERMISSION) starts when they
   have finished, never over them.
   Pause (Hold during a show), in this order: ZERO_FLAME_CUES and
   BLANK_LASERS at once (a real blank command to BEYOND, not only frozen
   timecode: a frozen laser cue is a static beam), then FREEZE_SHOW (pixels,
   video and timecode hold the current frame, and timecode keeps SENDING
   that frozen frame so receivers hold instead of timing out), then
   FADE_MUSIC_OUT. Resume: RESUME_SHOW carries on from the frozen frame,
   FADE_MUSIC_IN, and UNBLANK_LASERS only once timecode is moving again.
   A Stop (and a failed start, and a restart during a show): ZERO_FLAME_CUES
   and BLANK_LASERS at once; then FADE_MUSIC_OUT, FADE_VIDEO_OUT and
   FADE_PIXELS together over their length, the whole show fading to black;
   then STOP_CONDUCTOR once the fade is done. Nothing follows: the rig stays
   dark until an operator acts or the next show starts.
   Lasers blanked by a pause or a Stop stay blanked until a RESUME_SHOW
   or the next START_SHOW. The engine itself never arms or disarms
   anything; on an operator's Stop every flame group is disarmed at once
   as well (Jeff, 2026-09-27, for the Abort that Stop replaced), and that
   is the engine's and the show conductor's job (remote.py, conductor.py),
   not an effect listed here. A failed start leaves every group as it is
   (Jeff, 2026-10-12). A show cut by a restart is not disarmed by it.
3. Never perform anything for a refused Outcome (Outcome.refused is set).
4. Send SHOW_CONFIRMED as soon as timecode is seen advancing after a
   START_SHOW. Until then the show counts as not yet started.
5. Send SHOW_FAILED only for a show that did not start: never confirmed,
   and within CONFIRM_WINDOW_S of the start. With nothing_sent when the
   start was refused before anything went to the rig: it then has no
   effects at all, so nothing is faded or stopped for it. A later
   SHOW_FAILED is not a show failure and is recorded as a fault with the
   show left running.
6. Never send SHOW_FAILED for a fault during a show. Send FAULT_RAISED,
   which sets the FAULT flag and leaves the show running: a show that loses
   MadMapper midway free runs to its end.
7. Send SHOW_ENDED, with the show number, when a show finishes.
8. Send CLOSING_DONE when the closing effects have finished.
9. Send BOOT_DONE once, after restoring tonight, then TICK at least twice
   a second from the OS wall clock with a zone attached. The late rule
   counts whole seconds, so a tick has to land inside every second.
10. Send operator events only with `who` and `screen` filled in, and send
    Stop (STOP_SHOW) and End night with confirmed=True only after the
    operator has answered (Stop's double tap; End night's confirm question
    from ACTIONS).
11. Never read flame arm state for the scheduler's sake, and never set the
    OS clock.
"""
import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone

try:
    import zoneinfo
except ImportError:                       # pragma: no cover, 3.9+ has it
    zoneinfo = None


# ------------------------------------------------------------ vocabulary --

BOOT, IDLE, STANDBY, SHOW, PAUSED, CLOSING, OFF, HOLD = (
    "BOOT", "IDLE", "STANDBY", "SHOW", "PAUSED", "CLOSING", "OFF", "HOLD")
STATES = (BOOT, IDLE, STANDBY, SHOW, PAUSED, CLOSING, OFF, HOLD)

ACTORS = ("scheduler", "operator", "madmapper", "safety", "reader", "system")

# Slot statuses. PENDING is a show still to come; the view calls the first
# of those NEXT. FIRED is a transition reason, never a resting status.
PENDING, RUNNING, DONE, MISSED, SKIPPED, ABORTED, FAULT = (
    "PENDING", "RUNNING", "DONE", "MISSED", "SKIPPED", "ABORTED", "FAULT")
NEXT = "NEXT"
# A show whose time passed during a Hold. It waits, never starts by itself,
# and starts only when the operator presses Start now.
DELAYED = "DELAYED"
STATUSES = (DONE, RUNNING, NEXT, PENDING, DELAYED, MISSED, SKIPPED, ABORTED,
            FAULT)
FINAL = frozenset((DONE, MISSED, SKIPPED, ABORTED, FAULT))

# Effects. Somebody else performs these; this module only names them.
PRESHOW_LOOK = "PRESHOW_LOOK"        # IDLE: the preshow look, no loop
INTERMISSION = "INTERMISSION"        # STANDBY: the intermission timeline
START_SHOW = "START_SHOW"            # select the bank, play from beginning
STOP_CONDUCTOR = "STOP_CONDUCTOR"    # MadMapper conductor stop
FADE_PIXELS = "FADE_PIXELS"          # pixels to black over `seconds`
ZERO_FLAME_CUES = "ZERO_FLAME_CUES"  # zero on every flame cue channel, now
BLACKOUT = "BLACKOUT"                # everything dark
# The night closed with the idle look held (after_last_show "idle", Jeff,
# 2026-11-14): the pixels stay on the idle look, everything else is off,
# until someone presses End of night.
IDLE_LOOK_HELD = "IDLE_LOOK_HELD"
# Hold during a show pauses it in place (Jeff, 2026-09-23).
FREEZE_SHOW = "FREEZE_SHOW"          # pixels, video and timecode hold the
                                     # current frame; timecode keeps sending
                                     # the frozen frame
FADE_MUSIC_OUT = "FADE_MUSIC_OUT"    # show music fades out
FADE_VIDEO_OUT = "FADE_VIDEO_OUT"    # MadMapper's video fades to black
BLANK_LASERS = "BLANK_LASERS"        # a real blank command to BEYOND
RESUME_SHOW = "RESUME_SHOW"          # carry on from the frozen frame
FADE_MUSIC_IN = "FADE_MUSIC_IN"      # show music fades back up
UNBLANK_LASERS = "UNBLANK_LASERS"    # once timecode is moving again
EFFECTS = (PRESHOW_LOOK, INTERMISSION, START_SHOW, STOP_CONDUCTOR,
           FREEZE_SHOW, FADE_MUSIC_OUT, FADE_VIDEO_OUT, BLANK_LASERS,
           RESUME_SHOW,
           FADE_MUSIC_IN, UNBLANK_LASERS,
           FADE_PIXELS, ZERO_FLAME_CUES, BLACKOUT, IDLE_LOOK_HELD)

# Abort fades the whole show to black (Jeff, 2026-09-24: "On an abort, the
# whole show should fade to black"). Flame cues to zero and lasers blanked
# at once; music, video and pixels fade together over ABORT_FADE_S; then the
# MadMapper conductor stops. On an operator's Abort every flame group is
# also disarmed at once (Jeff, 2026-09-27); the show conductor does that, so
# it is not one of these effects. A failed start disarms every flame group
# too, but latches nothing (failed_start in conductor.py, Jeff,
# 2026-10-03); a show cut by a restart does not disarm (show_stopped).
ABORT_FADE_S = 1.0
CLOSING_FADE_S = 1.0

# The one place it is decided what follows a show stopped early (Abort, a
# start that failed, a restart during a show). Jeff, 2026-09-24: "On an
# abort, the whole show should fade to black." So False: after the fade the
# rig stays dark, in STANDBY, until an operator acts or the next show
# starts. True would bring the intermission back after the fade.
INTERMISSION_AFTER_A_STOPPED_SHOW = False

# How long after START_SHOW a show may still be reported as not having
# started. Past this, a SHOW_FAILED is recorded as a fault and the show
# keeps running: six minutes into a show is not a failed start.
CONFIRM_WINDOW_S = 10

# The intermission loop starts this long before the first show of the
# night, not the moment the night opens and not only once the first show's
# own time arrives (Jeff, 2026-10-01). Before this window IDLE plays the
# preshow look; inside it, STANDBY runs the intermission timeline. If the
# night opens with less than this much time before the first show, there
# is no preshow phase at all: it goes straight to STANDBY. See
# _in_preshow_lead, used by _boot_done, _tick and _resume.
PRESHOW_LEAD_S = 30 * 60

# The nightly reset (Jeff, 2026-10-03). Until 2026-10-30 a show night ran
# until this time, local, on the next calendar day, always, and no night's
# first show could be before it. Since Jeff's "Don't restrict the schedule
# in any way" (2026-10-30) it is only where a night hands over when nothing
# of it is left to run: night_reset with the rule moves the hand over later
# while a show of the night still has to run, and earlier when the next
# night's first show is earlier. A show still delayed at the hand over is
# MISSED, out loud (close_at_reset). Jeff's reason for 2 AM: during
# operations nothing happens at 2 AM, and
# media shoots sometimes run at 4 or 5 AM, so 2 AM is the safe gap. It
# replaced the 2026-10-02 default, where a night closed only when the next
# night's preshow began (30 minutes before its first show). A Stop's Hold
# is not the night's: it stays until Resume, whatever the night.
NIGHT_RESET = time(2, 0)


def reset_words():
    """The nightly reset for a sentence: "2 AM"."""
    h, mi = NIGHT_RESET.hour, NIGHT_RESET.minute
    return (f"{h % 12 or 12}{f':{mi:02d}' if mi else ''} "
            f"{'AM' if h < 12 else 'PM'}")

# Events, and who may send each one. A blank or unknown actor is a
# programming error and raises; an event sent in the wrong state is refused
# with a sentence.
BOOT_DONE = "BOOT_DONE"
TICK = "TICK"
SHOW_CONFIRMED = "SHOW_CONFIRMED"   # timecode seen: the show really started
SHOW_ENDED = "SHOW_ENDED"
SHOW_FAILED = "SHOW_FAILED"         # the show did NOT start; see _show_failed
FAULT_RAISED = "FAULT_RAISED"
CLEAR_FAULT = "CLEAR_FAULT"
CLOSING_DONE = "CLOSING_DONE"
START_NOW = "START_NOW"
HOLD_ON = "HOLD"
RESUME = "RESUME"
SKIP_NEXT = "SKIP_NEXT"
DELAY_NEXT = "DELAY_NEXT"
DELAY_REST = "DELAY_REST"
END_NIGHT = "END_NIGHT"
# Stop during a scheduled show (Jeff, 2026-10-26: Stop is a complete halt
# of everything, the show ends): the show is cut short and faded to dark,
# NOTHING is latched, and the schedule goes on a Stop's Hold until Resume
# (2026-10-30). The engine disarms every flame group and laser itself
# before it sends this. There is no Abort and no Reset any more (Jeff,
# 2026-10-30): Stop does everything Abort did, and Resume ends a Hold.
STOP_SHOW = "STOP_SHOW"
# A Hold that a Stop put on (Jeff, 2026-10-30): the Hold's detail starts
# with one of these. Such a Hold is marked (Machine.stop_hold): only Resume
# ends it, and it carries over the nightly reset. "an older version's
# Abort" is the upgrade's: a saved Abort latch read back as a Stop's Hold.
STOP_HOLD_DETAILS = ("pressed Stop", "kept the Hold of a Stop",
                     "kept the Hold of an Abort")
EDIT_MOVE = "EDIT_MOVE"
EDIT_ADD = "EDIT_ADD"
EDIT_REMOVE = "EDIT_REMOVE"

DEVICES = ("madmapper", "reader", "system")
EVENT_ACTORS = {
    BOOT_DONE: ("system",),
    TICK: ("scheduler",),
    SHOW_CONFIRMED: DEVICES,
    SHOW_ENDED: DEVICES,
    SHOW_FAILED: DEVICES,
    FAULT_RAISED: ("scheduler", "madmapper", "safety", "reader", "system"),
    CLEAR_FAULT: ("operator", "system"),
    CLOSING_DONE: ("system",),
    START_NOW: ("operator",),
    # "system": the engine's own Hold at showtime while an alert is open
    # (Jeff, 2026-10-26; schedule_service.Service.tick, alerthold.py).
    HOLD_ON: ("operator", "system"),
    RESUME: ("operator",),
    SKIP_NEXT: ("operator",),
    DELAY_NEXT: ("operator",),
    DELAY_REST: ("operator",),
    END_NIGHT: ("operator",),
    STOP_SHOW: ("operator",),
    EDIT_MOVE: ("operator",),
    EDIT_ADD: ("operator",),
    EDIT_REMOVE: ("operator",),
}
EVENTS = tuple(EVENT_ACTORS)
DELAY_CHOICES = (5, 10)

# The late rule (Jeff, 2026-11-01): a show is MISSED only when it is more
# than 2 minutes (120 s) late; within that it still starts, late. The setting
# late_grace_s keeps its name; when the rule file does not give one, this is
# the value. It was 15 s before (and 0 when the file left it out).
DEFAULT_LATE_GRACE_S = 120
# Show control turned on late (Jeff, 2026-11-19: "When you turn show control
# back on, if it's past the start time by even a second, it should not
# start"): a show already this many whole seconds past its start at the
# moment show control went on (Event.run_on_at) is MISSED, never started by
# the scheduler, whatever the late rule above allows. Start now, Resume and
# Start at a cue stay the operator's own presses.
RUN_ON_LATE_S = 1
# The press of Show control on is its moment (Jeff, 2026-11-19), as long as
# the show file is first seen running within this many seconds of the
# press; otherwise the first look that sees it running (a tick or the show
# runner's check, up to about a quarter second late) is the moment (the
# later time, fail closed).
RUN_ON_PRESS_GRACE_S = 10
RUN_OFF_AT_START = "MISSED (show control was off at its start time)"
# The late rule's ceiling (5 minutes). A bigger number in the rule file is
# refused with a sentence rather than quietly clamped: a silent clamp is a
# setting that says one thing and does another. A grace longer than the gap
# between shows lets a late show run into the next one's slot; the next show
# then waits for it and may be late itself (the save warning says so).
MAX_LATE_GRACE_S = 300

# Who may press things, until the operators file says otherwise.
DEFAULT_OPERATORS = ("Andy", "Jeff")

# What the night does when its last scheduled show is over (Jeff,
# 2026-11-14): "close" (the default, as before) fades the pixels to black
# at once; "idle" keeps the pixels on the idle look, with the flame cues
# zero, the lasers disarmed, the hazers off and MadMapper dark, until
# someone presses End of night (or the night hands over). The rule file's
# after_last_show; a file that leaves it out closes.
AFTER_CLOSE, AFTER_IDLE = "close", "idle"
AFTER_LAST_SHOW = (AFTER_CLOSE, AFTER_IDLE)
# Close for the night's detail when it is the End of night button (an
# operator's press while the idle look is held): any role (the engine's
# route asks for a sign-in, remote.Remote.end_of_night_press).
END_OF_NIGHT_DETAIL = "End of night"
# Who End of night names when nobody was signed in (users.UNSIGNED).
SIGNED_OUT_WHO = ("", "unsigned", "signed out")
# A Stop that ends the held idle look (schedule_service.halt_schedule): the
# same close as End of night, journaled as the Stop it was.
HELD_LOOK_STOP_DETAIL = "Stop"


def signed_out_who(who):
    """(True, the device or "") when `who` names nobody signed in: "", the
    users' "unsigned", "signed out", or Tailscale's "unsigned, <device>"
    (remote._actor); else (False, who). Pure."""
    who = str(who or "").strip()
    head, _, rest = who.partition(", ")
    if who.lower() in SIGNED_OUT_WHO:
        return True, ""
    if rest and head.lower() in SIGNED_OUT_WHO:
        return True, rest.strip()
    return False, who


# -------------------------------------------------------------- the rule --

class RuleError(ValueError):
    """The rule file is wrong. Carries every problem found, each a sentence."""

    def __init__(self, problems, where=""):
        self.problems = list(problems)
        head = f"{where}: " if where else ""
        if len(self.problems) == 1:
            msg = head + self.problems[0]
        else:
            msg = (head + f"{len(self.problems)} things are wrong with the "
                   f"schedule:\n  " + "\n  ".join(self.problems))
        super().__init__(msg)


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
RULE_KEYS = frozenset(("timezone", "season", "weekly", "exceptions",
                       "show_len_s", "guard_s", "late_grace_s", "version",
                       "soak_only", "after_last_show"))
SEASON_KEYS = frozenset(("first_date", "last_date"))
NIGHT_KEYS = frozenset(("first_start", "interval_min", "last_end"))

_TIME = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


@dataclass(frozen=True)
class NightRule:
    first_start: time
    interval_min: int
    last_end: time


@dataclass(frozen=True)
class Rule:
    timezone: str
    first_date: date
    last_date: date
    weekly: dict             # "thu" -> NightRule
    exceptions: dict         # date -> NightRule, or None for a closed night
    show_len_s: int
    guard_s: int
    late_grace_s: int = DEFAULT_LATE_GRACE_S
    version: int = 0
    tz: object = field(default=None, compare=False, repr=False)
    # AFTER_CLOSE or AFTER_IDLE (Jeff, 2026-11-14).
    after_last_show: str = AFTER_CLOSE
    # What parse_rule had to change to use the file at all (a value capped,
    # a weekday written twice), said first by rule_warnings.
    notes: tuple = field(default=(), compare=False, repr=False)


def zone(name):
    """The time zone, or a sentence saying why it is not there."""
    if not isinstance(name, str) or not name:
        raise RuleError(["timezone has to name a time zone, such as "
                         "\"America/Denver\"."])
    if zoneinfo is None:                  # pragma: no cover
        raise RuleError(["This Python has no time zone support, so the "
                         "schedule cannot run on it."])
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        raise RuleError([
            f"The time zone {name!r} is not known on this machine. Check the "
            f"spelling. On Windows, time zones come from the tzdata package, "
            f"and the schedule cannot run until it is installed."])


def _whole(v, name, low, high=None, unit="seconds"):
    """A whole number in range, or a sentence. True and 3.5 are not numbers
    of seconds, whatever JSON thinks."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) \
            or (isinstance(v, float) and not v.is_integer()):
        return None, f"{name} has to be a whole number of {unit}, not {v!r}."
    v = int(v)
    if v < low:
        return None, f"{name} is {v}, and it cannot be less than {low}."
    if high is not None and v > high:
        return None, f"{name} is {v}, and the most it can be is {high}."
    return v, None


def parse_time(text, name="time"):
    """'17:30' or '17:30:15' as a time of day, or ValueError with a sentence."""
    m = _TIME.match(text.strip()) if isinstance(text, str) else None
    if not m:
        raise ValueError(f"{name} has to be a time of day like \"17:30\", "
                         f"not {text!r}.")
    h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    if h > 23 or mi > 59 or s > 59:
        raise ValueError(f"{name} is {text!r}, which is not a time of day.")
    return time(h, mi, s)


def _date(text, name):
    try:
        if not isinstance(text, str):
            raise ValueError
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{name} has to be a date like \"2026-11-14\", "
                         f"not {text!r}.")


# Weekdays as an operator may write them: "thu", "Thu", "Thursday".
WEEKDAY_NAMES = {w: w for w in WEEKDAYS}
WEEKDAY_NAMES.update({full: w for w, full in zip(WEEKDAYS, (
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday"))})


# The longest a show, a guard or the gap between shows can be (review of
# PR #196: a show length of 1e14 s loaded, then every tick overflowed).
# Longer is capped to this, and said; it is not refused.
MAX_SPAN_S = 24 * 3600
# The season's furthest dates (a season from year 1 to 9999 ran off the
# calendar when the night before or after it was looked at).
SEASON_MIN = date(1971, 1, 1)
SEASON_MAX = date(9998, 12, 30)


def _capped(v, most, name, notes):
    if v is not None and v > most:
        notes.append(f"{name} is {v}, more than {most}; {most} is used. "
                     f"Saved as it is.")
        return most
    return v


def _night(doc, where, show_len_s, guard_s, problems, notes=None):
    if not isinstance(doc, dict):
        problems.append(f"{where} has to be a block with first_start, "
                        f"interval_min and last_end.")
        return None
    unknown = sorted(k for k in doc if k not in NIGHT_KEYS)
    if unknown:
        problems.append(f"{where}: {', '.join(repr(k) for k in unknown)} is "
                        f"not a setting a night has. It takes: "
                        f"{', '.join(sorted(NIGHT_KEYS))}.")
    missing = sorted(k for k in NIGHT_KEYS if k not in doc)
    if missing:
        problems.append(f"{where} is missing {', '.join(missing)}.")
        return None
    try:
        first = parse_time(doc["first_start"], f"{where} first_start")
        last = parse_time(doc["last_end"], f"{where} last_end")
    except ValueError as e:
        problems.append(str(e))
        return None
    interval, why = _whole(doc["interval_min"], f"{where} interval_min", 1,
                           unit="minutes")
    if why:
        problems.append(why)
        return None
    interval = _capped(interval, MAX_SPAN_S // 60, f"{where} interval_min",
                       [] if notes is None else notes)
    # Jeff, 2026-10-30: "Don't restrict the schedule in any way." A night
    # may start at any time of day and run past midnight (last_end at or
    # before first_start is on the next day); spacing that does not fit is
    # warned about (rule_warnings), never refused.
    return NightRule(first, interval, last)


def parse_rule(doc, where=""):
    """Validate a rule document and return a Rule, or raise RuleError naming
    every problem at once. Unknown keys fail loudly: a setting spelled wrong
    loads clean and silently does nothing, which is worse than missing."""
    if isinstance(doc, (str, bytes)):
        try:
            doc = json.loads(doc)
        except ValueError as e:
            raise RuleError([f"This is not readable JSON: {e}."], where)
    if not isinstance(doc, dict):
        raise RuleError(["The schedule has to be one JSON object."], where)
    problems = []
    unknown = sorted(k for k in doc if k not in RULE_KEYS)
    if unknown:
        problems.append(f"{', '.join(repr(k) for k in unknown)} is not a "
                        f"setting the schedule has. It takes: "
                        f"{', '.join(sorted(RULE_KEYS))}.")
    for k in ("timezone", "season", "weekly", "show_len_s", "guard_s"):
        if k not in doc:
            problems.append(f"The schedule is missing {k}.")
    soak_only = doc.get("soak_only", False)
    if soak_only is not True and soak_only is not False:
        # Written by the soak test only (schedule_service.load_rule refuses
        # it anywhere else). Only the JSON words true and false.
        problems.append(f"'soak_only' has to be true or false, not "
                        f"{soak_only!r}.")

    tz = None
    if "timezone" in doc:
        try:
            tz = zone(doc["timezone"])
        except RuleError as e:
            problems.extend(e.problems)

    show_len_s = guard_s = None
    grace = DEFAULT_LATE_GRACE_S
    version = 0
    notes = []
    if "show_len_s" in doc:
        show_len_s, why = _whole(doc["show_len_s"], "show_len_s", 1)
        if why:
            problems.append(why)
        show_len_s = _capped(show_len_s, MAX_SPAN_S, "show_len_s", notes)
    if "guard_s" in doc:
        guard_s, why = _whole(doc["guard_s"], "guard_s", 0)
        if why:
            problems.append(why)
        guard_s = _capped(guard_s, MAX_SPAN_S, "guard_s", notes)
    if "late_grace_s" in doc:
        grace, why = _whole(doc["late_grace_s"], "late_grace_s", 0,
                            MAX_LATE_GRACE_S)
        if why:
            if isinstance(doc["late_grace_s"], (int, float)) \
                    and not isinstance(doc["late_grace_s"], bool) \
                    and doc["late_grace_s"] > MAX_LATE_GRACE_S:
                why += (" A show that far behind its time does not start by "
                        "itself; the operator can press Start now.")
            problems.append(why)
            grace = DEFAULT_LATE_GRACE_S
    if "version" in doc:
        version, why = _whole(doc["version"], "version", 0, unit="saves")
        if why:
            problems.append(why)
            version = 0
    after = doc.get("after_last_show", AFTER_CLOSE)
    if after not in AFTER_LAST_SHOW:
        problems.append(f"after_last_show has to be \"close\" (go dark when "
                        f"the last show is over) or \"idle\" (keep the idle "
                        f"look until End of night), not {after!r}.")
        after = AFTER_CLOSE

    first_date = last_date = None
    season = doc.get("season")
    if "season" in doc:
        if not isinstance(season, dict):
            problems.append("season has to be a block with first_date and "
                            "last_date.")
        else:
            unknown = sorted(k for k in season if k not in SEASON_KEYS)
            if unknown:
                problems.append(f"season: {', '.join(repr(k) for k in unknown)}"
                                f" is not a setting the season has. It takes: "
                                f"first_date, last_date.")
            try:
                first_date = _date(season.get("first_date"),
                                   "season first_date")
                last_date = _date(season.get("last_date"), "season last_date")
            except ValueError as e:
                problems.append(str(e))
                first_date = last_date = None
            # A season that ends before it starts is warned about
            # (rule_warnings): only the date exceptions then have shows.
            if first_date and first_date < SEASON_MIN:
                notes.append(f"The season starts on {first_date}; "
                             f"{SEASON_MIN} is used. Saved as it is.")
                first_date = SEASON_MIN
            if last_date and last_date > SEASON_MAX:
                notes.append(f"The season ends on {last_date}; {SEASON_MAX} "
                             f"is used. Saved as it is.")
                last_date = SEASON_MAX

    weekly = {}
    if "weekly" in doc:
        if not isinstance(doc["weekly"], dict):
            problems.append("weekly has to be a block of weekdays, such as "
                            "\"thu\", \"fri\" and \"sat\".")
        else:
            for k0, v in doc["weekly"].items():
                k = WEEKDAY_NAMES.get(str(k0).strip().lower(), k0)
                if k not in WEEKDAYS:
                    problems.append(f"weekly: {k!r} is not a weekday. Use "
                                    f"{', '.join(WEEKDAYS)}.")
                    continue
                n = _night(v, f"weekly {k}", show_len_s, guard_s, problems,
                           notes)
                if n is not None:
                    if k in weekly:
                        # Review of PR #196: {"thu": A, "Thursday": B}.
                        notes.append(f"weekly: {k0!r} is {k} again; the "
                                     f"later one is used. Saved as it is.")
                    weekly[k] = n

    exceptions = {}
    exc = doc.get("exceptions", {})
    if not isinstance(exc, dict):
        problems.append("exceptions has to be a block of dates.")
        exc = {}
    for k, v in exc.items():
        try:
            d = _date(k, "An exception")
        except ValueError as e:
            problems.append(str(e))
            continue
        # An exception outside the season is used anyway: its date runs its
        # own hours (rule_warnings says so).
        if v is None:
            exceptions[d] = None
            continue
        n = _night(v, f"exception {d}", show_len_s, guard_s, problems, notes)
        if n is not None:
            exceptions[d] = n

    if problems:
        raise RuleError(problems, where)
    return Rule(timezone=doc["timezone"], first_date=first_date,
                last_date=last_date, weekly=weekly, exceptions=exceptions,
                show_len_s=show_len_s, guard_s=guard_s, late_grace_s=grace,
                version=version, tz=tz, notes=tuple(notes),
                after_last_show=after)


def rule_to_doc(rule):
    """The rule back as the JSON it came from, normalised."""
    def night(n):
        if n is None:
            return None
        return {"first_start": _hms(n.first_start),
                "interval_min": n.interval_min,
                "last_end": _hms(n.last_end)}
    doc = {
        "timezone": rule.timezone,
        "season": {"first_date": rule.first_date.isoformat(),
                   "last_date": rule.last_date.isoformat()},
        "weekly": {k: night(rule.weekly[k]) for k in WEEKDAYS
                   if k in rule.weekly},
        "exceptions": {d.isoformat(): night(n)
                       for d, n in sorted(rule.exceptions.items())},
        "show_len_s": rule.show_len_s,
        "guard_s": rule.guard_s,
        "late_grace_s": rule.late_grace_s,
        "version": rule.version,
    }
    if rule.after_last_show != AFTER_CLOSE:
        # Only when it is not the default, so every rule that leaves it
        # out keeps its fingerprint (rule_fingerprint): an update never
        # rebuilds tonight's list for a setting nobody made.
        doc["after_last_show"] = rule.after_last_show
    return doc


# ------------------------------------------------------------- expansion --

@dataclass(frozen=True)
class Plan:
    """One date, expanded. `source` says why it looks the way it does."""
    date: date
    source: str              # weekly, exception, closed, dark, off-season
    night: object            # the NightRule used, or None
    starts: tuple            # aware datetimes in the rule's zone
    why: str                 # a sentence for the page


def _wall(d, t, tz):
    """A wall clock time on a date, in the zone. A time that does not exist
    (inside the spring gap) comes out one hour later, which is what the wall
    clock will read; a time that happens twice (the autumn repeat) is the
    first one. Neither can happen with evening shows, but the rule is written
    for any hours."""
    return datetime.combine(d, t, tzinfo=tz).astimezone(timezone.utc) \
        .astimezone(tz)


def night_window(n, d, tz):
    """(first_start, last_end) of one night rule on date `d`, in UTC. A
    last_end at or before first_start is on the next day: the night runs
    past midnight (Jeff, 2026-10-30). Pure."""
    start = datetime.combine(d, n.first_start, tzinfo=tz).astimezone(
        timezone.utc)
    on = d + timedelta(days=1) if n.last_end <= n.first_start else d
    end = datetime.combine(on, n.last_end, tzinfo=tz).astimezone(
        timezone.utc)
    return start, end


def expand(rule, d, count_only=False):
    """The shows for one date. No I/O; the answer depends only on the rule and
    the date. Slots are first_start, then every interval_min in real elapsed
    time, and one is kept only if start + show_len_s + guard_s <= last_end,
    because last_end is when the last show must be finished."""
    wd = WEEKDAYS[d.weekday()]
    if d not in rule.exceptions and \
            not (rule.first_date <= d <= rule.last_date):
        return Plan(d, "off-season", None, (),
                    f"{d} is outside the season, so there are no shows.")
    if d in rule.exceptions:
        n = rule.exceptions[d]
        if n is None:
            return Plan(d, "closed", None, (),
                        f"{d} is closed by an exception in the schedule.")
        source, why = "exception", f"{d} has its own hours in the schedule."
    elif wd in rule.weekly:
        n = rule.weekly[wd]
        source, why = "weekly", f"{d} runs the usual {wd} hours."
    else:
        return Plan(d, "dark", None, (),
                    f"{d} is a {wd}, which is a dark night.")
    tz = rule.tz or zone(rule.timezone)
    start, end = night_window(n, d, tz)
    step = timedelta(minutes=n.interval_min)
    need = timedelta(seconds=rule.show_len_s + rule.guard_s)
    if count_only:
        # Only the first and last start, without the list (_night_span, on
        # every tick and across a long season: review of PR #196).
        if start + need > end:
            return None
        k = (end - need - start) // step
        return start, start + k * step
    out = []
    s = start
    while s + need <= end:
        out.append(s.astimezone(tz))
        s += step
    return Plan(d, source, n, tuple(out), why)


def expand_season(rule):
    """Every date of the season, expanded. For tests and for the page."""
    d, out = rule.first_date, []
    while d <= rule.last_date:
        out.append(expand(rule, d))
        d += timedelta(days=1)
    return out


def _night_span(rule, d):
    """(first show start, end of the last show and its guard) of the
    night of `d` from the rule, UTC; (None, None) with no shows. Pure."""
    plan = expand(rule, d, count_only=True)
    if plan is None or isinstance(plan, Plan):
        return None, None
    first, last = plan
    return first, last + timedelta(seconds=rule.show_len_s + rule.guard_s)


# How many nights of the season rule_warnings looks at for two nights
# running into each other.
SCAN_NIGHTS = 400


# How many date exceptions rule_warnings looks at (review B of PR #196:
# 100000 exceptions took over 20 s).
SCAN_EXCEPTIONS = 2000


def rule_warnings(rule, most=6):
    """Sentences for a schedule that is saved and used as it is, but has
    something an operator should know (Jeff, 2026-10-30: "Don't restrict
    the schedule in any way": what was refused is now said here). Never
    raises: a failure is itself a sentence (review B of PR #196: it was
    swallowed and the save said nothing). Pure."""
    try:
        return _rule_warnings(rule, most)
    except Exception as e:                       # noqa: BLE001
        return [f"The schedule could not be checked for warnings "
                f"({type(e).__name__}: {e}). It is saved and used as it "
                f"is; check its numbers."]


def _rule_warnings(rule, most):
    out = list(rule.notes)
    exc_all = sorted(rule.exceptions.items())
    exc = dict(exc_all[:SCAN_EXCEPTIONS])
    if len(exc_all) > SCAN_EXCEPTIONS:
        out.append(f"The schedule has {len(exc_all)} date exceptions; the "
                   f"first {SCAN_EXCEPTIONS} were checked for warnings. All "
                   f"of them are used.")
    need = rule.show_len_s + rule.guard_s
    nights = [(f"weekly {k}", rule.weekly[k]) for k in WEEKDAYS
              if k in rule.weekly]
    nights += [(f"exception {d}", n) for d, n in sorted(exc.items())
               if n is not None]
    for where, n in nights:
        if n.interval_min * 60 < need:
            out.append(
                f"{where}: shows overlap and can run late. They are "
                f"{n.interval_min} minutes apart; a show plus its guard is "
                f"{rule.show_len_s + rule.guard_s} s ({rule.show_len_s} s "
                f"and {rule.guard_s} s). A show more than "
                f"{rule.late_grace_s} s late is missed, so "
                f"lateness can add up from show to show. Saved as it is.")
        start, end = night_window(n, date(2000, 1, 3), timezone.utc)
        if (end - start).total_seconds() < need:
            out.append(
                f"{where}: from {_hm(n.first_start)} to {_hm(n.last_end)} "
                f"there is not room for one show ({rule.show_len_s} s plus "
                f"the {rule.guard_s} s guard), so that night has no shows. "
                f"Saved as it is.")
    if rule.last_date < rule.first_date:
        out.append(f"The season ends on {rule.last_date} before it starts "
                   f"on {rule.first_date}, so only the date exceptions have "
                   f"shows. Saved as it is.")
    for d, n in sorted(exc.items()):
        if not (rule.first_date <= d <= rule.last_date):
            out.append(f"The exception for {d} is outside the season "
                       f"({rule.first_date} to {rule.last_date}). "
                       + ("It runs its own hours on that date anyway."
                          if n is not None else
                          "That date has no shows anyway."))
    # One night's last show running into the next night's first show:
    # every night next to an exception, and the first SCAN_NIGHTS of the
    # season, each weekday said once (review of PR #196: a season to 2099
    # took 8 s, every save).
    tz = rule.tz or zone(rule.timezone)
    names = dict(zip(WEEKDAYS, ("Monday", "Tuesday", "Wednesday",
                                "Thursday", "Friday", "Saturday", "Sunday")))
    one = timedelta(days=1)
    dates = set()
    for e in exc:
        dates.update((e - one, e))
    lo, hi = sorted((rule.first_date, rule.last_date))
    d, k = lo - one, 0
    while d <= hi and k < SCAN_NIGHTS:
        dates.add(d)
        d += one
        k += 1
    scanned_all = d > hi
    seen, clash = set(), []
    need = timedelta(seconds=rule.show_len_s + rule.guard_s)
    for d in sorted(dates):
        plan = expand(rule, d)
        first = _next_night_first(rule, d)
        if not plan.starts or first is None:
            continue
        starts = [_utc(x) for x in plan.starts]
        # What really happens (night_reset): a show at or after the next
        # night's first show is MISSED when tonight hands over before it;
        # a show that starts before it but ends, with its guard, after it
        # makes that first show late, and MISSED if the lateness passes its
        # grace.
        after = [x for x in starts if x >= first]
        grace_td = timedelta(seconds=rule.late_grace_s)
        inside = [x for x in starts if x < first and x + need > first]
        # A show that starts as late as its grace allows ends that much
        # later (Jeff, 2026-11-01: up to 120 s late still starts).
        maybe = [x for x in starts if x < first and x + need <= first and
                 x + need + grace_td > first]
        if not after and not inside and not maybe:
            continue
        special = d in rule.exceptions or d + one in rule.exceptions
        key = d if special else WEEKDAYS[d.weekday()]
        if key in seen:
            continue
        seen.add(key)
        who = (f"The night of {d}" if special else
               f"A {names[WEEKDAYS[d.weekday()]]} night")

        def at_(x):
            return _hm(x.astimezone(tz).timetz())
        f_at = at_(first)
        # "Runs on time" only when no earlier show of tonight overruns it.
        on_time = ("" if inside else ", and the next night's first show "
                                     "runs on time")
        if after:
            many = len(after) > 1
            clash.append(
                f"{who} has {'shows' if many else 'a show'} at "
                f"{at_(after[0])}" +
                (f" to {at_(after[-1])}" if many else "") +
                f", at or after the next night's first show at {f_at}: "
                f"tonight hands over before {'them' if many else 'it'}, so "
                f"{'they' if many else 'it'} will be MISSED{on_time}. "
                f"Saved as it is; nothing is refused.")
        if inside:
            late = int((inside[-1] + need - first) // ONE_SECOND)
            grace = rule.late_grace_s
            if late > grace:
                fate = (f"so that first show will be MISSED (late by "
                        f"{fmt_span(late)}, more than its {grace} s grace)")
            else:
                fate = (f"so that first show starts late by "
                        f"{fmt_span(late)}, within its {grace} s grace, "
                        f"and is MISSED only if something else delays it "
                        f"further")
            clash.append(
                f"{who} has a show at {at_(inside[-1])} that ends, with its "
                f"guard, {fmt_span(late)} after the next night's first show "
                f"at {f_at}: the next night begins only once this one's "
                f"guard is over, {fate}. Saved as it is; nothing is "
                f"refused.")
        if maybe and not inside:
            x = maybe[-1]
            worst = int((x + need + grace_td - first) // ONE_SECOND)
            clash.append(
                f"{who} has a show at {at_(x)} that ends, with its guard, "
                f"just before the next night's first show at {f_at}; if it "
                f"starts as late as its {rule.late_grace_s} s grace allows "
                f"it ends {fmt_span(worst)} after it, and that first show "
                f"then starts late, or is MISSED if that is more than its "
                f"own grace. Saved as it is; nothing is refused.")
    if not scanned_all:
        clash.append(f"Nights running into each other were checked for the "
                     f"first {SCAN_NIGHTS} nights of the season only.")
    out += clash
    if len(out) > most:
        out = out[:most] + [f"And {len(out) - most} more like these."]
    return out


# -------------------------------------------------------- the late rule --

ONE_SECOND = timedelta(seconds=1)


def _utc(dt):
    """Every instant the machine keeps is in UTC. Python subtracts and
    compares two datetimes that share a zone as bare wall clock times, which
    is an hour wrong across a clock change; in UTC there is no such thing."""
    return dt.astimezone(timezone.utc)


def lateness_s(slot_start, now):
    """Whole seconds past the slot's start, rounded down.

    DESIGN CHOICE, for Jeff: a show is on time for the whole second it names.
    With late_grace_s 0, a show at 18:00:00 still starts at 18:00:00.999 and
    does not start at 18:00:01.000. Grace N widens that to the end of second
    N. Without this, a scheduler that looks a few times a second would
    almost never land on the exact instant, and grace 0 would mean never."""
    return (_utc(now) - _utc(slot_start)) // ONE_SECOND


def late_limit_s(grace_s, allowance_s=0):
    """How late a show may start, in whole seconds: the late grace, and for
    a show whose rig check (pre-roll) could only run at its time, the check's
    allowance on top, but never past DEFAULT_LATE_GRACE_S (Jeff, 2026-11-01:
    a show more than 2 minutes late is MISSED, full stop). So the allowance
    only helps a grace set below 120 s; a grace of 120 or more is the limit
    as it stands."""
    grace_s = int(grace_s)
    return max(grace_s, min(grace_s + max(0, int(allowance_s)),
                            DEFAULT_LATE_GRACE_S))


def may_fire(slot_start, now, grace_s):
    """The late rule. A slot fires only while now <= start + late_grace_s,
    counted in whole seconds (see lateness_s), and never before its start."""
    return 0 <= lateness_s(slot_start, now) <= grace_s


def fmt_span(seconds):
    """4m 12s. 1h 0m 5s. 12s. Never a colon: a colon reads as a time of day."""
    s = int(seconds)
    if s < 0:
        s = -s
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m {s}s"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def _hm(t):
    return t.strftime("%H:%M") if t.second == 0 else t.strftime("%H:%M:%S")


_hms = _hm


def clock(dt):
    """A time for a sentence: 18:00, or 18:00:07 when the seconds matter."""
    return _hm(dt.timetz())


# ------------------------------------------------------ the state machine --

@dataclass(frozen=True)
class Slot:
    n: int                   # the show number tonight, fixed once given
    start: datetime          # in UTC; shown in the rule's zone
    status: str = PENDING
    reason: str = ""
    origin: str = "rule"     # rule, edit (added tonight), operator (Start now)
    planned: object = None   # the start it had before tonight's edits
    fired_at: object = None
    confirmed_at: object = None   # timecode seen after the start
    ended_at: object = None
    paused_s: float = 0.0    # time spent paused, which moves its end later


# The presses that are taken whoever pressed them and wherever: see step().
# Stop (STOP_SHOW) is a halt like them: the deck's Stop with no operator
# chosen still stops the show.
ALWAYS_TAKEN = frozenset((HOLD_ON, STOP_SHOW))


@dataclass(frozen=True)
class Event:
    kind: str
    actor: str
    detail: str = ""         # what a device reported, in words
    minutes: int = 0         # Delay next / Delay the rest
    confirmed: bool = False  # Stop and End night
    show: int = 0            # which show an edit or an end is about
    at: str = ""             # a wall clock time for an edit, "18:25"
    screen: str = ""         # operator events: which screen, from config
    who: str = ""            # operator events: the operator's name
    # A press from the remote page (Jeff, 2026-10-07: no sign-in): `who`
    # names the surface ("Rack screen", "iPad at 10.20.0.44"), not a person
    # on the operator list, so the list check is not asked of it. Every
    # other rule (state, confirm, the screen named) applies as before.
    surface: bool = False
    # SHOW_FAILED only: the performer refused the start before it sent
    # anything to the rig (Run not pressed, auto_start off, the conductor
    # latched). Nothing started, so nothing is faded or stopped: the
    # failed start has no effects (Pico, 2026-10-23: a leftover schedule
    # with Run never pressed faded MadMapper every 15 minutes overnight).
    nothing_sent: bool = False
    # TICK only, filled in by the service (preroll.py, Jeff 2026-10-28):
    # show `late_show` may still start up to `late_ok_s` seconds past its
    # late grace, because its pre-roll could only run at its time (Run
    # pressed late, LTC Player started inside the window). It starts late
    # rather than without the check. Every other show keeps the grace.
    late_show: int = 0
    late_ok_s: int = 0
    # A TICK that only settles a night being handed over (schedule_service
    # _ensure_night): it may mark shows MISSED and finish what is over, but
    # never starts a show, so every start goes through the normal alert
    # hold, pre-roll and Stop checks (Jeff's rule; simulation review B of
    # PR #202).
    settle: bool = False
    # STOP_SHOW only (Jeff, 2026-11-19): False for Show control off, which
    # ends a live show as every Stop does but leaves the schedule OFF Hold,
    # so the night carries on to its next show (_stop_show_no_hold).
    hold: bool = True
    # TICK only, filled in by the service (Jeff, 2026-11-19): when show
    # control was last turned on (the service's own clock), or None when
    # this engine has no show control gate. A show RUN_ON_LATE_S or more
    # past its start at that moment is MISSED, never started (_sweep).
    run_on_at: object = None


@dataclass(frozen=True)
class Effect:
    kind: str
    show: int = 0
    seconds: float = 0.0


@dataclass(frozen=True)
class LogEvent:
    at: datetime             # local time with offset
    state: str               # the state the system was in
    to_state: str            # the state it is in afterwards
    actor: str
    action: str
    outcome: str             # done, refused, fired, missed, ...
    reason: str              # never blank
    show: int = 0
    screen: str = ""
    who: str = ""
    text: str = ""           # the plain English line for the journal

    def to_dict(self):
        return {"at": self.at.isoformat(timespec="seconds"),
                "state": self.state, "to_state": self.to_state,
                "actor": self.actor, "action": self.action,
                "outcome": self.outcome, "reason": self.reason,
                "show": self.show or None, "screen": self.screen or None,
                "who": self.who or None, "text": self.text}


@dataclass(frozen=True)
class Machine:
    date: date
    tz: object
    show_len_s: int
    guard_s: int
    late_grace_s: int
    state: str = BOOT
    slots: tuple = ()
    running: int = 0             # the show number running, 0 for none
    last_end: object = None      # when the last show ended, for guard_s
    paused_at: object = None     # when the running show was paused
    held_from: str = ""          # where Resume goes back to
    faults: tuple = ()           # FAULT is a flag: these are its sentences
    shows_started: int = 0
    night_end: object = None     # tonight's last_end, UTC; None when dark
    resumed_from: str = ""       # the state saved before a restart
    rule_id: str = ""            # which rule tonight was built from
    operators: tuple = DEFAULT_OPERATORS   # who may press things
    # The rig was left dark by a show stopped early (a Stop, a failed start,
    # a restart during a show) and nothing has brought a look back since.
    # Kept in tonight's file, so a restart stays dark too (Jeff: after a
    # stopped show the rig stays dark until the operator acts). Set and
    # cleared only by _enter.
    dark: bool = False
    # An operator pressed Close for the night tonight. Kept in tonight's
    # file and across every rebuild (a save, a restart), so a saved
    # schedule never opens the night again, even when nothing was left to
    # skip when it was pressed (review of PR #180). Set only by _end_night;
    # a new night starts without it. Start now still runs an extra show.
    closed_by_operator: bool = False
    # OFF because tonight had no shows at all when the scheduler started
    # (BOOT_DONE), so no closing ever ran and the rig was never blacked out
    # by one (review of PR #180, B1: a save on such a night came up dark
    # and said "The night had closed"). A schedule saved on it starts
    # tonight as a restart would (follow_rule). Cleared as soon as the
    # night leaves OFF; in memory only: a restart runs BOOT_DONE again.
    never_opened: bool = False
    # The first show of the NEXT night, UTC, from the rule when this night
    # was built (None when the next night has none). Not kept in tonight's
    # file: a restart builds it again. The hand over (night_reset) and the
    # warnings about a show that cannot fit before it read it (review of
    # PR #196, round 2).
    next_first: object = None
    # The schedule's Hold was put on by a Stop (Jeff, 2026-10-30): only an
    # operator's Resume (or a show started by hand) ends it, and it carries
    # over the nightly reset. Kept in tonight's file. True only while state
    # is HOLD: _enter clears it on leaving HOLD.
    stop_hold: bool = False
    # The rule's after_last_show (AFTER_CLOSE or AFTER_IDLE), from the rule
    # this night was built from. Not kept in tonight's file.
    after_last_show: str = AFTER_CLOSE
    # The night closed with the idle look held (after_last_show "idle"):
    # the pixels stay on the idle look until someone presses End of night
    # (Close for the night, accepted in OFF only while this is set), a
    # Stop, or the night hands over. Set and cleared only by _enter: True
    # only in CLOSING and OFF. Kept in tonight's file (written only when
    # true), so a restart holds it again only if it stood before.
    held_look: bool = False

    @property
    def fault(self):
        return bool(self.faults)

    def slot(self, n):
        for s in self.slots:
            if s.n == n:
                return s
        return None

    def pending(self):
        return sorted((s for s in self.slots if s.status == PENDING),
                      key=lambda s: (s.start, s.n))

    def next_slot(self):
        p = self.pending()
        return p[0] if p else None

    def delayed(self):
        """The show waiting after a Hold, or None. There is never more than
        one."""
        for s in self.slots:
            if s.status == DELAYED:
                return s
        return None

    def waiting(self):
        """Is any show still to come, scheduled or delayed?"""
        return self.next_slot() is not None or self.delayed() is not None

    def expected_end(self, now=None):
        """When the running show should finish: its start, its length, and
        every second it has spent paused (still counting while paused)."""
        s = self.slot(self.running)
        if s is None:
            return None
        paused = s.paused_s
        if self.paused_at is not None and now is not None:
            paused += max(0.0, (_utc(now) - self.paused_at) / ONE_SECOND)
        return s.fired_at + timedelta(seconds=self.show_len_s + paused)

    def hm(self, dt):
        """An instant as tonight's wall clock reads it: 18:20, and
        "00:30 (tomorrow)" once it is past midnight, on the next day
        (review of PR #196: a list that runs past midnight)."""
        local = dt.astimezone(self.tz)
        day = (local.date() - self.date).days
        # The autumn's repeated hour: the second 01:05 is said as such
        # (review B of PR #196).
        head = "the second " if getattr(local, "fold", 0) else ""
        return head + clock(local) + (
            " (tomorrow)" if day == 1 else f" ({local.date()})" if day else "")


@dataclass(frozen=True)
class Outcome:
    machine: Machine
    effects: tuple = ()
    log: tuple = ()
    refused: str = ""

    @property
    def accepted(self):
        return not self.refused


def new_night(rule, d):
    """A fresh machine for one date, in BOOT, with the rule's shows on it."""
    plan = expand(rule, d)
    slots = tuple(Slot(n=i + 1, start=_utc(s))
                  for i, s in enumerate(plan.starts))
    tz = rule.tz or zone(rule.timezone)
    end = (night_window(plan.night, d, tz)[1]
           if plan.night is not None else None)
    return Machine(date=d, tz=tz, show_len_s=rule.show_len_s,
                   guard_s=rule.guard_s, late_grace_s=rule.late_grace_s,
                   slots=slots, night_end=end, rule_id=rule_fingerprint(rule),
                   after_last_show=rule.after_last_show,
                   next_first=_next_night_first(rule, d))


def rule_fingerprint(rule):
    """What the rule says, as a short hash. The version number is left out,
    so a hand edit that forgot to bump it still counts as a change, and a
    save that changed nothing does not."""
    doc = rule_to_doc(rule)
    doc.pop("version", None)
    text = json.dumps(doc, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def runs_late(m, s):
    """True when a show still to come finishes, with its guard, after
    tonight's last_end. Allowed, because an operator may need to run late,
    but said out loud."""
    return (m.night_end is not None and s.status == PENDING and
            s.start + timedelta(seconds=m.show_len_s + m.guard_s)
            > m.night_end)


def clash_with_next_night(m, s):
    """How a show still to come meets what follows tonight: "after" (it
    starts at or after the next night's first show, so tonight hands over
    before it), "beyond" (it starts later than tonight's hold limit,
    hold_limit: it cannot hold the night either), "inside" (it ends, with
    its guard, after the next night's first show: that night begins only
    once this one's guard is over), "near" (it is inside the next night's
    preshow lead: that preshow begins only after it), or None. Pure."""
    if s.status != PENDING:
        return None
    if m.next_first is not None and s.start >= m.next_first:
        return "after"
    if s.start > hold_limit(m):
        return "beyond"
    if m.next_first is None:
        return None
    if s.start + timedelta(seconds=m.show_len_s + m.guard_s) > m.next_first:
        return "inside"
    if (s.planned is not None or s.origin != "rule") and \
            s.start >= m.next_first - timedelta(seconds=PRESHOW_LEAD_S):
        # Only a show an operator moved or added: the rule's own shows
        # are the rule's business (rule_warnings).
        return "near"
    return None


def clash_warnings(m):
    """Sentences for every show still to come that cannot be fitted into
    tonight's hand over. Said, never refused (Jeff, 2026-10-30)."""
    out = []
    for s in m.pending():
        how = clash_with_next_night(m, s)
        if how == "after":
            out.append(
                f"Show {s.n} at {m.hm(s.start)} is at or after the next "
                f"night's first show at {m.hm(m.next_first)}, so tonight "
                f"hands over before it and show {s.n} will be missed.")
        elif how == "beyond":
            out.append(
                f"Show {s.n} at {m.hm(s.start)} is more than "
                f"{int(EDIT_DAY_LIMIT.total_seconds() // 3600)} hours after "
                f"tonight's last show ends ({m.hm(hold_limit(m) - EDIT_DAY_LIMIT)}), "
                f"so tonight hands over before it and show {s.n} will be "
                f"missed.")
        elif how == "inside":
            late = int((s.start + timedelta(
                seconds=m.show_len_s + m.guard_s) - m.next_first) // ONE_SECOND)
            out.append(
                f"Show {s.n} at {m.hm(s.start)} ends, with its guard, "
                f"{fmt_span(late)} after the next night's first show at "
                f"{m.hm(m.next_first)}, so that show can be missed: the next "
                f"night begins only once this one's guard is over.")
        elif how == "near":
            out.append(
                f"Show {s.n} at {m.hm(s.start)} is inside the "
                f"{fmt_span(PRESHOW_LEAD_S)} before the next night's first "
                f"show at {m.hm(m.next_first)}, so that night's preshow "
                f"begins only after show {s.n} and its guard.")
    return out


def late_warnings(m):
    return [f"Show {s.n} at {m.hm(s.start)} finishes after tonight's "
            f"last_end of {m.hm(m.night_end)}, so the night runs late."
            for s in m.pending() if runs_late(m, s)] + clash_warnings(m)


def _local(m, now):
    return now.astimezone(m.tz)


class _Tx:
    """Collects one transition's changes. Local to `step`; never escapes."""

    def __init__(self, m, ev, now):
        self.m0 = m
        self.m = m
        self.ev = ev
        self.when = now
        self.effects = []
        self.log = []

    def set_slot(self, n, **kw):
        slots = tuple(replace(s, **kw) if s.n == n else s
                      for s in self.m.slots)
        self.m = replace(self.m, slots=slots)

    def note(self, action, outcome, reason, text, show=0, actor=None,
             state=None):
        ev = self.ev
        actor = actor or ev.actor
        op = actor == "operator"
        self.log.append(LogEvent(
            at=_local(self.m, self.when), state=state or self.m0.state,
            to_state=self.m.state, actor=actor, action=action,
            outcome=outcome, reason=reason, show=show,
            screen=ev.screen if op else "", who=ev.who if op else "",
            text=text))

    def note_actor(self):
        return "operator" if self.ev.actor == "operator" else "scheduler"

    def _set_state(self, state):
        # Only _enter calls this, so no state is ever entered without the
        # effects that belong to it.
        self.m = replace(self.m, state=state)

    def done(self):
        # Every log line records where the machine ended up, even the ones
        # written before the last state change in this transition.
        final = self.m.state
        log = tuple(replace(e, to_state=final) for e in self.log)
        return Outcome(self.m, tuple(self.effects), log)


def _operator_name(ev):
    return ev.who or "The operator"


def _pressed(ev, what):
    """"Andy pressed Stop on the Rack screen", or, with no operator chosen,
    "Stop pressed on the Rack screen with no operator chosen"."""
    if ev.who.strip():
        return f"{ev.who.strip()} pressed {what}{_screen(ev)}"
    return f"{what} pressed{_screen(ev)} with no operator chosen"


def _refuse(m, ev, now, sentence):
    op = ev.actor == "operator"
    le = LogEvent(at=_local(m, now), state=m.state, to_state=m.state,
                  actor=ev.actor, action=ev.kind, outcome="refused",
                  reason=sentence, screen=ev.screen if op else "",
                  who=ev.who if op else "",
                  text=f"{_who(ev)} {_verb(ev)} was refused. {sentence}")
    return Outcome(m, (), (le,), sentence)


def _who(ev):
    if ev.actor == "operator":
        return _operator_name(ev) + "'s"
    return {"scheduler": "The scheduler's", "madmapper": "MadMapper's",
            "safety": "The safety process's", "reader": "The wire reader's",
            "system": "The system's"}[ev.actor]


def _verb(ev):
    return {
        BOOT_DONE: "start up", TICK: "clock tick",
        SHOW_CONFIRMED: "show running report",
        SHOW_ENDED: "show ended report", SHOW_FAILED: "show failed report",
        FAULT_RAISED: "fault report", CLEAR_FAULT: "clear fault",
        CLOSING_DONE: "closing finished report", START_NOW: "Start now",
        HOLD_ON: "Hold", RESUME: "Resume", SKIP_NEXT: "Skip next",
        DELAY_NEXT: f"Delay next +{ev.minutes}",
        DELAY_REST: f"Delay the rest of the night +{ev.minutes}",
        END_NIGHT: (END_OF_NIGHT_DETAIL if ev.detail == END_OF_NIGHT_DETAIL
                    else "Close for the night"),
        STOP_SHOW: "Stop",
        EDIT_MOVE: "move of a show", EDIT_ADD: "added show",
        EDIT_REMOVE: "removal of a show",
    }[ev.kind]


def _check_event(ev):
    if not isinstance(ev, Event):
        raise TypeError("step() takes an Event")
    if ev.kind not in EVENT_ACTORS:
        raise ValueError(f"{ev.kind!r} is not an event the scheduler knows. "
                         f"It knows: {', '.join(EVENTS)}.")
    if not ev.actor:
        raise ValueError(f"The {ev.kind} event has no actor. Every event says "
                         f"who did it: {', '.join(ACTORS)}.")
    if ev.actor not in ACTORS:
        raise ValueError(f"{ev.actor!r} is not an actor. It has to be one of "
                         f"{', '.join(ACTORS)}.")
    if ev.actor not in EVENT_ACTORS[ev.kind]:
        raise ValueError(f"A {ev.kind} event cannot come from {ev.actor}; it "
                         f"comes from {', '.join(EVENT_ACTORS[ev.kind])}.")


def _aware(now):
    if not isinstance(now, datetime) or now.tzinfo is None \
            or now.utcoffset() is None:
        raise ValueError("now has to be a datetime with a time zone. A bare "
                         "time is ambiguous on the night the clocks change.")
    return now


def _guard_left(m, now):
    """Seconds still to wait after the previous show before another may
    start, or 0."""
    if m.last_end is None:
        return 0
    left = (m.last_end + timedelta(seconds=m.guard_s) - now) / ONE_SECOND
    return max(0.0, left)


def _in_preshow_lead(m, now):
    """True once `now` is within PRESHOW_LEAD_S of the first show, which is
    whatever `next_slot()` says while nothing tonight has happened yet (the
    only time this is asked). None if there is no show left to be first."""
    nxt = m.next_slot()
    return nxt is not None and \
        now >= nxt.start - timedelta(seconds=PRESHOW_LEAD_S)


def _closing_effects(held=False):
    if held:
        # after_last_show "idle": flames zero and MadMapper faded and
        # stopped as at any closing, the pixels kept on the idle look.
        return [Effect(ZERO_FLAME_CUES), Effect(STOP_CONDUCTOR),
                Effect(FADE_VIDEO_OUT, seconds=CLOSING_FADE_S),
                Effect(IDLE_LOOK_HELD)]
    return [Effect(ZERO_FLAME_CUES), Effect(STOP_CONDUCTOR),
            Effect(FADE_PIXELS, seconds=CLOSING_FADE_S), Effect(BLACKOUT)]


def _holds_idle(m, dark):
    """Does a closing that starts now keep the idle look (after_last_show
    "idle")? Never after a Stop, a failed start or a cut show left the rig
    dark (`dark`, the night's flag before the closing), and never once an
    operator pressed Close for the night or End of night. A restart in
    CLOSING or OFF holds it again only if it was held before (Jeff: a
    restart must never light what was dark)."""
    if m.after_last_show != AFTER_IDLE or dark or closed_by_operator(m):
        return False
    if m.resumed_from in (CLOSING, OFF):
        return m.held_look
    return True


def _abort_effects(n):
    """A show stopped early, faded whole: used by Abort (from SHOW or
    PAUSED), a start that failed, and a restart during a show. From PAUSED
    the lasers are already blanked; blanking again is harmless."""
    return [Effect(ZERO_FLAME_CUES, show=n), Effect(BLANK_LASERS, show=n),
            Effect(FADE_MUSIC_OUT, show=n, seconds=ABORT_FADE_S),
            Effect(FADE_VIDEO_OUT, show=n, seconds=ABORT_FADE_S),
            Effect(FADE_PIXELS, show=n, seconds=ABORT_FADE_S),
            Effect(STOP_CONDUCTOR, show=n)]


def _stays_dark(state, after_stop):
    """Arriving in `state` after a stopped show asks for no look at all:
    the one place the choice above is read."""
    return bool(after_stop and not INTERMISSION_AFTER_A_STOPPED_SHOW
                and state in (STANDBY, HOLD))


# What arriving in each state asks for. The ONE place states are entered:
# IDLE is the preshow look; STANDBY is the intermission timeline running; HOLD
# keeps the intermission running; SHOW starts the show; CLOSING fades out,
# stops MadMapper, blacks out and zeroes the flame cues; OFF asks for nothing.
def entry_effects(state, show=0, after_stop=False, resume=False,
                  held=False):
    if state == IDLE:
        return [Effect(PRESHOW_LOOK)]
    if state == PAUSED:
        # Flames and lasers first, because they are the ones that must not
        # linger; then the freeze, then the music.
        return [Effect(ZERO_FLAME_CUES, show=show),
                Effect(BLANK_LASERS, show=show),
                Effect(FREEZE_SHOW, show=show),
                Effect(FADE_MUSIC_OUT, show=show)]
    if state == SHOW and resume:
        return [Effect(RESUME_SHOW, show=show), Effect(FADE_MUSIC_IN, show=show),
                Effect(UNBLANK_LASERS, show=show)]
    if state in (STANDBY, HOLD):
        if _stays_dark(state, after_stop):
            return []
        return [Effect(INTERMISSION)]
    if state == SHOW:
        return [Effect(START_SHOW, show=show)]
    if state == CLOSING:
        return _closing_effects(held)
    return []


def _enter(tx, state, show=0, after_stop=False, resume=False, held=None):
    """Change state and add the effects that belong to arriving there.
    Also the one place `dark` is decided: true only while the state was
    entered after a stopped show and so asked for no look of its own. And
    the one place `held_look` is: decided on entering CLOSING (_holds_idle,
    or `held` when the caller already knows), kept in OFF, cleared in
    every other state."""
    if state == CLOSING:
        if held is None:
            held = _holds_idle(tx.m, tx.m.dark)
        held = bool(held)
    else:
        held = state == OFF and tx.m.held_look
    tx._set_state(state)
    if state != OFF and tx.m.never_opened:
        tx.m = replace(tx.m, never_opened=False)
    if tx.m.held_look != held:
        tx.m = replace(tx.m, held_look=held)
    tx.effects.extend(entry_effects(state, show, after_stop, resume, held))
    dark = _stays_dark(state, after_stop)
    if tx.m.dark != dark:
        tx.m = replace(tx.m, dark=dark)
    if state != HOLD and tx.m.stop_hold:
        tx.m = replace(tx.m, stop_hold=False)


def _after_show(tx, abort=False, stopped=False, hold=False,
                stop_hold=True):
    """Where a show that has just finished, or been stopped, leaves the
    night. `stopped` is a show cut short (Abort, a failed start). `hold`
    is an operator's Stop (Jeff, 2026-10-30): with a show still to come it
    leaves the schedule on HOLD, dark, so nothing starts by itself until
    Resume (or an explicit Start now); with none left it leaves the night
    as an Abort does (STANDBY, and the next tick closes it)."""
    m = tx.m
    if hold and m.waiting():
        # stop_hold False: an operator's Hold that was on (a show paused,
        # then Show control off) stays an operator's Hold.
        tx.m = replace(tx.m, held_from=STANDBY, stop_hold=stop_hold)
        _enter(tx, HOLD, after_stop=stopped)
    elif abort or m.waiting():
        # Abort stays in STANDBY even when no show is left; the next tick
        # closes the night if so.
        _enter(tx, STANDBY, after_stop=stopped)
    else:
        # A show stopped short (a failed last start) never leaves the idle
        # look held: the night closes dark, as before.
        _enter(tx, CLOSING, held=False if stopped else None)


# Start now's two reasons. Jeff, 2026-10-02: Start now runs an EXTRA show;
# it never jumps the next scheduled slot early (that was the 2026-09-23
# STARTED_EARLY reason, now gone). A show waiting after a Hold (DELAYED) is
# still the one Start now starts.
DELAYED_START = "DELAYED START (operator hold)"
EXTRA_SHOW = "EXTRA SHOW (operator)"
# Start at a cue (play_from.py, part 2; Jeff, 2026-10-31): START_NOW whose
# detail starts with this is a start at a saved cue. It is ALWAYS an extra
# show ("every play-from counts as an extra show"), never the delayed one;
# a delayed show is then overtaken, as by any other show that starts
# (_fire: MISSED, "show N was started instead"). Everything else is Start
# now's (one show, then a Stop's Hold comes back; refused while a show is
# up or an Abort stands).
PLAY_FROM_DETAIL = "from the cue "
# Close for the night's reason on every show it skipped. A saved schedule
# never opens such a night again (rebuild_night).
CLOSED_BY_OPERATOR = "SKIPPED (operator, Close for the night)"
# A time a saved schedule gave a night already closed with Close for the
# night. A later save drops such a row when its time left the schedule, so
# saves never pile them up (review of PR #180, F3).
CLOSED_SAVED = ("SKIPPED (the night had been closed with Close for the "
                "night before this time was saved)")


def _fire(tx, s, reason="FIRED"):
    """Start one show. `reason` is FIRED for the schedule, or one of Start
    now's two reasons."""
    now = tx.when
    operator = reason != "FIRED"
    tx.set_slot(s.n, status=RUNNING, reason=reason, fired_at=now)
    tx.m = replace(tx.m, running=s.n, shows_started=tx.m.shows_started + 1,
                   held_from="", paused_at=None)
    _enter(tx, SHOW, show=s.n)
    if operator:
        what = {DELAYED_START: f"the delayed show {s.n}, planned for "
                               f"{clock(_local(tx.m, s.start))}",
                EXTRA_SHOW: f"an extra show, {s.n}"}[reason]
        cue = str(getattr(tx.ev, "detail", "") or "")
        if cue.startswith(PLAY_FROM_DETAIL):
            text = (f"{_operator_name(tx.ev)} pressed Start at a cue"
                    f"{_screen(tx.ev)}. Started {what}, {cue}, at "
                    f"{clock(_local(tx.m, now))}.")
        else:
            text = (f"{_operator_name(tx.ev)} pressed Start now"
                    f"{_screen(tx.ev)}. Started {what}, at "
                    f"{clock(_local(tx.m, now))}.")
        nxt = tx.m.next_slot()
        if reason == EXTRA_SHOW and nxt is not None:
            text += (f" Show {nxt.n} at {clock(_local(tx.m, nxt.start))} "
                     f"stays where it is.")
    else:
        late = lateness_s(s.start, now)
        text = (f"Show {s.n} started on schedule at "
                f"{clock(_local(tx.m, s.start))}"
                + (f", {late} s after its time." if late else "."))
    tx.note(START_NOW if operator else "fire", "fired", reason, text,
            show=s.n, actor="operator" if operator else "scheduler")
    # A show that was waiting after a Hold has now been overtaken.
    d = tx.m.delayed()
    if d is not None and d.n != s.n:
        why = f"MISSED (show {s.n} started on schedule)" if not operator \
            else f"MISSED (show {s.n} was started instead)"
        tx.set_slot(d.n, status=MISSED, reason=why)
        tx.note("miss", "missed", why,
                f"The delayed show {d.n} will not run: show {s.n} started "
                f"instead.", show=d.n, actor=tx.note_actor())


def _screen(ev):
    return f" on the {ev.screen}" if ev.screen else ""


def _miss(tx, s, why):
    tx.set_slot(s.n, status=MISSED, reason=why)
    tx.note("miss", "missed", why,
            f"Show {s.n} at {clock(_local(tx.m, s.start))} did not start: "
            f"{why}. It will not start by itself; Start now is still there.",
            show=s.n, actor="scheduler")


# A show missed while an older version's Abort latch stood said this; a
# saved list may still carry it as a MISSED show's reason.
LATCHED_MISSED = "MISSED (aborted, not Reset)"


def _hold_back(tx, s, extra=0):
    """A show's time passed during a Hold, or while an extra show started
    with Start now was in the way (`extra` is that show's number): it waits
    instead of being missed. Only the most recent one waits; an earlier one
    still waiting is MISSED."""
    old = tx.m.delayed()
    if old is not None:
        why = "MISSED (on hold, a later show was delayed)"
        tx.set_slot(old.n, status=MISSED, reason=why)
        tx.note("miss", "missed", why,
                f"Show {old.n} at {clock(_local(tx.m, old.start))} will not "
                f"run: a later show's time has also passed during the Hold, "
                f"and only the most recent one waits.", show=old.n,
                actor="scheduler")
    if extra:
        why = f"DELAYED (extra show {extra} was in the way)"
        cause = (f"the extra show {extra}, started with Start now, was "
                 f"still running or inside its {tx.m.guard_s} s guard")
    else:
        why = "DELAYED (on hold)"
        cause = "the Hold"
    tx.set_slot(s.n, status=DELAYED, reason=why)
    tx.note("delay", "delayed", why,
            f"Show {s.n} at {clock(_local(tx.m, s.start))} is delayed by "
            f"{cause}. It waits, and starts only when someone presses Start "
            f"now.", show=s.n, actor="scheduler")


def _extra_in_the_way(m):
    """The number of the extra show (Start now, Jeff 2026-10-02) that is
    running, or whose guard is still counting because it was the last show
    to end; 0 if none. A scheduled show whose time passes because of it is
    DELAYED, not MISSED: the operator chose the extra show, so the operator
    chooses what happens to the show it pushed aside."""
    if m.running:
        s = m.slot(m.running)
        return s.n if s is not None and s.origin == "operator" else 0
    if m.last_end is None:
        return 0
    for s in m.slots:
        if s.ended_at == m.last_end and s.origin == "operator":
            return s.n
    return 0


def _sweep(tx, held=None):
    """Walk the pending shows against the clock: mark what has passed,
    fire at most one that is due. Used by BOOT_DONE and TICK. `held` says
    whether the time passed during a Hold (a paused show is a Hold too)."""
    now = tx.when
    if held is None:
        held = tx.m.state in (HOLD, PAUSED)
    for s in tx.m.pending():
        late = lateness_s(s.start, now)
        if late < 0:
            break
        state = tx.m.state
        on_at = tx.ev.run_on_at
        if on_at is not None and not held and \
                lateness_s(s.start, on_at) >= RUN_ON_LATE_S:
            # Show control came on after this show's time: never started
            # by the scheduler, even inside the late rule (Jeff,
            # 2026-11-19).
            _miss(tx, s, RUN_OFF_AT_START)
            continue
        grace = tx.m.late_grace_s
        if tx.ev.late_show and tx.ev.late_show == s.n:
            grace = late_limit_s(grace, tx.ev.late_ok_s)
        if late > grace:
            if held:
                _hold_back(tx, s)
                continue
            in_guard = state in (BOOT, IDLE, STANDBY) and \
                _guard_left(tx.m, s.start
                            + timedelta(seconds=tx.m.late_grace_s)) > 0
            extra = _extra_in_the_way(tx.m) \
                if state == SHOW or in_guard else 0
            if extra:
                _hold_back(tx, s, extra=extra)
                continue
            if state == SHOW:
                why = f"MISSED (show {tx.m.running} was running)"
            elif in_guard:
                why = (f"MISSED (inside the {tx.m.guard_s} s guard after the "
                       f"previous show)")
            elif tx.ev.late_show == s.n and tx.ev.late_ok_s:
                # Its rig check could only run at its time (the service
                # gave this tick its allowance) and had not let it start
                # by the limit: say so, not only how late (Windows stress
                # round 3, 2026-11-10).
                why = (f"MISSED (late by {fmt_span(late)}: the rig check "
                       f"before it took the time, and a show more than "
                       f"{fmt_span(grace)} late is not started)")
            else:
                why = f"MISSED (late by {fmt_span(late)})"
            _miss(tx, s, why)
            continue
        # Inside the window. Only a waiting machine fires, and only if the
        # guard after the previous show has run out. A settling tick never
        # fires: the show stays PENDING for the normal tick (or the hand
        # over's own MISSED).
        if tx.ev.settle:
            break
        if state in (IDLE, STANDBY) and _guard_left(tx.m, now) == 0:
            _fire(tx, s)
        break


# BOOT_DONE's detail when a schedule saved on a night that never opened
# starts it (follow_rule): its journal line says so, not "started".
SAVED_START = "a schedule was saved on a night that had no shows"


def _boot_done(m, ev, now):
    tx = _Tx(m, ev, now)
    if not m.slots:
        _enter(tx, OFF)
        tx.m = replace(tx.m, never_opened=True)
        tx.note(BOOT_DONE, "done", "no shows tonight",
                f"The scheduler started. There are no shows on "
                f"{m.date}, so it is off for the night.")
        return tx.done()
    was = m.resumed_from
    cut = bool(was and m.running)
    if cut:
        # The program stopped during a show. Nothing is playing now (ltcplay
        # is the clock), so that show is over: FAULT, the rig made safe, and
        # the guard counted from now so the next show cannot crowd it.
        n = m.running
        why = "FAULT (ltcplay restarted during the show)"
        tx.set_slot(n, status=FAULT, reason=why, ended_at=now)
        tx.m = replace(tx.m, running=0, last_end=now,
                       faults=tx.m.faults + (
                           f"Show {n} was cut off when ltcplay restarted.",))
        tx.effects.extend(_abort_effects(n))
        tx.note(BOOT_DONE, "fault", why,
                f"ltcplay restarted during show {n}. The show is over and "
                f"marked FAULT; flame cues zeroed, lasers blanked, the show "
                f"faded to black and MadMapper stopped.", show=n)
    tx.m = replace(tx.m, resumed_from="")
    # Anything already past its window is MISSED before choosing a state,
    # which is the restart rule: a reboot at 18:04 marks 18:00 MISSED and
    # waits for 18:20. It never starts a show here; the first TICK does, and
    # only inside the window. A restored night goes through the same rule;
    # one that was on hold treats the time it was down as more Hold.
    tx.m = replace(tx.m, paused_at=None)
    _sweep(tx, held=(was == HOLD))
    # A restart never brings back a look a stopped show took away: if the
    # rig was dark before it (a Stop, a failed start, a show cut by an
    # earlier restart, and nobody has acted since), it stays dark until an
    # operator acts or the next show starts (Jeff's rule; before 2026-10-02
    # a restart brought the intermission loop back on its own).
    dark = cut or m.dark
    stayed = ""
    if not tx.m.waiting():
        # The idle look is held again only as _holds_idle says: with the
        # night's own flags, from before this start.
        _enter(tx, CLOSING, held=_holds_idle(
            replace(tx.m, resumed_from=was, held_look=m.held_look), dark))
        why = "every show tonight has already passed"
    elif was == HOLD:
        tx.m = replace(tx.m, held_from=STANDBY)
        _enter(tx, HOLD, after_stop=dark)
        why = "it was on hold before the restart"
    elif any(s.status != PENDING for s in tx.m.slots):
        _enter(tx, STANDBY, after_stop=dark)
        why = "shows have already passed tonight"
    elif dark:
        # Every show is still to come, but the rig was left dark: no
        # preshow look and no intermission loop, the rig waits dark.
        _enter(tx, STANDBY, after_stop=True)
        why = ("the rig was left dark, so it waits dark rather than "
               "showing the preshow look")
    elif _in_preshow_lead(tx.m, now):
        _enter(tx, STANDBY)
        why = (f"within {fmt_span(PRESHOW_LEAD_S)} of the first show, so the "
               f"intermission loop runs rather than the preshow look")
    else:
        _enter(tx, IDLE)
        why = "before the first show"
    if tx.m.dark and not cut:
        stayed = (" The rig stays dark, as it was before the restart: the "
                  "last show was stopped early and nobody has acted since. "
                  "The next show, or an operator, brings it back.")
    if tx.m.held_look:
        stayed += (" " + HELD_LOOK_WORDS)
    nxt = tx.m.next_slot()
    head = ("The scheduler restarted and picked up tonight's list as it was"
            if was else "Tonight started from the schedule just saved"
            if ev.detail == SAVED_START else "The scheduler started")
    tx.note(BOOT_DONE, "done", why,
            f"{head}, in {tx.m.state}: {why}."
            + (f" Next is show {nxt.n} at {clock(_local(m, nxt.start))}."
               if nxt else "") + stayed)
    return tx.done()


def _tick(m, ev, now):
    if m.state in (CLOSING, OFF):
        return Outcome(m)
    tx = _Tx(m, ev, now)
    before = tx.m.state
    # A delayed show keeps the night open on its own (Jeff, 2026-10-01): it
    # is never auto-missed or auto-closed just because midnight came and
    # went. It waits for Start now, or for the operator to Close for the
    # night, until the nightly reset (NIGHT_RESET, Jeff, 2026-10-03), where
    # the service closes the night with close_at_reset.
    _sweep(tx)
    st = tx.m.state
    if st in (IDLE, STANDBY) and not tx.m.waiting():
        _enter(tx, CLOSING)
        tx.note("close", "done", "no more shows tonight",
                "The last show of the night has gone by. " + (
                    HELD_CLOSING_WORDS if tx.m.held_look else
                    "Closing: flame cues to zero, MadMapper stopped, pixels "
                    "faded, blackout."),
                actor="scheduler")
    elif before == IDLE and st == IDLE and \
            any(s.status == MISSED and s.reason not in PAST_REASONS
                for s in tx.m.slots):
        # A time a saved schedule put in the past (PAST_REASONS) is not a
        # show going by: the save never changes the look (review of PR
        # #180).
        # The first show went by without starting; the night is under way.
        _enter(tx, STANDBY)
        tx.note("standby", "done", "the first show was missed",
                "Waiting for the next show with the intermission running.",
                actor="scheduler")
    elif before == IDLE and st == IDLE and _in_preshow_lead(tx.m, now):
        # The first show is close enough now that the intermission loop
        # takes over from the preshow look (Jeff, 2026-10-01).
        nxt = tx.m.next_slot()
        _enter(tx, STANDBY)
        tx.note("standby", "done",
                f"within {fmt_span(PRESHOW_LEAD_S)} of the first show",
                f"The intermission loop starts: show {nxt.n} is "
                f"{fmt_span(lateness_s(now, nxt.start))} away.",
                actor="scheduler")
    return tx.done()


def _pause_so_far(tx):
    """Seconds the running show has been paused this time, never below
    zero. A clock set back during a pause would make it negative, which
    would pull the show's end earlier; it is taken as 0 and said out loud."""
    m = tx.m
    if m.paused_at is None:
        return 0.0
    raw = (tx.when - m.paused_at) / ONE_SECOND
    if raw < 0:
        tx.note("clock", "clock stepped back", "clock stepped back during a "
                "pause",
                f"The clock went back by about {-raw:.0f} s while show "
                f"{m.running} was paused, so this pause counts as 0 s.",
                show=m.running, actor="system")
        return 0.0
    return raw


def _show_stopped(m, ev, now, status, reason, text, effects, abort=False,
                  stopped=None, hold=False, stop_hold=True):
    tx = _Tx(m, ev, now)
    n = m.running
    s = m.slot(n)
    paused = s.paused_s + _pause_so_far(tx)
    tx.set_slot(n, status=status, reason=reason, ended_at=now,
                paused_s=paused)
    tx.m = replace(tx.m, running=0, last_end=now, paused_at=None)
    if status == FAULT:
        tx.m = replace(tx.m, faults=tx.m.faults + (text,))
    tx.effects.extend(effects)
    _after_show(tx, abort=abort,
                stopped=bool(effects) if stopped is None else stopped,
                hold=hold, stop_hold=stop_hold)
    tx.note(ev.kind, status.lower(), reason, text, show=n)
    return tx.done()


def _show_ended(m, ev, now):
    if ev.show and ev.show != m.running:
        return _refuse(m, ev, now, f"The report is about show {ev.show}, but "
                                   f"show {m.running} is the one running.")
    d = f" ({ev.detail})" if ev.detail else ""
    return _show_stopped(m, ev, now, DONE, f"DONE{d}",
                         f"Show {m.running} finished at "
                         f"{clock(_local(m, now))}{d}.", [])


def _show_confirmed(m, ev, now):
    s = m.slot(m.running)
    if ev.show and ev.show != m.running:
        return _refuse(m, ev, now, f"The report is about show {ev.show}, but "
                                   f"show {m.running} is the one running.")
    if s.confirmed_at is not None:
        return _refuse(m, ev, now, f"Show {s.n} was already confirmed "
                                   f"running.")
    tx = _Tx(m, ev, now)
    tx.set_slot(s.n, confirmed_at=now)
    late = (now - s.fired_at) / ONE_SECOND
    tx.note(SHOW_CONFIRMED, "done", "running",
            f"Show {s.n} is running: {ev.actor} confirmed it {late:.1f} s "
            f"after the start was sent.", show=s.n)
    return tx.done()


def _show_failed(m, ev, now):
    """The show did NOT start: the start went out and it never confirmed
    (for example no timecode after start). Only then is a show stopped by a
    fault. A fault DURING a confirmed show is FAULT_RAISED: it sets the flag
    and the show keeps running, because a show that loses MadMapper midway
    free runs to its end (bench tests 3 and 5)."""
    s = m.slot(m.running)
    if ev.show and ev.show != m.running:
        return _refuse(m, ev, now, f"The report is about show {ev.show}, but "
                                   f"show {m.running} is the one running.")
    if s.confirmed_at is not None:
        return _refuse(m, ev, now,
                       f"Show {s.n} has already started. A problem during a "
                       f"show is reported as a fault and the show keeps "
                       f"running.")
    what = ev.detail or "no reason given"
    after = lateness_s(s.fired_at, now)
    if after > CONFIRM_WINDOW_S:
        # Too late to be a failed start. Refused as a show failure and
        # recorded as a fault instead: the flag goes up, nothing is stopped.
        tx = _Tx(m, ev, now)
        sentence = (f"A failed start for show {s.n} was reported "
                    f"{fmt_span(after)} after the start, past the "
                    f"{CONFIRM_WINDOW_S} s window, so it is not treated as a "
                    f"failed start. It is recorded as a fault and show "
                    f"{s.n} keeps running.")
        tx.m = replace(tx.m, faults=tx.m.faults + (what,))
        tx.note(SHOW_FAILED, "recorded as a fault",
                f"too late for a failed start: {what}",
                f"{sentence} {ev.actor} said: {what}.", show=s.n)
        return tx.done()
    if ev.nothing_sent:
        # Refused before anything went out: no effects at all, and the
        # night waits as it does after any failed start (no look of its
        # own), so nothing is sent for it either.
        return _show_stopped(
            m, ev, now, FAULT, f"FAULT ({what})",
            f"Show {m.running} did not start: {what}. Reported by "
            f"{ev.actor}. Slot marked FAULT. {NOTHING_SENT_TO_RIG} Nothing "
            f"is latched: Start now works at once, and the next show is "
            f"still attempted.", [], stopped=True)
    return _show_stopped(
        m, ev, now, FAULT, f"FAULT ({what})",
        f"Show {m.running} did not start: {what}. Reported by {ev.actor}. "
        f"Slot marked FAULT; flame cues zeroed, lasers blanked, the show "
        f"faded to black and MadMapper stopped. {FAILED_START_NOT_DISARMED} "
        f"Nothing is latched: Start now works at once, and the next show is "
        f"still attempted.",
        _abort_effects(m.running))


def _fault_raised(m, ev, now):
    tx = _Tx(m, ev, now)
    what = ev.detail or f"{ev.actor} reported a fault with no detail"
    tx.m = replace(tx.m, faults=tx.m.faults + (what,))
    during = (f" Show {m.running} keeps running." if m.state == SHOW else "")
    tx.note(FAULT_RAISED, "flagged", what,
            f"Fault from {ev.actor}: {what}.{during} The schedule carries "
            f"on.")
    return tx.done()


def _clear_fault(m, ev, now):
    tx = _Tx(m, ev, now)
    tx.m = replace(tx.m, faults=())
    tx.note(CLEAR_FAULT, "done", "fault acknowledged",
            f"{_operator_name(ev) if ev.actor == 'operator' else 'The system'}"
            f" cleared the fault flag{_screen(ev)}.")
    return tx.done()


def _closing_done(m, ev, now):
    tx = _Tx(m, ev, now)
    _enter(tx, OFF)
    if tx.m.held_look:
        tx.note(CLOSING_DONE, "done", "the idle look is held",
                "Closing finished. The scheduler is off until tomorrow. "
                + HELD_LOOK_WORDS)
        return tx.done()
    tx.note(CLOSING_DONE, "done", "the rig is dark",
            "Closing finished. The scheduler is off until tomorrow.")
    return tx.done()


def _start_now(m, ev, now):
    """Start now has no restriction except that it does nothing while a show
    is running or paused (refused in step). It ignores guard_s, and it works
    straight after a Stop. It starts the DELAYED show if there is one;
    otherwise it inserts an EXTRA show and runs it now.

    Jeff, 2026-10-02: Start now runs an extra show. The next scheduled slot
    stays where it is and fires normally, subject to the usual rules: if
    the extra show is still running, or its guard_s is still counting,
    when that slot's time passes, the slot is DELAYED (the same state a
    Hold leaves a show in, see _extra_in_the_way) and waits for Start now.
    This replaces the 2026-09-23 behavior, where Start now with a show
    still to come started that show early (STARTED_EARLY) and used up its
    slot.

    Start now inside the 2 minute guard after a show needs no cooldown:
    decided (Jeff, 2026-10-03). The extra show and the guard as built
    stand."""
    tx = _Tx(m, ev, now)
    d = m.delayed()
    if d is not None and not str(ev.detail or "").startswith(
            PLAY_FROM_DETAIL):
        _fire(tx, d, DELAYED_START)
    else:
        n = max((s.n for s in m.slots), default=0) + 1
        tx.m = replace(tx.m, slots=tx.m.slots + (
            Slot(n=n, start=now, origin="operator"),))
        _fire(tx, tx.m.slot(n), EXTRA_SHOW)
    return tx.done()


def _hold(m, ev, now):
    # ev.detail, when set, is an announcement's own claim wording (see
    # schedule_service.hold_for_announcement), so the journal reads as
    # held FOR the announcement -- naming it, the operator and the screen
    # -- rather than as an indistinguishable operator Hold press (review
    # round 2, 2026-09-26: audit15_journal_noise2.py). Empty (the default,
    # every operator's own Hold press) keeps the original wording exactly.
    tx = _Tx(m, ev, now)
    if m.state == SHOW:
        # Hold during a show pauses it where it is (Jeff, 2026-09-23).
        n = m.running
        tx.m = replace(tx.m, paused_at=now)
        _enter(tx, PAUSED, show=n)
        if ev.detail:
            text = (f"{_operator_name(ev)} {ev.detail}. Show {n} is held "
                    f"for it: flame cues zeroed, lasers blanked, music "
                    f"fading out. Resume carries on from there.")
        else:
            text = (f"{_pressed(ev, 'Hold')} during "
                    f"show {n}. The show is paused at its current frame: "
                    f"flame cues zeroed, lasers blanked, music fading out. "
                    f"Resume carries on from there.")
        tx.note(HOLD_ON, "paused", "PAUSED (operator hold)", text, show=n)
        return tx.done()
    stop = str(ev.detail or "").startswith(STOP_HOLD_DETAILS)
    tx.m = replace(tx.m, held_from=m.state, stop_hold=stop)
    # A Stop's Hold is dark (cold review of #191 round 2, item 5): no look
    # is asked for; the engine takes the idle look down with the
    # conductor's Stop. Resume clears the dark flag (the rig stays dark
    # until the next show starts: nothing brings the intermission back).
    _enter(tx, HOLD, after_stop=stop)
    if ev.detail:
        text = (f"{_operator_name(ev)} {ev.detail}. No show starts by "
                f"itself until Resume; a show whose time passes meanwhile "
                f"is delayed and waits for Start now.")
    else:
        text = (f"{_pressed(ev, 'Hold')}. No show "
                f"starts by itself until Resume; a show whose time passes "
                f"meanwhile is delayed and waits for Start now.")
    tx.note(HOLD_ON, "done", "schedule on hold", text)
    return tx.done()


def _resume(m, ev, now):
    tx = _Tx(m, ev, now)
    if m.state == PAUSED:
        n = m.running
        paused = _pause_so_far(tx)
        tx.set_slot(n, paused_s=m.slot(n).paused_s + paused)
        tx.m = replace(tx.m, paused_at=None)
        _enter(tx, SHOW, show=n, resume=True)
        tx.note(RESUME, "resumed", f"RESUMED (paused {fmt_span(paused)})",
                f"{_operator_name(ev)} pressed Resume{_screen(ev)}. Show {n} "
                f"carries on from where it froze after {fmt_span(paused)} "
                f"paused; it now ends at "
                f"{clock(_local(tx.m, tx.m.expected_end()))}.", show=n)
        return tx.done()
    if m.state == HOLD:
        # A show whose late limit passed during the Hold waits (DELAYED),
        # as a tick on the Hold would have made it, even when no tick ran
        # since: Resume never hands the next tick a show to call MISSED
        # (final review of #199). Still on HOLD here, so nothing fires.
        _sweep(tx, held=True)
    back = m.held_from if m.held_from in (IDLE, STANDBY) else STANDBY
    if back == IDLE and (any(s.status != PENDING for s in m.slots) or
                          _in_preshow_lead(m, now)):
        # Either a show has already happened, or the Hold ran long enough
        # that the first show is now inside the preshow lead: either way
        # Resume lands in the intermission, not the preshow look.
        back = STANDBY
    tx.m = replace(tx.m, held_from="")
    _enter(tx, back)
    nxt, d = tx.m.next_slot(), tx.m.delayed()
    tx.note(RESUME, "done", "schedule resumed",
            f"{_operator_name(ev)} pressed Resume{_screen(ev)}."
            + (f" The delayed show {d.n} still waits for Start now."
               if d else "")
            + (_resume_words(tx, nxt, now)
               if nxt else " There are no more scheduled shows tonight."))
    return tx.done()


RESUME_MARGIN_S = 5


def _resume_starts_next(tx, nxt, now):
    """What the next tick will do with `nxt` after this Resume, as far as
    the engine can tell: "yes" (a state a show starts from, no guard
    left, and more than RESUME_MARGIN_S of its late limit left), "close" (the same but within RESUME_MARGIN_S of
    the limit: it may still start, or be MISSED a second later), or "no".
    Delta reviews of PR #202: Resume at exactly 120 s said "starts now" and
    the show was MISSED a tick later."""
    m = tx.m
    late = lateness_s(nxt.start, now)
    if (m.state not in (IDLE, STANDBY) or nxt.status != PENDING or
            _guard_left(m, now) != 0 or not 0 <= late <= m.late_grace_s):
        return "no"
    return "yes" if late <= m.late_grace_s - RESUME_MARGIN_S else "close"


def _resume_words(tx, nxt, now):
    m = tx.m
    how = _resume_starts_next(tx, nxt, now)
    at = clock(_local(m, nxt.start))
    if how == "yes":
        return (f" Show {nxt.n}, due at {at}, is still inside its late "
                f"limit and starts at the next tick, "
                f"{lateness_s(nxt.start, now)} s late, unless something "
                f"else holds it (an open alert, show control, the rig check).")
    if how == "close":
        return (f" Show {nxt.n}, due at {at}, is close to its limit "
                f"({lateness_s(nxt.start, now)} s late of "
                f"{m.late_grace_s}) and may still start at the next tick.")
    return f" Next on the schedule is show {nxt.n} at {at}."


def _need_next(m, ev, now):
    nxt = m.next_slot()
    if nxt is None:
        return None, _refuse(m, ev, now, "There is no show still to come "
                                         "tonight.")
    return nxt, None


def _skip_next(m, ev, now):
    """Skips the delayed show if one is waiting, since that is the one that
    would run next; otherwise the next scheduled show."""
    nxt = m.delayed()
    if nxt is None:
        nxt, bad = _need_next(m, ev, now)
        if bad:
            return bad
    tx = _Tx(m, ev, now)
    tx.set_slot(nxt.n, status=SKIPPED, reason="SKIPPED (operator)")
    tx.note(SKIP_NEXT, "done", "SKIPPED (operator)",
            f"{_operator_name(ev)} pressed Skip next{_screen(ev)}. Show "
            f"{nxt.n} at {clock(_local(m, nxt.start))} will not run.",
            show=nxt.n)
    return tx.done()


def _spacing_problem(m, slots, moved, now):
    """A sentence if any show this edit touched would start too close to its
    neighbour, or in the past; None if the night still works. Only pairs that
    involve a moved show are judged, so an edit is never refused over a
    problem it did not make."""
    need = timedelta(seconds=m.show_len_s + m.guard_s)
    guard = timedelta(seconds=m.guard_s)
    length = timedelta(seconds=m.show_len_s)
    for s in slots:
        if s.n in moved and s.start <= now:
            return (f"Show {s.n} would be at {clock(_local(m, s.start))}, "
                    f"which has already passed.")
        # A show may be moved or added past midnight (Jeff, 2026-10-30:
        # "Don't restrict the schedule in any way"); the night stays open
        # until it has run (night_reset with the machine).
    seq = sorted((s for s in slots if s.status in (PENDING, RUNNING)),
                 key=lambda s: (s.start if s.status == PENDING
                                else s.fired_at, s.n))
    for a, b in zip(seq, seq[1:]):
        if a.n not in moved and b.n not in moved:
            continue
        a_start = (a.fired_at + timedelta(seconds=a.paused_s)
                   if a.status == RUNNING else a.start)
        if b.start < a_start + need:
            return (f"Show {b.n} at {clock(_local(m, b.start))} would start "
                    f"before show {a.n} has finished and its "
                    f"{m.guard_s} s guard has run out. It can be no earlier "
                    f"than {clock(_local(m, a_start + need))}.")
    if m.last_end is not None and not m.running:
        first = next((s for s in seq if s.status == PENDING), None)
        if first is not None and first.n in moved \
                and first.start < m.last_end + guard:
            return (f"Show {first.n} at {clock(_local(m, first.start))} "
                    f"would start inside the {m.guard_s} s guard after the "
                    f"last show.")
    return None


def _note_clash(tx, m_before):
    """Journal every show an edit or a Delay has just made meet the next
    night's first show (clash_with_next_night). Allowed, never silent."""
    was = {s.n: clash_with_next_night(m_before, s)
           for s in m_before.pending()}
    for s in tx.m.pending():
        how = clash_with_next_night(tx.m, s)
        if how is None or was.get(s.n) == how:
            continue
        text = [w for w in clash_warnings(tx.m)
                if w.startswith(f"Show {s.n} at ")][0]
        tx.note(tx.ev.kind, "clashes with the next night",
                "CLASHES WITH THE NEXT NIGHT", text + " Allowed.", show=s.n)


def _note_late(tx, m_before):
    """Journal every show an edit has just pushed past last_end. Allowed, and
    never silent."""
    _note_clash(tx, m_before)
    was = {s.n for s in m_before.pending() if runs_late(m_before, s)}
    for s in tx.m.pending():
        if runs_late(tx.m, s) and s.n not in was:
            end = s.start + timedelta(seconds=tx.m.show_len_s)
            tx.note(tx.ev.kind, "runs late",
                    f"RUNS LATE (past last_end {tx.m.hm(tx.m.night_end)})",
                    f"Show {s.n} at {tx.m.hm(s.start)} now finishes at "
                    f"{tx.m.hm(end)}, and with its {tx.m.guard_s} s guard "
                    f"that is after tonight's last_end of "
                    f"{tx.m.hm(tx.m.night_end)}. Allowed; the night runs "
                    f"late.", show=s.n)


def _shift(m, slots, which, minutes):
    d = timedelta(minutes=minutes)
    return tuple(replace(s, start=s.start + d,
                         planned=s.planned or s.start)
                 if s.n in which else s for s in slots)


def _delay(m, ev, now, rest):
    if ev.minutes not in DELAY_CHOICES:
        return _refuse(m, ev, now, f"A delay is +5 or +10 minutes, not "
                                   f"{ev.minutes!r}.")
    nxt, bad = _need_next(m, ev, now)
    if bad:
        return bad
    which = {s.n for s in m.pending()} if rest else {nxt.n}
    slots = _shift(m, m.slots, which, ev.minutes)
    hi = edit_window(m.date, m.tz)[1]
    far = [x.n for x in slots if x.n in which and x.start > hi]
    if far:
        return _refuse(m, ev, now,
                       f"Show {far[0]} would move past the furthest time a "
                       f"night's list can hold ("
                       f"{MAX_EDIT_AHEAD.days // 366} years after tonight). "
                       f"Move it to an earlier day first.")
    why = _spacing_problem(m, slots, which, now)
    if why:
        if not rest:
            why += (" Delay the rest of the night moves every show after it "
                    "as well.")
        return _refuse(m, ev, now, why)
    tx = _Tx(m, ev, now)
    tx.m = replace(tx.m, slots=slots)
    reason = f"DELAYED (operator, +{ev.minutes} min)"
    for n in sorted(which):
        tx.note(ev.kind, "done", reason,
                f"Show {n} moved from "
                f"{clock(_local(m, m.slot(n).start))} to "
                f"{clock(_local(m, tx.m.slot(n).start))}.", show=n)
    head = ("Delay the rest of the night" if rest else "Delay next")
    tx.note(ev.kind, "done", reason,
            f"{_operator_name(ev)} pressed {head} +{ev.minutes}"
            f"{_screen(ev)}. {len(which)} show(s) moved later.",
            show=0 if rest else nxt.n)
    _note_late(tx, m)
    return tx.done()


# Jeff, 2026-09-27: on Abort the flame cues go to zero AND every flame group
# is disarmed at once. The wording below (the journal line and the Abort
# confirm question say every flame group is disarmed) is decided (Jeff,
# 2026-10-03). The engine performs nothing, so its own line says
# who does the disarm; schedule_service.py replaces this sentence with what
# the show conductor really did when one is attached, so the journal never
# says a disarm happened that did not, or that none did when one was sent.
NOTHING_DISARMED = ("Every flame group is to be disarmed at once as well; "
                    "the show conductor does that, and none is attached "
                    "here, so nothing was disarmed.")
# Jeff's ruling 1, 2026-10-12: a show that fails to start leaves every
# flame group AS IT IS (no disarm; this reverses 2026-10-03's "disarm the
# flame units while we are troubleshooting"), and latches nothing: Start
# now stays allowed. The engine raises an alert (alerts.py) so a person is
# told. The same sentence with or without a show conductor: neither
# disarms.
FAILED_START_NOT_DISARMED = (
    "No flame group is disarmed: every group stays as it was (Jeff, "
    "2026-10-12), and the alert on the rack screen waits for an "
    "Acknowledge.")
NOTHING_SENT_TO_RIG = (
    "Nothing was sent to the rig for it: no fade, no blank, no MadMapper "
    "or BEYOND command and no flame cue, and every flame group stays as it "
    "was.")


def _stop_show_no_hold(m, ev, now):
    """Show control turned off during a show (Jeff, 2026-11-19: "Show
    Control Off should do everything it does now except put the schedule
    on Hold"): the show ends exactly as a Stop ends it (the same Abort
    sequence, nothing latched), but the schedule is NOT put on Hold. With
    a show still to come the night waits in STANDBY, dark; with none left
    it stays STANDBY and the next tick closes it, as after an Abort. A
    show that was PAUSED (an operator's Hold pressed during it) ends onto
    that Hold, dark, still the operator's Hold (not a Stop's): a Hold that
    was on stays on. A show whose time comes while show control is off is
    refused by the show runner, which sends nothing to the rig."""
    n = m.running
    who = ev.who.strip() or "Someone, with no operator chosen,"
    paused = m.state == PAUSED
    return _show_stopped(
        m, ev, now, ABORTED, "STOPPED (show control turned off)",
        f"{who} turned show control off{_screen(ev)} during show {n}. "
        f"Flame cues zeroed and lasers blanked; music, video and pixels "
        f"fading to black over {ABORT_FADE_S:g} s, then MadMapper stopped. "
        f"Nothing is latched. "
        + ("The Hold that was on stays on: no show starts by itself until "
           "Resume." if paused and m.waiting() else
           "The schedule is not on Hold: the night carries on, and no show "
           "starts while show control is off."),
        _abort_effects(n), abort=True, hold=paused, stop_hold=False)


def _stop_show(m, ev, now):
    """Stop during a show (every Stop: a screen's double tap, an iPad, the
    Stream Deck's Stop held): the show ends now, faded to dark, and
    nothing is latched. Stop also holds (Jeff, 2026-10-30): with a show
    still to come the schedule goes on HOLD, dark (held_from STANDBY), so
    no later show starts by itself until Resume; Run is left alone. After
    the last show of the night it leaves the night STANDBY and dark, and
    the next tick closes it (review of #130, 2). The engine disarms the
    flame groups and lasers itself before this and journals how that went,
    so this line claims only what the scheduler does. The slot's status is
    ABORTED (a show cut short), its reason STOPPED (operator Stop)."""
    if not ev.hold:
        return _stop_show_no_hold(m, ev, now)
    n = m.running
    held = m.waiting()
    return _show_stopped(
        m, ev, now, ABORTED, "STOPPED (operator Stop)",
        f"{_pressed(ev, 'Stop')} during show {n}. Flame cues zeroed and "
        f"lasers blanked; music, video and pixels fading to black over "
        f"{ABORT_FADE_S:g} s, then MadMapper stopped. Nothing is latched. "
        + (f"The schedule is on Hold: no show starts by itself until "
           f"Resume; a show whose time passes meanwhile is delayed and "
           f"waits for Start now." if held else
           f"There are no more shows tonight, so the night closes; the "
           f"Stop's Hold stands until Resume, so no show starts by itself "
           f"on a later night."),
        # Never straight to closing, and on HOLD while a show is still to
        # come.
        _abort_effects(n), abort=True, hold=True)


def _end_night(m, ev, now):
    if m.state == OFF:
        return _end_held_look(m, ev, now)
    tx = _Tx(m, ev, now)
    skipped = []
    for s in m.pending() + ([m.delayed()] if m.delayed() else []):
        tx.set_slot(s.n, status=SKIPPED, reason=CLOSED_BY_OPERATOR)
        skipped.append(s.n)
    tx.m = replace(tx.m, held_from="", closed_by_operator=True)
    _enter(tx, CLOSING)
    for n in skipped:
        tx.note(END_NIGHT, "skipped", CLOSED_BY_OPERATOR,
                f"Show {n} will not run: the night was closed.", show=n)
    tx.note(END_NIGHT, "done", "night closed by the operator",
            f"{_operator_name(ev)} pressed Close for the night"
            f"{_screen(ev)}. "
            f"{len(skipped)} show(s) skipped. Closing: flame cues to zero, "
            f"MadMapper stopped, pixels faded, blackout.")
    return tx.done()


def _end_held_look(m, ev, now):
    """End of night (Jeff, 2026-11-14): the idle look held after the last
    show ends. The night closes again as Close for the night closes it:
    flame cues zero, MadMapper stopped, the pixels faded to black, then
    OFF until the hand over. Marked closed by the operator, so a restart
    or a saved schedule never holds or opens it again. Only in OFF while
    the look is held (step refuses it otherwise)."""
    tx = _Tx(m, ev, now)
    tx.m = replace(tx.m, closed_by_operator=True, held_from="")
    _enter(tx, CLOSING, held=False)
    # The route asks for a sign-in when users are set up (Jeff,
    # 2026-11-28); with none, anyone may press it: the journal names who,
    # or says nobody was signed in. A Stop that ends
    # the look is journaled as the Stop it was.
    what = ("Stop" if ev.detail == HELD_LOOK_STOP_DETAIL else
            END_OF_NIGHT_DETAIL)
    anon, who = signed_out_who(ev.who)
    by = (f"{what} was pressed{_screen(ev)}, signed out (nobody was signed "
          f"in{', from ' + who if who else ''})" if anon else
          f"{who} pressed {what}{_screen(ev)}")
    tx.note(END_NIGHT, "done", "the held idle look ended",
            f"{by}. The idle look held since the last show ends: flame cues "
            f"to zero, MadMapper stopped, pixels faded, blackout. The "
            f"scheduler is off until the next night.")
    return tx.done()


# The held idle look in words, for the journal (after_last_show "idle").
HELD_CLOSING_WORDS = ("Closing with the idle look held (after_last_show is "
                      "idle): flame cues to zero, lasers disarmed, hazers "
                      "off, MadMapper faded and stopped; the pixels stay on "
                      "the idle look.")
HELD_LOOK_WORDS = ("The pixels stay on the idle look until someone presses "
                   "End of night (a signed-in person, tap twice; it signs "
                   "everyone out), or a Stop, or the night hands over to the next "
                   "one. Flame cues, lasers, hazers and MadMapper were "
                   "switched off at the closing; nothing here turns them "
                   "on again.")


RESET_MISSED = f"MISSED (still waiting at the {reset_words()} nightly reset)"


def night_of(now, tz, rule=None, m=None):
    """Which night `now` belongs to: its local calendar date from the
    nightly reset on, the day before until then (Jeff, 2026-10-03). Read on
    the local wall clock, so on a night the clocks change the reset is still
    the first instant the wall clock reads NIGHT_RESET or later (in the
    spring gap, the first instant after it). Pure.

    With the `rule` (and the machine `m` on the scheduler, when it is one
    of those nights) the hand over is night_reset's: the night before runs
    on past 2 AM while one of its shows still has to run, and the next
    night begins earlier when its first show is earlier (Jeff,
    2026-10-30: shows between midnight and 2 AM)."""
    now = _utc(_aware(now))
    local = now.astimezone(tz)
    if rule is None:
        if local.time() < NIGHT_RESET:
            return local.date() - timedelta(days=1)
        return local.date()
    for back in (2, 1):
        y = local.date() - timedelta(days=back)
        live = m if m is not None and m.date == y else None
        if now < night_reset(y, tz, rule, live):
            return y
    # Today's night may hand over before midnight, when tomorrow's first
    # show is early enough that its preshow starts tonight (review B of PR
    # #196: a first show at 00:10 had no preshow).
    today = local.date()
    live = m if m is not None and m.date == today else None
    if now >= night_reset(today, tz, rule, live):
        return today + timedelta(days=1)
    return today


NEXT_NIGHT_LOOK = 8


def _next_night_first(rule, d):
    """The first show of the first LATER night that has shows (up to
    NEXT_NIGHT_LOOK days on), UTC, or None (delta review of PR #196: a dark
    night let this night swallow the one after). Pure."""
    one = timedelta(days=1)
    for k in range(1, NEXT_NIGHT_LOOK + 1):
        first, _e = _night_span(rule, d + k * one)
        if first is not None:
            return first
    return None


def hold_limit(m):
    """How late a show of this night's list may start and still hold the
    night open: its last planned end (or the 2 AM reset, whichever is
    later) plus EDIT_DAY_LIMIT, the same window a time typed without a day
    may land in. A show further out never holds the night: it is warned
    about when typed and missed out loud at the hand over (delta review of
    PR #196: a date years ahead). Pure."""
    base = _utc(datetime.combine(m.date + timedelta(days=1), NIGHT_RESET,
                                 tzinfo=m.tz))
    end = m.night_end if m.night_end is not None else base
    return max(base, end) + EDIT_DAY_LIMIT


def _next_reset_after(t, tz):
    """The first NIGHT_RESET (local) strictly after the instant `t`."""
    local = _utc(t).astimezone(tz)
    r = _utc(datetime.combine(local.date(), NIGHT_RESET, tzinfo=tz))
    if r <= _utc(t):
        r = _utc(datetime.combine(local.date() + timedelta(days=1),
                                  NIGHT_RESET, tzinfo=tz))
    return r


def night_reset(d, tz, rule=None, m=None):
    """The instant the night of `d` closes: NIGHT_RESET, local, on the next
    calendar day. A reset inside the spring gap comes out as the first
    instant after it, the same instant night_of moves on at. Pure.

    With the `rule` it is where the night of `d` hands over to the next
    (Jeff, 2026-10-30, replacing the fixed reset): 2 AM as before, later
    while a show of the night still has to run (the end of its last show
    and guard, from the rule, and from the machine `m` when given: a show
    delayed or moved still to come, or running), and earlier when the
    next night's first show is earlier (its preshow, PRESHOW_LEAD_S before
    it), but never before this night's own shows have run. It never drops
    a planned show of the night and never starts one early."""
    base = _utc(datetime.combine(d + timedelta(days=1), NIGHT_RESET,
                                 tzinfo=tz))
    if rule is None:
        return base
    _first, end = _night_span(rule, d)
    nxt = _next_night_first(rule, d)
    hold = None
    dl = None
    if m is not None:
        # The machine is the night: what it still has to run decides, not
        # the file's hours (review B of PR #196: a night closed with Close
        # for the night, or with its late shows skipped, held the next
        # night back until its planned end). Nothing left to run: over.
        end = None
        need = timedelta(seconds=m.show_len_s + m.guard_s)
        limit = hold_limit(m)
        for s in m.slots:
            if s.status == PENDING:
                if s.start > limit:
                    # Too far out to hold the night (a date days or years
                    # ahead): warned when typed, missed at the hand over.
                    continue
                if nxt is not None and s.start >= nxt:
                    # At or after the next night's first show: this night
                    # cannot hold the next one back for it (review of PR
                    # #196, round 2: "18:10 tomorrow" held Thursday open
                    # all Friday and Friday's shows were missed). It is
                    # warned about when typed, and missed out loud at the
                    # hand over (close_unrun_at_handover).
                    continue
                # Until it can no longer start: its time, the late grace
                # it may still start inside, and then its length and guard
                # (simulation review B of PR #202: a night handed over
                # while a show could still start inside its grace).
                e = s.start + need + timedelta(seconds=m.late_grace_s)
            elif s.status == RUNNING and m.running == s.n:
                e = m.expected_end(s.fired_at or s.start) + \
                    timedelta(seconds=m.guard_s)
            else:
                continue
            end = e if end is None else max(end, e)
        if m.last_end is not None:
            # The last show that ran still has its guard: the next night's
            # first show never starts inside it (review of PR #196, round
            # 2: Friday's 00:18 show started 40 s into Thursday's guard).
            tail = m.last_end + timedelta(seconds=m.guard_s)
            end = tail if end is None else max(end, tail)
        dl = m.delayed()
        if dl is not None:
            # A show delayed (a Hold) waits for Start now and holds the
            # night open, as far as the next 2 AM after its own time (the
            # old reset, for a show before 2 AM), never past the next
            # night's start (review of PR #196, round 2: a show delayed
            # after 2 AM was missed 10 s later).
            hold = _next_reset_after(dl.start, tz)
    r = base if end is None else max(base, end)
    if hold is not None:
        r = max(r, hold)
    if nxt is not None:
        opens = nxt - timedelta(seconds=PRESHOW_LEAD_S)
        floor = opens
        if dl is not None and dl.start >= opens:
            # A show delayed inside the next night's preshow waits until
            # that night's first show, not its preshow (delta review of PR
            # #196: it was missed one tick after it became DELAYED).
            floor = max(opens, min(nxt, hold))
        r = min(r, floor if end is None else max(end, floor))
    return r


# The same, when the night handed over at another time than 2 AM (a show
# still to run after 2 AM, or the next night's first show before it).
HANDOVER_MISSED = ("MISSED (still waiting when the night ended, as the "
                   "next night began)")


UNRUN_AT_HANDOVER = ("MISSED (the night handed over to the next night "
                     "before its time)")


def close_unrun_at_handover(m, now):
    """Shows still to come when the night hands over (typed for a time at or
    after the next night's first show, review of PR #196): MISSED out loud,
    each a fault line, never started and never left PENDING in the file.
    Returns an Outcome; the caller sets the night aside. Pure."""
    pend = m.pending()
    if not pend:
        return Outcome(m)
    now = _utc(_aware(now))
    tx = _Tx(m, Event(TICK, "scheduler"), now)
    texts = []
    for sl in pend:
        text = (f"Show {sl.n}, set for {m.hm(sl.start)}, never started: the "
                f"night of {m.date} handed over to the next night first. "
                f"It is {UNRUN_AT_HANDOVER}.")
        tx.set_slot(sl.n, status=MISSED, reason=UNRUN_AT_HANDOVER)
        tx.note("miss", "fault", UNRUN_AT_HANDOVER, text, show=sl.n,
                actor="scheduler")
        texts.append(text)
    tx.m = replace(tx.m, faults=tx.m.faults + tuple(texts))
    return tx.done()


def close_at_reset(m, now, at_default=True):
    """A night kept open past midnight by a delayed show (Jeff, 2026-10-01)
    closes at the nightly reset (Jeff, 2026-10-03): the delayed show becomes
    MISSED, out loud, as a fault line naming it and why, and it goes on the
    night's fault list. Nothing for it reaches the rig.

    Returns an Outcome; the machine keeps its state (the caller sets the
    night aside). Pure."""
    now = _utc(_aware(now))
    d = m.delayed()
    if d is None:
        return Outcome(m)
    tx = _Tx(m, Event(TICK, "scheduler"), now)
    why = RESET_MISSED if at_default else HANDOVER_MISSED
    when = (f"at the {reset_words()} nightly reset on "
            f"{m.date + timedelta(days=1)}" if at_default else
            f"when the night ended at {clock(_local(m, now))}, as the next "
            f"night began")
    text = (f"Show {d.n}, planned for {clock(_local(m, d.start))} on "
            f"{m.date} and delayed since, never started: it was still "
            f"waiting {when}, and nobody had pressed Start now "
            f"or Close for the night. The night of {m.date} is closed and "
            f"show {d.n} is {why}.")
    tx.set_slot(d.n, status=MISSED, reason=why)
    tx.m = replace(tx.m, faults=tx.m.faults + (text,))
    tx.note("miss", "fault", why, text, show=d.n,
            actor="scheduler")
    return tx.done()


# How far past tonight's last planned show a typed time may land before it
# has to say its day (review of PR #196: at 22:40 "10:55", meant 22:55,
# became Friday 10:55 AM and started then).
EDIT_DAY_LIMIT = timedelta(hours=3)
# How far ahead a typed time may be, and the same window the file reader
# accepts (delta review of PR #196: a time the editor took made the file
# unreadable on a restart). Further is an arithmetic limit, refused with a
# sentence, not a scheduling restriction.
MAX_EDIT_AHEAD = timedelta(days=5 * 366)


def _wall_all(d, t, tz):
    """Every instant the wall clock reads `t` on date `d`, earliest first:
    two in the autumn's repeated hour, one otherwise (a time inside the
    spring gap is one hour later, as _wall does). Pure."""
    out = []
    for fold in (0, 1):
        dt = datetime.combine(d, t, tzinfo=tz).replace(fold=fold)
        u = _utc(dt)
        if fold == 1 and u.astimezone(tz).replace(tzinfo=None) != \
                dt.replace(tzinfo=None):
            continue
        if u not in out:
            out.append(u)
    return sorted(out)


_TIME_WORDS = ("today", "tomorrow", "tonight", "first", "second")


def _edit_words(text):
    """(time text, day word or None, date or None, "first"/"second" or
    None) from what was typed: "00:30", "10:55 tomorrow", "23:30 today",
    "10:55 2026-11-14", "01:45 second". ValueError with the sentence."""
    parts = str(text or "").split()
    if not parts:
        raise ValueError("The new time has to be a time of day like "
                         "\"17:30\", not nothing.")
    day = which = on = None
    for w in (x.lower() for x in parts[1:]):
        if w in ("first", "second"):
            if which is not None and which != w:
                raise ValueError(f"{text!r} says both first and second. "
                                 f"Say one.")
            which = w
        elif w in ("today", "tomorrow", "tonight"):
            if day is not None or on is not None:
                raise ValueError(f"{text!r} names the day twice. Give one "
                                 f"of today, tomorrow or a date.")
            day = w
        else:
            if day is not None or on is not None:
                raise ValueError(f"{text!r} names the day twice. Give one "
                                 f"of today, tomorrow or a date.")
            try:
                on = date.fromisoformat(w)
            except ValueError:
                raise ValueError(
                    f"The new time has to be a time of day like \"17:30\", "
                    f"then if you like today, tomorrow, a date like "
                    f"2026-11-14, or second for the later of a time that "
                    f"happens twice; not {text!r}.")
    return parts[0], day, on, which


def edit_window(d, tz):
    """The one limit on any show time a night's list may hold: from a night's
    preshow (never earlier than PRESHOW_LEAD_S before midnight of its date)
    to MAX_EDIT_AHEAD after that midnight, both ends inclusive. The editor,
    Delay, Move and the file reader all use it, measured from midnight(d) and
    not from this week's schedule file, so a save that changes the hours can
    never make a list the program wrote unreadable (round 3 of PR #196).
    Returns (earliest, latest) in UTC."""
    midnight = _utc(datetime.combine(d, time(0), tzinfo=tz))
    return (midnight - timedelta(seconds=PRESHOW_LEAD_S),
            midnight + MAX_EDIT_AHEAD)


def _edit_time(m, ev, now=None):
    """_edit_time_inner, with an arithmetic limit made a sentence: a date
    the calendar cannot hold, or further than MAX_EDIT_AHEAD, is refused
    with how far it may go (delta review of PR #196: 9999-12-31 raised an
    uncaught OverflowError). Not a scheduling restriction."""
    try:
        when = _edit_time_inner(m, ev, now)
    except OverflowError:
        when = None
    years = MAX_EDIT_AHEAD.days // 366
    lo, hi = edit_window(m.date, m.tz)
    if when is None or when > hi:
        raise ValueError(f"{str(ev.at).strip()!r} is more than {years} years "
                         f"away. Type a day within {years} years of "
                         f"tonight.")
    if when < lo:
        raise ValueError(f"{str(ev.at).strip()!r} is before this night "
                         f"began. Type a time from {clock(_local(m, lo))} "
                         f"on, tonight or later.")
    return when


def _edit_time_inner(m, ev, now=None):
    """The time an operator typed for tonight's list ("00:30", or "10:55
    tomorrow", "23:30 today", "10:55 2026-11-14", "01:45 second").

    "today" and "tomorrow" are the calendar days of NOW, on the clock, in
    the show's zone (review of PR #196, round 2: counted from the night's
    date they gave the wrong day after midnight); "tonight" is the night's
    own date. A date may be typed in full. "second" is the later of a time
    the clocks make happen twice.

    Without a day, the time is the nearest occurrence still to come inside
    tonight's window: from the start of the night's date to its planned end
    (the file's last_end, or its last planned show) plus EDIT_DAY_LIMIT
    (review B of PR #196). A time that has gone by and is still near
    tonight's hours is taken (and then refused as passed); anything else is
    never guessed: it is refused, saying how to type it with its day. In a
    time that happens twice, the first one still to come is taken, and the
    journal says so (_time_notes)."""
    tpart, day, on, which = _edit_words(ev.at)
    t = parse_time(tpart, "The new time")
    now_u = _utc(_aware(now)) if now is not None else None
    today = (now_u.astimezone(m.tz).date() if now_u is not None else m.date)

    def pick(cands):
        if which == "second":
            ambiguous = [c for c in cands if c.astimezone(m.tz).fold == 1]
            return (ambiguous or cands)[-1]
        if which == "first":
            cands = [c for c in cands if c.astimezone(m.tz).fold == 0] or cands
        if now_u is not None:
            ahead = [c for c in cands if c > now_u]
            if ahead:
                return ahead[0]
        return cands[0]
    if on is not None:
        return pick(_wall_all(on, t, m.tz))
    if day == "tomorrow":
        return pick(_wall_all(today + timedelta(days=1), t, m.tz))
    if day == "today":
        return pick(_wall_all(today, t, m.tz))
    if day == "tonight":
        return pick(_wall_all(m.date, t, m.tz))
    both = sorted(_wall_all(m.date, t, m.tz) +
                  _wall_all(m.date + timedelta(days=1), t, m.tz))
    if which == "second":
        both = [c for c in both if c.astimezone(m.tz).fold == 1] or both
    elif which == "first":
        both = [c for c in both if c.astimezone(m.tz).fold == 0] or both
    planned = [(s.planned or s.start) for s in m.slots if s.origin == "rule"]
    ends = [x for x in (m.night_end, max(planned, default=None))
            if x is not None]
    if not ends:
        return both[0]
    start = _utc(datetime.combine(m.date, time(0), tzinfo=m.tz))
    limit = max(ends) + EDIT_DAY_LIMIT
    cut = now_u if now_u is not None else start
    for c in both:
        if cut < c <= limit:
            return c
    # Gone by, near tonight's own hours: it is tonight's, and refused as
    # passed by the spacing check.
    same = [c for c in both if c.astimezone(m.tz).date() == m.date]
    if planned and same and min(planned) - EDIT_DAY_LIMIT <= same[0] <= limit:
        return same[0]
    hhmm = _hm(t)
    d1, d2 = today, today + timedelta(days=1)
    raise ValueError(
        f"{hhmm} is not inside tonight's night, which ends at "
        f"{m.hm(max(ends))} (with {int(EDIT_DAY_LIMIT.total_seconds() // 3600)}"
        f" hours to spare). Say which day: type \"{hhmm} today\" "
        f"({d1:%a %d %b}) or \"{hhmm} tomorrow\" ({d2:%a %d %b}), or "
        f"\"{hhmm} {d1}\" with a date.")


def _time_notes(m, ev, when):
    """Sentences about how a typed time was read: a time the clocks make
    happen twice (which one was taken, how to type the other), and "first"
    or "second" typed for a time that does not happen twice (it changes
    nothing). "" when there is nothing to say. Pure."""
    local = when.astimezone(m.tz)
    other = local.replace(fold=1 - getattr(local, "fold", 0))
    twice = _utc(other) != _utc(local)
    clk = clock(local)
    try:
        which = _edit_words(ev.at)[3]
    except ValueError:
        which = None
    if not twice:
        return (f" {clk} does not happen twice, so \"{which}\" changes "
                f"nothing." if which else "")
    if getattr(local, "fold", 0):
        return (f" {clk} happens twice tonight, as the clocks go back; this "
                f"is the second one.")
    return (f" {clk} happens twice tonight, as the clocks go back; this is "
            f"the first one (type \"{clk} second\" for the later one).")


def _edit_move(m, ev, now):
    s = m.slot(ev.show)
    if s is None:
        return _refuse(m, ev, now, f"There is no show {ev.show} tonight.")
    if s.status != PENDING:
        return _refuse(m, ev, now, f"Show {s.n} is {s.status} and can no "
                                   f"longer be moved.")
    try:
        when = _edit_time(m, ev, now)
    except ValueError as e:
        return _refuse(m, ev, now, str(e))
    slots = tuple(replace(x, start=when, planned=x.planned or x.start)
                  if x.n == s.n else x for x in m.slots)
    why = _spacing_problem(m, slots, {s.n}, now)
    if why:
        return _refuse(m, ev, now, why)
    tx = _Tx(m, ev, now)
    tx.m = replace(tx.m, slots=slots)
    reason = (f"MOVED (operator, {clock(_local(m, s.start))} to "
              f"{clock(_local(m, when))})")
    tx.note(EDIT_MOVE, "done", reason,
            f"{_operator_name(ev)} moved show {s.n} from "
            f"{m.hm(s.start)} to {m.hm(when)}"
            f"{_screen(ev)}, for tonight only."
            f"{_time_notes(m, ev, when)}", show=s.n)
    _note_late(tx, m)
    return tx.done()


def _edit_add(m, ev, now):
    try:
        when = _edit_time(m, ev, now)
    except ValueError as e:
        return _refuse(m, ev, now, str(e))
    n = max((s.n for s in m.slots), default=0) + 1
    slots = m.slots + (Slot(n=n, start=when, origin="edit"),)
    why = _spacing_problem(m, slots, {n}, now)
    if why:
        return _refuse(m, ev, now, why)
    tx = _Tx(m, ev, now)
    tx.m = replace(tx.m, slots=slots)
    tx.note(EDIT_ADD, "done", "ADDED (operator)",
            f"{_operator_name(ev)} added show {n} at "
            f"{m.hm(when)}{_screen(ev)}, for tonight only."
            f"{_time_notes(m, ev, when)}",
            show=n)
    _note_late(tx, m)
    return tx.done()


def _edit_remove(m, ev, now):
    s = m.slot(ev.show)
    if s is None:
        return _refuse(m, ev, now, f"There is no show {ev.show} tonight.")
    if s.status != PENDING:
        return _refuse(m, ev, now, f"Show {s.n} is {s.status} and can no "
                                   f"longer be taken off tonight's list.")
    tx = _Tx(m, ev, now)
    reason = "SKIPPED (operator, removed from tonight)"
    tx.set_slot(s.n, status=SKIPPED, reason=reason)
    tx.note(EDIT_REMOVE, "done", reason,
            f"{_operator_name(ev)} took show {s.n} at "
            f"{clock(_local(m, s.start))} off tonight's list{_screen(ev)}.",
            show=s.n)
    return tx.done()


_ALL = frozenset(STATES)
_LIVE = frozenset((IDLE, STANDBY, HOLD, SHOW, PAUSED))

# Which states accept which event. Anything else is refused with a sentence
# from _why_not. The selftest checks every state against every event with
# its own table, written out by hand, so this and that have to agree.
ALLOWED = {
    BOOT_DONE: frozenset((BOOT,)),
    TICK: _ALL - {BOOT},
    SHOW_CONFIRMED: frozenset((SHOW, PAUSED)),
    SHOW_ENDED: frozenset((SHOW,)),
    SHOW_FAILED: frozenset((SHOW,)),
    FAULT_RAISED: _ALL,
    CLEAR_FAULT: _ALL,
    CLOSING_DONE: frozenset((CLOSING,)),
    START_NOW: frozenset((IDLE, STANDBY, HOLD, CLOSING, OFF)),
    HOLD_ON: frozenset((IDLE, STANDBY, SHOW)),
    RESUME: frozenset((HOLD, PAUSED)),
    SKIP_NEXT: _LIVE,
    DELAY_NEXT: _LIVE,
    DELAY_REST: _LIVE,
    # OFF: End of night, only while the idle look is held (step).
    END_NIGHT: frozenset((IDLE, STANDBY, HOLD, OFF)),
    STOP_SHOW: frozenset((SHOW, PAUSED)),
    EDIT_MOVE: _LIVE,
    EDIT_ADD: _LIVE,
    EDIT_REMOVE: _LIVE,
}

_HANDLERS = {
    BOOT_DONE: _boot_done, TICK: _tick, SHOW_CONFIRMED: _show_confirmed,
    SHOW_ENDED: _show_ended,
    SHOW_FAILED: _show_failed, FAULT_RAISED: _fault_raised,
    CLEAR_FAULT: _clear_fault, CLOSING_DONE: _closing_done,
    START_NOW: _start_now, HOLD_ON: _hold, RESUME: _resume,
    SKIP_NEXT: _skip_next, DELAY_NEXT: lambda m, e, n: _delay(m, e, n, False),
    DELAY_REST: lambda m, e, n: _delay(m, e, n, True),
    END_NIGHT: _end_night, STOP_SHOW: _stop_show, EDIT_MOVE: _edit_move, EDIT_ADD: _edit_add,
    EDIT_REMOVE: _edit_remove,
}


def _why_not(m, ev):
    """The sentence for an event the current state does not take."""
    k, st = ev.kind, m.state
    if st == BOOT:
        return ("The scheduler is still starting up and has not worked out "
                "tonight yet. Try again in a moment.")
    if k == BOOT_DONE:
        return "The scheduler has already started."
    if st == PAUSED and k in (SHOW_ENDED, SHOW_FAILED):
        return (f"Show {m.running} is paused, so it has neither ended nor "
                f"failed to start. Resume or Stop it first.")
    if k in (SHOW_CONFIRMED, SHOW_ENDED, SHOW_FAILED, STOP_SHOW):
        return f"No show is running; the scheduler is in {st}."
    if k == CLOSING_DONE:
        return f"The scheduler is not closing; it is in {st}."
    if k == START_NOW:
        how = "paused" if st == PAUSED else "running"
        return (f"Show {m.running} is {how}. Start now does nothing while a "
                f"show is running or paused.")
    if k == HOLD_ON:
        if st == HOLD:
            return "The schedule is already on hold."
        if st == PAUSED:
            return f"Show {m.running} is already paused."
        return "The night is over, so there is nothing to hold."
    if k == RESUME:
        return "Nothing is on hold or paused."
    if k == END_NIGHT:
        if st in (SHOW, PAUSED):
            how = "paused" if st == PAUSED else "running"
            return (f"Show {m.running} is {how}. Stop it first, then "
                    f"Close for the night.")
        return "The night has already been closed."
    if k in (SKIP_NEXT, DELAY_NEXT, DELAY_REST, EDIT_MOVE, EDIT_ADD,
             EDIT_REMOVE):
        return ("The night is over. Tonight's list can no longer change; "
                "Start now still works.")
    return f"{k} does not apply in {st}."   # pragma: no cover


def step(m, ev, now):
    """The whole state machine: (machine, event, now) in, Outcome out.

    Nothing is performed. The Outcome carries the new machine, the effects a
    performer should carry out in order, and the log events to write. An
    event the state does not take comes back refused, with a sentence and a
    log line, and the machine unchanged."""
    _check_event(ev)
    now = _utc(_aware(now))
    # Stop and Hold are never refused for who pressed them or where (the
    # coordinator for Jeff, 2026-10-03, PR #43 fix round 1, for the Abort
    # that Stop replaced): no operator chosen, a blank screen or a name not
    # on the list still stops the show, and the journal says so. Start now,
    # Resume and every edit still name someone on the list and a screen.
    if ev.actor == "operator" and ev.kind in ALWAYS_TAKEN:
        pass
    elif ev.actor == "operator" and not (ev.who.strip() and
                                         ev.screen.strip()):
        missing = " and ".join(x for x, v in (("who pressed it", ev.who),
                                             ("which screen it came from",
                                              ev.screen)) if not v.strip())
        return _refuse(m, ev, now,
                       f"The {_verb(ev)} does not say {missing}. Every "
                       f"operator "
                       f"action names the operator and the screen, so the "
                       f"night journal can say who did what. Nothing was "
                       f"changed.")
    if ev.actor == "operator" and ev.kind not in ALWAYS_TAKEN and \
            not ev.surface and \
            ev.who.strip().lower() not in {n.lower() for n in m.operators}:
        return _refuse(m, ev, now,
                       f"{ev.who.strip()!r} is not on the operator list "
                       f"({', '.join(m.operators) or 'empty'}). Pick a name "
                       f"from the list. Nothing was changed.")
    if m.state not in ALLOWED[ev.kind] or (
            ev.kind == END_NIGHT and m.state == OFF and not m.held_look):
        return _refuse(m, ev, now, _why_not(m, ev))
    if ev.kind == END_NIGHT and ev.detail == END_OF_NIGHT_DETAIL and \
            not m.held_look:
        # The End of night button never closes a night still running
        # (that is Close for the night's, with its own question).
        return _refuse(m, ev, now, "The idle look is not being held, so "
                                   "there is nothing for End of night to "
                                   "end. Nothing was changed.")
    if ev.kind in (END_NIGHT, STOP_SHOW) and not ev.confirmed:
        return _refuse(m, ev, now, f"{_verb(ev)} has to be confirmed first. "
                                   f"Nothing was changed.")
    if ev.kind == CLEAR_FAULT and not m.faults:
        return _refuse(m, ev, now, "There is no fault to clear.")
    return _HANDLERS[ev.kind](m, ev, now)


# ------------------------------------------------ tonight, as data --

# Format 4 (2026-10-02) is format 3 plus `dark` (and, until 2026-10-30,
# `abort_latched`), each written only when true. A night that is neither is
# still written as format 3, byte for byte as before, so an older ltcplay
# can still read it. A night that IS dark is written as format 4, which an
# older ltcplay refuses ("not a saved night this version can read") and
# sets aside, rather than reading the night and quietly dropping the dark:
# that would bring the rig back up after a restart.
#
# The upgrade (Abort removed, Jeff, 2026-10-30): a list saved with
# `abort_latched` true is still read, never refused or set aside, and the
# Abort it carries becomes a Stop's Hold (dark, and nothing starts by
# itself until Resume): abort_latch_in(). This version never writes
# `abort_latched`.
TONIGHT_FORMAT = 4
# A list with a show on the next day (a night past midnight, PR #196):
# an older ltcplay reads every show as on the night's own date, so it is
# told plainly that the file is newer, and sets it aside.
TONIGHT_NEXT_DAY_FORMAT = 5
TONIGHT_PLAIN_FORMAT = 3
TONIGHT_FORMATS = (TONIGHT_PLAIN_FORMAT, TONIGHT_FORMAT,
                   TONIGHT_NEXT_DAY_FORMAT)
TONIGHT_KEYS = frozenset((
    "format", "date", "rule_id", "state", "running", "last_end",
    "held_from", "faults", "shows_started", "slots"))
# Format 4 only, and written only when true. `closed_by_operator` (PR #180)
# and `stop_hold` (#191) ride on format 4 the same way: an older ltcplay
# refuses the file and sets it aside rather than reading a closed night as
# open, or a Stop's Hold as a plain one.
TONIGHT_OPTIONAL = frozenset(("dark", "abort_latched", "closed_by_operator",
                              "held_look",
                              "stop_hold", "stop_held"))
# `stop_held` (simulation review B of #199, M3) is the service's own
# record that a Stop's Hold stands, whatever the state (HOLD, CLOSING,
# OFF): a second copy of ltcplay_stop_hold.json, so a restart tonight or
# on the next night keeps the Hold when that file could not be written.
# The machine never reads it (schedule_service.py does); written only
# when true, on format 4 or later.
# Read, never written: an older version's Abort latch (the upgrade above).
TONIGHT_LEGACY = frozenset(("abort_latched",))
SLOT_KEYS = frozenset((
    "n", "start", "status", "reason", "origin", "planned", "fired_at",
    "confirmed_at", "ended_at", "paused_s"))
ORIGINS = ("rule", "edit", "operator")


def _iso(dt):
    return _utc(dt).isoformat() if dt is not None else None


def machine_to_doc(m):
    """Tonight as JSON, so a restart can pick it up. Only what happened
    tonight is kept: the slots, their statuses and edits, when the last show
    ended, hold and faults. show_len_s, guard_s, late_grace_s and the zone
    always come from the rule file, never from here. Pure."""
    marked = m.dark or m.closed_by_operator or m.stop_hold or m.held_look
    next_day = any(t is not None and t.astimezone(m.tz).date() != m.date
                   for s in m.slots for t in (s.start, s.planned))
    doc = {
        "format": (TONIGHT_NEXT_DAY_FORMAT if next_day else
                   TONIGHT_FORMAT if marked else TONIGHT_PLAIN_FORMAT),
        "date": m.date.isoformat(),
        "rule_id": m.rule_id, "state": m.state, "running": m.running,
        "last_end": _iso(m.last_end),
        "held_from": m.held_from, "faults": list(m.faults),
        "shows_started": m.shows_started,
        "slots": [{"n": s.n, "start": _iso(s.start), "status": s.status,
                   "reason": s.reason, "origin": s.origin,
                   "planned": _iso(s.planned), "fired_at": _iso(s.fired_at),
                   "confirmed_at": _iso(s.confirmed_at),
                   "ended_at": _iso(s.ended_at),
                   "paused_s": s.paused_s} for s in m.slots],
    }
    if m.dark:
        doc["dark"] = True
    if m.closed_by_operator:
        doc["closed_by_operator"] = True
    if m.stop_hold:
        doc["stop_hold"] = True
    if m.held_look:
        doc["held_look"] = True
    return doc


def machine_from_doc(doc, rule, d, now, notes=None):
    """Tonight's saved list, checked, on a machine built from the CURRENT
    rule. It comes back in BOOT with `resumed_from` set, so BOOT_DONE runs
    the late rule over it exactly as it does over a fresh night.

    Everything in the file is checked, because a file is only a file: slot
    times on tonight's date in the rule's zone and not past midnight,
    statuses from the known set, no show still to come that carries a start
    or an end, and at most one running show and it is the one named. Raises
    ValueError with a sentence.

    A recorded time AFTER now is not corruption: it is the OS clock having
    been stepped back (the Windows time service does this) since it was
    written. Such times are taken as now, so the show they describe still
    counts as having happened, and a sentence with the size of the step is
    appended to `notes`."""
    now = _utc(_aware(now))
    ahead = []
    base = new_night(rule, d)
    tz = base.tz
    # A night may run past midnight (Jeff, 2026-10-30), and a show may be
    # typed for any later day: the file reads whatever the editor accepts,
    # through the one shared limit (edit_window), or one wrong show would
    # set the whole night aside.
    start_of_day, end_of_day = edit_window(d, tz)

    def when(v, what, optional=True):
        if v is None:
            if optional:
                return None
            raise ValueError(f"{what} is missing.")
        try:
            dt = datetime.fromisoformat(v)
        except (TypeError, ValueError):
            raise ValueError(f"{what} is not a time: {v!r}.")
        if dt.tzinfo is None:
            raise ValueError(f"{what} has no time zone.")
        dt = _utc(dt)
        if dt > now:
            ahead.append(dt)
            dt = now
        return dt

    def tonight(v, what):
        try:
            dt = _utc(datetime.fromisoformat(v))
        except (TypeError, ValueError):
            raise ValueError(f"{what} is not a time: {v!r}.")
        if dt < start_of_day:
            raise ValueError(f"{what} is before the night of {d} began "
                             f"(in {rule.timezone}).")
        if dt > end_of_day:
            raise ValueError(f"{what} is more than "
                             f"{MAX_EDIT_AHEAD.days // 366} years after the "
                             f"night of {d} in {rule.timezone}.")
        return dt

    if not isinstance(doc, dict):
        raise ValueError("It is not a saved night this version can read.")
    fmt = doc.get("format")
    if fmt not in TONIGHT_FORMATS:
        newer = isinstance(fmt, int) and not isinstance(fmt, bool) and \
            fmt > TONIGHT_NEXT_DAY_FORMAT
        reads = (", ".join(str(f) for f in TONIGHT_FORMATS[:-1]) +
                 f" and {TONIGHT_FORMATS[-1]}")
        if newer:
            raise ValueError(f"It was saved by a newer ltcplay (format "
                             f"{fmt}); this version reads formats {reads}.")
        raise ValueError(f"It is not a saved night this version can read "
                         f"(format {fmt!r}; this version reads formats "
                         f"{reads}).")
    allowed = TONIGHT_KEYS | (TONIGHT_OPTIONAL if fmt in (
        TONIGHT_FORMAT, TONIGHT_NEXT_DAY_FORMAT)
                              else frozenset())
    unknown = sorted(k for k in doc if k not in allowed)
    missing = sorted(k for k in TONIGHT_KEYS if k not in doc)
    if unknown or missing:
        raise ValueError("It has " + "; ".join(
            x for x in (unknown and f"settings it should not: "
                                    f"{', '.join(unknown)}",
                        missing and f"settings missing: "
                                    f"{', '.join(missing)}") if x) + ".")
    if doc["date"] != d.isoformat():
        raise ValueError(f"It is for {doc['date']}, not {d}.")
    state = doc["state"]
    if state not in STATES or state == BOOT:
        raise ValueError(f"{state!r} is not a state it can resume in.")
    for k in sorted(TONIGHT_OPTIONAL):
        if not isinstance(doc.get(k, False), bool):
            raise ValueError(f"{k} has to be true or false.")
    if doc["held_from"] not in ("", IDLE, STANDBY):
        raise ValueError(f"held_from {doc['held_from']!r} is not a state "
                         f"Resume can return to.")
    if not isinstance(doc["faults"], list) or \
            not all(isinstance(f, str) for f in doc["faults"]):
        raise ValueError("faults has to be a list of sentences.")
    for k in ("running", "shows_started"):
        if isinstance(doc[k], bool) or not isinstance(doc[k], int) \
                or doc[k] < 0:
            raise ValueError(f"{k} has to be a whole number.")
    if not isinstance(doc["slots"], list):
        raise ValueError("slots has to be a list.")
    slots, seen = [], set()
    for x in doc["slots"]:
        if not isinstance(x, dict) or set(x) != SLOT_KEYS:
            raise ValueError(f"A show on the list is not in the right shape: "
                             f"{x!r}.")
        n = x["n"]
        if isinstance(n, bool) or not isinstance(n, int) or n < 1 \
                or n in seen:
            raise ValueError(f"Show number {n!r} is not a new whole number.")
        seen.add(n)
        status = x["status"]
        if status not in (PENDING, RUNNING, DELAYED) + tuple(sorted(FINAL)):
            raise ValueError(f"Show {n} has status {status!r}.")
        if x["origin"] not in ORIGINS or not isinstance(x["reason"], str):
            raise ValueError(f"Show {n} has origin {x['origin']!r}.")
        start = tonight(x["start"], f"Show {n}'s start")
        sl = Slot(n=n, start=start, status=status, reason=x["reason"],
                  origin=x["origin"],
                  planned=(tonight(x["planned"], f"Show {n}'s planned start")
                           if x["planned"] is not None else None),
                  fired_at=when(x["fired_at"], f"Show {n}'s start time"),
                  confirmed_at=when(x["confirmed_at"],
                                    f"Show {n}'s confirm time"),
                  ended_at=when(x["ended_at"], f"Show {n}'s end time"),
                  paused_s=x["paused_s"])
        if isinstance(sl.paused_s, bool) or \
                not isinstance(sl.paused_s, (int, float)):
            raise ValueError(f"Show {n}'s paused time is not a number of "
                             f"seconds.")
        if sl.paused_s < 0:
            # Only a clock set back during a pause can do this. Zero, not a
            # broken file: throwing tonight away would be worse.
            if notes is not None:
                notes.append(f"Show {n}'s saved paused time was "
                             f"{sl.paused_s:.0f} s, which only a clock set "
                             f"back during a pause can cause. It is taken "
                             f"as 0 s.")
            sl = replace(sl, paused_s=0.0)
        if status in (PENDING, DELAYED) and (sl.fired_at or sl.confirmed_at
                                             or sl.ended_at or sl.paused_s):
            raise ValueError(f"Show {n} is still to come but has already "
                             f"started or ended.")
        if status == RUNNING and (sl.fired_at is None or sl.ended_at):
            raise ValueError(f"Show {n} is running but has no start, or "
                             f"has already ended.")
        slots.append(sl)
    if sum(1 for sl in slots if sl.status == DELAYED) > 1:
        raise ValueError("More than one show is delayed; only one ever "
                         "waits.")
    running = [sl.n for sl in slots if sl.status == RUNNING]
    if running != ([doc["running"]] if doc["running"] else []):
        raise ValueError(f"It says show {doc['running'] or 'none'} is "
                         f"running, but the list says "
                         f"{', '.join(map(str, running)) or 'none'}.")
    if (state in (SHOW, PAUSED)) != bool(running):
        raise ValueError(f"It is in {state} with "
                         f"{'a' if running else 'no'} show running.")
    last_end = when(doc["last_end"], "The last show's end")
    if last_end is not None and last_end < start_of_day:
        raise ValueError("The last show's end is before tonight.")
    if ahead and notes is not None:
        step = (max(ahead) - now) / ONE_SECOND
        notes.append(
            f"The clock seems to have been set back by about {step:.0f} s: "
            f"tonight's record has times up to "
            f"{max(ahead).astimezone(tz):%H:%M:%S}, and it is now "
            f"{now.astimezone(tz):%H:%M:%S}. Those times are taken as now, "
            f"so nothing already started is started again.")
    return replace(
        base, slots=tuple(slots), running=doc["running"],
        last_end=last_end, held_from=doc["held_from"], faults=tuple(doc["faults"]),
        shows_started=doc["shows_started"], resumed_from=state,
        rule_id=str(doc["rule_id"]),
        # An older version's Abort latch is a Stop's Hold now (the
        # upgrade): dark, and marked as the Stop's while it is a Hold. The
        # service keeps it standing on every later state too
        # (abort_latch_in, its Stop's Hold file).
        dark=doc.get("dark", False) or abort_latch_in(doc),
        closed_by_operator=doc.get("closed_by_operator", False),
        stop_hold=(doc.get("stop_hold", False) or abort_latch_in(doc))
        and state == HOLD,
        # The held idle look (after_last_show "idle"): read only for a
        # night saved closing or over; BOOT_DONE decides it again
        # (_holds_idle).
        held_look=doc.get("held_look", False) is True and
        state in (CLOSING, OFF))


def abort_latch_in(doc):
    """True when a saved list (a dict as read from tonight's file) carries
    an older version's Abort latch (`abort_latched` true, format 4 or 5).
    The upgrade reads it as a Stop's Hold (Jeff, 2026-10-30: Abort is
    removed; every Stop holds until Resume). Never raises. Pure."""
    return isinstance(doc, dict) and doc.get("abort_latched") is True


UNREADABLE = "MISSED (tonight's record was unreadable)"


def assume_the_worst(m, now):
    """A fresh night for when tonight's record existed but could not be
    used. What already ran is unknown, so assume the worst: the last show
    ended just now, so guard_s holds off anything immediate, and every show
    at or before now counts as passed, whatever the grace. Returns
    (machine, sentences). Pure."""
    now = _utc(_aware(now))
    notes, slots = [], []
    for sl in m.slots:
        if sl.status == PENDING and sl.start <= now:
            sl = replace(sl, status=MISSED, reason=UNREADABLE)
            notes.append(f"Show {sl.n} at {m.hm(sl.start)} is marked "
                         f"{UNREADABLE}: it may already have run.")
        slots.append(sl)
    notes.insert(0, f"Tonight's record could not be used, so the scheduler "
                    f"assumes a show may have just ended: nothing starts "
                    f"before {m.hm(now + timedelta(seconds=m.guard_s))}, "
                    f"and no show at or before {m.hm(now)} starts at all.")
    return replace(m, slots=tuple(slots), last_end=now), notes


def closed_by_operator(m):
    """True when tonight was closed with Close for the night. The machine's
    own flag says so (kept in tonight's file and across every rebuild, so
    a night closed with nothing left to skip counts too); a show SKIPPED
    for it says so as well."""
    return m.closed_by_operator or any(s.reason == CLOSED_BY_OPERATOR
                                       for s in m.slots)


def keeps_tonight(rule, saved):
    """True when `rule` gives tonight the show times tonight's list was
    planned from: no time is new, and no show still to come lost its time.
    Tonight's list is then kept exactly as it is, with every change made to
    it tonight (Delay next, Delay the rest, a move, a show added, removed
    or skipped): a save that changed another night, an exception, the
    season or the wording undoes nothing (reviews of PR #180: a save of
    Friday's hours undid a Delay the rest and show 1 started 10 minutes
    early). Only the times are compared, so a save and a restart decide
    alike: a restart reads tonight's list onto the new rule and never knew
    the old show length, guard or grace. A new one applies to the kept list
    as to any other, and every start is still checked against it (the
    guard, a show still running). Pure."""
    fresh = new_night(rule, saved.date)
    new = {sl.start for sl in fresh.slots}
    ours = [sl for sl in saved.slots if sl.origin == "rule"]
    planned = {(sl.planned or sl.start) for sl in ours}
    to_come = {(sl.planned or sl.start) for sl in ours
               if sl.status in (PENDING, DELAYED)}
    return new <= planned and to_come <= new


def _carried(fresh, saved, slots, running):
    """Tonight on `fresh` (the new rule's lengths, guard, grace and zone)
    with `slots` and everything else that happened tonight from `saved`."""
    return replace(fresh, slots=slots, running=running,
                   last_end=saved.last_end, held_from=saved.held_from,
                   faults=saved.faults, shows_started=saved.shows_started,
                   resumed_from=saved.resumed_from, dark=saved.dark,
                   closed_by_operator=saved.closed_by_operator,
                   # A save keeps the held look only while the new rule
                   # still says "idle"; otherwise the look ends (black).
                   held_look=saved.held_look and
                   fresh.after_last_show == AFTER_IDLE,
                   never_opened=saved.never_opened,
                   stop_hold=saved.stop_hold)


def rebuild_night(rule, saved, dropped=None, now=None, skipped=None):
    """The rule changed since tonight was saved.

    When it gives tonight the same times still to come (keeps_tonight),
    tonight's list is kept as it is, every change made tonight with it; the
    rule's show length, guard, grace and zone are the new rule's.

    Otherwise tonight is built again from the new rule, keeping what
    already happened: every show with a final status (and one that was
    running, or delayed and waiting for Start now) is carried over as it
    is, a show taken off tonight's list or skipped stays SKIPPED. A show
    still to come that was delayed or moved tonight keeps its time while
    the time it was planned for is still in the schedule: a save never
    brings it earlier. A show whose planned time left the schedule, and a
    show added tonight, are dropped: each one is a sentence, also appended
    to `dropped` when given, so the answer to a save can say so plainly.

    Either way, a time from the file too close (show length plus guard) to
    a show an operator delayed or moved is SKIPPED (TOO_CLOSE), never the
    delayed show (review of PR #180, round 3): see _room_for_delays. Times
    at or before `now` are left out of that check; the save misses them.
    Each such skip is a sentence, also appended to `skipped`.

    Numbers (Jeff, Pico, 2026-10-29: after a rebuild the extra show 19 came
    back as show 23): a show that happened, and an extra show, keeps its
    number; the shows still to come are numbered in time order, each
    taking the lowest number no show that happened has. On a night closed
    with Close for the night every show still to come is SKIPPED for the
    same reason: a saved schedule never opens a night an operator closed.

    Used by a restart (schedule_service._load_tonight) and by a schedule
    saved while ltcplay runs (follow_rule), the one rebuild for both.
    Returns (machine, sentences), one sentence per change, for the
    journal. The machine is in BOOT, as a fresh night is. Pure."""
    fresh = new_night(rule, saved.date)
    if keeps_tonight(rule, saved):
        notes = []
        m = _carried(fresh, saved, saved.slots, saved.running)
        return _room_for_delays(m, now, notes, skipped), notes
    hm = fresh.hm
    fresh_times = {sl.start for sl in fresh.slots}
    closed = closed_by_operator(saved)
    slots = {}
    notes = []
    running = 0
    taken = set()
    # The number of the show still to come at each planned time.
    to_come = {}
    # A show still to come that was delayed or moved tonight, by the time
    # it was planned for; `orphans`, those whose planned time left the file.
    moved = {}
    orphans = []

    def drop(text):
        notes.append(text)
        if dropped is not None:
            dropped.append(text)
    for sl in sorted(saved.slots, key=lambda x: (x.start, x.n)):
        planned = sl.planned or sl.start
        if sl.status == PENDING:
            if sl.origin != "rule":
                drop(f"The show added tonight at {hm(sl.start)} is dropped "
                     f"because the schedule changed.")
                continue
            to_come.setdefault(planned, sl.n)
            if sl.planned is not None and planned in fresh_times:
                # Its time is still in the schedule: the Delay or move is
                # kept (review of PR #180: dropping it put the show back at
                # a time already gone by, and it was MISSED).
                moved.setdefault(planned, sl)
                notes.append(f"Tonight's move of the {hm(planned)} show to "
                             f"{hm(sl.start)} (a Delay or a move) is kept.")
            elif sl.planned is not None:
                # Never dropped either (review of PR #180, round 3): the
                # operator delayed or moved it, so it stays at its time.
                orphans.append(sl)
                notes.append(f"Tonight's move of the {hm(planned)} show to "
                             f"{hm(sl.start)} (a Delay or a move) is kept, "
                             f"though the {hm(planned)} show is no longer in "
                             f"the schedule.")
            elif planned not in fresh_times:
                notes.append(f"The {hm(planned)} show is no longer in the "
                             f"schedule.")
            continue
        if sl.status == SKIPPED and sl.reason.startswith(TOO_CLOSE_HEAD) \
                and sl.origin == "rule":
            # Skipped by a save for a delayed show: judged again from the
            # new file, like any time still to come.
            to_come.setdefault(planned, sl.n)
            continue
        if sl.reason == CLOSED_SAVED and planned not in fresh_times:
            # Only ever a row a save added to a closed night: gone with its
            # time, not piled up (review of PR #180, F3).
            continue
        if sl.origin == "rule" and planned in fresh_times:
            taken.add(planned)
        slots[sl.n] = sl
        if sl.status == RUNNING:
            running = sl.n
        notes.append(f"Show {sl.n} at {hm(sl.start)} keeps its status, "
                     f"{sl.status}.")
    # The times still to come are numbered in time order, each taking the
    # lowest number no show that happened (or extra show) has (review of
    # PR #180: a save at 17:00 numbered the night 2, 4, 1, 3, 5).
    # Each entry goes by the time it was planned for; a delayed show's
    # place in the order is its delayed time.
    left = [sl for sl in fresh.slots if sl.start not in taken] + [
        replace(o, start=o.planned, planned=None) for o in orphans]
    moved.update({o.planned: o for o in orphans})

    def at(sl):
        return moved[sl.start].start if sl.start in moved else sl.start
    numbers = {}
    used = set(slots)
    free = 1
    for sl in sorted(left, key=lambda x: (at(x), x.start)):
        while free in used:
            free += 1
        numbers[sl.start] = free
        used.add(free)
    for sl in left:
        n = numbers[sl.start]
        new = sl.start not in to_come
        if not new and to_come[sl.start] != n:
            notes.append(f"The {hm(sl.start)} show, show "
                         f"{to_come[sl.start]} before, is now show {n}, so "
                         f"tonight's shows still to come are numbered in "
                         f"time order.")
        if closed:
            sl = replace(sl, status=SKIPPED, reason=CLOSED_SAVED)
            notes.append(f"Show {n} at {hm(sl.start)} is "
                         f"{'new in' if new else 'still in'} the schedule, "
                         f"but tonight was closed with Close for the night, "
                         f"so it is skipped.")
        else:
            if new:
                notes.append(f"Show {n} at {hm(sl.start)} is new in the "
                             f"schedule.")
            was = moved.get(sl.start)
            if was is not None:
                sl = replace(sl, start=was.start, planned=was.planned)
        slots[n] = replace(sl, n=n)
    m = _carried(fresh, saved,
                 tuple(sorted(slots.values(), key=lambda x: x.n)), running)
    return _room_for_delays(m, now, notes, skipped), notes


# A time from the file skipped because a show an operator delayed or moved
# is too close to it (review of PR #180, round 3).
TOO_CLOSE_HEAD = "SKIPPED (too close to the delayed show "


def _room_for_delays(m, now, notes, skipped=None):
    """A show an operator delayed or moved tonight (planned set) is never
    moved earlier or dropped by a save. Any other show still to come that
    starts too close to it (show length plus guard either way) is SKIPPED,
    "too close to the delayed show N", and said in `notes` (and `skipped`).
    Times at or before `now` are left out: the save misses those, as any
    time gone by. Two shows that are both delayed or both from the file
    are never judged here: the file's own times are spaced by the file,
    and a Delay press was spaced when pressed. Pure."""
    need = timedelta(seconds=m.show_len_s + m.guard_s)
    cut = _LONG_AGO if now is None else _utc(_aware(now))
    while True:
        pend = [x for x in m.pending() if x.start > cut]
        hit = None
        for a, b in zip(pend, pend[1:]):
            if b.start >= a.start + need:
                continue
            if a.planned is not None and b.planned is None:
                hit = (b, a)
            elif b.planned is not None and a.planned is None:
                hit = (a, b)
            if hit:
                break
        if hit is None:
            return m
        victim, kept = hit
        why = f"{TOO_CLOSE_HEAD}{kept.n})"
        m = replace(m, slots=tuple(
            replace(x, status=SKIPPED, reason=why) if x.n == victim.n
            else x for x in m.slots))
        text = (f"Show {victim.n} at {m.hm(victim.start)} is skipped: it is "
                f"too close to show {kept.n} at {m.hm(kept.start)}, which "
                f"an operator delayed or moved tonight, for both to run. A "
                f"save never moves a delayed show earlier.")
        notes.append(text)
        if skipped is not None:
            skipped.append(text)


# Before any instant the machine keeps.
_LONG_AGO = datetime(1970, 1, 1, tzinfo=timezone.utc)


# A schedule saved while ltcplay runs (Jeff, Pico, 2026-10-29: a schedule
# saved after the night had closed planned nothing until the engine was
# restarted). In these states tonight is rebuilt only once they are over:
# a running or paused show is never touched, and a closing finishes first.
FOLLOW_LATER = frozenset((SHOW, PAUSED, CLOSING))

SAVED_PAST = "MISSED (its time had gone by when the schedule was saved)"
# The same at a restart that found the schedule file changed, and for a
# save followed only once the show or closing it waited for was over
# (review of PR #180: the time had not gone by when that was saved).
RESTART_PAST = ("MISSED (its time had gone by when the changed schedule "
                "file was read at a restart)")
FOLLOWED_PAST = ("MISSED (its time had gone by when the saved schedule "
                 "was followed, after the show or the closing it waited "
                 "for)")
PAST_REASONS = frozenset((SAVED_PAST, RESTART_PAST, FOLLOWED_PAST))


def _settle_saved_past(tx, before, held, why=SAVED_PAST):
    """A rebuild never lets a show start whose time is at or before now,
    unless that same show was already waiting for that same time before it
    (review of PR #180: with a late grace, a save made the next tick
    start a show whose time had gone by, during the save's own answer).
    Every other such show is MISSED (SAVED_PAST). On a Hold with no show
    already waiting, the latest of them waits as DELAYED instead, as any
    show whose time passes during a Hold does; a show already waiting stays
    the one that waits. A show that was waiting for the same time before is
    left for the next tick, exactly as if nothing had been saved."""
    now = tx.when
    late = []
    for s in tx.m.pending():
        if s.start > now:
            break
        old = before.slot(s.n)
        if old is not None and old.status == PENDING and \
                old.start == s.start:
            continue
        late.append(s)
    wait = late[-1] if held and late and tx.m.delayed() is None else None
    for s in late:
        if s is wait:
            _hold_back(tx, s)
        else:
            _miss(tx, s, why)


def follow_rule(rule, m, now, dropped=None, past=SAVED_PAST, skipped=None):
    """Tonight rebuilt from a schedule saved while the scheduler runs, the
    same rebuild a restart makes (rebuild_night), with nothing started.
    Returns (Outcome, sentences): the Outcome has no effects, ever; the
    sentences are rebuild_night's (and, in BOOT, the shows it settled).
    `dropped` gets the sentences for tonight's changes the rebuild undid.

    Every state: a show the rebuild puts at or before now that was not
    already waiting for that same time is MISSED, or DELAYED on a Hold
    (_settle_saved_past); it is never started late. A show that was
    already waiting is left to the next tick, as if nothing was saved.
    BOOT (a restart): BOOT_DONE then works out the state, as it always has.
    IDLE, STANDBY, HOLD: the state is kept (a Hold stays a Hold, nothing is
    Resumed), and so is the show waiting after a Hold.
    OFF: a closed night with a show still to come opens again in STANDBY,
    dark (the closing blacked the rig out, and nothing is sent to bring a
    look back). Never SHOW, and nothing starts: the next show starts at its
    time only while Run is pressed, and only by the usual rules. With
    nothing to come, or closed with Close for the night, it stays OFF.
    SHOW, PAUSED, CLOSING (FOLLOW_LATER): refused, so a running show and its
    status are never disturbed.
    OFF on a night that never opened (never_opened: no shows at all when
    the scheduler started, so no closing ran): tonight starts as a restart
    would start it. The machine comes back in BOOT and the caller sends
    BOOT_DONE, which picks IDLE (the preshow look) or STANDBY by the usual
    rules (review of PR #180, B1). With nothing to come it stays OFF.
    `past` is the reason a show the rebuild put in the past is MISSED
    with; a restart (BOOT) always uses RESTART_PAST. Pure."""
    now = _utc(_aware(now))
    if m.state in FOLLOW_LATER:
        raise ValueError(f"Tonight is not rebuilt in {m.state}; it waits "
                         f"until that is over.")
    rebuilt, notes = rebuild_night(rule, m, dropped, now, skipped)
    was = m.state
    tx = _Tx(m, Event(TICK, "scheduler"), now)
    if was == BOOT:
        tx.m = rebuilt
        _settle_saved_past(tx, m, held=(m.resumed_from == HOLD),
                           why=RESTART_PAST)
        out = tx.done()
        return Outcome(out.machine), notes + [e.text for e in out.log]
    tx.m = replace(rebuilt, state=was, running=0, paused_at=None,
                   operators=m.operators)
    _settle_saved_past(tx, m, held=(was == HOLD), why=past)
    if was == OFF and m.never_opened and not closed_by_operator(tx.m):
        if tx.m.waiting():
            tx.m = replace(tx.m, state=BOOT, held_from="", resumed_from="")
            tx.note("open", "done", "tonight had no shows",
                    "Tonight had no shows when the scheduler started, and "
                    "the schedule just saved has a show tonight, so "
                    "tonight starts now as a restart would start it. "
                    "Nothing is started by the save; a show starts by "
                    "itself only while show control is on.", actor="scheduler")
        return tx.done(), notes
    if was == OFF and tx.m.waiting() and not closed_by_operator(tx.m):
        tx.m = replace(tx.m, held_from="")
        _enter(tx, STANDBY, after_stop=True)
        nxt = tx.m.next_slot() or tx.m.delayed()
        what = (f"show {nxt.n} at {clock(_local(tx.m, nxt.start))} is next"
                if tx.m.next_slot() else
                f"show {nxt.n} is delayed and waits for Start now")
        tx.note("reopen", "done", "a show is still to come",
                f"The night had closed, and the schedule just saved has a "
                f"show still to come tonight, so the scheduler is back in "
                f"STANDBY: {what}. Nothing was started and the rig stays "
                f"dark until the next show. A show starts by itself only "
                f"while show control is on.", actor="scheduler")
    return tx.done(), notes


# --------------------------------------------------- operator actions --

# The transport panel, as data. The GUI draws from this; `confirm` is the
# question to ask before sending, or None for actions that go straight out.
ACTIONS = (
    {"id": "start_now", "label": "Start now", "event": START_NOW,
     "minutes": 0, "confirm": None},
    {"id": "hold", "label": "Hold", "event": HOLD_ON, "minutes": 0,
     "confirm": None},
    {"id": "resume", "label": "Resume", "event": RESUME, "minutes": 0,
     "confirm": None},
    {"id": "skip_next", "label": "Skip next", "event": SKIP_NEXT,
     "minutes": 0, "confirm": None},
    {"id": "delay_next_5", "label": "Delay next +5", "event": DELAY_NEXT,
     "minutes": 5, "confirm": None},
    {"id": "delay_next_10", "label": "Delay next +10", "event": DELAY_NEXT,
     "minutes": 10, "confirm": None},
    {"id": "delay_rest_5", "label": "Delay the rest of the night +5",
     "event": DELAY_REST, "minutes": 5, "confirm": None},
    {"id": "delay_rest_10", "label": "Delay the rest of the night +10",
     "event": DELAY_REST, "minutes": 10, "confirm": None},
    {"id": "end_night", "label": "Close for the night", "event": END_NIGHT,
     "minutes": 0,
     "confirm": ("Close for the night? Every show still to come tonight is "
                 "skipped, and the rig fades out and goes dark.")},
)


def action_event(action_id, confirmed=False, screen="", who=""):
    for a in ACTIONS:
        if a["id"] == action_id:
            return Event(a["event"], "operator", minutes=a["minutes"],
                         confirmed=bool(confirmed), screen=screen, who=who)
    raise ValueError(f"{action_id!r} is not an operator action. They are: "
                     f"{', '.join(a['id'] for a in ACTIONS)}.")


def actions_for(m):
    """The transport panel for the machine as it stands: each action, whether
    the state takes it, and the confirm question with the show filled in."""
    out = []
    for a in ACTIONS:
        # Start now inside the guard is time dependent: the button stays
        # live and the press itself says how long is left.
        ok = m.state in ALLOWED[a["event"]]
        if a["event"] == END_NIGHT and m.state == OFF and not m.held_look:
            ok = False
        if a["event"] in (SKIP_NEXT, DELAY_NEXT, DELAY_REST) and \
                m.next_slot() is None:
            ok = False
        q = a["confirm"]
        out.append({"id": a["id"], "label": a["label"], "allowed": ok,
                    "confirm": q.format(show=m.running) if q else None})
    return out


# ---------------------------------------------------------------- views --

def slot_view(m, now=None):
    """Tonight's list for the page, in start order, with NEXT picked out."""
    nxt = m.next_slot()
    now = _utc(now) if now is not None else None
    out = []
    for s in sorted(m.slots, key=lambda s: (s.start, s.n)):
        status = NEXT if (nxt is not None and s.n == nxt.n) else s.status
        row = {"show": s.n, "start": m.hm(s.start),
               "start_iso": _local(m, s.start).isoformat(timespec="seconds"),
               "status": status, "reason": s.reason, "origin": s.origin,
               "planned": (m.hm(s.planned)
                           if s.planned is not None else None),
               "past_last_end": runs_late(m, s)}
        if now is not None and s.status == PENDING:
            row["in_s"] = int((s.start - now) // ONE_SECOND)
        out.append(row)
    return out


def machine_view(m, now=None):
    nxt = m.next_slot()
    now = _utc(now) if now is not None else None
    return {
        "date": m.date.isoformat(), "state": m.state, "fault": m.fault,
        "faults": list(m.faults), "running": m.running or None,
        "paused": m.state == PAUSED,
        "expected_end": (clock(_local(m, m.expected_end(now)))
                         if m.running else None),
        "delayed": ({"show": m.delayed().n,
                     "planned": clock(_local(m, m.delayed().start))}
                    if m.delayed() else None),
        "runs_late": bool(late_warnings(m)),
        "warnings": late_warnings(m),
        "last_end": m.hm(m.night_end) if m.night_end else None,
        # in_s is whole seconds, rounded down, for the journal and the
        # deck; in_s_exact is the same to the millisecond, for the rack
        # screen's countdown, which counts down smoothly from it (soak
        # 2026-10-21: aging whole seconds made its last digit flicker).
        "next": ({"show": nxt.n, "start": clock(_local(m, nxt.start)),
                  "in_s": (int((nxt.start - now) // ONE_SECOND)
                           if now is not None else None),
                  "in_s_exact": (round((nxt.start - now).total_seconds(), 3)
                                 if now is not None else None)}
                 if nxt else None),
        "guard_left_s": (int(-(-_guard_left(m, now) // 1))
                         if now is not None else None),
        # The idle look held after the last show (after_last_show "idle"):
        # the screens show End of night while this is true.
        "held_look": m.held_look,
        "after_last_show": m.after_last_show,
        "actions": actions_for(m),
    }


# ------------------------------------------------------------ the clock --

CLOCK_WARN_S = 2.0


def judge_clock_offset(offset_s, server=""):
    """(level, sentence) for an NTP offset. The clock is never set here or
    anywhere else; a bad clock is said out loud and left alone."""
    src = f" from {server}" if server else ""
    if offset_s is None:
        return ("unknown", f"The clock could not be checked against a time "
                           f"server{src}, so it is running unchecked. Shows "
                           f"start by this machine's clock.")
    ahead = "ahead of" if offset_s < 0 else "behind"
    size = abs(offset_s)
    if size > CLOCK_WARN_S:
        return ("warn", f"This machine's clock is {size:.1f} s {ahead} the "
                        f"time server{src}. Shows start by this clock, so "
                        f"they will be {size:.1f} s off. It was not changed; "
                        f"fix the time setting on this machine.")
    return ("ok", f"This machine's clock is within {size:.2f} s of the time "
                  f"server{src}.")
