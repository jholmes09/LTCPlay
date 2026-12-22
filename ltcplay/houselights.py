"""House lights (Jeff, 2026-12-19): a few dimmer pack channels that
LTC Player sets itself, never the FSEQ. Fire & Ice only.

"Lights are on during intermission and then off in the show. Simple 3s
fade up and down."

The show file names them:

    "house_lights": {"controller": "House Dimmers", "channels": [1, 2, 3],
                     "level": 100, "fade_s": 3}

`controller` is the dimmer pack's controller name in xlights_networks.xml
and `channels` count from 1 within it.

A dimmer pack that is not in xlights_networks.xml (Fire & Ice, 2026-12-20:
nothing else drives it, an sACN node feeds it) is named by its node in
place of a controller, and the network file is left alone:

    "house_lights": {"sacn": {"ip": "10.0.0.50", "universe": 1},
                     "channels": [1, 2, 3], "level": 100, "fade_s": 3}

`ip` is the node's own address (unicast; a broadcast or multicast address
is refused) and `universe` its sACN universe, 1 to 63999; `channels` are
DMX addresses in that universe, 1 to 512. The session adds that one
universe to the pixel output (add_direct_universe), sized to the highest
house channel, so it is sent, blacked out and stopped exactly like every
other universe. It is refused when xlights_networks.xml already sends that
universe to that address. `level` is the house level in
percent (default 100) and `fade_s` the time a full fade takes (default 3,
0 is a cut). Whatever the FSEQ, the idle look or a Hold's black carries on
those channels, the player writes the house level there on every frame
(Player._loop, after the alert pulse). It needs the show audio clock
("clock": {"source": "audio_master"}): that is what says a show is playing.

What sets the level
===================

Auto (the default):

  - DOWN while the show cue plays (the show audio clock is playing its
    "show" cue, not paused, not fading out on an Abort). Programming's
    playback of the show cue is the same.
  - UP the rest of the time: the idle look, the intermission, between
    shows, after a show that finished by itself.
  - After a Stop, Hold, Abort or a show that failed (the show cue paused,
    fading out, or ended any way but finished), the setting "On Stop,
    Hold or Abort": up (the default), stay (frozen where they are) or
    dark. It holds until the show cue plays again (a Resume or the next
    show) or someone presses Up, Down or Auto.

Up and Down (the operator's buttons, the Show row) hold until Auto is
pressed or the next show starts. A Resume is not a new start.

Every change fades at the same rate: `level` over `fade_s`.

Show control off
================

Nothing reaches the rig while show control is off (CLAUDE.md), the house
lights included: there is no player to send them. What the dimmer pack
does then is its own loss-of-signal setting. The last frames sent as show
control goes off (Session.stop, Player.stop) carry, by the setting "When
show control goes off": keep (the default) the house channels at the level
they were heading to and every other channel black, or dark (all black,
as before house lights existed). Set the pack to hold its last look to
keep the lights up.

Show control coming on starts the house lights at the level Auto wants,
with no fade.

The settings live in SETTINGS_FILE in the settings folder, written whole
and atomically and checked when read. A file that cannot be read is the
defaults, said in `fault`, until the next good save. The mode is memory
only: Auto at every engine start.
"""
import json
import os
import threading
import time

SETTINGS_FILE = "ltcplay_house_lights.json"
SETTINGS_FORMAT = 1

AUTO, UP, DOWN = "auto", "up", "down"
MODES = (AUTO, UP, DOWN)
# On Stop, Hold or Abort.
HALT_UP, HALT_STAY, HALT_DARK = "up", "stay", "dark"
HALT_CHOICES = (HALT_UP, HALT_STAY, HALT_DARK)
# When show control goes off.
OFF_KEEP, OFF_DARK = "keep", "dark"
OFF_CHOICES = (OFF_KEEP, OFF_DARK)
DEFAULTS = {"on_halt": HALT_UP, "on_show_control_off": OFF_KEEP}

MAX_FADE_S = 30.0
# The controller name a direct sACN universe goes out under.
DIRECT_CONTROLLER = "House lights (sACN)"
DMX_CHANNELS = 512


class HouseConfigError(ValueError):
    pass


class HouseConfig:
    """The show file's "house_lights" block, checked."""

    KEYS = frozenset(("controller", "sacn", "channels", "level", "fade_s"))
    __slots__ = ("controller", "channels", "level", "fade_s", "sacn")

    def __init__(self, controller, channels, level=100, fade_s=3.0,
                 sacn=None):
        self.controller = controller
        self.channels = tuple(channels)
        self.level = level            # 0 to 255
        self.fade_s = float(fade_s)
        self.sacn = sacn              # None, or (ip, universe)

    @classmethod
    def parse(cls, doc, path=""):
        where = f"{path}: " if path else ""
        if not isinstance(doc, dict):
            raise HouseConfigError(
                f"{where}'house_lights' must be an object like "
                f'{{"controller": "House Dimmers", "channels": [1, 2]}}')
        unknown = sorted(k for k in doc if k not in cls.KEYS)
        if unknown:
            raise HouseConfigError(
                f"{where}'house_lights' has no setting "
                f"{', '.join(repr(k) for k in unknown)}; it takes "
                f"{', '.join(sorted(cls.KEYS))}.")
        sacn = None
        if "sacn" in doc:
            if "controller" in doc:
                raise HouseConfigError(
                    f"{where}'house_lights' takes 'controller' or 'sacn', "
                    f"not both.")
            sacn = _parse_sacn(doc["sacn"], where)
            ctl = DIRECT_CONTROLLER
        else:
            ctl = doc.get("controller")
            if not isinstance(ctl, str) or not ctl.strip():
                raise HouseConfigError(
                    f"{where}'house_lights.controller' is the dimmer pack's "
                    f"controller name in xlights_networks.xml, or give "
                    f"'sacn' with its node's ip and universe.")
        chans = doc.get("channels")
        if not isinstance(chans, list) or not chans:
            raise HouseConfigError(
                f"{where}'house_lights.channels' is a list of the dimmer "
                f"pack's channels, counting from 1.")
        for c in chans:
            if isinstance(c, bool) or not isinstance(c, int) or c < 1:
                raise HouseConfigError(
                    f"{where}'house_lights.channels' lists {c!r}; a channel "
                    f"is a whole number, counting from 1.")
        if sacn is not None and max(chans) > DMX_CHANNELS:
            raise HouseConfigError(
                f"{where}'house_lights.channels' lists {max(chans)}; an sACN "
                f"universe has channels 1 to {DMX_CHANNELS}.")
        if len(set(chans)) != len(chans):
            raise HouseConfigError(
                f"{where}'house_lights.channels' lists a channel twice.")
        level = doc.get("level", 100)
        if isinstance(level, bool) or not isinstance(level, (int, float)) \
                or level != level or not 1 <= level <= 100:
            raise HouseConfigError(
                f"{where}'house_lights.level' is the house level in "
                f"percent, 1 to 100.")
        fade = doc.get("fade_s", 3)
        if isinstance(fade, bool) or not isinstance(fade, (int, float)) \
                or fade != fade or not 0 <= fade <= MAX_FADE_S:
            raise HouseConfigError(
                f"{where}'house_lights.fade_s' is the fade time in seconds, "
                f"0 to {MAX_FADE_S:g}.")
        return cls(ctl.strip(), chans, int(round(level * 255 / 100.0)), fade,
                   sacn=sacn)


def _parse_sacn(doc, where):
    """(ip, universe) from 'house_lights.sacn'."""
    import ipaddress
    if not isinstance(doc, dict) or sorted(doc) != ["ip", "universe"]:
        raise HouseConfigError(
            f"{where}'house_lights.sacn' must be an object like "
            f'{{"ip": "10.0.0.50", "universe": 1}}: the sACN node\'s '
            f"address and its universe.")
    ip = doc["ip"]
    try:
        addr = ipaddress.IPv4Address(ip.strip() if isinstance(ip, str)
                                     else "")
    except ValueError:
        addr = None
    if addr is None or addr.is_multicast or addr.is_unspecified or \
            str(addr) == "255.255.255.255" or str(addr).endswith(".255"):
        raise HouseConfigError(
            f"{where}'house_lights.sacn.ip' is the sACN node's own address, "
            f"like 10.0.0.50 (not a broadcast or multicast address).")
    u = doc["universe"]
    if isinstance(u, bool) or not isinstance(u, int) or not 1 <= u <= 63999:
        raise HouseConfigError(
            f"{where}'house_lights.sacn.universe' is the node's sACN "
            f"universe, 1 to 63999.")
    return str(addr), u


def add_direct_universe(cfg, netmap):
    """For a house_lights block with 'sacn': add its universe to `netmap`
    (after every xLights universe, sized to the highest house channel),
    so the pixel output sends it. Nothing for a 'controller' block.
    Raises HouseConfigError when the network file already sends that
    universe to that address: two senders on one universe fight."""
    if cfg is None or cfg.sacn is None:
        return None
    from .netmap import Universe
    ip, universe = cfg.sacn
    for u in netmap.universes:
        if u.ip == ip and u.universe == universe:
            raise HouseConfigError(
                f"House lights: xlights_networks.xml already sends universe "
                f"{universe} to {ip} ({u.controller}). Give the house lights "
                f"their own universe.")
    if any(u.controller == DIRECT_CONTROLLER for u in netmap.universes):
        raise HouseConfigError(
            f"House lights: xlights_networks.xml has a controller named "
            f"{DIRECT_CONTROLLER!r}. Rename it in xLights.")
    start = max([netmap.total_channels] +
                [u.end for u in netmap.universes]) + 1
    u = Universe(ip, "e131", universe, start, max(cfg.channels),
                 DIRECT_CONTROLLER)
    netmap.universes.append(u)
    netmap.total_channels = u.end
    return u


def resolve_channels(cfg, netmap):
    """The absolute channel numbers (1-based) the house channels are at,
    from `cfg.controller`'s universes in `netmap` (after the session left
    out what the pixel output never sends). Raises HouseConfigError when
    the controller is not sent by the pixel output or has no such
    channel."""
    us = sorted((u for u in netmap.universes
                 if u.controller == cfg.controller), key=lambda u: u.start)
    if not us:
        raise HouseConfigError(
            f"House lights: the controller {cfg.controller!r} is not sent "
            f"by the pixel output (not in xlights_networks.xml, Inactive, "
            f"or the flame controller). Check the name in xLights.")
    first = us[0].start
    sent = set()
    for u in us:
        sent.update(range(u.start, u.start + u.count))
    out = []
    for c in cfg.channels:
        a = first + c - 1
        if a not in sent:
            raise HouseConfigError(
                f"House lights: {cfg.controller!r} has no channel {c} in "
                f"xlights_networks.xml.")
        out.append(a)
    return tuple(out)


class Settings:
    """The two choices, in SETTINGS_FILE. Never raises on read."""

    def __init__(self, folder):
        self.path = os.path.join(folder, SETTINGS_FILE) if folder else None
        self.values = dict(DEFAULTS)
        self.fault = ""
        self._lock = threading.Lock()
        self.load()

    @staticmethod
    def check(doc):
        """The values a document holds, all of them checked; ValueError
        with the reason otherwise."""
        if not isinstance(doc, dict):
            raise ValueError("not a house lights settings file")
        if doc.get("house_lights_format") != SETTINGS_FORMAT:
            raise ValueError("not a house lights settings file")
        out = dict(DEFAULTS)
        for k, allowed in (("on_halt", HALT_CHOICES),
                           ("on_show_control_off", OFF_CHOICES)):
            if k in doc:
                if doc[k] not in allowed:
                    raise ValueError(f"{k} must be "
                                     f"{' or '.join(allowed)}")
                out[k] = doc[k]
        return out

    def load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8-sig") as fh:
                self.values = self.check(json.load(fh))
            self.fault = ""
        except (OSError, ValueError) as e:
            self.values = dict(DEFAULTS)
            self.fault = (f"{SETTINGS_FILE} could not be read ({e}). House "
                          f"lights use the defaults until saved again.")

    def save(self, **changes):
        """Set and write; raises ValueError for a value that is not one of
        the choices (nothing written) and OSError for a write that failed
        (nothing changed)."""
        with self._lock:
            new = dict(self.values)
            new.update(changes)
            doc = {"house_lights_format": SETTINGS_FORMAT}
            doc.update(new)
            new = self.check(doc)
            if self.path:
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(doc, fh, indent=1)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
            self.values = new
            self.fault = ""
            return dict(new)


def show_state(clk):
    """(cue role or None, live, cues_played, last_ended) read off the show
    audio clock (clock.AudioMaster, duck-typed, no lock, as
    flamelink.audio_master_state reads it)."""
    if clk is None:
        return None, False, None, ""
    cue = getattr(clk, "_cue", None)
    role = cue.get("role") if isinstance(cue, dict) else None
    live = (role is not None and not getattr(clk, "paused", True)
            and not getattr(clk, "_halting", False))
    return (role, live, getattr(clk, "cues_played", None),
            str(getattr(clk, "last_ended", "") or ""))


class HouseLights:
    """One per engine. attach() at each show control on, detach() at off;
    mix() on the output thread every frame."""

    def __init__(self, folder=None, journal=None, clock=time.monotonic):
        self.settings = Settings(folder)
        self.journal = journal       # (who, screen, outcome, text) or None
        self._now = clock
        self._lock = threading.Lock()
        self.mode = AUTO
        self.cfg = None
        self.channels = ()
        self._clock_get = None
        self._reset()

    def _reset(self):
        self.level = None            # 0 to 255, float; None before a frame
        self.target = None
        self.halted = False
        self._in_show = False        # the show cue playing or paused
        self._seen_start = None
        self._at = None

    # -- the session --------------------------------------------------------
    def attach(self, cfg, channels, clock_get):
        with self._lock:
            self.cfg = cfg
            self.channels = tuple(channels)
            self._clock_get = clock_get
            self._reset()

    def detach(self):
        with self._lock:
            self.cfg = None
            self.channels = ()
            self._clock_get = None
            self._reset()

    @property
    def attached(self):
        return self.cfg is not None

    # -- the level ----------------------------------------------------------
    def _target(self):
        """The level wanted now, from the clock, the latch and the mode.
        Lock held."""
        cfg = self.cfg
        try:
            clk = self._clock_get() if self._clock_get else None
        except Exception:            # noqa: BLE001
            clk = None
        role, live, played, ended = show_state(clk)
        show = role == "show"
        new_start = False
        if show and live:
            if self._seen_start is not None and played != self._seen_start:
                new_start = True
            self._seen_start = played
            self.halted = False
            self._in_show = True
        elif show:
            # Paused (Hold, a Programming pause) or fading out (Abort, Stop).
            self.halted = True
            self._in_show = True
        else:
            if self._in_show and not ended.endswith("finished"):
                self.halted = True
            self._in_show = False
            if self._seen_start is None:
                self._seen_start = played
        if new_start and self.mode != AUTO:
            was = self.mode
            self.mode = AUTO
            self._say("", "", "auto",
                      f"House lights: back to Auto (the show started; they "
                      f"were held {was.upper()}).")
        if self.mode == UP:
            return float(cfg.level)
        if self.mode == DOWN:
            return 0.0
        if show and live:
            return 0.0
        if self.halted:
            how = self.settings.values.get("on_halt", HALT_UP)
            if how == HALT_DARK:
                return 0.0
            if how == HALT_STAY and self.level is not None:
                return self.level
        return float(cfg.level)

    def step(self, now=None):
        """Move the level one frame toward the target; returns the whole
        value (0 to 255), or None when not attached."""
        with self._lock:
            if self.cfg is None:
                return None
            now = self._now() if now is None else now
            t = self._target()
            self.target = t
            if self.level is None or self.cfg.fade_s <= 0:
                self.level = t
            else:
                dt = max(0.0, now - (self._at if self._at is not None
                                     else now))
                rate = max(1, self.cfg.level) / self.cfg.fade_s
                d = t - self.level
                lim = rate * dt
                self.level += max(-lim, min(lim, d))
            self._at = now
            return int(round(self.level))

    def mix(self, frame, now=None):
        """`frame` with every house channel at the house level. The
        player's output thread calls it on every frame; never raises
        (a fault leaves the frame as it was)."""
        try:
            v = self.step(now)
            if v is None:
                return frame
            chans = self.channels
            out = bytearray(frame or b"")
            top = max(chans)
            if len(out) < top:
                out.extend(bytes(top - len(out)))
            for c in chans:
                out[c - 1] = v
            return bytes(out)
        except Exception:            # noqa: BLE001
            return frame

    def final_frame(self):
        """The frame show control going off sends (in place of black):
        every channel black and, with "keep", the house channels at the
        level they were heading to."""
        with self._lock:
            if self.cfg is None or not self.channels:
                return b""
            if self.settings.values.get("on_show_control_off") != OFF_KEEP:
                return b""
            t = self.target if self.target is not None else self.level
            if t is None:
                return b""
            out = bytearray(max(self.channels))
            for c in self.channels:
                out[c - 1] = int(round(t))
            return bytes(out)

    # -- the operator -------------------------------------------------------
    def press(self, mode, who="", screen=""):
        """Up, Down or Auto. (ok, text)."""
        if mode not in MODES:
            return False, "Say up, down or auto. Nothing was changed."
        with self._lock:
            if self.cfg is None:
                return False, ("House lights: show control is off, or this "
                               "show has none. Nothing was changed.")
            was = self.mode
            self.mode = mode
        text = {AUTO: "House lights: AUTO.", UP: "House lights: UP.",
                DOWN: "House lights: DOWN."}[mode]
        if was != mode:
            self._say(who, screen, mode, f"{who or 'Someone'} on the "
                                         f"{screen or 'engine'}: {text}")
        return True, text

    def save_settings(self, body, who="", screen=""):
        """The Settings tab's card. (ok, text)."""
        changes = {k: body[k] for k in ("on_halt", "on_show_control_off")
                   if k in body}
        if not changes:
            return False, "Nothing to save."
        try:
            new = self.settings.save(**changes)
        except ValueError as e:
            return False, f"House lights: {e}. Nothing was saved."
        except OSError as e:
            return False, (f"House lights: the settings could not be "
                           f"written ({e}). Nothing was saved.")
        text = (f"House lights saved: on Stop, Hold or Abort "
                f"{HALT_WORDS[new['on_halt']]}; when show control goes off "
                f"{OFF_WORDS[new['on_show_control_off']]}.")
        self._say(who, screen, "settings",
                  f"{who or 'Someone'} on the {screen or 'engine'}: {text}")
        return True, text

    def _say(self, who, screen, outcome, text):
        j = self.journal
        if j is None:
            return
        # Never on the output thread: a journal line waits on a file.
        threading.Thread(target=self._say_now,
                         args=(j, who, screen, outcome, text),
                         daemon=True, name="ltcplay-house-journal").start()

    @staticmethod
    def _say_now(j, who, screen, outcome, text):
        try:
            j(who, screen, outcome, text)
        except Exception:            # noqa: BLE001
            pass

    def view(self):
        with self._lock:
            cfg = self.cfg
            lv = self.level
            out = {"available": cfg is not None, "mode": self.mode,
                   "on_halt": self.settings.values["on_halt"],
                   "on_show_control_off":
                       self.settings.values["on_show_control_off"],
                   "fault": self.settings.fault}
            if cfg is not None:
                out["level_pct"] = (None if lv is None else
                                    int(round(lv * 100 / 255.0)))
                out["full_pct"] = int(round(cfg.level * 100 / 255.0))
                out["going"] = (None if self.target is None or lv is None
                                else "up" if self.target > lv + 0.5
                                else "down" if self.target < lv - 0.5
                                else None)
            return out


HALT_WORDS = {HALT_UP: "fade up", HALT_STAY: "stay where they are",
              HALT_DARK: "go dark"}
OFF_WORDS = {OFF_KEEP: "keep their level", OFF_DARK: "go dark"}
