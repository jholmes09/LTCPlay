"""The phone page against the REAL engine handlers, second rig.

Built from the selftest's own pieces: _morning_rig (scheduler + conductor +
flamesafe feed + Morning/purge/lasers), a real FlameLink on a recording socket
(_hz_link), real Hazers and HazerTest wired the way web.serve wires them, and
optionally real Users. Time moves in real time (the loop advances the rig's
clocks), the scheduler is ticked once a second, flamesafe and the Stream Deck
program are played by the loop.

Usage: python3 tools/ui/phone_real_engine2.py <repo root> [users] [session]
  users    real U.Users on the rig: Jeff admin, Ollie operator, Vic viewer, all
           with a password already chosen on the rack (<Name>-pw-1234).
  session  show control on from the start (stand-in for a running show file
           session, see SESSION below)

Prints:
  PORT n     the engine, reached as LOCAL (requests from 127.0.0.1)
  NETPORT n  the same engine, reached as a NETWORK device: a byte proxy in this
             process connects from source address 127.0.0.2 and rewrites Host,
             Origin and Referer to the engine's show-network address, so the
             engine sees a non-loopback client with a valid Host
  CTL n      a side port for the driver: GET /state (rig objects as JSON),
             GET /do?cmd=... (session-on, session-off, fail-video, ok-video)

SESSION: show control on means a show file session running. There is no audio
interface here, so `httpd.control.session` is a SimpleNamespace(running=True,
snapshot=...). Everything else (scheduler, conductor, Remote handlers, flame
status, hazers, users) is the real code."""
import sys, os, threading, time, json, types, socket, datetime, tempfile, urllib.parse
ROOT = sys.argv[1]
sys.path.insert(0, ROOT); os.chdir(ROOT)
FLAGS = set(sys.argv[2:])
import selftest as T
S = T._sched()
from ltcplay import hazers as HZ, users as U, web as web_mod

link = T._hz_link(live=False, gate=True)
R = T._morning_rig(S, T._MO_CONFIG, link=link)
R.m.timed_blockers = R.remote.timed_purge_blockers
R.pt = [{"name": n, "slots": sl, "haze": sl[0], "fan": sl[1], "asked": False,
         "enabled": False, "passing": False, "kind": "hazer",
         "why": "switched off in the show program"} for n, sl in T._HZ]


def feed():
    on = set(R.link.hazers_on) | set(R.link.hazer_test_live_now())
    for p in R.pt:
        p["asked"] = p["enabled"] = p["name"] in on
        p["passing"] = p["name"] in on
    doc = {"t": "status", "k": "k" * 20, "fault": "", "groups": R.groups,
           "passthrough": R.pt}
    if R.fs_lockout is not None:
        doc["lockout"] = R.fs_lockout
    R.remote.flame_status.note(json.dumps(doc).encode())
R.feed = feed
feed()
R.remote.hazers = HZ.Hazers(
    link_get=lambda: R.link,
    flames_get=lambda: R.remote.flame_status.view(),
    show_state=R.remote.hazer_show_state, blocker=R.remote.hazer_blocker,
    folder=R.work,
    journal=lambda who, screen, outcome, text, fault=False:
    R.remote._journal(who or "system", screen or "engine", "hazers",
                      outcome, text, fault=fault),
    clock=lambda: R.mono[0], threaded=False)


class _H:
    remote = R.remote
    fire_ice = None
    def server_close(self): pass
web_mod._attach_hazer_test(_H())
R.ht = R.remote.hazer_test
R.ht._threaded = False
R.ht._clock = lambda: R.mono[0]

# users
udir = tempfile.mkdtemp()
if "users" in FLAGS:
    us = U.Users(udir, hash_params=T._U_FAST)
    us.seed([("Jeff", "admin"), ("Ollie", "operator"), ("Vic", "viewer")])
    for n in ("Jeff", "Ollie", "Vic"):
        ok = us.sign_in(n, "", True, "rack", new_password=n + "-pw-1234")
        assert ok[0], ok
        us.sign_out(ok[2], local=True)          # the setup sign-in is not left on the rack
    R.remote.users = us

# show control (stand-in session)
def session_on():
    R.httpd.control.session = types.SimpleNamespace(
        running=True, snapshot=lambda: {"running": True, "show": "Ignite the Night",
                                        "state": "running"})
def session_off():
    R.httpd.control.session = None
if "session" in FLAGS:
    session_on()

# rig check (preroll) stand-in is not wired here, see CTL notes in the driver
taken = []; done = [R.remote._disarm_ids]
wall0 = time.monotonic()
tick_at = [0.0]
FAIL = {"video": False}
def loop():
    last = time.monotonic()
    while True:
        time.sleep(0.05)
        now = time.monotonic(); dt = now - last; last = now
        R.mono[0] += dt; R.wall[0] += dt
        try:
            R.now[0] = R.now[0] + datetime.timedelta(seconds=dt)
            q = ("taken=" + ",".join(map(str, taken))) if taken else ""
            del taken[:]
            d = R.remote.deck_input(q)
            for e in d["disarms"]:
                if e["id"] > done[0]:
                    done[0] = e["id"]
                    if 0 <= e["group"] < len(R.groups):
                        R.groups[e["group"]].update(armed="disarmed", wanted=False)
            for h in d["holds"]:
                g = R.groups[h["group"]]
                if h["fresh"] and h["held_s"] >= 1.0 and not g["wanted"]:
                    g.update(armed="armed", wanted=True); taken.append(h["id"])
            pv = R.m.purge.view()
            want = set(pv.get("groups_wanted") or [])
            for i, g in enumerate(R.groups):
                if i in want and g["armed"] != "armed":
                    g.update(armed="armed", wanted=True, purge=True)
                elif g.get("purge") and i not in want:
                    g.update(armed="disarmed", wanted=False, purge=False)
            # flamesafe disarms every group when the engine says disarm-all /
            # stop: the conductor's rig records flames_disarm_all calls
            n_dis = R.rig.count("flames_disarm_all")
            if n_dis != loop.n_dis:
                loop.n_dis = n_dis
                for g in R.groups:
                    g.update(armed="disarmed", wanted=False)
            R.remote._deck_seen = R.mono[0]
            R.feed()
            link.send_frame()
            if R.m.purge.timed_running(): R.m.purge.timed_send()
            R.m.tick()
            R.remote.hazers.check()
            if R.ht.run is not None and now - loop.ht_at > 0.25:
                loop.ht_at = now; R.ht.send()
            if now - tick_at[0] >= 1.0:
                tick_at[0] = now
                R.svc.tick()
            # the show's own confirm (MadMapper's word) once it is starting
            st = R.svc.machine.state
            if st in ("STARTING", "STARTING_SHOW") or getattr(R.svc.machine, "starting", False):
                T._confirm(S, R.svc)
            R.c.run_pending()
        except Exception as e:
            import traceback; traceback.print_exc()
            print("loop error", type(e).__name__, e, flush=True)
loop.n_dis = 0; loop.ht_at = 0.0
threading.Thread(target=loop, daemon=True).start()
threading.Thread(target=R.httpd.serve_forever, daemon=True).start()
PORT = R.httpd.server_address[1]

BIND = R.httpd.bind_address            # 10.20.0.5 (the show network address)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phone_real_net as NET
NETPORT = NET.serve_net(PORT, BIND)

# ---- side port: the rig's objects as JSON
import http.server
def state():
    m = R.svc.machine
    hz = R.remote.hazers
    la = R.m.laser_arm
    def safe(f):
        try: return f()
        except Exception as e: return "ERR %s %s" % (type(e).__name__, e)
    return {
        "sched_state": m.state, "stop_hold": getattr(m, "stop_hold", None),
        "held_look": getattr(m, "held_look", None),
        "groups": [(g["name"], g["armed"], g["wanted"]) for g in R.groups],
        "hazers_view": safe(lambda: [(h.get("name"), h.get("armed"), h.get("state"), h.get("haze_pct"), h.get("fan_pct")) for h in hz.view().get("hazers", [])]),
        "link_hazers_on": sorted(R.link.hazers_on),
        "hazer_test_on": safe(lambda: sorted(R.link.hazer_test_live_now())),
        "ht_run": safe(lambda: None if R.ht.run is None else {k: (v if k != "names" else sorted(v)) for k, v in R.ht.run.items() if k in ("names", "page")}),
        "lasers_armed": safe(lambda: la.view()),
        "laser_out_calls": list(R.laser_out.calls)[-12:],
        "conductor_calls": [c[0] for c in R.rig.calls][-14:],
        "session": R.httpd.control.session is not None,
        "show_state_hazer": R.remote.hazer_show_state(),
        "users": safe(lambda: sorted(R.remote.users.names()) if R.remote.users else None),
        "journal": [(r.get("who"), r.get("action"), r.get("outcome"), str(r.get("text"))[:110]) for r in list(R.svc.journal)[-8:]],
    }
def do_cmd(c):
    if c == "session-on": session_on(); return "ok"
    if c == "session-off": session_off(); return "ok"
    return "unknown"
CTL = NET.serve_ctl(state, do_cmd)
print("PORT", PORT, flush=True)
print("NETPORT", NETPORT, flush=True)
print("CTL", CTL, flush=True)
while True: time.sleep(1)
