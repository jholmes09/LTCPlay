"""Is BEYOND's timeline following the timecode this program sends?

Show PC, 2026-12-07: BEYOND's TC-IN button was off. Every laser command
went out and BEYOND played no show cue for seven shows; nothing here could
tell. BEYOND sends nothing back by itself (beyond.py, bench B8). It can be
made to (show PC bench, 2026-12-08): an empty event at the start of the
show's own timeline, named "LTC heartbeat", whose On Event Enter script is
OscOut "/ltcplay/heartbeat", 1. With TC-IN on, the message came 0.66 s
after timecode started from zero; with TC-IN off, never. And
/beyond/general/TimelineEnableTC with the float 1 turns TC-IN on, also
when it is on already (it never toggles); 0 turns it off.

  Listener  a UDP socket on loopback, its own thread: the time each
            ADDRESS message arrived, and nothing else.
  Enabler   sends TimelineEnableTC 1.0 to BEYOND's OSC input, three
            times, 20 ms apart: the one message it can send, never 0.
  verdict() for a show whose timecode started at `t0`: "following" when
            the heartbeat came by WAIT_S; "not following" otherwise; None
            before WAIT_S.

Off unless ltcplay_fire_ice.json has "beyond_follow_port". The Enabler
only ever turns TC-IN on; the check raises an alert and never blanks,
arms, disarms or holds anything.
"""
import socket
import threading
import time

ADDRESS = "/ltcplay/heartbeat"
DEFAULT_HOST = "127.0.0.1"
# Where the heartbeat event sits on the timeline (0.1 s) plus BEYOND's
# lock: it came 0.66 s after the timecode started.
MARK_S = 0.66
# The start of the timecode is known to about this much.
EARLY_S = 0.5
# A heartbeat by this long after the timecode starts, or it is not
# following.
WAIT_S = 3.0
KEEP = 64
# BEYOND's own command for the timeline's TC-IN button, and the one value
# this module sends with it.
ENABLE_ADDR = "/beyond/general/TimelineEnableTC"
ENABLE_VALUE = 1.0
ENABLE_COPIES = 3
ENABLE_GAP_S = 0.02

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
    times of the heartbeat, the time the show's timecode started and the
    time now, all on one clock."""
    if now - t0 < WAIT_S:
        return None
    return "following" if any(t0 - EARLY_S <= t <= t0 + WAIT_S
                              for t in times) else "not following"


def enable_packet():
    """The one OSC message the Enabler sends: ENABLE_ADDR with the float
    ENABLE_VALUE."""
    import struct

    def pad(b):
        return b + b"\x00" * (4 - len(b) % 4)
    return pad(ENABLE_ADDR.encode("ascii")) + pad(b",f") + \
        struct.pack(">f", ENABLE_VALUE)


class Enabler:
    """Turns BEYOND's TC-IN on. `host`, `port`: BEYOND's OSC input (the
    settings' "beyond" block). send() never raises."""

    def __init__(self, host, port, socket_factory=None, sleep=time.sleep):
        self.host, self.port = host, int(port)
        self._factory = socket_factory
        self._sleep = sleep
        self.sent = 0

    def send(self):
        """ENABLE_COPIES copies, ENABLE_GAP_S apart. True when one got
        out."""
        ok = False
        try:
            s = (self._factory or (lambda: socket.socket(
                socket.AF_INET, socket.SOCK_DGRAM)))()
        except Exception:                        # noqa: BLE001
            return False
        try:
            pkt = enable_packet()
            for i in range(ENABLE_COPIES):
                try:
                    s.sendto(pkt, (self.host, self.port))
                    ok = True
                    self.sent += 1
                except OSError:
                    pass
                if i < ENABLE_COPIES - 1:
                    self._sleep(ENABLE_GAP_S)
        finally:
            try:
                s.close()
            except Exception:                    # noqa: BLE001
                pass
        return ok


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
