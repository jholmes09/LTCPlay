"""BEYOND: the laser blank/unblank device layer.

Imported ONLY when a show file has a "beyond" block. The GPL show at
Dollywood never has one, so on the Mac none of this is loaded -- the same
inertness madmapper.py, clock.py and schedule_service.py each already rely
on: see test_the_gpl_path_never_loads_beyond.

Everything below follows the Pico bench report, 2026-09-25
(bench/bench_report_2026-09-25.md on branch bench/2026-09-25), section B8,
which override the handoff wherever the two differ. BEYOND is Pangolin's
laser show program; Andy Win's laser rig chases the same Art-Net timecode
ltcplay sends MadMapper (clock.py's ArtNetConfig already names more than one
node -- nothing anywhere in this codebase assumes a single timecode
destination; see the PR body's setup section for the two-node address split
B8.0 found: MadMapper on 127.0.0.1 or its Interface address, BEYOND on
127.0.0.2, because MadMapper binds specific addresses and BEYOND binds
0.0.0.0).

This module is DEVICE LAYER ONLY, like madmapper.py: blank() and unblank()
are the only two operations, there is no sequencing logic here, and this
module has no idea when a show starts, holds or aborts. An earlier version
of this PR wired blank/unblank into a scheduler-state-derived sequence
(hold()/resume()/abort()/closing(), reached through Link.on_transition);
that entire mechanism was removed after an opus review found real races
from deriving actions from state pairs on the scheduler's own unordered
hook threads (see madmapper.py's module docstring). The follow-up
"conductor" module is what will decide WHEN to call blank()/unblank(), on
one serialized executor, with the real ordering guarantees Hold, Resume,
Abort and Closing each need.

devices.py, alongside this module, composes blank()/unblank() with
madmapper.py's own primitives into on_hold()/on_resume()/on_abort() --
plain synchronous functions with the handoff's ordering already built in,
ready for that future conductor to call directly without re-deriving it.
Abort blanks BEYOND at once, before the video and audio fade (Jeff and
Andy, 2026-10-04): this module's allow-list (S5, below) permits only the
two exact values 0.0 and 100.0, and that is the design, not a gap. There
is no laser ramp anywhere.

The facts that shape this module:

  No feedback, ever (like MadMapper: bench B2.4, and BEYOND's own OSC
  Monitor in the bench only ever showed messages ltcplay SENT, never a
  reply). So nothing here can confirm a command landed on its own -- see
  blank()/unblank()'s own retry-and-report design below, and health(),
  which says only that a command was sent and what happened trying,
  never a liveness claim (Jeff/Andy, 2026-09-26: "Don't show any liveness
  for BEYOND on the health panel beyond command sent").

  The blank (B8.3): `/beyond/master/livecontrol/brightness` ,f 0. BEYOND's
  preview went black at once, no ramp needed (bench: "Preview black at 0,
  back at 100"). Unblank is the same address with ,f 100. The timeline and
  the timecode input both keep running throughout: this is a real blank,
  not a stop.

  unblank() itself requires an explicit `in_show` (True/False, no default,
  same strictness devices.py's on_resume() already enforces): "No lasers
  during intermission" has to hold even for a caller that reaches this
  primitive directly instead of going through devices.py's on_resume(),
  which is the only sanctioned path for deciding when a Resume may bring
  the lasers back. See unblank()'s own docstring for exactly what happens
  when in_show is False.

  blank()/unblank() send the brightness packet 3 times, about 20 ms apart,
  and check whether at least one actually got out (an audit of the first
  version of this PR, round 2, found a failed send was still journaled as
  "blanked" -- a false "the lasers are down" report is worse than no
  report, since it is trusted). A failed socket open is retried within the
  same call rather than silently dropped by the socket's own reopen
  backoff, which exists for ordinary traffic, not a deliberate short retry
  burst a few tens of milliseconds long.

  ONLY the brightness address, and ONLY the values 0.0 and 100.0, are ever
  allowed off this module at all (S5, an audit finding: a deny list alone
  let `/beyond/general/blackout` (wrong case), a trailing slash, a
  wildcard, an OSC bundle-looking string and a dozen other near-misses
  straight through, and nothing below _send() enforced anything at all).
  See _allowed(), enforced at BOTH _send() and the socket's own send() --
  two layers, so a future change that bypasses one still meets the other.
  The original exact-address deny list for BlackOut/MasterPause is kept as
  a third, explicit layer on top of that, named for what it is (the two
  addresses that must never be sent, not just "not brightness"):

    /beyond/general/BlackOut restarts BEYOND's own application core (bench
    B8.3) and switches its TC-IN toolbar toggle off; the only way back is a
    manual "Show it now" press, and a second BlackOut does not undo it.

    /beyond/general/MasterPause freezes the beams on whatever they were
    doing when it arrived (bench: "beams frozen") -- a static beam, the
    exact hazard a blank exists to prevent, not achieve.

  Laser output on and off (Jeff's ruling 1, 2026-10-22): the allow-list
  was extended, deliberately and by exactly two addresses, for the laser
  arm (laserarm.py). `/beyond/general/EnableLaserOutput` and
  `/beyond/general/DisableLaserOutput`, each with NO argument at all (an
  OSC message whose type tag string is a bare ","). Both are on Pangolin's
  OSC list and both were accepted by BEYOND 5.5 in the bench (B8.3, the
  OSC Monitor); with no laser hardware attached the bench could not see
  what they do to a projector, and EnableLaserOutput did NOT undo a
  BlackOut. They are GLOBAL: BEYOND's own laser output switch, every
  projector and zone at once. No per-projector or per-zone enable,
  disable or brightness address is verified anywhere in this repo, so
  none is allowed here; laserarm.py says what that means for one laser
  disarmed while another is armed. Nothing else changed: brightness still
  takes only 0.0 and 100.0, BlackOut and MasterPause are still refused by
  name, and enable_output() needs an explicit armed=True, the same
  strictness unblank()'s in_show has. disable_output() cuts short an
  enable_output() under way on another thread, the way a blank cuts an
  unblank.

  The calibration test level (Jeff, 2026-11-29): a third brightness
  value, TEST_VALUE (10.0), and only test_brightness() may send it. Found
  on the show PC that day: with the between-show blank standing (0), a
  test grid cue started over OSC runs but draws nothing, so a laser test
  never lit from the rack screen. While a calibration test is on the
  master brightness is 10, and the last test off puts it back to 0
  (end_test_brightness()). Nothing else changed: _allowed() passes 10.0
  only with test=True, which only test_brightness() gives; a blank cuts a
  test level short and wins over it (a 10 is never BEYOND's last word
  after a blank); nothing here sends a 10 while the show level (100)
  stands, and an unblank is never followed by a 10 or by the test's own
  0. See test_brightness().

  "Keep running even though timecode stops" MUST be OFF in BEYOND's own
  Settings > Configuration > Timecode In (bench B8.2): the default, ON,
  keeps the lasers moving straight through a frozen or lost timecode feed.
  This is a manual, one-time BEYOND setting, not something OSC can read
  back or this module can enforce in code -- see the PR body's BEYOND
  setup section, and the same section's note that the TC-IN toolbar
  toggle has to be checked by eye before every show, since it switches
  itself off after a BlackOut or a Configuration OK and BEYOND exposes no
  OSC way to read it.

  Safe defaults (an audit finding, S6): build() blanks once immediately,
  before returning, so a fresh link never starts in an unknown state; and
  close() blanks before it closes the socket, so tearing a link down never
  leaves the lasers live by omission.
"""
import ipaddress
import math
import socket
import struct
import threading
import time

# Deliberately NOT `from . import madmapper`: this module has its own tiny
# copy of the OSC wire format and the self-healing socket, the same way
# clock.py's TimecodeOut and output.py's Sender each have their own socket
# rather than sharing one. It also keeps this module's own inertness proof
# honest: a show file with a "beyond" block but no "madmapper" block must
# not load madmapper.py just to blank the lasers, and
# test_the_gpl_path_never_loads_madmapper enumerates every module except
# madmapper.py itself, which would otherwise import it right back in
# through here.

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8100                    # bench B8: 8000 clashes with MadMapper
BRIGHTNESS_ADDR = "/beyond/master/livecontrol/brightness"
BLANK_VALUE = 0.0
UNBLANK_VALUE = 100.0
ALLOWED_VALUES = (BLANK_VALUE, UNBLANK_VALUE)
# The calibration test level (Jeff, 2026-11-29): the grids at 10%. NOT in
# ALLOWED_VALUES: _allowed() passes it only with test=True, and only
# Beyond.test_brightness() says test=True.
TEST_VALUE = 10.0
# BEYOND's own laser output switch, on and off (Jeff's ruling 1,
# 2026-10-22). GLOBAL, and sent with NO argument: `value` is None for
# these two and nothing else. See the module docstring.
ENABLE_OUTPUT_ADDR = "/beyond/general/EnableLaserOutput"
DISABLE_OUTPUT_ADDR = "/beyond/general/DisableLaserOutput"
OUTPUT_ADDRESSES = frozenset((ENABLE_OUTPUT_ADDR, DISABLE_OUTPUT_ADDR))
# The whole allow-list, for the selftest to hold exactly: these three
# addresses and nothing else ever leave this module.
ALLOWED_ADDRESSES = frozenset((BRIGHTNESS_ADDR,)) | OUTPUT_ADDRESSES

# OSC pattern-matching special characters (the OSC 1.0 spec's own address
# pattern syntax) plus the bundle marker: none of these can ever appear in
# a single, exact, allowed address, but _allowed() checks for them
# explicitly anyway -- see its own docstring for why.
_SPECIAL_CHARS = frozenset("*?[]{}#")

# NEVER sent by this module, under any path. Named for what they are, on
# top of (not instead of) the allow-list in _allowed(): see the module
# docstring's "ONLY the brightness address" paragraph.
FORBIDDEN_ADDRESSES = frozenset(("/beyond/general/BlackOut",
                                 "/beyond/general/MasterPause"))

RETRY_COUNT = 3
RETRY_INTERVAL_S = 0.02          # about 20 ms apart, per the audit


class BeyondConfigError(ValueError):
    """A beyond block that cannot run, with the sentence that says why."""


def _obj(v, where, what):
    if not isinstance(v, dict):
        raise BeyondConfigError(f"{where}: {what} must be an object like "
                                f"{{...}}")
    return v


def _no_typos(doc, keys, where, what):
    unknown = sorted(k for k in doc if k not in keys)
    if unknown:
        raise BeyondConfigError(
            f"{where}: {what} has no setting "
            f"{', '.join(repr(k) for k in unknown)}; it takes: "
            f"{', '.join(sorted(keys))}.")


def _str(doc, key, where, what, default=None, required=False):
    v = doc.get(key, default)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v.strip():
        raise BeyondConfigError(f"{where}: {what}.{key} has to be a name, "
                                f"not {v!r}.")
    return v.strip()


def _port(doc, key, where, what, default):
    v = doc.get(key, default)
    if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 65535:
        raise BeyondConfigError(f"{where}: {what}.{key} is a port number, "
                                f"1 to 65535, not {v!r}.")
    return v


class BeyondConfig:
    """The "beyond" block of a show file, validated. There is no
    "address" setting on purpose: the brightness address is the only one
    this module ever sends, and it is not configurable -- see _allowed()."""

    KEYS = frozenset(("host", "port", "notes"))

    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT):
        self.host = host
        self.port = port

    @classmethod
    def parse(cls, doc, where="timeline"):
        what = "'beyond'"
        _obj(doc, where, what)
        _no_typos(doc, cls.KEYS, where, what)
        host = _str(doc, "host", where, what, DEFAULT_HOST, required=True)
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            # A name is looked up again on every one of the 3 packets in a
            # blank. On a show network whose name server is unreachable each
            # lookup can take seconds, so a blank could take seconds too.
            # IPv4 only: the socket below is AF_INET, so an IPv6 address
            # would be accepted here and then every blank would fail to
            # send (review round 3).
            raise BeyondConfigError(
                f"{where}: {what}.host has to be an IPv4 address like "
                f"127.0.0.2 or 192.168.1.20, not {host!r}. A name is looked "
                f"up on every laser blank, and on a show network without a "
                f"working name server that can delay the blank by seconds. "
                f"An IPv6 address cannot be reached at all: ltcplay talks "
                f"to BEYOND over IPv4.") from None
        port = _port(doc, "port", where, what, DEFAULT_PORT)
        if port == 8000:
            raise BeyondConfigError(
                f"{where}: {what}.port is 8000, MadMapper's own OSC input "
                f"port on the same PC (bench B8). BEYOND needs its own "
                f"port; the bench used 8100. In BEYOND itself: Settings > "
                f"OSC > OSC Settings, Enable receiving OSC messages on, "
                f"Incoming port 8100 (it defaults to off, and to 8000 once "
                f"turned on).")
        return cls(host, port)

    def summary(self):
        return f"{self.host}:{self.port}"


def _allowed(address, value, test=False):
    """S5's allow-list: the ONLY things this module may ever send are the
    brightness address, with the value exactly 0.0 or 100.0 (or, with
    test=True and only then, exactly TEST_VALUE and nothing else: the
    calibration test level, test_brightness()), and BEYOND's
    EnableLaserOutput and DisableLaserOutput, with no argument at all
    (value None; Jeff's ruling 1, 2026-10-22). Checked at
    BOTH _send() and _Socket.send() (see each) -- an audit (R6) found a
    deny list alone let a wrong-case address, a trailing slash, a doubled
    slash, an OSC wildcard/range/alternation pattern and a direct call
    below _send() all straight through; none of those can pass an
    EXACT-match allow-list, which is what this is, checked as such (not
    merely inferred from the special-character reject, which is kept as
    an explicit, separately testable condition even though the exact-match
    check below already excludes every string that contains one)."""
    if not isinstance(address, str):
        return False
    if address.startswith("#"):
        return False
    if address in OUTPUT_ADDRESSES:
        # Exactly one of the two output switches, and no argument: a
        # value of any kind (0, 1, "on", 0.0) is refused.
        return value is None
    if any(c in _SPECIAL_CHARS for c in address):
        return False
    if address != BRIGHTNESS_ADDR:
        return False
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    if math.isnan(value):
        return False
    if test is not False:
        # The laser-test path: the test level and nothing else. Anything
        # but the real bool True is not the test path.
        return test is True and value == TEST_VALUE
    return any(value == v for v in ALLOWED_VALUES)


def _pad(b):
    """Null-terminate then pad to a 4-byte boundary: at least one null,
    always. The identical rule madmapper.py's own _pad follows -- both are
    the OSC 1.0 spec, not a shared implementation."""
    b = b + b"\x00"
    while len(b) % 4:
        b += b"\x00"
    return b


def _encode_float(address, value):
    """One OSC message carrying exactly one float argument -- all this
    module ever needs to send (brightness, 0.0 or 100.0). The same wire
    format madmapper.py's own encode() produces (see that module's own
    test against the bench's captured bytes); this module's copy is
    proved against the bench's own B8.3 numbers by
    test_beyond_osc_bytes_and_config_refusals."""
    if not isinstance(address, str) or not address.startswith("/"):
        raise ValueError(f"an OSC address has to start with /, not "
                         f"{address!r}")
    return (_pad(address.encode("utf-8")) + _pad(b",f")
           + struct.pack(">f", float(value)))


def _encode_no_args(address):
    """One OSC message with NO argument: the address, then a type tag
    string that is a bare "," (OSC 1.0), padded. All EnableLaserOutput and
    DisableLaserOutput ever carry."""
    if not isinstance(address, str) or not address.startswith("/"):
        raise ValueError(f"an OSC address has to start with /, not "
                         f"{address!r}")
    return _pad(address.encode("utf-8")) + _pad(b",")


def _encode(address, value):
    """The packet for one allowed message: no argument for the two output
    switches, one float for brightness."""
    if value is None:
        return _encode_no_args(address)
    return _encode_float(address, value)


class _Socket:
    """One UDP socket to BEYOND. Never raises OSError into the caller --
    the same self-healing rule clock.py's TimecodeOut, output.py's Sender
    and madmapper.py's own socket all follow, scaled down for one
    destination and no acks (bench B8: BEYOND answers nothing at all, so a
    "failure" here only ever means the OS refused to hand the packet to
    the network). DOES raise BeyondConfigError for anything that fails
    _allowed() or is one of the two forbidden addresses -- see the module
    docstring's "ONLY the brightness address" paragraph: this is the
    lowest level anything reaches the network from, so this is where the
    guard has to hold even if every layer above it did not."""

    FAILURES_BEFORE_REOPEN = 3
    REOPEN_BACKOFF_S = 1.0

    def __init__(self, host, port, socket_factory=None,
                clock=time.perf_counter, on_fail=None):
        self.host = host
        self.port = port
        self._factory = socket_factory or self._default_socket
        self._clock = clock
        self.on_fail = on_fail
        self._sock = None
        self._fails = 0
        self._last_open = None
        self.packets_sent = 0
        self.send_errors = 0
        self.last_error = ""
        self.last_error_at = None
        self.last_ok_at = None
        # A blank may be sent from the pressing thread while the
        # conductor's executor is part way through an unblank (Beyond's
        # own docstring), so two threads can reach this socket at once.
        # Only opening is guarded; sendto() itself is never held up.
        self._open_lock = threading.Lock()

    @staticmethod
    def _default_socket():
        return socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def _ensure(self, now, force=False):
        with self._open_lock:
            if self._sock is not None:
                return self._sock
            if not force and self._last_open is not None and \
                    now - self._last_open < self.REOPEN_BACKOFF_S:
                return None
            self._last_open = now
            try:
                self._sock = self._factory()
            except OSError as e:
                self._fail(now, f"open: {e}")
                return None
            return self._sock

    def _fail(self, now, msg):
        self.send_errors += 1
        self.last_error = msg
        self.last_error_at = now
        if self.on_fail:
            try:
                self.on_fail(msg)
            except Exception:
                pass

    def send(self, address, value, force=False, test=False):
        if address in FORBIDDEN_ADDRESSES or \
                not _allowed(address, value, test=test):
            raise BeyondConfigError(
                f"beyond.py's socket layer refuses to send {address!r} "
                f"with value {value!r}: only the brightness address, "
                f"with 0.0 or 100.0 (10.0 from the calibration test "
                f"alone), and EnableLaserOutput or "
                f"DisableLaserOutput with no argument, are ever allowed "
                f"off this module (S5).")
        now = self._clock()
        sock = self._ensure(now, force=force)
        if sock is None:
            return False
        pkt = _encode(address, value)
        try:
            sock.sendto(pkt, (self.host, self.port))
        except OSError as e:
            self._fail(now, f"{address}: {e}")
            self._fails += 1
            if self._fails >= self.FAILURES_BEFORE_REOPEN:
                self._fails = 0
                self.close()
            return False
        self.packets_sent += 1
        self._fails = 0
        self.last_ok_at = now
        return True

    def close(self):
        s, self._sock = self._sock, None
        if s is not None:
            try:
                s.close()
            except OSError:
                pass


def _for_show(show):
    return f" for show {show}" if show else ""


class Beyond:
    """BEYOND's OSC transport: blank and unblank ONLY (bench B8.3). No
    ramp -- brightness jumps at once in the bench. Pure device layer: no
    sequencing, no idea when a show starts, holds or aborts (see the
    module docstring).

    Each call sends the brightness packet 3 times, about 20 ms apart
    (RETRY_COUNT/RETRY_INTERVAL_S), forcing the socket open on every
    attempt rather than trusting a single try. Returns True the instant at
    least one of the 3 got out, False if all 3 failed -- and only ever
    journals the calm "blanked"/"unblanked" sentence when it actually
    succeeded; a failure gets its own sentence, flagged as a fault, never
    silently reported as done.

    A blank cuts short an unblank already under way on another thread
    (independent review of PR #29, finding D). The conductor's Abort
    blanks on the pressing thread, never queued behind whatever the
    conductor's executor is doing, and that may be an unblank part way
    through its 3 packets. So every blank() bumps `_blank_epoch` before
    its first packet, and an unblank checks it before EVERY one of its
    packets and stops once it has moved. A 100 packet that was already on
    its way out when the blank began is followed by the 0 again from the
    unblank itself, with the same 3 tries as a blank. Nothing here ever
    holds a lock across a send, so a slow socket never makes a blank wait
    for an unblank.

    What this does NOT cover on its own (review round 3, probe b2 a): an
    unblank that has been entered but is paused before it reads
    `_blank_epoch` for the first time. A blank that lands in that window
    bumps the counter before the unblank has noted it, so the unblank
    then reads the new value as its starting point and sends all three
    100s after the blank's 0s; the lasers end up lit. Inside this module
    nothing closes that window. In production it is closed by the
    conductor: it passes unblank()'s `still_wanted` ("is this restore
    still the latest request"), and it makes that false, under its own
    lock, BEFORE it calls blank(). still_wanted is asked before every
    packet, the first one included, so an unblank paused anywhere stops
    before any 100. A caller that calls unblank() and blank() from two
    threads without a still_wanted gets no such promise."""

    def __init__(self, cfg, socket_factory=None, clock=time.perf_counter,
                sleep=time.sleep, journal=None):
        self.cfg = cfg
        self.journal = journal
        self._sleep = sleep
        self._osc = _Socket(cfg.host, cfg.port, socket_factory=socket_factory,
                            clock=clock, on_fail=self._on_send_fail)
        self._lock = threading.Lock()
        self._blank_epoch = 0
        self._disable_epoch = 0
        # The calibration test level (test_brightness()). _lit: the show
        # level (100) was asked for and no blank has come since; no 10 is
        # sent while it stands. _test_on: a 10 was sent and neither a
        # blank, an unblank nor end_test_brightness() has come since.
        # _test_lock is held across each test-path packet (the 10, and the
        # 0 that ends a test) and taken by unblank() on its way in, so
        # every such packet is either out before the first 100 or never
        # sent. blank() never takes it: a blank waits for nothing.
        self._lit = False
        self._test_on = False
        self._test_lock = threading.Lock()
        self.test_result = None        # "ok", "failed", "refused" or "cut"
        self.last_command = None       # "blank" or "unblank"
        self.last_result = None        # "ok", "failed", "refused" or "cut"
        self.output_command = None     # "enable" or "disable"
        self.output_result = None      # "ok", "failed", "refused" or "cut"

    def _on_send_fail(self, msg):
        self._note(f"A BEYOND command failed: {msg}.", action="command",
                  outcome="failed", fault=True)

    def _note(self, text, **extra):
        if self.journal:
            try:
                self.journal(text, **extra)
            except Exception:
                pass

    def _send(self, address, value=0.0, force=False, test=False):
        """The one place any OSC message reaches BEYOND above the socket
        layer. Refuses the two forbidden addresses AND anything that
        fails the allow-list outright (both checked again, independently,
        at _Socket.send() itself -- see its own docstring)."""
        if address in FORBIDDEN_ADDRESSES or \
                not _allowed(address, value, test=test):
            raise BeyondConfigError(
                f"beyond.py refuses to send {address!r} with value "
                f"{value!r}: only the brightness address, with 0.0 or "
                f"100.0 (10.0 from the calibration test alone), and "
                f"EnableLaserOutput or DisableLaserOutput with "
                f"no argument, are ever allowed (S5), and "
                f"BlackOut/MasterPause are refused by name as well (BlackOut restarts BEYOND's "
                f"own core and needs a manual recovery; MasterPause "
                f"freezes the beams, a static-beam hazard).")
        return self._osc.send(address, value, force=force, test=test)

    def _send_retried(self, value):
        ok = False
        for i in range(RETRY_COUNT):
            if self._send(BRIGHTNESS_ADDR, value, force=True):
                ok = True
            if i < RETRY_COUNT - 1:
                self._sleep(RETRY_INTERVAL_S)
        return ok

    @staticmethod
    def _wanted(still_wanted):
        if still_wanted is None:
            return True
        try:
            return still_wanted() is True
        except Exception:
            return False

    def _unblank_retried(self, still_wanted):
        """_send_retried(UNBLANK_VALUE), but cut short by a blank that
        starts after the epoch read below, or by `still_wanted` turning
        false. Returns (ok, cut). See the class docstring, including the
        window before that first read which only still_wanted closes."""
        with self._lock:
            epoch = self._blank_epoch
        ok = False
        for i in range(RETRY_COUNT):
            with self._lock:
                if self._blank_epoch != epoch or \
                        not self._wanted(still_wanted):
                    return ok, True
            if self._send(BRIGHTNESS_ADDR, UNBLANK_VALUE, force=True):
                ok = True
            with self._lock:
                late = self._blank_epoch != epoch
            if late:
                # A blank began while this 100 was on its way out: the 0
                # again, after it, so BEYOND's last word is dark. Sent with
                # the same 3 tries as a blank (review round 3): the blank
                # itself may already have returned True, so a single 0
                # lost on its way out would leave the lasers lit while
                # everything above this module believes they are dark.
                self._send_retried(BLANK_VALUE)
                return ok, True
            if i < RETRY_COUNT - 1:
                self._sleep(RETRY_INTERVAL_S)
        return ok, False

    def blank(self, show=None):
        """A real blank command: brightness to 0. The timeline and the
        timecode input both keep running (bench B8.3) -- this never stops
        or pauses anything on BEYOND's side, only dims its output dark.
        Returns True if at least one of the 3 packets got out. Stops an
        unblank under way on another thread before its next packet, with
        one exception the caller's still_wanted has to cover (class
        docstring)."""
        with self._lock:
            # A blank ends the test level and the show level alike.
            self._test_on = False
            self._lit = False
        with self._lock:
            self._blank_epoch += 1
        ok = self._send_retried(BLANK_VALUE)
        self.last_command = "blank"
        self.last_result = "ok" if ok else "failed"
        if ok:
            self._note(f"BEYOND blanked{_for_show(show)}.", action="blank",
                      show=show)
        else:
            self._note(
                f"BEYOND failed to blank{_for_show(show)}: no packet got "
                f"out after {RETRY_COUNT} tries. The lasers may still be "
                f"showing whatever they were.", action="blank",
                outcome="failed", show=show, fault=True)
        return ok

    def unblank(self, show=None, *, in_show, still_wanted=None):
        """Send brightness 100 -- but ONLY when `in_show` is the real bool
        True. unblank() is a public primitive, callable directly (there is
        no other way to reach BEYOND from outside this module), so this is
        where "No lasers during intermission" (handoff, section 5) has to
        hold even if a caller reaches this primitive directly instead of
        going through devices.py's on_resume() -- the only SANCTIONED path
        for deciding when a Resume may bring the lasers back. This is a
        second, independent layer on top of on_resume()'s own in_show
        check, the identical "hold even if a layer above it did not"
        pattern S5's allow-list already follows twice over (see
        _allowed()'s own docstring and _Socket.send()).

        `in_show` has no default, on purpose, matching on_resume()'s own
        rule exactly: it must be the real bool True or False. Anything else
        (a state name, "false", 1, None) raises TypeError BEFORE anything
        is sent, rather than being read as truthy.

        When `in_show` is not True, nothing is sent at all -- no packet,
        no socket even opened -- and this returns False, the same "did not
        happen" value a failed send reports; the refusal is also noted
        through this Beyond's own `journal`, if one is configured, so a
        direct call still leaves a trace even though devices.py's
        on_resume() logs its own, fuller refusal sentence through its own
        journal for the sanctioned path.

        Returns True if at least one of the 3 packets got out, False if
        all 3 failed OR the unblank was refused for in_show=False, OR it
        was cut short: by a blank on another thread, or by `still_wanted`
        (a function, checked before every packet) no longer returning
        True. A cut unblank never sends another 100 (class docstring)."""
        if not isinstance(in_show, bool):
            raise TypeError(
                f"unblank() needs in_show=True or in_show=False, not "
                f"{in_show!r}: whether the lasers may come back is never "
                f"guessed from a truthy value.")
        if in_show is not True:
            self.last_command = "unblank"
            self.last_result = "refused"
            self._note(
                f"BEYOND stays blanked{_for_show(show)}: unblank() was "
                f"called with in_show=False (no lasers during "
                f"intermission).", action="unblank", outcome="refused",
                show=show)
            return False
        # The show level from here on: no test-path packet (a 10, or the 0
        # that ends a test) starts after this, and one on its way out is
        # out before the first 100 below (_test_lock).
        with self._test_lock:
            with self._lock:
                self._lit = True
                self._test_on = False
        ok, cut = self._unblank_retried(still_wanted)
        self.last_command = "unblank"
        if cut:
            self.last_result = "cut"
            self._note(
                f"BEYOND unblank{_for_show(show)} stopped part way: a blank "
                f"or a newer request came in first.",
                action="unblank", outcome="cut", show=show)
            return False
        self.last_result = "ok" if ok else "failed"
        if ok:
            self._note(f"BEYOND unblanked{_for_show(show)}.",
                      action="unblank", show=show)
        else:
            self._note(
                f"BEYOND failed to unblank{_for_show(show)}: no packet "
                f"got out after {RETRY_COUNT} tries. The lasers stay "
                f"dark.", action="unblank", outcome="failed", show=show,
                fault=True)
        return ok

    # -- the calibration test level (Jeff, 2026-11-29) --------------------
    def _test_zero_retried(self):
        """The 0 that ends a test level, 3 tries: each one only while the
        show level does not stand, checked and sent under _test_lock, so
        it never lands after an unblank's 100. Returns (ok, cut)."""
        ok = False
        for i in range(RETRY_COUNT):
            with self._test_lock:
                with self._lock:
                    lit = self._lit
                if lit:
                    return ok, True
                if self._send(BRIGHTNESS_ADDR, BLANK_VALUE, force=True):
                    ok = True
            if i < RETRY_COUNT - 1:
                self._sleep(RETRY_INTERVAL_S)
        return ok, False

    def test_brightness(self, show=None, *, permitted, still_wanted=None):
        """Brightness TEST_VALUE (10), for a laser calibration test: 3
        times about 20 ms apart, and the only way a 10 ever leaves this
        module. `permitted` has no default, as unblank()'s in_show has
        none: a function that answers the real bool True while a test
        may be lit (no show live, no Abort standing; the engine's own
        check). It and `still_wanted` (the test is still on) are asked
        before EVERY packet, the first included; anything but True, a
        raise included, sends nothing more.

        Never while the show level stands (an unblank asked for 100 and
        no blank has come since): refused, nothing sent. A blank on
        another thread cuts it short before its next packet, and a 10
        already on its way out when the blank began is followed by the 0
        again, 3 tries, so a 10 is never BEYOND's last word after a
        blank. An unblank that begins meanwhile is never followed by a 10
        (the class's _test_lock). The same window unblank() has, a blank
        that lands before the first epoch read, is closed the same way:
        by the caller's still_wanted, made false before the blank's first
        packet (beyondtc.Blanking.blank, lasertest.LaserTests.blanked).

        Returns True if at least one 10 got out and nothing cut it."""
        if not callable(permitted):
            raise TypeError(
                f"test_brightness() needs permitted, a function answering "
                f"True while a laser test may be lit, not {permitted!r}: "
                f"whether a test level may be sent is never guessed.")
        with self._lock:
            epoch = self._blank_epoch
        ok = False
        cut = refused = False
        for i in range(RETRY_COUNT):
            if not self._wanted(permitted):
                refused = not ok
                cut = ok
                break
            if not self._wanted(still_wanted):
                cut = True
                break
            with self._test_lock:
                with self._lock:
                    lit = self._lit
                    stale = self._blank_epoch != epoch
                    if not lit and not stale:
                        self._test_on = True
                if lit or stale:
                    refused = lit and not ok
                    cut = not refused
                    break
                if self._send(BRIGHTNESS_ADDR, TEST_VALUE, force=True,
                              test=True):
                    ok = True
            with self._lock:
                late = self._blank_epoch != epoch
            if late:
                # A blank began while this 10 was on its way out: the 0
                # again, after it (unless the show level has been asked
                # for since, whose 100s all follow this 10 anyway).
                self._test_zero_retried()
                cut = True
                break
            if i < RETRY_COUNT - 1:
                self._sleep(RETRY_INTERVAL_S)
        if refused:
            self.test_result = "refused"
            self._note(
                f"BEYOND stays as it is{_for_show(show)}: no test "
                f"brightness is sent while a show is live, an Abort stands "
                f"or the show level is up.", action="test_brightness",
                outcome="refused", show=show)
            return False
        if cut:
            self.test_result = "cut"
            self._note(
                f"BEYOND test brightness{_for_show(show)} stopped part way: "
                f"a blank, a show start or the test's own end came in "
                f"first.", action="test_brightness", outcome="cut",
                show=show)
            return False
        self.test_result = "ok" if ok else "failed"
        if ok:
            self._note(f"BEYOND at test brightness (10%){_for_show(show)}.",
                       action="test_brightness", show=show)
        else:
            self._note(
                f"BEYOND test brightness failed{_for_show(show)}: no packet "
                f"got out after {RETRY_COUNT} tries. The test grids stay "
                f"dark.", action="test_brightness", outcome="failed",
                show=show, fault=True)
        return ok

    def end_test_brightness(self, show=None):
        """The last calibration test went off: brightness back to 0, the
        between-show blank, 3 tries. Only while a test level stands: after
        a blank (already 0) or an unblank (the show's 100, which this must
        never undo) nothing is sent and this returns None. True when a 0
        got out, False when none did (the level may still be 10: a fault
        line, and a later call tries again)."""
        with self._lock:
            standing = self._test_on and not self._lit
        if not standing:
            return None
        ok, cut = self._test_zero_retried()
        if cut:
            return None
        if ok:
            with self._lock:
                self._test_on = False
            self._note(f"BEYOND blanked{_for_show(show)}: the calibration "
                       f"test level is off.", action="test_brightness",
                       outcome="ended", show=show)
            return True
        self._note(
            f"BEYOND failed to blank{_for_show(show)} after the calibration "
            f"test: no packet got out after {RETRY_COUNT} tries. The lasers "
            f"may still be at test brightness (10%).",
            action="test_brightness", outcome="failed", show=show,
            fault=True)
        return False

    # -- BEYOND's laser output switch (Jeff's ruling 1, 2026-10-22) -------
    def _send_output_retried(self, address):
        ok = False
        for i in range(RETRY_COUNT):
            if self._send(address, None, force=True):
                ok = True
            if i < RETRY_COUNT - 1:
                self._sleep(RETRY_INTERVAL_S)
        return ok

    def disable_output(self, show=None):
        """BEYOND's laser output OFF: /beyond/general/DisableLaserOutput,
        no argument, 3 times about 20 ms apart. GLOBAL (every projector).
        Stops an enable_output() under way on another thread before its
        next packet, and one already on its way out is followed by the
        disable again. Returns True if at least one packet got out."""
        with self._lock:
            self._disable_epoch += 1
        ok = self._send_output_retried(DISABLE_OUTPUT_ADDR)
        self.output_command = "disable"
        self.output_result = "ok" if ok else "failed"
        if ok:
            self._note(f"BEYOND laser output disabled{_for_show(show)} "
                       f"(DisableLaserOutput).", action="laser_output",
                       outcome="disabled", show=show)
        else:
            self._note(
                f"BEYOND laser output could NOT be disabled"
                f"{_for_show(show)}: no DisableLaserOutput packet got out "
                f"after {RETRY_COUNT} tries. The laser output may still be "
                f"on.", action="laser_output", outcome="failed", show=show,
                fault=True)
        return ok

    def enable_output(self, show=None, *, armed, still_wanted=None):
        """BEYOND's laser output ON: /beyond/general/EnableLaserOutput, no
        argument, 3 times about 20 ms apart, but ONLY when `armed` is the
        real bool True (no default; anything else raises TypeError before
        anything is sent, as unblank()'s in_show does). GLOBAL: it turns
        on BEYOND's output for every projector at once, so the caller
        (laserarm.py) sends it only when every laser is armed and none is
        locked out. `still_wanted` is asked before every packet, the first
        included, and a disable on another thread cuts it short: a cut or
        refused enable never sends another packet, and returns False."""
        if not isinstance(armed, bool):
            raise TypeError(
                f"enable_output() needs armed=True or armed=False, not "
                f"{armed!r}: whether BEYOND's laser output may come on is "
                f"never guessed from a truthy value.")
        if armed is not True:
            self.output_command = "enable"
            self.output_result = "refused"
            self._note(f"BEYOND laser output stays off{_for_show(show)}: "
                       f"enable_output() was called with armed=False.",
                       action="laser_output", outcome="refused", show=show)
            return False
        with self._lock:
            epoch = self._disable_epoch
        ok = False
        cut = False
        for i in range(RETRY_COUNT):
            with self._lock:
                if self._disable_epoch != epoch or \
                        not self._wanted(still_wanted):
                    cut = True
                    break
            if self._send(ENABLE_OUTPUT_ADDR, None, force=True):
                ok = True
            with self._lock:
                late = self._disable_epoch != epoch
            if late:
                # A disable began while this enable was on its way out:
                # the disable again, after it, so BEYOND's last word is off.
                self._send_output_retried(DISABLE_OUTPUT_ADDR)
                cut = True
                break
            if i < RETRY_COUNT - 1:
                self._sleep(RETRY_INTERVAL_S)
        self.output_command = "enable"
        if cut:
            self.output_result = "cut"
            self._note(f"BEYOND laser output enable{_for_show(show)} "
                       f"stopped part way: a disable or a disarm came in "
                       f"first.", action="laser_output", outcome="cut",
                       show=show)
            return False
        self.output_result = "ok" if ok else "failed"
        if ok:
            self._note(f"BEYOND laser output enabled{_for_show(show)} "
                       f"(EnableLaserOutput).", action="laser_output",
                       outcome="enabled", show=show)
        else:
            self._note(f"BEYOND laser output could not be enabled"
                       f"{_for_show(show)}: no EnableLaserOutput packet got "
                       f"out after {RETRY_COUNT} tries. The lasers stay "
                       f"dark.", action="laser_output", outcome="failed",
                       show=show, fault=True)
        return ok

    def health(self):
        """No liveness claim -- BEYOND sends no feedback at all (bench
        B8), so this says only that a command was sent, what happened
        trying, and how many packets actually went out."""
        return {"last_command": self.last_command,
                "last_result": self.last_result,
                "output_command": self.output_command,
                "output_result": self.output_result,
                "test_level": self._test_on,
                "packets_sent": self._osc.packets_sent,
                "last_sent_at": self._osc.last_ok_at}

    def close(self):
        """A safe default (S6): blank before closing, so tearing this
        link down never leaves the lasers live by omission."""
        try:
            self.blank()
        except Exception:
            pass
        self._osc.close()


def build(cfg, journal=None, clock=time.perf_counter, sleep=time.sleep,
         socket_factory=None):
    """A Beyond, blanked once immediately (S6's other safe default: a
    fresh link never starts in an unknown state)."""
    link = Beyond(cfg, socket_factory=socket_factory, clock=clock,
                 sleep=sleep, journal=journal)
    link.blank()
    return link
