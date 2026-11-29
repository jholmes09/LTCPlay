// Drives ltcplay/web/phone.html against the REAL engine (phone_real_engine2.py).
//   node tools/ui/phone_real_flows.js <flow> <port> <ctlPort> <label>
//     flow   1 show | 2 rigcheck | 3 hazers | 4 signin | 5 master
//     port   PORT (reached as LOCAL) or NETPORT (reached as a NETWORK device)
//     label  free text for the output and the screenshot names (local, net)
// Prints, per step, what the page showed (observed) and the engine's state.
// Screenshots go to tools/ui/shots_real/. Viewport 390x844, hasTouch.
const {chromium} = require("playwright");
const fs = require("fs");
const path = require("path");
const SHOTS = path.join(__dirname, "shots_real");
fs.mkdirSync(SHOTS, {recursive: true});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const [flow, port, ctl, label = "x"] = process.argv.slice(2);

async function jget(url) { try { const r = await fetch(url); return await r.json(); } catch (e) { return {err: String(e)}; } }

async function open(opts = {}) {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({viewport: {width: 390, height: 844}, hasTouch: true, isMobile: true, deviceScaleFactor: 2});
  const page = await ctx.newPage();
  const errs = [], reqs = [];
  page.on("pageerror", (e) => errs.push("pageerror " + e.message));
  page.on("console", (m) => { if (m.type() === "error") errs.push("console " + m.text().slice(0, 240)); });
  page.on("response", (r) => { if (r.status() >= 400) errs.push("HTTP " + r.status() + " " + r.request().method() + " " + r.url().replace(/^http:\/\/[^/]+/, "")); if (r.request().method() === "POST") reqs.push(r.url().replace(/^.*\/api\/remote\//, "") + " " + r.status()); });
  await page.goto(`http://127.0.0.1:${port}/phone`);
  await page.waitForFunction(() => /LINK OK/.test(document.getElementById("link").textContent), null, {timeout: 8000}).catch(() => {});
  await sleep(500);
  return {browser, ctx, page, errs, reqs};
}

async function view(page) {
  return page.evaluate(() => {
    const t = (s) => { const e = document.querySelector(s); return e ? e.innerText.replace(/\s+/g, " ").trim() : null; };
    const sheet = document.getElementById("sheet"), cfg = document.getElementById("cfg");
    return {
      top: t("#top"), link: t("#link"), hero: t(".hero"),
      transport: [...document.querySelectorAll(".transport button")].map((b) => b.innerText.replace(/\s+/g, " ") + (b.disabled ? " [disabled]" : "")),
      cont: t('[data-act="cont"]'),
      bar: sheet.hidden ? null : sheet.innerText.replace(/\s+/g, " ").trim(),
      cfg: cfg.hidden ? null : cfg.innerText.replace(/\s+/g, " ").trim(),
      master: t("#master"),
      main: (t("#main") || "").slice(0, 520),
    };
  });
}
async function eng(who) {
  const st = await jget(`http://127.0.0.1:${port}/api/remote/status`);
  const c = await jget(`http://127.0.0.1:${ctl}/state`);
  const sc = st.schedule || {};
  return {
    status: {status_as: who, me_local: (st.me || {}).local, sched: sc.state, held: sc.held, stop_held: sc.stop_held, running: sc.running,
      show_control_on: (st.show || {}).show_control_on, start_blocked: sc.start_blocked, preroll: (st.preroll || {}).state,
      flames: ((st.flames || {}).groups || []).map((g) => g.name + ":" + g.armed).join(","),
      hazers: ((st.hazers || {}).hazers || []).map((h) => h.name + ":" + h.state).join(","),
      lasers: ((st.laser_arm || {}).lasers || []).map((l) => l.id + ":" + l.armed).join(",")},
    rig: c,
  };
}
const out = [];
const say = (s) => { out.push(s); console.log(s); };
let N = 0;
async function step(env, name, fn, wait = 600) {
  N++;
  say(`\n[${N}] ${name}`);
  if (fn) { try { await fn(); } catch (e) { say("   ACTION FAILED: " + String(e).split("\n")[0]); } }
  await sleep(wait);
  const v = await view(env.page);
  say("   PAGE  top=" + JSON.stringify(v.top) + " link=" + JSON.stringify(v.link));
  say("   PAGE  hero=" + JSON.stringify(v.hero));
  say("   PAGE  transport=" + JSON.stringify(v.transport) + (v.cont ? " cont=" + JSON.stringify(v.cont) : ""));
  if (v.main && flow !== "1" && flow !== "2") say("   PAGE  main=" + JSON.stringify(v.main) + " master=" + JSON.stringify(v.master));
  if (flow === "4") say("   PAGE  arm buttons=" + JSON.stringify(await env.page.evaluate(() => [...document.querySelectorAll('#main [data-act="arm"],#main [data-act="arm-all"],[data-act="go"],[data-act="hold"]')].map((b) => b.innerText.replace(/\s+/g, " ") + (b.disabled ? " [disabled]" : " [enabled]")))));
  if (v.bar) say("   PAGE  bar/sheet=" + JSON.stringify(v.bar));
  if (v.cfg) say("   PAGE  cfg=" + JSON.stringify(v.cfg));
  const e = await eng();
  say("   ENGINE status=" + JSON.stringify(e.status));
  say("   ENGINE rig=" + JSON.stringify({sched: e.rig.sched_state, stop_hold: e.rig.stop_hold, session: e.rig.session, groups: e.rig.groups, hazers: e.rig.hazers_view, link_hazers_on: e.rig.link_hazers_on, ht: e.rig.ht_run, lasers: (e.rig.lasers_armed || {}).lasers && e.rig.lasers_armed.lasers.map((l) => l.id + ":" + l.armed), laser_out: e.rig.laser_out_calls, cond: e.rig.conductor_calls}));
  await env.page.screenshot({path: path.join(SHOTS, `f${flow}-${label}-${String(N).padStart(2, "0")}-${name.replace(/[^a-z0-9]+/gi, "_").slice(0, 28)}.png`)});
  return {v, e};
}
const tap = (env, sel) => () => env.page.locator(sel).first().tap({timeout: 3000});
// Start now and Resume are tap, then confirm (the review of the page, P0-3).
const tapGo = (env) => async () => { await env.page.locator('[data-act="go"]').first().tap({timeout: 3000}); await sleep(800); await env.page.locator('#sheet [data-act="ok"]').first().tap({timeout: 3000}); };
const tapConfirm = (env) => async () => { await sleep(800); await env.page.locator('#sheet [data-act="ok"]').first().tap({timeout: 3000}); };

const FLOWS = {};

// ---------------------------------------------------------------- flow 1
FLOWS["1"] = async () => {
  const env = await open();
  await step(env, "loaded, show control on, nothing playing");
  await step(env, "tap START NOW", tapGo(env), 400);
  await step(env, "start now +1.5 s", null, 1500);
  await step(env, "start now +3 s", null, 1500);
  await step(env, "tap HOLD", tap(env, '[data-act="hold"]'), 800);
  await step(env, "hold +1.5 s", null, 1500);
  await step(env, "tap RESUME", tapGo(env), 800);
  await step(env, "resume +2 s", null, 2000);
  await step(env, "tap STOP once", tap(env, '[data-act="stop"]'), 400);
  await step(env, "tap STOP second time", tap(env, '[data-act="stop"]'), 900);
  await step(env, "stop +2 s", null, 2000);
  await step(env, "tap RESUME after stop", tapGo(env), 800);
  await step(env, "after resume +2 s", null, 2000);
  await step(env, "after resume +5 s", null, 3000);
  await step(env, "after resume +10 s", null, 5000);
  return env;
};


// helpers for the other flows
const signinOn = (env, name, pw) => async () => {
  if (await env.page.locator('#cfg:not([hidden])').count() === 0) await env.page.locator('#gear').tap();
  await sleep(400);
  await env.page.locator(`#cfg [data-act="pick"][data-n="${name}"]`).tap();
  await env.page.fill("#pw", pw);
  await env.page.locator('#cfg [data-act="signin"]').tap();
};
const tabTo = (env, t) => async () => { await env.page.locator(`#tabs [data-n="${t}"]`).tap(); };
const kindTo = (env, k) => async () => { await env.page.locator(`[data-act="kind"][data-n="${k}"]`).tap(); };
const postFromPage = (env, route, body) => () => env.page.evaluate(async ([r, b]) => {
  const x = await fetch("/api/remote/" + r, {method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json"}, body: JSON.stringify(b)});
  window.__lastPost = r + " -> " + x.status + " " + (await x.text()).slice(0, 200);
}, [route, body]);
async function lastPost(env) { return env.page.evaluate(() => window.__lastPost || null); }

// ---------------------------------------------------------------- flow 2 (engine3)
FLOWS["2"] = async () => {
  const env = await open();
  await step(env, "loaded, signed out (sign-in sheet?)");
  await step(env, "sign in Ollie (operator)", signinOn(env, "Ollie", "Ollie-pw-1234"), 1200);
  await step(env, "close any sheet", async () => { if (await env.page.locator('#cfg:not([hidden]) [data-act="close"]').count()) await env.page.locator('#cfg [data-act="close"]').first().tap(); }, 400);
  await step(env, "tap START NOW (rig check will run, Video fails)", tapGo(env), 600);
  await step(env, "check +2 s", null, 2000);
  await step(env, "check +4 s", null, 2000);
  await step(env, "tap CONTINUE ANYWAY", tap(env, '[data-act="cont"]'), 500);
  await step(env, "confirm bar after hold time", async () => { await sleep(1500); }, 100);
  await step(env, "tap CONFIRM (start without video)", async () => { await env.page.locator('#sheet [data-act="ok"]').first().tap({timeout: 3000}); }, 1500);
  await step(env, "after continue +3 s", null, 3000);
  return env;
};

// ---------------------------------------------------------------- flow 3 (engine2, no session)
const hz = (n) => `[data-act="arm-haze"][data-n="${n}"]`;
FLOWS["3"] = async () => {
  const env = await open();
  await step(env, "loaded");
  await step(env, "ARM tab, HAZE kind", async () => { await tabTo(env, "arm")(); await sleep(300); await kindTo(env, "haze")(); }, 500);
  await step(env, "tap ARM Hazer 1", tap(env, hz("Hazer 1")), 700);
  await step(env, "tap CONFIRM", tapConfirm(env), 1800);
  await step(env, "tap ARM ALL HAZERS", tap(env, '[data-act="arm-all-haze"]'), 700);
  await step(env, "tap CONFIRM (arm all)", tapConfirm(env), 2500);
  await step(env, "tap DISARM Hazer 2", tap(env, '[data-act="dis-haze"][data-n="Hazer 2"]'), 1500);
  await step(env, "tap DISARM ALL HAZERS", tap(env, '[data-act="dis-all-haze"]'), 1500);
  await step(env, "tap ARM ALL HAZERS again", tap(env, '[data-act="arm-all-haze"]'), 700);
  await step(env, "tap CONFIRM", tapConfirm(env), 2500);
  await step(env, "HAZE tab", tabTo(env, "haze"), 600);
  await step(env, "ALL haze + (5)", tap(env, '.card.all [data-act="lv"][data-f="haze"][data-d="5"]'), 1500);
  await step(env, "ALL haze + again (10)", tap(env, '.card.all [data-act="lv"][data-f="haze"][data-d="5"]'), 1500);
  await step(env, "Hazer 2 fan + (5)", tap(env, '[data-act="lv"][data-n="Hazer 2"][data-f="fan"][data-d="5"]'), 1500);
  await step(env, "Hazer 1 haze - (down from 10)", tap(env, '[data-act="lv"][data-n="Hazer 1"][data-f="haze"][data-d="-5"]'), 1500);
  await step(env, "ALL fan - at 0 (floor)", tap(env, '.card.all [data-act="lv"][data-f="fan"][data-d="-5"]'), 1500);
  await step(env, "SERVICE tab", tabTo(env, "service"), 700);
  await step(env, "tap RUN Hazer 1", tap(env, '[data-act="run"][data-n="Hazer 1"]'), 700);
  await step(env, "tap CONFIRM (run)", tapConfirm(env), 1500);
  await step(env, "run +4 s", null, 4000);
  await step(env, "run +9 s", null, 5000);
  await step(env, "tap STOP Hazer 1", tap(env, '[data-act="run-stop"][data-n="Hazer 1"]'), 1500);
  await step(env, "tap RUN ALL", tap(env, '[data-act="run"][data-n="*"]'), 700);
  await step(env, "tap CONFIRM (run all)", tapConfirm(env), 1500);
  await step(env, "run all +20 s", null, 20000);
  await step(env, "run all +50 s (engine ends it at 60 s)", null, 30000);
  await step(env, "run all +64 s", null, 14000);
  return env;
};

// ---------------------------------------------------------------- flow 4 (engine2 users)
FLOWS["4"] = async () => {
  const env = await open();
  await step(env, "loaded, nobody signed in");
  await step(env, "open ARM tab behind the sheet (close sheet)", async () => { if (await env.page.locator('#cfg:not([hidden]) [data-act="close"]').count()) await env.page.locator('#cfg [data-act="close"]').first().tap(); await tabTo(env, "arm")(); }, 500);
  await step(env, "signed out: force arm-request from the page", postFromPage(env, "arm-request", {group: "front row"}), 600);
  say("   LAST POST (signed out arm-request): " + await lastPost(env));
  await step(env, "signed out: force start-now", postFromPage(env, "start-now", {confirmed: true}), 600);
  say("   LAST POST (signed out start-now): " + await lastPost(env));
  await step(env, "signed out: force hold (safety)", postFromPage(env, "hold", {}), 600);
  say("   LAST POST (signed out hold): " + await lastPost(env));
  await step(env, "sign in Ollie, WRONG password", signinOn(env, "Ollie", "wrong-password-1"), 1200);
  await step(env, "sign in Ollie, right password", async () => { await env.page.fill("#pw", "Ollie-pw-1234"); await env.page.locator('#cfg [data-act="signin"]').tap(); }, 1500);
  await step(env, "signed in: ARM tab", tabTo(env, "arm"), 500);
  await step(env, "tap ARM front row", tap(env, '#main .card:not(.all) [data-act="arm"]'), 700);
  await step(env, "tap CONFIRM", tapConfirm(env), 2500);
  await step(env, "open gear (signed-in sheet)", tap(env, "#gear"), 500);
  await step(env, "tap SIGN OUT", tap(env, '#cfg [data-act="signout"]'), 1200);
  await step(env, "signed out again: force arm-request", postFromPage(env, "arm-request", {group: "cat-walk"}), 600);
  say("   LAST POST (signed out again arm-request): " + await lastPost(env));
  await step(env, "sign in Vic (viewer), right password", async () => { if (await env.page.locator('#cfg:not([hidden])').count() === 0) await env.page.locator('#gear').tap(); await sleep(300); await env.page.locator('#cfg [data-act="pick"][data-n="Vic"]').tap(); await env.page.fill("#pw", "Vic-pw-1234"); await env.page.locator('#cfg [data-act="signin"]').tap(); }, 1500);
  await step(env, "viewer: ARM tab (buttons disabled?)", async () => { await tabTo(env, "arm")(); }, 500);
  const dis = await env.page.evaluate(() => [...document.querySelectorAll('#main [data-act="arm"],#main [data-act="arm-all"]')].map((b) => b.innerText.replace(/\s+/g, " ") + (b.disabled ? " [disabled]" : " [enabled]")));
  say("   viewer ARM buttons: " + JSON.stringify(dis));
  await step(env, "viewer: force arm-request", postFromPage(env, "arm-request", {group: "cat-walk"}), 600);
  say("   LAST POST (viewer arm-request): " + await lastPost(env));
  return env;
};

// ---------------------------------------------------------------- flow 5 (engine2, no session)
FLOWS["5"] = async () => {
  const env = await open();
  await step(env, "loaded");
  await step(env, "ARM tab, flame: arm front row", async () => { await tabTo(env, "arm")(); await sleep(300); await env.page.locator('#main .card:not(.all) [data-act="arm"]').first().tap(); }, 700);
  await step(env, "confirm", tapConfirm(env), 2500);
  await step(env, "HAZE kind: arm all hazers", async () => { await kindTo(env, "haze")(); await sleep(300); await env.page.locator('[data-act="arm-all-haze"]').tap(); }, 700);
  await step(env, "confirm", tapConfirm(env), 2500);
  await step(env, "LASER kind: arm all lasers", async () => { await kindTo(env, "laser")(); await sleep(300); await env.page.locator('[data-act="arm-all-laser"]').tap(); }, 700);
  await step(env, "confirm", tapConfirm(env), 2500);
  await step(env, "everything armed, before master", null, 500);
  await step(env, "ONE tap on DISARM ALL (master)", tap(env, "#master"), 300);
  await step(env, "master +1 s", null, 1000);
  await step(env, "master +3 s", null, 2000);
  await step(env, "master +6 s", null, 3000);
  return env;
};

const which = FLOWS[flow];
(async () => {
  if (!which) { console.log("no such flow " + flow); process.exit(2); }
  const env = await which();
  console.log("\nPOSTS (status): " + JSON.stringify(env.reqs));
  console.log("ERRORS " + JSON.stringify(env.errs.slice(0, 12)));
  await env.browser.close();
})().catch((e) => { console.error(e); process.exit(2); });
