"""The engine's garbage collection, kept off show time.

Python's collector walks every object it tracks during a full collection
and holds the interpreter lock from start to end, so no thread runs
meanwhile: no flame frame goes out, the rig check hears nothing.
fire_ice.keep_flame_frames_on_time set the start up objects aside
(2026-10-29), but a full collection still walks everything made since,
whenever Python chooses.

Show PC, 2026-12-07: the engine froze 11 times in three days, 0.1 to 3 s
each, with its own memory read back in one step and nothing else on the PC
at work, at gaps that grew as the engine's memory grew. The 3 s one landed
in the pre-roll of a show: flamesafe disarmed every group and the rig
check failed. That is the shape of a full collection over memory Windows
had taken out of RAM (ltcwin.keep_memory keeps it in).

So, in `ltc serve`:
  - Python no longer starts a full collection by itself (the third
    threshold is set out of reach). The small, young collections go on as
    before.
  - This module runs the collections, on its own thread, only when no
    show is up, none starts within NEAR_SHOW_S and the rig is not being
    checked: once a show has ended, and every FULL_EVERY_S while idle.
    Each is followed by gc.freeze(), so the next one walks only what was
    made since: a few milliseconds, whatever Windows has done with the
    rest of the memory.
  - What was set aside is only ever walked again in a DEEP collection
    (unfreeze, collect, freeze), which frees any garbage among it: at
    most every DEEP_EVERY_S, and only when show control is off or no
    show starts within DEEP_CLEAR_S. That is the one that can take
    seconds, and it is journaled with how long it took.
  - Every collection is timed (gc.callbacks). One that held the engine up
    for SLOW_MS or more is journaled with how long it took, which is what
    says, on the first night, whether the freezes were these.

Nothing here touches the rig. A collection frees memory and changes
nothing else.
"""
import threading
import time

# A full collection this often while idle (and once after every show).
FULL_EVERY_S = 300.0
# No full collection when a show starts within this long.
NEAR_SHOW_S = 90.0
# A collection that took this long is journaled.
SLOW_MS = 100.0
# How often the thread looks.
CHECK_S = 5.0
# Busy for this long without a break (a Programming session, a clock that
# cannot be read): one full collection anyway, said, so memory cannot grow
# without end.
MAX_WAIT_S = 3600.0
# The deep collection: this often at most, and never with a show this near.
DEEP_EVERY_S = 6 * 3600.0
DEEP_CLEAR_S = 20 * 60.0
# A third threshold Python's own count never reaches.
NEVER = 1_000_000_000


def busy_for(schedule, conductor, clock=None):
    """busy() for `ltc serve`: a sentence while a full collection must
    wait, else "". The show is up (the conductor's look, so a Programming
    Play from counts), the scheduler is in a show, the rig is being
    checked, or the next show starts within NEAR_SHOW_S. Anything that
    cannot be read counts as busy."""
    def busy():
        try:
            if conductor is not None and \
                    conductor.look_and_keep()[0] == "PLAYING":
                return "a show is up"
            m = getattr(schedule, "machine", None)
            if m is None:
                return ""
            if m.state in ("SHOW", "PAUSED"):
                return "a show is up"
            pr = getattr(schedule, "preroll", None)
            if pr is not None and pr.checking():
                return "the rig is being checked"
            nxt = m.next_slot()
            if nxt is not None:
                now = (clock or schedule.clock)()
                left = (nxt.start - now).total_seconds()
                if -NEAR_SHOW_S <= left <= NEAR_SHOW_S:
                    return f"a show starts in {max(0, int(left))} s"
            return ""
        except Exception as e:                   # noqa: BLE001
            return f"the schedule could not be read ({type(e).__name__})"
    return busy


def quiet_for(schedule, clock=None):
    """quiet() for `ltc serve`: True when a collection that may take
    seconds can hold nothing up: show control is off, there is no
    schedule, or no show starts within DEEP_CLEAR_S. Anything that cannot
    be read is not quiet."""
    def quiet():
        try:
            m = getattr(schedule, "machine", None)
            if m is None:
                return True
            if m.state in ("SHOW", "PAUSED"):
                return False
            if not schedule._run_pressed():
                return True
            nxt = m.next_slot()
            if nxt is None:
                return True
            now = (clock or schedule.clock)()
            return (nxt.start - now).total_seconds() >= DEEP_CLEAR_S
        except Exception:                        # noqa: BLE001
            return False
    return quiet


class Collector:
    """`busy()` -> a sentence while a collection must wait, else "".
    `quiet()` -> True when a deep collection may run. `journal(text,
    **fields)`. `gc_mod`, `clock` (seconds, monotonic) and `perf` are for
    the selftest."""

    def __init__(self, busy, quiet=None, journal=None, gc_mod=None,
                 clock=time.monotonic, perf=time.perf_counter):
        import gc as _gc
        self.busy = busy
        self.quiet = quiet or (lambda: False)
        self._last_deep = None
        self.deep = 0               # deep collections run here
        self._journal = journal or (lambda text, **kw: None)
        self.gc = gc_mod or _gc
        self._clock = clock
        self._perf = perf
        self._t0 = None             # a collection's start (the callback)
        self._slow = []             # (generation, ms) not yet journaled
        self._mine = False          # this module's own collection runs
        self._was_busy = False
        self._last_full = None
        self._busy_since = None
        self.full = 0               # full collections run here
        self.worst_ms = 0.0
        self.last_ms = None
        self._was = None            # Python's own thresholds, for close()
        self._stop = threading.Event()
        self._thread = None

    # -- set up -----------------------------------------------------------
    def setup(self):
        """Python starts no full collection by itself from now on, and
        every collection is timed. One sentence for the log. Never
        raises."""
        try:
            a, b, c = self.gc.get_threshold()
            self._was = (a, b, c)
            self.gc.set_threshold(a, b, NEVER)
            if self._timed not in self.gc.callbacks:
                self.gc.callbacks.append(self._timed)
            self._last_full = self._last_deep = self._clock()
            return (f"Garbage collection: full collections run only "
                    f"between shows now (after each show, and every "
                    f"{FULL_EVERY_S / 60:g} minutes while idle), never by "
                    f"themselves, and each walks only what was made since "
                    f"the last; one that takes {SLOW_MS:g} ms or more is "
                    f"written here.")
        except Exception as e:                   # noqa: BLE001
            return (f"Garbage collection could not be kept off show time "
                    f"({type(e).__name__}: {e}); it runs as before.")

    def _timed(self, phase, info):
        """gc.callbacks: time every collection. It may run on any thread
        at any allocation, with that thread's locks held, so it only
        writes numbers down; tick() journals them."""
        try:
            if phase == "start":
                self._t0 = self._perf()
                return
            t0, self._t0 = self._t0, None
            if t0 is None:
                return
            ms = (self._perf() - t0) * 1000.0
            if ms > self.worst_ms:
                self.worst_ms = ms
            if ms >= SLOW_MS and len(self._slow) < 20:
                self._slow.append((info.get("generation"), ms, self._mine))
        except Exception:                        # noqa: BLE001
            pass

    # -- the beat ---------------------------------------------------------
    def tick(self):
        """Say what was slow, then run a collection if one is due and
        nothing is busy. Returns "collected", "deep", "waiting" or "idle".
        Never raises."""
        try:
            self._say_slow()
            now = self._clock()
            why = self.busy()
            if why:
                if self._busy_since is None:
                    self._busy_since = now
                self._was_busy = True
                if now - self._busy_since < MAX_WAIT_S:
                    return "waiting"
                self._collect(f"none had run for "
                              f"{MAX_WAIT_S / 60:g} minutes ({why})",
                              said=True)
                self._busy_since = now
                return "collected"
            self._busy_since = None
            after_show, self._was_busy = self._was_busy, False
            if (self._last_deep is None or
                    now - self._last_deep >= DEEP_EVERY_S) and self.quiet():
                self._collect("", deep=True)
                return "deep"
            due = self._last_full is None or \
                now - self._last_full >= FULL_EVERY_S
            if not (after_show or due):
                return "idle"
            self._collect("a show had just ended" if after_show else "idle")
            return "collected"
        except Exception:                        # noqa: BLE001
            return "idle"

    def _collect(self, why, said=False, deep=False):
        t0 = self._perf()
        self._mine = "deep" if deep else True
        try:
            if deep:
                self.gc.unfreeze()
            self.gc.collect()
            self.gc.freeze()
        finally:
            self._mine = False
        ms = (self._perf() - t0) * 1000.0
        self._last_full = self._clock()
        self.full += 1
        self.last_ms = ms
        if deep:
            self._last_deep = self._last_full
            self.deep += 1
            self._journal(f"Garbage collection: the deep collection (all "
                          f"of the engine's memory, at most every "
                          f"{DEEP_EVERY_S / 3600:g} hours, only with no "
                          f"show near) took {ms:.0f} ms.",
                          action="collector", outcome="deep", ms=round(ms))
        if said:
            self._journal(f"Garbage collection: a full collection ran "
                          f"although the engine was busy, because {why}. "
                          f"It took {ms:.0f} ms.", action="collector",
                          outcome="forced")
        self._say_slow()

    def _say_slow(self):
        slow, self._slow = self._slow, []
        for gen, ms, mine in slow:
            if mine == "deep":
                continue            # its own line says how long it took
            kind = "full" if gen == 2 else "small"
            when = ("between shows, where it can hold nothing up" if mine
                    else "started by Python itself")
            self._journal(
                f"Garbage collection: a {kind} collection held the engine "
                f"up for {ms:.0f} ms ({when}). No thread ran meanwhile; "
                f"over 500 ms, flamesafe disarms every group.",
                fault=not mine, action="collector", outcome="slow",
                ms=round(ms))

    def snapshot(self):
        return {"full": self.full, "deep": self.deep,
                "last_ms": self.last_ms,
                "worst_ms": round(self.worst_ms, 1)}

    # -- the thread -------------------------------------------------------
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._run, daemon=True, name="ltcplay-collector")
            self._thread.start()
        return self

    def _run(self):
        while not self._stop.wait(CHECK_S):
            self.tick()

    def close(self):
        """Stop the thread and hand collection back to Python as it was.
        Never raises."""
        self._stop.set()
        try:
            self.gc.callbacks.remove(self._timed)
        except (ValueError, AttributeError):
            pass
        try:
            if self._was is not None:
                self.gc.set_threshold(*self._was)
                self._was = None
        except Exception:                        # noqa: BLE001
            pass
