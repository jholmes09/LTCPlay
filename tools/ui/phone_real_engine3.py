"""The phone page against the REAL engine: the rig check (preroll) and
Continue anyway.

Built from the selftest's own `_pr_night`: the real scheduler service with the
real Fire & Ice performer and conductor (fake devices), and a real PreRoll with
checks Audio, Video and Lasers; Video FAILS. A real web.serve + Remote is built
around that scheduler (as _RemoteRig does around its own), with real Users
(Jeff admin, Ollie operator, Vic viewer, password <Name>-pw-1234).

Usage: python3 tools/ui/phone_real_engine3.py <repo root> [pass]
  pass   the Video check passes (a healthy rig) instead of failing

Prints PORT (LOCAL), NETPORT (NETWORK device) and CTL as phone_real_engine2.py.
Show control on is a stand-in: `httpd.control.session` and the night's
`control.session` are the selftest's `_FiSession` (no audio interface here);
the scheduler, performer, conductor, preroll, Remote and Users are real."""
import sys, os, threading, time, json, types, datetime, tempfile
ROOT = sys.argv[1]
sys.path.insert(0, ROOT); os.chdir(ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
FLAGS = set(sys.argv[2:])
import selftest as T
import phone_real_net as NET
S = T._sched()
from ltcplay import web as web_mod, remote as RM, users as U

results = {} if "pass" in FLAGS else {"Video": (False, "NO ANSWER from the video machine on the network")}
n = T._pr_night(results)
svc, c, al = n.svc, n.c, n.al
svc.alert_sink = al.raise_
n.control.session.snapshot = lambda: {"running": True, "show": "Ignite the Night", "state": "running"}

folder = tempfile.mkdtemp(); work = tempfile.mkdtemp()
httpd = web_mod.serve(folder, port=0, bind="127.0.0.1")
httpd.bind_address = "10.20.0.5"
httpd.schedule = svc
httpd.control.session = n.control.session
mono = [1000.0]; wall = [1_800_000_000.0]
remote = RM.Remote(httpd.control, svc, folder=work, clock=lambda: mono[0], wall=lambda: wall[0], log=lambda t: None)
httpd.remote = remote
remote.alerts = al
remote.preroll = n.pr
RM.save_settings(work, screen_arming=True)
udir = tempfile.mkdtemp()
us = U.Users(udir, hash_params=T._U_FAST)
us.seed([("Jeff", "admin"), ("Ollie", "operator"), ("Vic", "viewer")])
for nm in ("Jeff", "Ollie", "Vic"):
    ok = us.sign_in(nm, "", True, "rack", new_password=nm + "-pw-1234"); assert ok[0], ok
    us.sign_out(ok[2], local=True)              # the setup sign-in is not left on the rack
remote.users = us

import json as _j
groups = [{"name": "front row", "armed": "disarmed", "wanted": False, "reason": ""}]
fs = RM.FlameStatus("127.0.0.1", 0, "k" * 20, [], clock=lambda: mono[0])
remote.flame_status = fs
remote._deck_seen = mono[0]

def loop():
    last = time.monotonic(); tick_at = 0.0
    while True:
        time.sleep(0.05)
        now = time.monotonic(); dt = now - last; last = now
        mono[0] += dt; wall[0] += dt
        try:
            n.now[0] = n.now[0] + datetime.timedelta(seconds=dt)
            remote._deck_seen = mono[0]
            fs.note(_j.dumps({"t": "status", "k": "k" * 20, "fault": "", "groups": groups}).encode())
            if now - tick_at >= 1.0:
                tick_at = now
                svc.tick()
            c.run_pending()
        except Exception as e:
            import traceback; traceback.print_exc()
threading.Thread(target=loop, daemon=True).start()
threading.Thread(target=httpd.serve_forever, daemon=True).start()
PORT = httpd.server_address[1]
NETPORT = NET.serve_net(PORT, httpd.bind_address)

def state():
    m = svc.machine
    pv = n.pr.view()
    return {
        "sched_state": m.state, "stop_hold": getattr(m, "stop_hold", None),
        "preroll": {k: pv.get(k) for k in ("state", "label", "text", "manual", "continued", "age_s")},
        "preroll_items": [(i["name"], i["ok"], i["required"], i["text"]) for i in (pv.get("items") or [])],
        "preroll_failed_open": n.pr.last_failed() is not None,
        "alerts_open": [(a.kind, a.text[:80]) for a in al.open()],
        "audio_started": len([x for x in n.calls if x[0] == "music_play"]),
        "calls": [x[0] for x in n.calls][-12:],
        "ran_checks": list(n.ran),
        "journal": [(r.get("who"), r.get("action"), r.get("outcome"), str(r.get("text"))[:130]) for r in list(svc.journal)[-8:]],
    }
def do_cmd(cmd):
    if cmd == "video-ok": n.results["Video"] = (True, ""); return "ok"
    if cmd == "video-fail": n.results["Video"] = (False, "NO ANSWER from the video machine on the network"); return "ok"
    return "unknown"
CTL = NET.serve_ctl(state, do_cmd)
print("PORT", PORT, flush=True)
print("NETPORT", NETPORT, flush=True)
print("CTL", CTL, flush=True)
while True: time.sleep(1)
