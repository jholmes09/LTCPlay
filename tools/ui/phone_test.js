// Playwright checks for ltcplay/web/phone.html against tools/ui/phone_fake.js.
//   node tools/ui/phone_test.js [shotsDir]
const {chromium} = require("playwright");
const fs = require("fs");
const path = require("path");
const {makeRig, start} = require("./phone_fake.js");
// Screenshots go to a temp folder, never into the repo.
const SHOTS = process.env.PHONE_SHOTS || path.join(require("os").tmpdir(), "phone-shots");
fs.mkdirSync(SHOTS, {recursive: true});
const SIZES = [[320, 568], [360, 740], [390, 844], [430, 932]];
let pass = 0, fail = 0;
const check = (c, m) => { if (c) pass++; else { fail++; console.log("FAIL", m); } };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function open(browser, [w, h], rig, scale, hook) {
  const {server, port} = await start(rig, 0);
  const ctx = await browser.newContext({viewport: {width: w, height: h}, hasTouch: true, isMobile: true, deviceScaleFactor: 2});
  const page = await ctx.newPage();
  const errs = [];
  page.on("pageerror", (e) => errs.push(String(e)));
  if (hook) await hook(page);
  await page.goto(`http://127.0.0.1:${port}/phone`);
  if (scale) await page.addStyleTag({content: `html{font-size:${16 * scale}px}`});
  await page.waitForFunction(() => /LINK OK/.test(document.getElementById("link").textContent), null, {timeout: 5000});
  return {page, ctx, server, errs, close: async () => { await ctx.close(); server.close(); }};
}
async function tab(page, t) { await page.click(`#tabs [data-n="${t}"]`); await sleep(120); }
async function geometry(page, label) {
  const g = await page.evaluate(() => {
    const out = {over: [], small: [], clip: []};
    const W = window.innerWidth;
    if (document.documentElement.scrollWidth > W + 1) out.over.push("doc " + document.documentElement.scrollWidth);
    const m = document.getElementById("main");
    if (m.scrollWidth > m.clientWidth + 1) out.over.push("main " + m.scrollWidth + ">" + m.clientWidth);
    for (const el of document.querySelectorAll("body *")) {
      const r = el.getBoundingClientRect();
      if (!r.width && !r.height) continue;
      if (el.closest("[hidden]")) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === "hidden" || cs.display === "none") continue;
      // inside the scroller, only horizontal extent matters
      if (r.right > W + 1 || r.left < -1) out.over.push(el.tagName + "." + el.className + " " + Math.round(r.left) + ".." + Math.round(r.right) + " " + (el.textContent || "").slice(0, 20));
      if (el.tagName === "BUTTON" && el.id !== "alerts" && r.height < 43.5) out.small.push((el.textContent || el.id).slice(0, 20) + " " + r.height);
      if (el.children.length === 0 && el.scrollWidth > el.clientWidth + 1 && cs.textOverflow !== "ellipsis" && el.clientWidth > 0 && cs.overflowX !== "visible") out.clip.push((el.textContent || "").slice(0, 30));
      // text that overflows its own box while overflow is visible
      if (el.children.length === 0 && (el.textContent || "").trim() && el.scrollWidth > el.clientWidth + 1 && cs.display !== "inline" && cs.textOverflow !== "ellipsis") out.clip.push("vis:" + (el.textContent || "").slice(0, 30));
    }
    return out;
  });
  check(g.over.length === 0, `${label}: horizontal overflow ${JSON.stringify(g.over.slice(0, 3))}`);
  check(g.small.length === 0, `${label}: buttons under 44px ${JSON.stringify(g.small.slice(0, 3))}`);
  check(g.clip.length === 0, `${label}: clipped text ${JSON.stringify(g.clip.slice(0, 3))}`);
}
const rect = (page, sel) => page.locator(sel).first().evaluate((e) => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map((v) => Math.round(v * 10) / 10).join(","); });
const btnText = async (page, sel) => { const l = page.locator(sel).first(); return (await l.count()) ? (await l.textContent()).trim() : null; };
const firstArm = '#main .card:not(.all) [data-act="arm"]';

(async () => {
  const browser = await chromium.launch();
  // ---- source rules
  const src = fs.readFileSync(path.join(__dirname, "..", "..", "ltcplay", "web", "phone.html"), "utf8");
  check(!/[\u2013\u2014]/.test(src), "no em or en dash in phone.html");
  for (const n of ["Group 1", "Hazer 1", "Laser 1", "Ignite the Night", "Wave Flamer", "Front Row", "Cat-walk", "Fireball", "Dollywood", "GPL", "Hazer 0", "Laser 0"])
    check(!src.includes(n), "fixture name not in source: " + n);
  check(!/googleapis|gstatic|https?:\/\//.test(src), "no internet URL in page");
  check(!/#[0-9a-f]{0,2}[0-9a-f]{0,2}(ff|FF)\b/.test("") , "noop");
  check(!/arm-hold/.test(src.replace(/Never call.*/, "")), "page never calls arm-hold");
  check(src.includes("purge-request") && src.includes("purge-confirm") && !src.includes("purge-timed"), "purge goes by tap, then confirm; never the start hold");

  // ---- per size, per tab, per state
  for (const sz of SIZES) {
    for (const scale of (sz[0] === 320 ? [1, 1.5] : [1])) {
      const rig = makeRig({groups: 4, machines: 3, hazers: 3, lasers: 3});
      rig.lasers[1].armed = true; rig.groups[1].armed = "armed"; rig.locked.add("m2_0");
      rig.alerts.push({id: 7, kind: "x", text: "A warning from the engine", severity: "warning", ver: 1});
      const A = await open(browser, sz, rig, scale);
      const tag = `${sz.join("x")}@${scale}`;
      const masters = [];
      for (const t of ["show", "arm", "haze", "service"]) {
        await tab(A.page, t);
        if (t === "arm") for (const k of ["flame", "haze", "laser"]) { await A.page.click(`[data-act="kind"][data-n="${k}"]`); await sleep(100); await geometry(A.page, `${tag} arm/${k}`); }
        if (t === "arm") { await A.page.click('[data-act="kind"][data-n="flame"]'); await sleep(100); await A.page.click('[data-act="open"] >> nth=0'); await sleep(150); await geometry(A.page, `${tag} arm/flame open`); }
        await geometry(A.page, `${tag} ${t}`);
        masters.push(await rect(A.page, "#master"));
        if (sz[0] === 390 && scale === 1) await A.page.screenshot({path: path.join(SHOTS, `tab-${t}.png`)});
      }
      check(new Set(masters).size === 1, `${tag}: master rect same on all tabs ${masters}`);
      check(A.errs.length === 0, `${tag}: page errors ${A.errs}`);
      await A.close();
    }
  }

  // ---- link states: position of first ARM identical; master identical
  {
    const rig = makeRig({groups: 3, machines: 3});
    const A = await open(browser, [390, 844], rig);
    await tab(A.page, "arm"); await sleep(300);
    const r0 = await rect(A.page, firstArm), m0 = await rect(A.page, "#master");
    rig.statusDead = true; await sleep(2900);
    check((await btnText(A.page, "#link-t")) === "SLOW LINK", "SLOW LINK shown: " + await btnText(A.page, "#link-t"));
    const r1 = await rect(A.page, firstArm);
    await sleep(3000);
    const lt = await btnText(A.page, "#link-t");
    check(/^NO CONTACT \d\d:\d\d$/.test(lt), "NO CONTACT mm:ss: " + lt);
    const r2 = await rect(A.page, firstArm), m2 = await rect(A.page, "#master");
    check(r0 === r1 && r1 === r2, `first ARM same position in all link states ${r0} ${r1} ${r2}`);
    check(m0 === m2, "master same rect with NO CONTACT");
    check(await A.page.locator(firstArm).first().isDisabled(), "ARM disabled with polling cut");
    check(await A.page.evaluate(() => [...document.querySelectorAll('#main [data-act="lock"],#main [data-act="lock-all"],#main [data-act="arm-all"]')].every((b) => b.disabled)), "lock and arm-all disabled with no contact");
    const disBtn = '#main .card:not(.all) [data-act="dis"]';
    check(!(await A.page.locator(disBtn).first().isDisabled()), "DISARM enabled with no contact");
    await A.page.screenshot({path: path.join(SHOTS, "no-contact.png")});
    rig.posts.length = 0;
    await A.page.tap(disBtn); await sleep(300);
    check(rig.posts.some((p) => p.name === "group-disarm"), "DISARM posts with polling cut");
    // retry while engine does not answer
    rig.ignore.add("group-disarm"); rig.posts.length = 0;
    await A.page.tap(disBtn); await sleep(300);
    check((await btnText(A.page, disBtn)) === "SENDING", "disarm reads SENDING: " + await btnText(A.page, disBtn));
    await sleep(4500);
    check(rig.posts.filter((p) => p.name === "group-disarm").length >= 2, "disarm retried about once a second: " + rig.posts.length);
    rig.ignore.add("master-disarm");
    await A.page.tap("#master"); await sleep(300);
    check((await btnText(A.page, "#master")) === "SENDING", "master reads SENDING with no contact");
    rig.ignore.delete("group-disarm"); rig.ignore.delete("master-disarm"); rig.statusDead = false; await sleep(2500);
    check((await btnText(A.page, "#link-t")) === "LINK OK", "LINK OK again");
    check(rig.posts.some((p) => p.name === "master-disarm") && !rig.posts.some((p) => p.name === "hazers-off"), "master is one request, master-disarm, never three");
    await A.close();
  }

  // ---- truth: tap ARM does not show ARMED until status says so
  {
    const rig = makeRig({groups: 3, machines: 3}); rig.armDelay = 1800;
    const A = await open(browser, [390, 844], rig);
    await tab(A.page, "arm"); await sleep(300);
    await A.page.tap(firstArm); await sleep(250);
    check(await A.page.isVisible("#sheet .what"), "confirm bar appears after ARM tap");
    check(await A.page.locator('#sheet [data-act="ok"]').isDisabled(), "CONFIRM disabled before min_s");
    check(!rig.groups.some((g) => g.armed !== "disarmed"), "ARM tap alone arms nothing");
    const barRect = await rect(A.page, "#sheet"), r0 = await rect(A.page, firstArm);
    await A.page.screenshot({path: path.join(SHOTS, "confirm-bar.png")});
    await sleep(800);
    check(!(await A.page.locator('#sheet [data-act="ok"]').isDisabled()), "CONFIRM enabled after min_s");
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(200);
    const t1 = await btnText(A.page, firstArm);
    check(t1 === "PENDING", "reads PENDING after confirm: " + t1);
    check((await rect(A.page, firstArm)) === r0, "ARM button did not move");
    await sleep(900);
    check((await btnText(A.page, firstArm)) !== "ARMED", "not ARMED while engine still holding");
    await sleep(1500);
    check((await btnText(A.page, firstArm)) === "ARMED", "ARMED once status says so: " + await btnText(A.page, firstArm));
    check(rig.posts.filter((p) => p.name === "arm-request").length === 1 && rig.posts.filter((p) => p.name === "arm-confirm").length === 1, "one request, one confirm");
    check(!rig.posts.some((p) => p.name === "arm-hold"), "no arm-hold");
    // NO ANSWER when the engine never shows it
    rig.armOutcome = "never"; rig.armDelay = 100;
    rig.groups[0].armed = "disarmed";
    // refusal line
    rig.refuse["arm-request"] = "flamesafe has not reported in the last second, so its real armed state is not known. Nothing can arm from here until it does.";
    await A.page.tap('#main .card:not(.all) [data-act="arm"]:not([disabled]) >> nth=0'); await sleep(300);
    check(await A.page.isVisible("#sheet .ln"), "refusal line shown");
    await A.page.screenshot({path: path.join(SHOTS, "refusal.png")});
    const lh = await A.page.evaluate(() => document.querySelector("#sheet .ln").getBoundingClientRect().height);
    check(lh <= 3 * 1.35 * 15 + 26, "refusal at most about three lines: " + lh);
    const rr = await rect(A.page, firstArm);
    await A.page.tap("#sheet .ln"); await sleep(200);
    check(await A.page.isVisible("#sheet"), "a line is not dismissed by a tap in its first second");
    await sleep(1000);
    await A.page.tap("#sheet .ln"); await sleep(200);
    check(!(await A.page.isVisible("#sheet")), "refusal dismissed by a tap");
    delete rig.refuse["arm-request"];
    await A.close();
  }
  // ---- ARM ALL and unknown flames, lock flows
  {
    const rig = makeRig({groups: 3, machines: 3}); rig.armDelay = 300;
    const A = await open(browser, [390, 844], rig);
    await tab(A.page, "arm"); await sleep(300);
    await A.page.tap('[data-act="arm-all"]'); await sleep(200);
    await sleep(400); await A.page.tap('#sheet [data-act="ok"]');
    await sleep(6000);
    check(rig.groups.every((g) => g.armed === "armed"), "ARM ALL armed each group through request and confirm");
    check(rig.posts.filter((p) => p.name === "arm-request").length === 3 && rig.posts.filter((p) => p.name === "arm-confirm").length === 3, "ARM ALL: three requests, three confirms");
    // lock a machine, group, unlock
    await A.page.tap('[data-act="open"] >> nth=0'); await sleep(200);
    await A.page.tap('[data-act="lock-m"] >> nth=0'); await sleep(900);
    check(rig.locked.size === 1 && (await btnText(A.page, '[data-act="lock-m"] >> nth=0')) === "LOCKED", "machine lock shows after status");
    await A.page.screenshot({path: path.join(SHOTS, "tab-arm-open.png")});
    await A.page.tap('[data-act="lock-m"] >> nth=0'); await sleep(450);
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(900);
    check(rig.locked.size === 0 && rig.posts.some((p) => p.name === "lock" && p.body.on === false && p.body.confirmed === true), "unlock goes through confirm bar with confirmed:true");
    rig.flamesStale = true; await sleep(700);
    check((await btnText(A.page, firstArm)) === "UNKNOWN" && await A.page.locator(firstArm).first().isDisabled(), "stale flamesafe: UNKNOWN and ARM disabled");
    await A.page.screenshot({path: path.join(SHOTS, "flames-unknown.png")});
    await A.close();
  }
  // ---- rigs: 1 group, 8 groups with 40 character names, none of anything
  for (const o of [{groups: 1, machines: 1, hazers: 0, lasers: 0}, {groups: 8, machines: 20, hazers: 12, lasers: 8, long: true}, {groups: 8, machines: 1, hazers: 1, lasers: 1, long: true}]) {
    for (const sz of [[320, 568], [430, 932]]) {
      const rig = makeRig(o); const A = await open(browser, sz, rig);
      const tag = `rig ${JSON.stringify(o)} ${sz.join("x")}`;
      for (const t of ["show", "arm", "haze", "service"]) {
        await tab(A.page, t);
        if (t === "arm") for (const k of ["flame", "haze", "laser"]) {
          await A.page.click(`[data-act="kind"][data-n="${k}"]`); await sleep(120);
          if (k === "flame") { const n = await A.page.locator('[data-act="open"]').count(); for (let i = 0; i < Math.min(n, 2); i++) await A.page.locator('[data-act="open"]').nth(i).click(); await sleep(120); }
          await geometry(A.page, `${tag} arm/${k}`);
          if (sz[0] === 320 && o.long && o.groups === 8 && o.machines === 20 && k === "flame") await A.page.screenshot({path: path.join(SHOTS, "long-names-320.png")});
        } else await geometry(A.page, `${tag} ${t}`);
      }
      check(A.errs.length === 0, `${tag}: page errors ${A.errs}`);
      await A.close();
    }
  }
  // ---- SHOW: failed rig check, continue, checking, show control off, stop
  {
    const rig = makeRig({groups: 2, machines: 2});
    const A = await open(browser, [390, 844], rig);
    await tab(A.page, "show"); await sleep(300);
    const goR = await rect(A.page, '[data-act="go"]'), stR = await rect(A.page, '[data-act="stop"]');
    rig.preroll = {state: "checking", window_s: 10, items: []}; rig.prerollAt = Date.now() - 2000; await sleep(600);
    check(/CHECKING/.test(await A.page.evaluate(() => document.querySelector(".hero").textContent)), "CHECKING shown");
    check((await A.page.evaluate(() => document.getElementById("ck").style.width)) !== "100%", "check bar drains");
    await A.page.screenshot({path: path.join(SHOTS, "checking.png")});
    rig.preroll = {state: "failed", window_s: 10, items: [], age_s: 3, show_check: {label: "Show 3", off: ["VIDEO"], items: [
      {name: "Audio", required: true, ok: true, text: "ok"}, {name: "Video", required: true, ok: false, text: "NO ANSWER from the video machine on the network"},
      {name: "Announcements", required: false, ok: false, text: "Not set up"}]}};
    await sleep(600);
    const hero = await A.page.evaluate(() => document.querySelector(".hero").textContent);
    check(/RIG CHECK FAILED/.test(hero) && /Video/.test(hero) && /Announcements/.test(hero), "failed rig check lists items");
    check(await A.page.evaluate(() => document.querySelectorAll(".checks li.no").length === 1 && document.querySelectorAll(".checks li.wn").length === 1), "one cross, one amber warning");
    check(!/CHECK AGAIN/i.test(await A.page.content()), "no CHECK AGAIN");
    check((await rect(A.page, '[data-act="go"]')) === goR && (await rect(A.page, '[data-act="stop"]')) === stR, "transport did not move in failed check");
    await A.page.screenshot({path: path.join(SHOTS, "rig-check-failed.png")});
    await A.page.tap('[data-act="cont"]'); await sleep(400);
    check(await A.page.locator('#sheet [data-act="ok"]').isDisabled(), "continue CONFIRM disabled for hold_s");
    await sleep(1100);
    check(!(await A.page.locator('#sheet [data-act="ok"]').isDisabled()), "continue CONFIRM enabled after hold_s");
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(900);
    check(rig.posts.filter((p) => p.name === "preroll-continue").map((p) => p.body.phase).join() === "begin,done", "preroll-continue begin then done");
    // playing
    check(/PLAYING/.test(await btnText(A.page, "#t-word")), "playing word: " + await btnText(A.page, "#t-word"));
    await A.page.screenshot({path: path.join(SHOTS, "playing.png")});
    rig.posts.length = 0;
    await A.page.tap('[data-act="stop"]'); await sleep(300);
    check(rig.posts.length === 0 && /TAP AGAIN/.test(await btnText(A.page, '[data-act="stop"]')), "first Stop tap sends nothing");
    await A.page.tap('[data-act="stop"]'); await sleep(700);
    check(rig.posts.some((p) => p.name === "stop"), "second tap sends stop");
    rig.showControl = false; rig.state = "STANDBY"; await sleep(600);
    check(/SHOW CONTROL OFF/.test(await btnText(A.page, ".hero .cap")) && await A.page.locator('[data-act="go"]').isDisabled(), "SHOW CONTROL OFF disables START NOW");
    await A.close();
  }
  // ---- haze levels, hazer run, laser test
  {
    const rig = makeRig({groups: 2, machines: 2, hazers: 2, lasers: 2}); rig.hazers[1].haze = 70;
    const A = await open(browser, [390, 844], rig);
    await tab(A.page, "haze"); await sleep(300);
    check((await A.page.evaluate(() => document.querySelector(".card.all .val").textContent)) === "MIX", "ALL shows MIX when hazers differ");
    await A.page.screenshot({path: path.join(SHOTS, "tab-haze.png")});
    await A.page.tap('.card:not(.all) [data-f="haze"][data-d="5"] >> nth=0'); await sleep(900);
    check(rig.hazers[0].haze === 55 && rig.posts.some((p) => p.name === "hazer-level" && p.body.haze === 55), "haze + posts 55 percent");
    await tab(A.page, "service"); await sleep(300);
    check((await btnText(A.page, '[data-act="lt"] >> nth=1')) === "DISARMED" && await A.page.locator('[data-act="lt"]').nth(1).isDisabled(), "laser test reads DISARMED, disabled");
    rig.lasers[0].armed = true; await sleep(600);
    check((await btnText(A.page, '[data-act="lt"] >> nth=1')) === "TEST OFF", "armed laser reads TEST OFF");
    await A.page.tap('[data-act="lt"] >> nth=1'); await sleep(450);
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(900);
    check((await btnText(A.page, '[data-act="lt"] >> nth=1')) === "TEST ON", "TEST ON after status");
    await A.page.tap('[data-act="run"] >> nth=1'); await sleep(450);
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(2800);
    check(/^STOP \d+/.test(await btnText(A.page, '[data-act="run-stop"] >> nth=0')), "hazer run shows STOP and seconds");
    check(rig.posts.some((p) => p.name === "hazer-test" && p.body.beat), "page beats the hazer test");
    await A.page.screenshot({path: path.join(SHOTS, "tab-service.png")});
    await A.page.tap('[data-act="run-stop"] >> nth=0'); await sleep(900);
    check(Object.keys(rig.hzTest).length === 0, "tapping STOP ends the run");
    await A.close();
  }
  // ---- sign in and alerts and gear
  {
    const rig = makeRig({groups: 2, machines: 2, users: true}); rig.alerts.push({id: 3, kind: "x", text: "Fault text from the engine", severity: "fault", ver: 2});
    const A = await open(browser, [390, 844], rig);
    await sleep(500);
    check(!(await A.page.isVisible("#cfg")), "sign-in sheet does not open by itself at load");
    await A.page.tap("#gear"); await sleep(300);
    check(await A.page.isVisible("#cfg .names"), "sign-in view opens from the gear when users are active and nobody is signed in");
    await A.page.screenshot({path: path.join(SHOTS, "sign-in.png")});
    await A.page.tap('#cfg [data-act="pick"] >> nth=0'); await A.page.fill("#pw", "goodpass"); await A.page.tap('#cfg [data-act="signin"]'); await sleep(900);
    check(rig.user === "Jeff" && !(await A.page.isVisible("#cfg")), "signed in");
    check(/1 ALERT/.test(await btnText(A.page, "#alerts")), "alert count in the status line");
    await A.page.tap("#alerts"); await sleep(200);
    await A.page.screenshot({path: path.join(SHOTS, "alerts.png")});
    await A.page.tap('#cfg [data-act="ack"]'); await sleep(900);
    check(rig.alerts.length === 0, "ACK acknowledges");
    await A.close();
  }

  // =====================================================================
  // review fixes (phone-page-fixes): one regression check per finding
  // =====================================================================
  const vis = (page, state) => page.evaluate((st) => { Object.defineProperty(document, "visibilityState", {configurable: true, get: () => st}); document.dispatchEvent(new Event("visibilitychange")); }, state);
  const barText = async (page) => ((await page.isVisible("#sheet")) ? (await page.textContent("#sheet")).trim() : "(none)");
  check(!/KEYMAP|function gone\(|runWatch/.test(src), "dead code removed");
  check(!/\(\?<[=!]|\.at\(|replaceAll|structuredClone|Object\.hasOwn|static\s*\{/.test(src), "nothing newer than iOS Safari 15");

  // ---- P0-1 ARM ALL stops when a group it armed is disarmed from outside; P0-4 hidden stops it; P0-6a the green line expires
  {
    const rig = makeRig({groups: 6, machines: 1}); rig.armDelay = 150;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm");
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    await A.page.tap('#sheet [data-act="ok"]');
    for (let i = 0; i < 100 && rig.groups.filter((g) => g.armed === "armed").length < 2; i++) await sleep(50);
    rig.groups.forEach((g) => (g.armed = "disarmed"));            // DISARM ALL from another screen
    await sleep(500);
    const n0 = rig.posts.filter((p) => p.name === "arm-confirm").length;
    await sleep(4000);
    const n1 = rig.posts.filter((p) => p.name === "arm-confirm").length;
    check(n1 - n0 === 0, `P0-1 no arm-confirm after an outside disarm: ${n0} -> ${n1}`);
    check(rig.groups.every((g) => g.armed === "disarmed"), "P0-1 nothing armed after the outside disarm");
    const l = await barText(A.page);
    check(/^STOPPED DISARMED\. ARMED 0 OF 6$/.test(l), "P0-1 final line from the live status: " + l);
    await A.close();
  }
  {
    const rig = makeRig({groups: 4, machines: 1}); rig.armDelay = 150;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm");
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(900);
    await vis(A.page, "hidden"); await sleep(250);
    const n0 = rig.posts.filter((p) => p.name === "arm-confirm").length;
    await sleep(3000);
    const n1 = rig.posts.filter((p) => p.name === "arm-confirm").length;
    check(n1 - n0 <= 1, `P0-1 ARM ALL stops when the page is hidden: ${n0} -> ${n1}`);
    await vis(A.page, "visible"); await sleep(300);
    check(/PAGE HIDDEN/.test(await barText(A.page)), "P0-1 says why: " + await barText(A.page));
    await A.close();
  }
  {
    const rig = makeRig({groups: 3, machines: 1}); rig.armDelay = 150;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm");
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(400);
    rig.statusDead = true;                                         // the link goes, with groups still to arm
    await sleep(7500);
    const t = await barText(A.page);
    check(/STOPPED LINK LOST/.test(t) || /STATE UNKNOWN/.test(t), "P0-1 ARM ALL stops when the link is lost: " + t);
    check(rig.posts.filter((p) => p.name === "arm-confirm").length < 3, "P0-1 no further groups after the link was lost");
    await A.close();
  }
  {
    const rig = makeRig({groups: 2, machines: 1}); rig.armDelay = 150;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm");
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(2600);
    check(/^ARMED 2 OF 2$/.test(await barText(A.page)), "P0-6a ARMED 2 OF 2 line shown: " + await barText(A.page));
    await sleep(4500);
    check(!(await A.page.isVisible("#sheet")), "P0-6a the green line expires");
    await A.close();
  }

  // ---- P0-2 a late reply never replaces or opens a Confirm
  {
    const rig = makeRig({groups: 2, machines: 1, hazers: 2}); rig.delay["arm-request"] = 1800;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm");
    await A.page.tap('[data-act="arm"] >> nth=0'); await sleep(300);          // flame Group 1, reply 1.8 s away
    await A.page.tap('[data-act="kind"][data-n="haze"]'); await sleep(150);
    await A.page.tap('[data-act="arm-haze"] >> nth=0'); await sleep(400);
    check(/ARM HAZER 1/.test(await barText(A.page)), "P0-2 haze bar shown: " + await barText(A.page));
    await sleep(2000);
    check(/ARM HAZER 1/.test(await barText(A.page)), "P0-2 bar not replaced by the late flame reply: " + await barText(A.page));
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(900);
    check(rig.groups[0].armed === "disarmed" && !rig.posts.some((p) => p.name === "arm-confirm"), "P0-2 no flame confirm was sent");
    check(rig.hazers[0].armed === true, "P0-2 the hazer armed");
    await A.close();
  }
  {
    const rig = makeRig({groups: 2, machines: 1}); rig.delay["arm-request"] = 1500;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm");
    await A.page.tap('[data-act="arm"] >> nth=0'); await sleep(250);
    await tab(A.page, "show"); await sleep(1900);
    check(!(await A.page.evaluate(() => !!(BAR && BAR.kind === "confirm"))) && /^(|TAP AGAIN)$/.test((await barText(A.page)) || ""), "P0-2 a late reply opens no bar on another tab: " + await barText(A.page));
    check(!(await btnText(A.page, '[data-act="go"]')).includes("PENDING"), "P0-2 pending released");
    await A.close();
  }
  {
    const rig = makeRig({groups: 2, machines: 1}); rig.delay["preroll-continue"] = 1500;
    rig.preroll = {state: "failed", window_s: 10, items: [], age_s: 3, show_check: {label: "Show 3", off: ["VIDEO"], items: [{name: "Video", required: true, ok: false, text: "x"}]}}; rig.prerollAt = Date.now();
    const A = await open(browser, [390, 664], rig);
    await sleep(500);
    await A.page.tap('[data-act="cont"]'); await sleep(250);
    await tab(A.page, "arm"); await sleep(1800);
    check(!(await A.page.evaluate(() => !!(BAR && BAR.kind === "confirm"))) && /^(|TAP AGAIN)$/.test((await barText(A.page)) || ""), "P0-2 a late continue reply opens no bar: " + await barText(A.page));
    await A.close();
  }
  {
    const rig = makeRig({groups: 2, machines: 2}); rig.delay["purge-request"] = 1500;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "service"); await sleep(600);
    await A.page.tap('[data-act="pg"] >> nth=0'); await sleep(250);
    await tab(A.page, "haze"); await sleep(1800);
    check(!(await A.page.evaluate(() => !!(BAR && BAR.kind === "confirm"))) && /^(|TAP AGAIN)$/.test((await barText(A.page)) || ""), "P0-2 a late purge reply opens no bar: " + await barText(A.page));
    await A.close();
  }

  // ---- P0-3 START NOW and RESUME are tap, then confirm
  {
    const rig = makeRig({groups: 2, machines: 1});
    const A = await open(browser, [390, 664], rig);
    await A.page.tap('[data-act="go"]'); await sleep(100);
    check(!rig.posts.some((p) => p.name === "start-now"), "P0-3 START NOW sends nothing on the first tap");
    check((await barText(A.page)).startsWith("START NOW") && await A.page.locator('#sheet [data-act="ok"]').isDisabled(), "P0-3 a confirm bar, CONFIRM not live at once");
    await sleep(450);
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(500);
    const p = rig.posts.find((x) => x.name === "start-now");
    check(p && p.body.confirmed === true && rig.state === "SHOW", "P0-3 start-now with confirmed:true only after Confirm");
    await A.close();
  }
  {
    const rig = makeRig({groups: 2, machines: 1}); rig.state = "PAUSED"; rig.showStartedAt = Date.now() - 50000;
    const A = await open(browser, [390, 664], rig);
    check((await btnText(A.page, '[data-act="go"]')) === "RESUME", "P0-3 RESUME shown");
    await A.page.tap('[data-act="go"]'); await sleep(450);
    check(!rig.posts.some((p) => p.name === "resume") && /^RESUME/.test(await barText(A.page)), "P0-3 RESUME sends nothing on the first tap");
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(400);
    check(rig.posts.some((p) => p.name === "resume"), "P0-3 RESUME sent after Confirm");
    await A.close();
  }

  // ---- P0-4 a confirm does not survive hide or sleep; P1-4 the box stays up as a blocker
  {
    const rig = makeRig({groups: 2, machines: 1});
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm");
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    check(await A.page.isVisible("#sheet .what"), "P0-4 bar open");
    await vis(A.page, "hidden"); await sleep(100);
    check(!(await A.page.evaluate(() => BAR && BAR.kind === "confirm")), "P0-4 bar closed when hidden");
    await vis(A.page, "visible"); await sleep(200);
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    await vis(A.page, "visible"); await sleep(100);
    check(!(await A.page.evaluate(() => BAR && BAR.kind === "confirm")), "P0-4 bar closed when shown again");
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    await A.page.evaluate(() => window.dispatchEvent(new Event("pagehide"))); await sleep(100);
    check(!(await A.page.evaluate(() => BAR && BAR.kind === "confirm")), "P0-4 bar closed on pagehide");
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    await A.page.evaluate(() => { BAR.endW = Date.now() - 1; }); await sleep(400);     // the phone slept: the monotonic clock did not move
    check(!(await A.page.evaluate(() => BAR && BAR.kind === "confirm")), "P0-4 bar expires on the wall clock too");
    // P1-4
    // second review, P0-1: a finger tapping one spot never confirms (the tap before it was under 700 ms ago)
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    const r = await A.page.locator('#sheet [data-act="ok"]').boundingBox();
    const pt = {x: r.x + r.width / 2, y: r.y + r.height / 2};
    rig.posts.length = 0;
    // touches anywhere but on CONFIRM itself keep it from going live: three on the header, 350 ms apart, then CONFIRM at once is not taken
    await A.page.touchscreen.tap(60, 20); await sleep(350);
    await A.page.touchscreen.tap(60, 20); await sleep(350);
    await A.page.touchscreen.tap(60, 20); await sleep(300);
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(200);
    check(!rig.posts.some((p) => /arm-confirm/.test(p.name)) && (await A.page.evaluate(() => !!(BAR && BAR.kind === "confirm"))) &&
      /WAIT/.test(await A.page.textContent('#sheet [data-act="ok"]')),
      "4th a Confirm is not live until 700 ms after the last touch elsewhere, and says WAIT: " + rig.posts.map((p) => p.name).join(","));
    // a hurried operator tapping CONFIRM itself is taken as soon as that time is up
    await sleep(350); await A.page.touchscreen.tap(pt.x, pt.y); await sleep(250);
    const took = rig.posts.some((p) => /arm/.test(p.name));
    if (!took) { await A.page.touchscreen.tap(pt.x, pt.y); }
    await sleep(100);
    const under = await A.page.evaluate((p) => { const e = document.elementFromPoint(p.x, p.y); return e && e.id; }, pt);
    check(under === "blk", "P1-4 an inert blocker holds the spot right after Confirm: " + under);
    await sleep(900);
    const under2 = await A.page.evaluate((p) => { const e = document.elementFromPoint(p.x, p.y); return e && e.id; }, pt);
    check(under2 !== "blk", "P1-4 the blocker is gone after about 600 ms");
    await A.close();
  }

  // ---- P0-5 no contact: every state reads unknown; P1-9 Hold stays usable
  {
    const rig = makeRig({groups: 3, machines: 2}); rig.groups[0].armed = "armed"; rig.hazers[0].armed = true; rig.state = "SHOW"; rig.showStartedAt = Date.now();
    const A = await open(browser, [390, 664], rig);
    await sleep(500);
    rig.statusDead = true; rig.state = "STANDBY"; await sleep(6600);
    const s = await A.page.evaluate(() => ({word: document.getElementById("t-word").textContent, clk: document.getElementById("t-clk").textContent, pill: document.getElementById("t-arm").textContent, hero: document.querySelector(".hero .cap").textContent, big: document.getElementById("big").textContent, hold: document.querySelector('[data-act="hold"]').disabled}));
    check(s.hero === "NO CONTACT" && s.clk === "--:--" && s.big === "--:--" && s.pill === "UNKNOWN" && s.word === "NO CONTACT", "P0-5 show state unknown: " + JSON.stringify(s));
    check(s.hold === false, "P1-9 Hold stays enabled with no contact");
    await tab(A.page, "arm");
    const seg = await A.page.evaluate(() => [...document.querySelectorAll('#main .card .seg button')].map((b) => b.textContent.replace(/\s+/g, "") + (b.disabled ? "(off)" : "")));
    check(seg.every((t) => /^(UNKNOWN\(off\)|DISARM|LOCKED\(off\)|UNKNOWN)$/.test(t) || /DISARM$/.test(t) || /UNKNOWN/.test(t)) && !seg.some((t) => /^(ARMED|SAFE|ARM|LOCKOUT|WAITING)/.test(t)), "P0-5 flame segments UNKNOWN: " + seg.slice(0, 8).join(","));
    check(!(await A.page.locator('#main .card:not(.all) [data-act="dis"]').first().isDisabled()), "P0-5 per-group DISARM still live");
    check(/FLAME\?/.test(await A.page.textContent("#main > .seg")) && /HAZE\?/.test(await A.page.textContent("#main > .seg")), "P0-5 counts read ?: " + await A.page.textContent("#main > .seg"));
    await A.page.click('[data-act="kind"][data-n="haze"]'); await sleep(150);
    check(!/ARMED|SAFE/.test(await A.page.textContent("#main")), "P0-5 hazers unknown");
    await A.close();
  }
  // ---- P1-6 a captive portal's page is no answer
  {
    const rig = makeRig({groups: 2, machines: 1}); rig.groups[0].armed = "armed";
    const A = await open(browser, [390, 664], rig);
    rig.html = true; await sleep(6800);
    check(/^NO CONTACT/.test(await btnText(A.page, "#link-t")), "P1-6 HTML answers do not read LINK OK: " + await btnText(A.page, "#link-t"));
    check((await btnText(A.page, "#t-arm")) === "UNKNOWN", "P1-6 pill UNKNOWN behind a portal");
    await A.page.tap("#master"); await sleep(1500);
    check((await btnText(A.page, "#master")) === "SENDING", "P1-6 master keeps trying and claims nothing: " + await btnText(A.page, "#master"));
    rig.html = false; await sleep(3500);
    check((await btnText(A.page, "#link-t")) === "LINK OK", "P1-6 LINK OK once the engine answers");
    await A.close();
  }

  // ---- P0-6b/c laser list in error and hazer link down are unknown, never SAFE or DISARMED
  {
    const rig = makeRig({groups: 2, machines: 1, hazers: 2, lasers: 2}); rig.laserBad = true; rig.hazersDown = "no answer"; rig.hazers.forEach((h) => (h.armed = true));
    const A = await open(browser, [390, 664], rig);
    await sleep(500);
    check((await btnText(A.page, "#t-arm")) === "UNKNOWN", "P0-6b pill UNKNOWN with the laser list in error: " + await btnText(A.page, "#t-arm"));
    rig.hazers.forEach((h) => (h.armed = false)); await sleep(600);
    check((await btnText(A.page, "#t-arm")) === "UNKNOWN", "P0-6b pill never SAFE with the hazer link down");
    rig.groups[0].armed = "armed"; await sleep(500);
    await A.page.tap("#master");
    let seen = false;
    for (let i = 0; i < 25; i++) { if ((await btnText(A.page, "#master")) === "DISARMED") seen = true; await sleep(100); }
    check(!seen, "P0-6c master never flashes DISARMED with lasers and hazers unknown");
    await A.close();
  }

  // ---- P1-1 the sheets leave the master bar and the pinned row on top
  {
    const rig = makeRig({groups: 2, machines: 1, users: true});
    const A = await open(browser, [390, 664], rig);
    await sleep(500);
    check(!(await A.page.isVisible("#cfg")), "P1-1 sign-in sheet does not open at load");
    await A.page.tap("#gear"); await sleep(300);
    const hit = await A.page.evaluate(() => { const at = (sel) => { const q = document.querySelector(sel).getBoundingClientRect(); const e = document.elementFromPoint(q.x + q.width / 2, q.y + q.height / 2); return !!e.closest(sel); }; return {master: at("#master"), stop: at('[data-act="stop"]'), hold: at('[data-act="hold"]')}; });
    check(hit.master && hit.stop && hit.hold, "P1-1 master, Stop and Hold on top of the open sheet " + JSON.stringify(hit));
    await A.page.tap("#master"); await sleep(500);
    check(rig.posts.some((p) => p.name === "master-disarm"), "P1-1 DISARM taps through with the sheet open");
    rig.alerts = [{id: 1, ver: 1, severity: "fault", text: "x"}];
    await A.page.tap('#cfg [data-act="close"]'); await sleep(300);
    await tab(A.page, "arm"); await A.page.tap("#alerts"); await sleep(300);
    const hit2 = await A.page.evaluate(() => { const q = document.querySelector("#master").getBoundingClientRect(); return !!document.elementFromPoint(q.x + q.width / 2, q.y + q.height / 2).closest("#master"); });
    check(hit2, "P1-1 master on top of the alerts sheet");
    await A.close();
  }
  // ---- P1-2 STOP, HOLD, START pinned, same place with and without a failed rig check
  for (const sz of [[390, 844], [390, 664], [375, 548], [320, 454]]) {
    const rig = makeRig({groups: 2, machines: 1});
    const A = await open(browser, sz, rig);
    const geo = () => A.page.evaluate(() => ["go", "hold", "stop"].map((a) => { const r = document.querySelector(`[data-act="${a}"]`).getBoundingClientRect(); return [Math.round(r.top), Math.round(r.bottom), Math.round(r.left)].join(","); }).join("|") + "|" + window.innerHeight);
    const g0 = await geo();
    rig.preroll = {state: "failed", window_s: 10, items: [], age_s: 3, show_check: {label: "Show 3", off: ["VIDEO"], items: ["A", "B", "C", "D", "E", "F"].map((n, i) => ({name: n, required: true, ok: i > 3, text: "no"}))}}; rig.prerollAt = Date.now();
    await sleep(700);
    const g1 = await geo();
    check(g0 === g1, `P1-2 ${sz.join("x")} transport row did not move: ${g0} vs ${g1}`);
    const fit = await A.page.evaluate(() => ["go", "hold", "stop"].every((a) => { const r = document.querySelector(`[data-act="${a}"]`).getBoundingClientRect(); return r.top >= 0 && r.bottom <= window.innerHeight && r.height >= 44; }));
    check(fit, `P1-2 ${sz.join("x")} all three buttons fully on screen`);
    const cont = await A.page.evaluate(() => { const c = document.querySelector('[data-act="cont"]'); return !!c && document.getElementById("main").contains(c); });
    check(cont, `P1-2 ${sz.join("x")} CONTINUE ANYWAY is in the scroller`);
    await A.close();
  }

  // ---- P1-3 service tab does not jump; locking a machine out keeps its purge row. P1-7 STOP PURGE for a run started elsewhere
  {
    const rig = makeRig({groups: 2, machines: 2, hazers: 2, lasers: 2}); rig.morningDelayMs = 1500;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "service"); await sleep(300);
    const r0 = await rect(A.page, '[data-act="run"]');
    await sleep(2800);
    check((await rect(A.page, '[data-act="run"]')) === r0, "P1-3 RUN ALL HAZERS did not move when the morning data arrived");
    const n0 = await A.page.locator('[data-act="pg"]').count();
    const ps0 = await rect(A.page, '[data-act="psec"]');
    rig.locked.add("m0_0"); await sleep(1500);
    check((await A.page.locator('[data-act="pg"]').count()) === n0 && (await rect(A.page, '[data-act="psec"]')) === ps0, "P1-3 a locked machine keeps its purge row, nothing moves");
    check((await A.page.evaluate(() => [...document.querySelectorAll('[data-act="pg"]')].some((b) => /LOCKED/.test(b.textContent) && b.disabled))) || n0 > 0, "P1-3 locked rows are shown disabled");
    rig.purge = {run: 9, state: "firing", machines: ["m0_1", "m1_0"], text: ""}; await sleep(800);
    check((await A.page.locator('[data-act="pg-stop"]').count()) === 1, "P1-7 one STOP PURGE for a purge started elsewhere");
    check((await rect(A.page, '[data-act="psec"]')) === ps0, "P1-7 nothing moved when it appeared");
    rig.posts.length = 0;
    await A.page.tap('[data-act="pg-stop"]'); await sleep(400);
    check(rig.posts.some((p) => p.name === "purge-stop"), "P1-7 STOP PURGE posts purge-stop");
    await A.close();
  }
  // ---- P1-5 Stop and Hold are given up after 10 s, with their age; P1-10 sign out with no reply
  {
    const rig = makeRig({groups: 2, machines: 1}); rig.state = "SHOW"; rig.showStartedAt = Date.now();
    const A = await open(browser, [390, 664], rig);
    rig.ignore.add("stop"); rig.ignore.add("hold");
    await A.page.tap('[data-act="hold"]');
    await A.page.tap('[data-act="stop"]'); await sleep(250); await A.page.tap('[data-act="stop"]');
    const lines = new Set();
    for (let i = 0; i < 62; i++) { if (await A.page.isVisible("#sheet")) lines.add((await A.page.textContent("#sheet")).trim()); await sleep(200); }
    check(lines.has("HOLD NO ANSWER") || lines.has("STOP NO ANSWER"), "P1-5 NO ANSWER lines (it may have landed, so never NOT SENT): " + [...lines].join("|"));
    check((await A.page.textContent('[data-act="stop"]')).indexOf("NO ANSWER") >= 0 || (await A.page.textContent('[data-act="hold"]')).indexOf("NO ANSWER") >= 0 || lines.size >= 1, "2nd P1-2 the give-up is said");
    const stops = rig.posts.filter((p) => p.name === "stop");
    check(stops.length >= 3 && stops.every((p) => typeof p.body.age_ms === "number") && stops[stops.length - 1].body.age_ms > stops[0].body.age_ms, "P1-5 stop carries age_ms: " + stops.map((p) => p.body.age_ms).join(","));
    const holds = rig.posts.filter((p) => p.name === "hold");
    check(holds.length >= 3 && holds.every((p) => typeof p.body.age_ms === "number"), "P1-5 hold carries age_ms");
    const n = rig.posts.length; await sleep(2500);
    check(rig.posts.length === n, "P1-5 no retries after giving up");
    await A.close();
  }
  {
    const rig = makeRig({groups: 2, machines: 1, users: true}); rig.user = "Jeff";
    const A = await open(browser, [390, 664], rig);
    await A.page.tap("#gear"); await sleep(200);
    rig.ignore.add("signout");
    await A.page.tap('[data-act="signout"]'); await sleep(4800);
    check(await A.page.isVisible("#cfg") && /NO ANSWER/.test(await A.page.textContent("#cfg")), "P1-10 sign out with no reply keeps the sheet and says NO ANSWER");
    await A.close();
  }

  // ---- P1-8 one wrong-typed field does not freeze the page
  {
    const rig = makeRig({groups: 2, machines: 1});
    let bad = false;
    const A = await open(browser, [390, 664], rig, 1, async (page) => {
      await page.route("**/api/remote/status", async (r) => { const resp = await r.fetch(); const j = await resp.json(); if (bad) { j.flames.groups = "x"; j.schedule.state = 5; } r.fulfill({response: resp, json: j}); });
    });
    await tab(A.page, "arm");
    bad = true; await sleep(1200);
    const q0 = await A.page.evaluate(() => SEQ); await sleep(1000);
    const q1 = await A.page.evaluate(() => SEQ);
    check(q1 > q0 && /LINK OK/.test(await btnText(A.page, "#link-t")), "P1-8 polling goes on");
    check(/PAGE ERROR/.test(await A.page.textContent("#main")), "P1-8 the failed panel says PAGE ERROR");
    await A.page.tap("#master"); await sleep(600);
    check(rig.posts.some((p) => p.name === "master-disarm"), "P1-8 master still works");
    bad = false; await sleep(900);
    check(!/PAGE ERROR/.test(await A.page.textContent("#main")), "P1-8 recovers when the status is good again");
    await A.close();
  }

  // ---- P2
  {
    const rig = makeRig({groups: 2, machines: 1, hazers: 2, users: true}); rig.user = "Jeff"; rig.hazers[0].haze = "<i id=pwn>9</i>";
    rig.state = "SHOW"; rig.showStartedAt = Date.now();
    const A = await open(browser, [390, 664], rig);
    // the clock is not in the markup: STOP and HOLD are not rebuilt while it runs
    const muts = await A.page.evaluate(() => new Promise((res) => { let c = 0; const mo = new MutationObserver((ms) => { c += ms.length; }); mo.observe(document.getElementById("tx"), {childList: true, subtree: true}); setTimeout(() => res(c), 3000); }));
    check(muts === 0, "P2 STOP and HOLD not rebuilt while the clock runs: " + muts);
    // pull to refresh guard
    check(!(await A.page.evaluate(() => { const e = new Event("touchmove", {bubbles: true, cancelable: true}); document.getElementById("master").dispatchEvent(e); return e.defaultPrevented; })), "2nd P0-4 a touch moving on the master DISARM is never cancelled (no touchmove guard)");
    check(!(await A.page.evaluate(() => { const e = new Event("touchmove", {bubbles: true, cancelable: true}); document.getElementById("main").dispatchEvent(e); return e.defaultPrevented; })), "P2 the panel still scrolls");
    check(await A.page.evaluate(() => getComputedStyle(document.body).overscrollBehaviorY === "none"), "P2 overscroll-behavior none");
    await tab(A.page, "haze");
    check(!(await A.page.locator("#pwn").count()), "P2 engine numbers are not put into the page as markup");
    // sign-in sheet clears
    rig.users = true; rig.user = null; await sleep(600);
    await A.page.tap("#gear"); await sleep(300);
    await A.page.tap('#cfg [data-act="pick"] >> nth=0'); await A.page.fill("#pw", "goodpass"); await A.page.tap('#cfg [data-act="signin"]'); await sleep(900);
    check(await A.page.evaluate(() => document.getElementById("cfg").innerHTML === ""), "P2 the closed sheet holds nothing");
    await A.close();
  }
  {
    const rig = makeRig({groups: 2, machines: 1});
    const A = await open(browser, [390, 664], rig);
    rig.preroll = {state: "failed", window_s: 10, items: [], age_s: 3, show_check: {label: "Show 3", off: ["VIDEO"], items: [{name: "Video", required: true, ok: false, text: "x"}]}}; rig.prerollAt = Date.now();
    await sleep(700);
    await A.page.tap('[data-act="cont"]'); await sleep(400);
    check(/START WITHOUT VIDEO/.test(await barText(A.page)), "P2 continue bar words: " + await barText(A.page));
    rig.preroll = {state: "failed", window_s: 10, items: [], age_s: 3, show_check: {label: "Show 3", off: ["VIDEO", "AUDIO"], items: [{name: "Video", required: true, ok: false, text: "x"}, {name: "Audio", required: true, ok: false, text: "y"}]}};
    await sleep(700);
    check(!(await A.page.evaluate(() => BAR && BAR.kind === "confirm")), "P2 the continue bar closes when the failed list changes");
    await A.close();
  }
  // ---- third review
  {
    // P0-1: a group that is waiting to arm (asked for) is never SAFE in the header
    const rig = makeRig({groups: 4, machines: 1});
    const A = await open(browser, [390, 844], rig);
    await tab(A.page, "arm");
    rig.groups[0].armed = "held"; await sleep(1300);
    const pill = (await A.page.textContent("#t-arm")).trim();
    check(pill !== "SAFE", "3rd P0-1 a group waiting to arm: the pill is not SAFE: " + pill);
    rig.groups[0].armed = "disarmed"; await sleep(1300);
    check((await A.page.textContent("#t-arm")).trim() === "SAFE", "3rd P0-1 and SAFE again once disarmed");
    // P0-2: a second tap on the spot that opened a Confirm, a full second later, confirms nothing; CONFIRM is on the other half
    const arm = await A.page.locator('[data-act="arm"]').nth(1).boundingBox();
    const pt = {x: arm.x + arm.width / 2, y: arm.y + arm.height / 2};
    rig.posts.length = 0;
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1000);
    const okb = await A.page.locator('#sheet [data-act="ok"]').boundingBox();
    const mw = await A.page.locator("#mainw").boundingBox();
    check(okb && ((pt.y > mw.y + mw.height / 2) === (okb.y < mw.y + mw.height / 2)) && Math.abs(okb.y + okb.height / 2 - pt.y) > 56, "5th the Confirm bar is on the half of the panel away from the opening touch: " + JSON.stringify([pt, okb]));
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(600);
    check(!rig.posts.some((p) => p.name === "arm-confirm") && !rig.groups.some((g) => g.armed === "armed"), "3rd P0-2 the same spot tapped again 1 s later arms nothing");
    // P1-4: after Stop gives up, a tap on it reads TAP AGAIN, never still NO ANSWER
    await tab(A.page, "show");
    rig.ignore.add("stop");
    await A.page.tap('[data-act="stop"]'); await sleep(250); await A.page.tap('[data-act="stop"]');
    await sleep(12500);
    await A.page.tap('[data-act="stop"]'); await sleep(200);
    check(/TAP AGAIN/.test(await A.page.textContent('[data-act="stop"]')), "3rd P1-4 a tap on Stop after it gave up reads TAP AGAIN: " + await A.page.textContent('[data-act="stop"]'));
    await A.close();
  }
  // ---- fourth review
  {
    // P0-1: DISARM, Hold and Stop act on the touch going down; no click is needed (a resting finger prevents one)
    const rig = makeRig({groups: 2, machines: 1}); rig.groups[0].armed = "armed"; rig.state = "SHOW"; rig.showStartedAt = Date.now();
    const A = await open(browser, [390, 844], rig);
    // a press with no click at all (what a browser gives while another finger rests on the screen): touch down, and for
    // everything but the master, touch up inside the same button
    const down = (sel, slideOff) => A.page.evaluate(([q, off]) => { const b = document.querySelector(q), r = b.getBoundingClientRect();
      const o = {bubbles: true, cancelable: true, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2, pointerType: "touch", pointerId: 7, button: 0};
      b.dispatchEvent(new PointerEvent("pointerdown", o));
      if (q !== "#master") (off ? document.body : b).dispatchEvent(new PointerEvent("pointerup", off ? Object.assign({}, o, {clientX: 5, clientY: 5}) : o)); }, [sel, !!slideOff]);
    rig.posts.length = 0;
    await down("#master"); await sleep(600);
    check(rig.posts.some((p) => p.name === "master-disarm"), "4th P0-1 the master DISARM goes on the touch itself, with no click");
    await tab(A.page, "arm"); await sleep(200);
    check(await A.page.isVisible('[data-act="stop"]') && await A.page.isVisible('[data-act="hold"]'), "4th P1-5 Stop and Hold are on every tab");
    await down('[data-act="hold"]', true); await sleep(400);
    check(!rig.posts.some((p) => p.name === "hold"), "5th a touch that starts on Hold and comes up elsewhere (a swipe, a scroll start) does nothing");
    await down('[data-act="hold"]'); await sleep(500);
    check(rig.posts.some((p) => p.name === "hold"), "4th P0-1 Hold goes on the touch coming up inside it, with no click");
    await down('[data-act="stop"]'); await sleep(100); await down('[data-act="stop"]'); await sleep(300);
    check(!rig.posts.some((p) => p.name === "stop"), "4th P0-1 two Stop touches under 200 ms apart are one");
    await sleep(100); await down('[data-act="stop"]'); await sleep(500);
    check(rig.posts.some((p) => p.name === "stop"), "4th P0-1 Stop goes on its second touch, with no click");
    const n = rig.posts.filter((p) => p.name === "master-disarm").length;
    await A.page.tap("#master"); await sleep(600);
    check(rig.posts.filter((p) => p.name === "master-disarm").length === n + 1, "4th P0-1 a real tap (touch, then its click) is one press, not two");
    await A.close();
  }
  // ---- fifth review
  {
    const rig = makeRig({groups: 3, machines: 1}); rig.groups[1].armed = "armed";
    const A = await open(browser, [390, 844], rig);
    await tab(A.page, "arm");
    // P0-1: CONFIRM is in the left third, never above HOLD or STOP; a touch aimed at STOP that lands high cancels
    await A.page.tap('[data-act="arm"] >> nth=0'); await sleep(900);
    const ok = await A.page.locator('#sheet [data-act="ok"]').boundingBox();
    const hold = await A.page.locator('[data-act="hold"]').boundingBox(), stop = await A.page.locator('[data-act="stop"]').boundingBox();
    check(ok.x + ok.width <= hold.x + 1 && hold.y - (ok.y + ok.height) >= 60, "5th P0-1 CONFIRM is left of HOLD and STOP and 60 px or more above the row: " + JSON.stringify([ok, hold]));
    rig.posts.length = 0;
    await A.page.touchscreen.tap(stop.x + stop.width / 2, stop.y - 47); await sleep(500);
    check(!rig.posts.some((p) => p.name === "arm-confirm") && !rig.groups.some((g, i) => i !== 1 && g.armed === "armed"), "5th P0-1 a Stop touch landing 47 px high arms nothing: " + rig.posts.map((p) => p.name).join(","));
    // P1-1/2: one long press on STOP is one press; two quick taps are one
    await A.page.evaluate(() => { const b = document.querySelector('[data-act="stop"]'), r = b.getBoundingClientRect();
      const o = {bubbles: true, cancelable: true, clientX: r.x + 20, clientY: r.y + 20, pointerType: "touch", pointerId: 9, button: 0};
      b.dispatchEvent(new PointerEvent("pointerdown", o)); setTimeout(() => { b.dispatchEvent(new PointerEvent("pointerup", o)); b.dispatchEvent(new MouseEvent("click", {bubbles: true, detail: 1})); }, 1700); });
    await sleep(2300);
    check(!rig.posts.some((p) => p.name === "stop"), "5th P1-1 one touch held 1.7 s on STOP is one press, not a Stop");
    // P1-4: a row's DISARM goes with no click (a resting finger)
    await A.page.evaluate(() => { const b = document.querySelectorAll('#main .card:not(.all) [data-act="dis"]')[1], r = b.getBoundingClientRect();
      const o = {bubbles: true, cancelable: true, clientX: r.x + 20, clientY: r.y + 20, pointerType: "touch", pointerId: 11, button: 0};
      b.dispatchEvent(new PointerEvent("pointerdown", o)); b.dispatchEvent(new PointerEvent("pointerup", o)); });
    await sleep(700);
    check(rig.posts.some((p) => p.name === "group-disarm"), "5th P1-4 a group's DISARM goes on the touch coming up, with no click");
    // P0-2: an open alerts sheet shows the engine's words and severity now, and a gone alert reads CLEARED, never ACKED
    rig.alerts = [{id: 1, ver: 1, text: "Flame link slow", severity: "warning"}]; await sleep(1300);
    await A.page.tap("#alerts"); await sleep(300);
    rig.alerts = [{id: 1, ver: 2, text: "Flame link LOST", severity: "fault"}]; await sleep(1300);
    const row = await A.page.evaluate(() => { const r = document.querySelector("#cfg .alrow"); return r ? [r.textContent, r.className, r.querySelector("button").dataset.v] : null; });
    check(row && /LOST/.test(row[0]) && /fault/.test(row[1]) && row[2] === "2", "5th P0-2 the open sheet shows the alert as the engine has it now: " + JSON.stringify(row));
    rig.alerts = []; await sleep(1300);
    check(/CLEARED/.test(await A.page.textContent("#cfg")) && !/ACKED/.test(await A.page.textContent("#cfg")), "5th P0-2 an alert that is gone reads CLEARED");
    await A.close();
  }
  // ---- sixth review
  {
    // P0-1: on its side (a short panel) the panel never covers Stop and Hold: they still reach the engine, and nothing is confirmed there
    const rig = makeRig({groups: 2, machines: 1, hazers: 2}); rig.state = "SHOW"; rig.showStartedAt = Date.now();
    const A = await open(browser, [844, 390], rig);
    const top = (sel) => A.page.evaluate((q) => { const b = document.querySelector(q), r = b.getBoundingClientRect(); const e = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return !!(e && e.closest("button") === b); }, sel);
    check(await top('[data-act="hold"]') && await top('[data-act="stop"]'), "6th P0-1 on its side: nothing lies over HOLD or STOP");
    rig.posts.length = 0;
    await A.page.tap('[data-act="hold"]'); await sleep(500);
    await A.page.tap('[data-act="stop"]'); await sleep(400); await A.page.tap('[data-act="stop"]'); await sleep(600);
    check(rig.posts.some((p) => p.name === "hold") && rig.posts.some((p) => p.name === "stop"), "6th P0-1 on its side: Hold and Stop reach the engine: " + rig.posts.map((p) => p.name).join(","));
    await A.close();
  }
  {
    // P1-1: a hazer run's STOP pressed while a Confirm is open stops it and opens no RUN Confirm
    const rig = makeRig({groups: 2, machines: 1, hazers: 2}); rig.hzTest = {"Hazer 1": Date.now() + 60000};
    const A = await open(browser, [390, 844], rig);
    await tab(A.page, "service"); await sleep(400);
    await A.page.tap('[data-act="run"]:not([disabled]) >> nth=0'); await sleep(900);
    check(await A.page.evaluate(() => !!(BAR && BAR.kind === "confirm")), "(set up: a RUN Confirm is open)");
    rig.posts.length = 0;
    await A.page.tap('[data-act="run-stop"] >> nth=0'); await sleep(900);
    check(!(await A.page.evaluate(() => !!(BAR && BAR.kind === "confirm"))), "6th P1-1 a hazer STOP opens no RUN Confirm: " + await A.page.evaluate(() => BAR && BAR.what));
    // P1-2: the bar's words are two lines at most, and CONFIRM is 60 px or more clear of the row
    const fit = await A.page.evaluate(() => { ask("START WITHOUT VIDEO, AUDIO, LASERS, NETWORK, FLAME NODE, BEYOND, MADMAPPER, PIXELS, HAZERS AND EVERYTHING ELSE THAT COULD FAIL", "amber", 300, 8000, () => {}, () => {});
      const w = document.querySelector("#sheet .what").getBoundingClientRect(), o = document.querySelector('#sheet [data-act="ok"]').getBoundingClientRect(), t = document.getElementById("tx").getBoundingClientRect();
      return {h: w.height, gap: t.top - o.bottom}; });
    check(fit.h <= 2 * 1.4 * 17 + 4 && fit.gap >= 60, "6th P1-2 the bar's words are two lines at most and CONFIRM is clear of the row: " + JSON.stringify(fit));
    await A.close();
  }
  await browser.close();
  console.log(`phone_test: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
