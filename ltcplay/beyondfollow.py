"""Is BEYOND's timeline following the timecode this program sends?

Show PC, 2026-12-07: BEYOND's TC-IN button was off. Every laser command
went out and BEYOND played no show cue for seven shows; nothing here could
tell. BEYOND sends nothing back by itself (beyond.py, bench B8). It can be
made to: a background PangoScript in BEYOND that waits for the timeline to
pass MARK_S and sends one OSC message to this PC (OPERATOR.md has the
script). This module listens for that message.

  Listener  a UDP socket on loopback, its own thread: the time each
            ADDRESS message arrived, and nothing else.
  verdict() for a show whose timecode started at `t0`: "following" when
            no message came in the first QUIET_S (the timeline was taken
            back to the start) and one came by WAIT_S (it passed the
            mark); "not following" otherwise; None before WAIT_S.

Off unless ltcplay_fire_ice.json has "beyond_follow_port". Display only:
it raises an alert and never blanks, arms, disarms or holds anything.
"""
import socket
import threading
import time

ADDRESS = "/ltcplay/timeline"
DEFAULT_HOST = "127.0.0.1"
# The script's mark on the timeline, in seconds.
MARK_S = 2.0
# No message this soon after the timecode starts: the timeline went back.
QUIET_S = 1.0
# A message by this long after the timecode starts, or it is not following.
WAIT_S = 8.0
KEEP = 64

NOT_FOLLOWING = ("BEYOND is not following timecode. Turn TC-IN on in "
                 "BEYOND.")


def osc_address(data):
    """The address of one OSC message, or None when it is not one."""
    try:
        end = data.index(b"\x00")
        text = data[:end].decode("ascii")
    except (ValueError, UnicodeDecodeError):
        return None
    return text if text.startswith("/") else None


def verdict(times, t0, now):
    """"following", "not following" or None (too early), from the arrival
    times of the mark message, the time the show's timecode started and
    the time now, all on one clock."""
    if now - t0 < WAIT_S:
        return None
    early = any(t0 < t <= t0 + QUIET_S for t in times)
    late = any(t0 + QUIET_S < t <= t0 + WAIT_S for t in times)
    return "following" if late and not early else "not following"


class Listener:
    """Bound at start(); `times()` are the arrivals of ADDRESS on `clock`.
    `socket_factory` and `clock` are for the selftest."""

    def __init__(self, port, host=DEFAULT_HOST, clock=time.monotonic,
                 socket_factory=None):
        self.host, self.port = host, int(port)
        self._clock = clock
        self._factory = socket_factory
        self._times = []
        self._lock = threading.Lock()
        self._sock = None
        self._thread = None
        self._stop = False
        self.heard = 0

    def start(self):
        s = (self._factory or (lambda: socket.socket(
            socket.AF_INET, socket.SOCK_DGRAM)))()
        s.bind((self.host, self.port))
        try:
            self.port = int(s.getsockname()[1])   # port 0: the one given
        except Exception:                        # noqa: BLE001
            pass
        s.settimeout(0.5)
        self._sock = s
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="ltcplay-beyond-follow")
        self._thread.start()
        return self

    def note(self, data):
        """One datagram. True when it was the mark message."""
        if osc_address(data) != ADDRESS:
            return False
        with self._lock:
            self._times.append(self._clock())
            del self._times[:-KEEP]
            self.heard += 1
        return True

    def _run(self):
        while not self._stop:
            try:
                data, _addr = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                self.note(data)
            except Exception:                    # noqa: BLE001
                pass

    def times(self):
        with self._lock:
            return list(self._times)

    def close(self):
        self._stop = True
        try:
            if self._sock is not None:
                self._sock.close()
        except OSError:
            pass
