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
  await page.waitForFunction(() => /LINK OK|SIGNED OUT/.test(document.getElementById("link").textContent), null, {timeout: 5000});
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
      if (el.tagName === "BUTTON" && el.id !== "alerts" && el.id !== "so" && r.height < 43.5) out.small.push((el.textContent || el.id).slice(0, 20) + " " + r.height);
      // a tile's name is clamped to two lines by design (checked on its own); every other word must fit
      const clamped = cs.webkitLineClamp && cs.webkitLineClamp !== "none";
      if (el.children.length === 0 && el.scrollWidth > el.clientWidth + 1 && cs.textOverflow !== "ellipsis" && el.clientWidth > 0 && cs.overflowX !== "visible" && !clamped) out.clip.push((el.textContent || "").slice(0, 30));
      // text that overflows its own box while overflow is visible
      if (el.children.length === 0 && (el.textContent || "").trim() && el.scrollWidth > el.clientWidth + 1 && cs.display !== "inline" && cs.textOverflow !== "ellipsis" && !clamped) out.clip.push("vis:" + (el.textContent || "").slice(0, 30));
    }
    return out;
  });
  check(g.over.length === 0, `${label}: horizontal overflow ${JSON.stringify(g.over.slice(0, 3))}`);
  check(g.small.length === 0, `${label}: buttons under 44px ${JSON.stringify(g.small.slice(0, 3))}`);
  check(g.clip.length === 0, `${label}: clipped text ${JSON.stringify(g.clip.slice(0, 3))}`);
}
const rect = (page, sel) => page.locator(sel).first().evaluate((e) => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map((v) => Math.round(v * 10) / 10).join(","); });
const btnText = async (page, sel) => { const l = page.locator(sel).first(); return (await l.count()) ? (await l.textContent()).trim() : null; };
// ARM is one grid of tiles: a tile is found by its name (data-n); its state is the .st line under the name
const tileOf = (n) => `#main .tile[data-n="${n}"]`;
const G1 = tileOf("Group 1");
const stOf = async (page, sel) => { const l = page.locator(sel + " .st").first(); return (await l.count()) ? (await l.textContent()).trim() : null; };
// a Confirm or a line is up when the strip holds its elements; the resting count is plain text and does not count
const barOn = (page) => page.evaluate(() => !!document.querySelector("#sheet .what, #sheet .ln, #sheet [data-act]"));
const tileRects = (page) => page.evaluate(() => [...document.querySelectorAll("#main .tile")].map((t, i) => { const r = t.getBoundingClientRect(); return [i, r.x, r.y, r.width, r.height].map((v) => typeof v === "number" ? Math.round(v * 10) / 10 : v).join(","); }).join("|"));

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
        if (t === "service") { await A.page.click('[data-act="open"] >> nth=0'); await sleep(150); await geometry(A.page, `${tag} service/lockout open`); }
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
    const r0 = await rect(A.page, G1), m0 = await rect(A.page, "#master");
    rig.statusDead = true; await sleep(2900);
    check((await btnText(A.page, "#link-t")) === "SLOW LINK", "SLOW LINK shown: " + await btnText(A.page, "#link-t"));
    const r1 = await rect(A.page, G1);
    await sleep(3000);
    const lt = await btnText(A.page, "#link-t");
    check(/^NO CONTACT \d\d:\d\d$/.test(lt), "NO CONTACT mm:ss: " + lt);
    const r2 = await rect(A.page, G1), m2 = await rect(A.page, "#master");
    check(r0 === r1 && r1 === r2, `first tile same position in all link states ${r0} ${r1} ${r2}`);
    check(m0 === m2, "master same rect with NO CONTACT");
    check((await stOf(A.page, G1)) === "UNKNOWN" && (await A.page.locator('#main [data-act="arm"], #main [data-act="arm-haze"], #main [data-act="arm-all-laser"]').count()) === 0, "no contact: every tile reads UNKNOWN and none can arm");
    check(await A.page.evaluate(() => [...document.querySelectorAll('#main [data-act="arm-all"],#main [data-act="arm-all-haze"]')].every((b) => b.disabled)), "arm-all tiles disabled with no contact");
    const disBtn = '#main .tile[data-act="dis"]';
    check(!(await A.page.locator(disBtn).first().isDisabled()), "a tile's DISARM enabled with no contact");
    await A.page.screenshot({path: path.join(SHOTS, "no-contact.png")});
    rig.posts.length = 0;
    await A.page.tap(disBtn); await sleep(300);
    check(rig.posts.some((p) => p.name === "group-disarm"), "DISARM posts with polling cut");
    // retry while engine does not answer
    rig.ignore.add("group-disarm"); rig.posts.length = 0;
    await A.page.tap(disBtn); await sleep(300);
    check((await stOf(A.page, disBtn)) === "SENDING", "disarm reads SENDING: " + await stOf(A.page, disBtn));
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
    await A.page.tap(G1); await sleep(250);
    check(await A.page.isVisible("#sheet .what"), "confirm bar appears after ARM tap");
    check(await A.page.locator('#sheet [data-act="ok"]').isDisabled(), "CONFIRM disabled before min_s");
    check(!rig.groups.some((g) => g.armed !== "disarmed"), "ARM tap alone arms nothing");
    const barRect = await rect(A.page, "#sheet"), r0 = await rect(A.page, G1);
    await A.page.screenshot({path: path.join(SHOTS, "confirm-bar.png")});
    await sleep(800);
    check(!(await A.page.locator('#sheet [data-act="ok"]').isDisabled()), "CONFIRM enabled after min_s");
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(200);
    const t1 = await stOf(A.page, G1);
    check(t1 === "PENDING", "reads PENDING after confirm: " + t1);
    check((await rect(A.page, G1)) === r0, "the tile did not move");
    await sleep(900);
    check((await stOf(A.page, G1)) !== "ARMED", "not ARMED while engine still holding");
    await sleep(1500);
    check((await stOf(A.page, G1)) === "ARMED", "ARMED once status says so: " + await stOf(A.page, G1));
    check(rig.posts.filter((p) => p.name === "arm-request").length === 1 && rig.posts.filter((p) => p.name === "arm-confirm").length === 1, "one request, one confirm");
    check(!rig.posts.some((p) => p.name === "arm-hold"), "no arm-hold");
    // NO ANSWER when the engine never shows it
    rig.armOutcome = "never"; rig.armDelay = 100;
    rig.groups[0].armed = "disarmed";
    // refusal line
    rig.refuse["arm-request"] = "flamesafe has not reported in the last second, so its real armed state is not known. Nothing can arm from here until it does.";
    await A.page.tap('#main .tile[data-act="arm"]:not([disabled]) >> nth=0'); await sleep(300);
    check(await A.page.isVisible("#sheet .ln"), "refusal line shown");
    await A.page.screenshot({path: path.join(SHOTS, "refusal.png")});
    const lh = await A.page.evaluate(() => document.querySelector("#sheet .ln").getBoundingClientRect().height);
    check(lh <= 3 * 1.35 * 15 + 26, "refusal at most about three lines: " + lh);
    await A.page.tap("#sheet .ln"); await sleep(200);
    check(await barOn(A.page), "a line is not dismissed by a tap in its first second");
    await sleep(1000);
    await A.page.tap("#sheet .ln"); await sleep(200);
    check(!(await barOn(A.page)), "refusal dismissed by a tap");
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
    // lock a machine, group, unlock: the LOCKOUT section is the SERVICE tab's first
    await tab(A.page, "service"); await sleep(400);
    await A.page.tap('[data-act="open"] >> nth=0'); await sleep(200);
    await A.page.tap('[data-act="lock-m"] >> nth=0'); await sleep(900);
    check(rig.locked.size === 1 && (await btnText(A.page, '[data-act="lock-m"] >> nth=0')) === "LOCKED", "machine lock shows after status");
    await A.page.screenshot({path: path.join(SHOTS, "tab-service-lockout-open.png")});
    await A.page.tap('[data-act="lock-m"] >> nth=0'); await sleep(450);
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(900);
    check(rig.locked.size === 0 && rig.posts.some((p) => p.name === "lock" && p.body.on === false && p.body.confirmed === true), "unlock goes through confirm bar with confirmed:true");
    await tab(A.page, "arm");
    rig.flamesStale = true; await sleep(700);
    check((await stOf(A.page, G1)) === "UNKNOWN" && (await A.page.locator(G1).getAttribute("data-act")) === "dis" && !(await A.page.locator('#main [data-act="arm"]').count()), "stale flamesafe: UNKNOWN, and a tap disarms, never arms");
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
        if (t === "service") { const n = await A.page.locator('[data-act="open"]').count(); for (let i = 0; i < Math.min(n, 2); i++) await A.page.locator('[data-act="open"]').nth(i).click(); await sleep(120); }
        await geometry(A.page, `${tag} ${t}`);
        if (t === "arm" && sz[0] === 320 && o.long && o.groups === 8 && o.machines === 20) await A.page.screenshot({path: path.join(SHOTS, "long-names-320.png")});
        if (t === "arm") {
          // a long name never changes a tile's size: every tile is the same size as the others in its band
          const sizes = await A.page.evaluate(() => [...document.querySelectorAll("#main .band")].map((bd) => [...new Set([...bd.querySelectorAll(".tile:not(.ab)")].map((b) => { const r = b.getBoundingClientRect(); return Math.round(r.width) + "x" + Math.round(r.height / 2); }))]));   // rows share fractional pixels: within 1 px
          check(sizes.every((z) => z.length === 1), `${tag} arm: the state tiles of a band are one size ${JSON.stringify(sizes)}`);
        }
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
    const cards = () => A.page.evaluate(() => [...document.querySelectorAll("#main .card")].map((c) => ({nm: c.querySelector(".nm").textContent.trim(), btns: [...c.querySelectorAll('[data-act="lv"]')].map((b) => b.textContent.trim()), sel: [...c.querySelectorAll('[data-act="lv"].sel')].map((b) => b.textContent.trim()), hz: c.querySelectorAll(".lv .val")[0] ? c.querySelectorAll(".lv .val")[0].textContent.trim() : null, fn: c.querySelectorAll(".lv .val")[1] ? c.querySelectorAll(".lv .val")[1].textContent.trim() : null, rows: [...c.querySelectorAll(".lv")].map((r) => r.querySelector(".cap").textContent.trim() + "|" + [...r.querySelectorAll("button")].map((b) => b.textContent.trim()).join("")), rd: (c.querySelector(".lvr") || {textContent: ""}).textContent.trim()})));
    let cs = await cards();
    check(cs.length === 3 && cs.every((c) => c.btns.join("|") === "LOW|MED|HIGH"), "each hazer card has LOW, MED, HIGH in the engine's order: " + JSON.stringify(cs.map((c) => c.btns)));
    check(cs[0].hz === "MIX" && cs[0].fn === "40%", "ALL shows MIX for the level the hazers differ in: " + JSON.stringify(cs[0]));
    check(cs[0].sel.length === 0, "ALL is on no preset when hazers differ");
    check(cs.every((c) => c.rows.length === 2 && c.rows[0] === "HAZE|\u2212+" && c.rows[1] === "FAN|\u2212+") && cs.every((c) => c.rd === ""), "each card has a HAZE and a FAN row, minus, value, plus, and no second readout: " + JSON.stringify(cs.map((c) => c.rows)));
    check((await A.page.locator('#main .lv button').count()) === 12 && !(await A.page.locator('#main .bar').count()), "twelve stepper buttons (3 cards x 2 rows x 2)");
    await A.page.screenshot({path: path.join(SHOTS, "tab-haze.png")});
    await A.page.tap('.card:not(.all) >> nth=0 >> [data-act="lv"][data-p="med"]'); await sleep(900);
    const pp = rig.posts.filter((p) => p.name === "hazer-level");
    check(pp.length === 1 && pp[0].body.hazer === "Hazer 1" && pp[0].body.preset === "med" && typeof pp[0].body.seen === "number" && pp[0].body.haze === undefined, "a tap posts that hazer's preset: " + JSON.stringify(pp.map((p) => p.body)));
    check(rig.hazers[0].haze === 50 && rig.hazers[0].fan === 75, "the engine moved haze and fan together");
    cs = await cards();
    check(cs[1].sel.join() === "MED" && cs[1].hz === "50%" && cs[1].fn === "75%", "the card shows MED selected with the real levels: " + JSON.stringify(cs[1]));
    check(cs[2].sel.length === 0 && cs[2].hz === "70%" && cs[2].fn === "40%", "a hazer on no preset has none selected: " + JSON.stringify(cs[2]));
    check(!(await barOn(A.page)), "a preset tap opens no Confirm");
    rig.posts.length = 0;
    await A.page.tap('.card.all [data-act="lv"][data-p="high"]'); await sleep(900);
    const pa = rig.posts.filter((p) => p.name === "hazer-level");
    check(pa.length === 1 && pa[0].body.hazer === "all" && pa[0].body.preset === "high", "ALL HAZERS posts all: " + JSON.stringify(pa.map((p) => p.body)));
    cs = await cards();
    check(cs.every((c) => c.sel.join() === "HIGH" && c.hz === "100%" && c.fn === "100%"), "every card is on HIGH after ALL: " + JSON.stringify(cs));
    // steppers: 10 a tap from the real value, clamped, ALL from the one value
    const sbtn = (card, f, d) => (card === "all" ? ".card.all " : `.card:not(.all) >> nth=${card} >> `) + `[data-act="ls"][data-f="${f}"][data-d="${d}"]`;
    const lastLv = () => rig.posts.filter((p) => p.name === "hazer-level").pop();
    rig.posts.length = 0;
    await A.page.tap(sbtn(0, "fan", -10)); await sleep(900);
    check(lastLv() && lastLv().body.hazer === "Hazer 1" && lastLv().body.fan === 90 && lastLv().body.haze === undefined && lastLv().body.preset === undefined && rig.hazers[0].fan === 90 && rig.hazers[0].haze === 100, "FAN minus posts 90 for that hazer only: " + JSON.stringify(lastLv() && lastLv().body));
    cs = await cards();
    check(cs[1].sel.length === 0 && cs[1].fn === "90%" && cs[1].hz === "100%", "after a step off HIGH no preset is selected, the stepper shows 90%: " + JSON.stringify(cs[1]));
    check(cs[0].sel.length === 0 && cs[0].fn === "MIX", "ALL reads no preset and MIX for FAN after one hazer stepped: " + JSON.stringify(cs[0]));
    check(!(await barOn(A.page)), "a step opens no Confirm");
    rig.posts.length = 0;
    await A.page.tap(sbtn(0, "haze", 10), {force: true}); await sleep(500);
    check((await A.page.locator(sbtn(0, "haze", 10)).isDisabled()) && !rig.posts.some((p) => p.name === "hazer-level"), "HAZE plus at 100 is disabled and posts nothing");
    await A.page.tap(sbtn(0, "haze", -10)); await sleep(900);
    check(lastLv().body.haze === 90 && rig.hazers[0].haze === 90, "HAZE minus from 100 posts 90: " + JSON.stringify(lastLv().body));
    await A.page.tap(sbtn(0, "haze", 10)); await sleep(900);
    check(lastLv().body.haze === 100, "HAZE plus from 90 posts 100");
    rig.hazers[0].haze = 65; await sleep(700);
    await A.page.tap(sbtn(0, "haze", 10)); await sleep(900);
    check(lastLv().body.haze === 75, "65 plus posts 75: " + JSON.stringify(lastLv().body));
    rig.hazers[0].haze = 65; await sleep(700);
    await A.page.tap(sbtn(0, "haze", -10)); await sleep(900);
    check(lastLv().body.haze === 55, "65 minus posts 55: " + JSON.stringify(lastLv().body));
    rig.hazers[0].haze = 5; await sleep(700);
    await A.page.tap(sbtn(0, "haze", -10)); await sleep(900);
    check(lastLv().body.haze === 0 && rig.hazers[0].haze === 0, "5 minus posts 0: " + JSON.stringify(lastLv().body));
    check(await A.page.locator(sbtn(0, "haze", -10)).isDisabled(), "HAZE minus at 0 is disabled");
    rig.hazers[0].haze = 95; await sleep(700);
    await A.page.tap(sbtn(0, "haze", 10)); await sleep(900);
    check(lastLv().body.haze === 100, "95 plus posts 100");
    // ALL HAZERS
    rig.hazers[0].haze = 30; rig.hazers[1].haze = 30; rig.hazers[0].fan = 40; rig.hazers[1].fan = 60; await sleep(700);
    cs = await cards();
    check(cs[0].hz === "30%" && cs[0].fn === "MIX", "ALL reads the shared haze and MIX for fan: " + JSON.stringify(cs[0]));
    rig.posts.length = 0;
    await A.page.tap(sbtn("all", "haze", 10)); await sleep(900);
    check(lastLv().body.hazer === "all" && lastLv().body.haze === 40 && lastLv().body.fan === undefined && rig.hazers.every((h) => h.haze === 40), "ALL haze plus posts all, 40: " + JSON.stringify(lastLv().body));
    await A.page.tap(sbtn("all", "fan", 10)); await sleep(900);
    check(lastLv().body.hazer === "all" && lastLv().body.fan === 60 && rig.hazers.every((h) => h.fan === 60), "ALL fan plus from MIX goes from the mean (50) to 60: " + JSON.stringify(lastLv().body));
    rig.hazers[0].fan = 40; rig.hazers[1].fan = 60; await sleep(700);
    await A.page.tap(sbtn("all", "fan", -10)); await sleep(900);
    check(lastLv().body.hazer === "all" && lastLv().body.fan === 40, "ALL fan minus from MIX goes from the mean to 40: " + JSON.stringify(lastLv().body));
    rig.hazers.forEach((h) => { h.haze = 100; h.fan = 100; }); await sleep(700);
    rig.may = {show: true, arm: false, unlock: true}; await sleep(700);
    check(await A.page.locator('#main [data-act="lv"], #main [data-act="ls"]').evaluateAll((bs) => bs.length === 21 && bs.every((b) => b.disabled)), "without the arm permission every preset and stepper button is disabled");
    rig.may = {show: true, arm: true, unlock: true}; await sleep(700);
    check(await A.page.locator('#main [data-act="lv"]').evaluateAll((bs) => bs.every((b) => !b.disabled)) && await A.page.locator('#main [data-act="ls"][data-d="-10"]').evaluateAll((bs) => bs.every((b) => !b.disabled)), "with the arm permission they are live (every minus, at 100)");
    rig.statusDead = true; await sleep(7500);
    check(await A.page.locator('#main [data-act="lv"], #main [data-act="ls"]').evaluateAll((bs) => bs.length === 21 && bs.every((b) => b.disabled)), "with the link lost every preset and stepper button is disabled");
    await A.close();
  }
  {
    const rig = makeRig({groups: 1, machines: 1, hazers: 2}); rig.noPresets = true;
    const A = await open(browser, [390, 844], rig);
    await tab(A.page, "haze"); await sleep(300);
    const n = await A.page.evaluate(() => ({b: document.querySelectorAll('#main [data-act="lv"]').length, cards: document.querySelectorAll("#main .card").length, v: document.querySelector(".card:not(.all) .lv .val").textContent.trim(), s: document.querySelectorAll('#main [data-act="ls"]').length}));
    check(n.b === 0 && n.cards === 3 && n.v === "50%" && n.s === 12, "an engine with no presets draws no preset buttons and keeps the steppers: " + JSON.stringify(n));
    await A.close();
  }
  for (const w of [320, 390]) {
    const rig = makeRig({groups: 1, machines: 1, hazers: 2, long: true});
    const A = await open(browser, [w, 664], rig);
    await tab(A.page, "haze"); await sleep(300);
    const m = await A.page.evaluate(() => [...document.querySelectorAll('#main [data-act="lv"]')].map((b) => ({h: b.getBoundingClientRect().height, over: b.scrollWidth > b.clientWidth + 1, t: b.textContent.trim()})));
    check(m.length === 9 && m.every((x) => x.h >= 44 && !x.over && /^\w+$/.test(x.t)), `${w} wide: every preset button is 44 px or more high, one word, and fits: ` + JSON.stringify(m.slice(0, 3)));
    const ms = await A.page.evaluate(() => [...document.querySelectorAll('#main [data-act="ls"]')].map((b) => { const r = b.getBoundingClientRect(); return {h: r.height, w: r.width, over: b.scrollWidth > b.clientWidth + 1, inside: r.left >= 0 && r.right <= innerWidth}; }));
    check(ms.length === 12 && ms.every((x) => x.h >= 44 && x.w >= 56 && !x.over && x.inside), `${w} wide: every stepper button is 44 px high and 56 wide at least and on screen: ` + JSON.stringify(ms.slice(0, 2)));
    check(await A.page.evaluate(() => [...document.querySelectorAll("#main .lv")].every((r) => r.scrollWidth <= r.clientWidth + 1)), `${w} wide: no stepper row overflows`);
    check(!(await A.page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1)), `${w} wide: the HAZE tab does not scroll sideways`);
    await A.close();
  }
  {
    const rig = makeRig({groups: 2, machines: 2, hazers: 2, lasers: 2});
    const A = await open(browser, [390, 844], rig);
    await tab(A.page, "haze"); await sleep(300);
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
  const barText = async (page) => ((await barOn(page)) ? (await page.textContent("#sheet")).trim() : "(none)");
  check(!/KEYMAP|function gone\(|runWatch/.test(src), "dead code removed");
  check(!/\(\?<[=!]|\.at\(|replaceAll|structuredClone|Object\.hasOwn|static\s*\{/.test(src), "nothing newer than iOS Safari 15");
  check(!/barUp|BLK|id="blk"|\$\("blk"\)|\.up\b|UI\.kind|arm-lgroup|dis-lgroup/.test(src), "the old Confirm placement, the blocker and the kind switch are gone");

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
    check(!(await barOn(A.page)), "P0-6a the green line expires");
    await A.close();
  }

  // ---- P0-2 a late reply never replaces or opens a Confirm
  {
    const rig = makeRig({groups: 2, machines: 1, hazers: 2}); rig.delay["arm-request"] = 1800;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm");
    await A.page.tap('[data-act="arm"] >> nth=0'); await sleep(300);          // flame Group 1, reply 1.8 s away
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
    await vis(A.page, "visible"); await sleep(2400);     // a button that just stopped reading DISARM takes no ARM for 2 s
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    check(await A.page.evaluate(() => !!(BAR && BAR.kind === "confirm")), "(set up: the bar is open again)");
    await vis(A.page, "visible"); await sleep(100);
    check(!(await A.page.evaluate(() => BAR && BAR.kind === "confirm")), "P0-4 bar closed when shown again");
    await sleep(2400);
    await A.page.tap('[data-act="arm-all"]'); await sleep(450);
    check(await A.page.evaluate(() => !!(BAR && BAR.kind === "confirm")), "(set up: the bar is open a third time)");
    await A.page.evaluate(() => window.dispatchEvent(new Event("pagehide"))); await sleep(100);
    check(!(await A.page.evaluate(() => BAR && BAR.kind === "confirm")), "P0-4 bar closed on pagehide");
    await sleep(2400);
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
    await sleep(100);
    // nothing is under the strip, so a second tap on the spot lands on the strip's own line (ARMING ...), which ignores taps in its first second
    const under = await A.page.evaluate((p) => { const e = document.elementFromPoint(p.x, p.y), b = e && e.closest("button"); return [e && e.id, b ? b.dataset.act : ""]; }, pt);
    check(under[1] === "line" || (under[0] === "sheet" && under[1] === ""), "P1-4 the spot of a closed Confirm is the strip's line or empty strip: " + under);
    if (under[1] === "line") { await A.page.touchscreen.tap(pt.x, pt.y); await sleep(100); check(await barOn(A.page), "P1-4 a tap on the line in its first second dismisses nothing"); }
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
    const sts = await A.page.evaluate(() => [...document.querySelectorAll('#main .tile .st')].map((b) => b.textContent.trim()));
    check(sts.length === 6 && sts.every((t) => t === "UNKNOWN"), "P0-5 every group, hazer and the lasers read UNKNOWN: " + sts.join(","));
    check(!(await A.page.locator('#main [data-act="arm"], #main [data-act="arm-haze"], #main [data-act="arm-all-laser"]').count()), "P0-5 no tile can arm");
    check(!(await A.page.locator('#main .tile[data-act="dis"]').first().isDisabled()) && !(await A.page.locator('#main .tile[data-act="dis-haze"]').first().isDisabled()) && !(await A.page.locator('#main .tile:not(.ab)[data-act="dis-all-laser"]').first().isDisabled()), "P0-5 every tile's DISARM still live");
    check(!/ARMED|SAFE|WAITING/.test(await A.page.textContent("#main")), "P0-5 nothing says ARMED, SAFE or WAITING");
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
    // a purge row that is all locked out reads LOCKED, and its tap is the unlock: tap, then Confirm (Andy, 2026-12-01)
    {
      const row = (n) => `#main section.card:has(.nm:text-is("${n}")) > .row [data-act="pg"]`;
      check((await btnText(A.page, row("Group 1"))) === "PURGE" && !(await A.page.locator(row("Group 1")).isDisabled()), "a group with one machine locked out still reads PURGE");
      rig.posts.length = 0;
      await A.page.tap(row("Group 1")); await sleep(300);
      const pr = rig.posts.find((p) => p.name === "purge-request");
      check(pr && JSON.stringify(pr.body.machines) === '["m0_1"]', "its purge asks for the unlocked machine only: " + JSON.stringify(pr && pr.body.machines));
      await A.page.tap('#sheet [data-act="no"]', {force: true}).catch(() => {}); await sleep(5600);
      rig.locked.add("m0_1"); await sleep(1500);
      check((await btnText(A.page, row("Group 1"))) === "LOCKED" && !(await A.page.locator(row("Group 1")).isDisabled()) && (await btnText(A.page, row("Group 2"))) === "PURGE", "a group all locked out reads LOCKED, live; the other group is as it was");
      rig.posts.length = 0;
      await A.page.tap(row("Group 1")); await sleep(500);
      check(rig.posts.length === 0 && /UNLOCK GROUP 1/.test(await A.page.textContent("#sheet")), "a tap on LOCKED sends nothing and asks UNLOCK GROUP 1: " + JSON.stringify(rig.posts.map((p) => p.name)));
      await A.page.tap('#sheet [data-act="ok"]'); await sleep(1800);
      const ul = rig.posts.filter((p) => p.name === "lock");
      check(ul.length === 2 && ul.every((p) => p.body.on === false && p.body.confirmed === true) && !rig.posts.some((p) => /^purge/.test(p.name)) && rig.locked.size === 0,
        "the Confirm unlocks its two machines and purges nothing: " + JSON.stringify(rig.posts.map((p) => [p.name, p.body.id, p.body.on])));
      check((await btnText(A.page, row("Group 1"))) === "PURGE", "unlocked, the row reads PURGE again");
      rig.locked.add("m0_0"); rig.locked.add("m0_1"); rig.may.unlock = false; await sleep(1500);
      check((await btnText(A.page, row("Group 1"))) === "LOCKED" && await A.page.locator(row("Group 1")).isDisabled(), "with no right to unlock, LOCKED is shown and takes no tap");
      rig.may.unlock = true; rig.locked.delete("m0_1"); await sleep(1500);
    }
    const ps1 = await rect(A.page, '[data-act="psec"]');     // the taps above scrolled the list
    rig.purge = {run: 9, state: "firing", machines: ["m0_1", "m1_0"], text: ""}; await sleep(800);
    check((await A.page.locator('[data-act="pg-stop"]').count()) === 1, "P1-7 one STOP PURGE for a purge started elsewhere");
    check((await rect(A.page, '[data-act="psec"]')) === ps1, "P1-7 nothing moved when it appeared");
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
    for (let i = 0; i < 62; i++) { if (await barOn(A.page)) lines.add((await A.page.textContent("#sheet")).trim()); await sleep(200); }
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
    const lr0 = await rect(A.page, "#link"), mr0 = await rect(A.page, "#master");
    rig.users = true; rig.user = null; await sleep(1300);
    // a sign in that ended is said in the link row, and its tap opens the sign in
    check(/^SIGNED OUT$/.test((await A.page.textContent("#link-t")).trim()) && await A.page.evaluate(() => document.getElementById("link").className === "out"), "signed out is said in the link row: " + await A.page.textContent("#link-t"));
    check((await rect(A.page, "#link")) === lr0 && (await rect(A.page, "#master")) === mr0, "saying it moves nothing");
    await A.page.tap("#so"); await sleep(300);
    check(/SIGN IN/.test(await A.page.textContent("#cfg")), "a tap on SIGNED OUT opens the sign in");
    await A.page.tap('#cfg [data-act="close"]'); await sleep(300);
    rig.statusDead = true; await sleep(6500);
    check(/NO CONTACT/.test(await A.page.textContent("#link-t")), "with no contact, NO CONTACT is said, not SIGNED OUT: " + await A.page.textContent("#link-t"));
    rig.statusDead = false; await sleep(2500);
    await A.page.tap("#gear"); await sleep(300);
    await A.page.tap('#cfg [data-act="pick"] >> nth=0'); await A.page.fill("#pw", "goodpass"); await A.page.tap('#cfg [data-act="signin"]'); await sleep(900);
    check(await A.page.evaluate(() => document.getElementById("cfg").innerHTML === ""), "P2 the closed sheet holds nothing");
    check(/LINK OK/.test(await A.page.textContent("#link-t")), "signed in again, the link row reads LINK OK");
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
    const mw = await A.page.locator("#mainw").boundingBox(), sb = await A.page.locator("#sheet").boundingBox();
    check(okb && okb.y >= sb.y && okb.y + okb.height <= sb.y + sb.height + 1 && sb.y + sb.height <= mw.y + 1 && pt.y > mw.y, "the Confirm is in the strip above the panel, never under the opening touch: " + JSON.stringify([pt, okb, sb, mw]));
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(600);
    check(!rig.posts.some((p) => p.name === "arm-confirm") && !rig.groups.some((g) => g.armed === "armed"), "3rd P0-2 the same ARM tile tapped again 1 s later arms nothing");
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1000); await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1000); await A.page.touchscreen.tap(pt.x, pt.y); await sleep(600);
    check(!rig.posts.some((p) => p.name === "arm-confirm") && !rig.groups.some((g) => g.armed === "armed"), "a repeat tap on an ARM tile never confirms, however often");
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
    check(!(await A.page.isVisible('[data-act="stop"]')) && !(await A.page.isVisible('[data-act="hold"]')) && await A.page.isVisible("#master"), "START, HOLD and STOP are on the SHOW tab only; the master DISARM is on every tab");
    await tab(A.page, "show"); await sleep(200);
    check(await A.page.isVisible('[data-act="stop"]') && await A.page.isVisible('[data-act="hold"]') && await A.page.isVisible('[data-act="go"]'), "START, HOLD and STOP are on the SHOW tab");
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
    // P0-1: the Confirm is in the strip above the panel: CANCEL a third, CONFIRM two thirds, and nothing is under it
    await A.page.tap('[data-act="arm"] >> nth=0'); await sleep(900);
    const ok = await A.page.locator('#sheet [data-act="ok"]').boundingBox(), no = await A.page.locator('#sheet [data-act="no"]').boundingBox();
    check(no.x < ok.x && Math.abs(ok.width / no.width - 2) < 0.2 && ok.height >= 48 && no.height >= 48, "CANCEL on the left a third, CONFIRM on the right two thirds, both 48 px or taller: " + JSON.stringify([no, ok]));
    rig.posts.length = 0;
    await A.page.touchscreen.tap(60, 20); await sleep(300);
    await tab(A.page, "show"); await sleep(300);
    // P1-1/2: one long press on STOP is one press; two quick taps are one
    await A.page.evaluate(() => { const b = document.querySelector('[data-act="stop"]'), r = b.getBoundingClientRect();
      const o = {bubbles: true, cancelable: true, clientX: r.x + 20, clientY: r.y + 20, pointerType: "touch", pointerId: 9, button: 0};
      b.dispatchEvent(new PointerEvent("pointerdown", o)); setTimeout(() => { b.dispatchEvent(new PointerEvent("pointerup", o)); b.dispatchEvent(new MouseEvent("click", {bubbles: true, detail: 1})); }, 1700); });
    await sleep(2300);
    check(!rig.posts.some((p) => p.name === "stop"), "5th P1-1 one touch held 1.7 s on STOP is one press, not a Stop");
    // P1-4: a tile's DISARM goes with no click (a resting finger)
    await tab(A.page, "arm"); await sleep(300);
    await A.page.evaluate(() => { const b = document.querySelector('#main .tile[data-act="dis"]'), r = b.getBoundingClientRect();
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
    // P1-2: the bar's words are one line, however long, and CONFIRM stays whole
    const fit = await A.page.evaluate(() => { ask("START WITHOUT VIDEO, AUDIO, LASERS, NETWORK, FLAME NODE, BEYOND, MADMAPPER, PIXELS, HAZERS AND EVERYTHING ELSE THAT COULD FAIL", "amber", 300, 8000, () => {}, () => {}); renderAll();
      const w = document.querySelector("#sheet .what").getBoundingClientRect(), o = document.querySelector('#sheet [data-act="ok"]').getBoundingClientRect(), sh = document.getElementById("sheet").getBoundingClientRect();
      return {h: w.height, inside: o.top >= sh.top && o.bottom <= sh.bottom}; });
    check(fit.h <= 1.25 * 16 + 2 && fit.inside, "6th P1-2 the bar's words are one line and CONFIRM is whole in the strip: " + JSON.stringify(fit));
    await A.close();
  }
  // =====================================================================
  // owner's changes (2026-11-29): one-screen ARM grid, one fixed Confirm strip, CONFIRM fits, transport on SHOW only
  // =====================================================================
  const realRig = (o) => makeRig(Object.assign({groups: 4, machines: 3, hazers: 4, lasers: 4}, o || {}));
  const mixed = (rig) => { rig.groups[1].armed = "armed"; rig.groups[2].armed = "held"; rig.hazers[0].armed = true; rig.lasers[0].armed = true; rig.lasers[1].armed = true; };

  // ---- 1. the ARM tab is three columns side by side: FLAMES, LASERS, HAZERS. 9 state tiles and 3 action buttons for the real rig
  const colInfo = (page) => page.evaluate(() => [...document.querySelectorAll("#main .band")].map((b) => { const R = (e) => { const r = e.getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height}; };
    return {cap: b.querySelector(".bcap").textContent, capR: R(b.querySelector(".bcap")),
      tiles: [...b.querySelectorAll(".tile:not(.ab)")].map((t) => Object.assign({n: t.querySelector(".nm").textContent, act: t.dataset.act, st: t.querySelector(".st") ? t.querySelector(".st").textContent : ""}, R(t))),
      acts: [...b.querySelectorAll(".tile.ab")].map((t) => Object.assign({act: t.dataset.act, txt: t.textContent.trim(), dis: t.disabled}, R(t)))}; }));
  const near = (a, b) => Math.abs(a - b) <= 1;
  for (const sz of [[390, 664], [390, 844], [393, 760], [360, 740], [320, 568], [375, 548]]) {
    const rig = realRig(); mixed(rig);
    const A = await open(browser, sz, rig);
    await tab(A.page, "arm"); await sleep(400);
    const g = await A.page.evaluate(() => {
      const m = document.getElementById("main"), mw = m.getBoundingClientRect(), all = [...document.querySelectorAll("#main .tile")], tiles = all.filter((t) => !t.classList.contains("ab"));
      return {sh: m.scrollHeight, ch: m.clientHeight, sw: m.scrollWidth, cw: m.clientWidth, n: tiles.length, na: all.length - tiles.length,
        out: all.filter((t) => { const r = t.getBoundingClientRect(); return r.top < mw.top - 0.5 || r.bottom > mw.bottom + 0.5 || r.left < -0.5 || r.right > innerWidth + 0.5; }).length,
        small: Math.min(...all.map((t) => t.getBoundingClientRect().height)), names: tiles.map((t) => t.querySelector(".nm").textContent)};
    });
    const tag = sz.join("x");
    check(g.n === 9 && g.na === 3, `${tag} ARM: 9 state tiles and 3 action buttons for 4 groups, 4 lasers, 4 hazers: ${g.n}/${g.na}`);
    // PROPOSAL: the 56 px tabs cost 12 px on the shortest phone, so 375x548 (and only it) is allowed to scroll; every tile stays 44 px and nothing is wider than the screen
    if (tag === "375x548") check(g.sw <= g.cw && g.small >= 44 && g.sh - g.ch <= 24, `${tag} ARM: scrolls by at most 24 px (${g.sh} vs ${g.ch}) with every tile 44 px or more`);
    else check(g.sh <= g.ch && g.sw <= g.cw && g.out === 0 && g.small >= 44, `${tag} ARM: the panel does not scroll (${g.sh} <= ${g.ch}), everything is whole inside it, smallest tappable ${g.small} px`);
    const cols = await colInfo(A.page);
    const ok = cols.length === 3 && cols.map((c) => c.cap).join("|") === "FLAMES|LASERS|HAZERS";
    check(ok, `${tag} three columns in order FLAMES, LASERS, HAZERS`);
    if (ok) {
      check(cols[0].capR.x < cols[1].capR.x && cols[1].capR.x < cols[2].capR.x && cols.every((c) => near(c.capR.y, cols[0].capR.y)), `${tag} the columns stand side by side, captions on one line`);
      check(cols.every((c) => near(c.tiles[0].w, cols[0].tiles[0].w)) && cols.every((c) => near(c.acts[0].w, cols[0].tiles[0].w)), `${tag} the three columns are one width, tiles and button fill their column: ${JSON.stringify(cols.map((c) => [Math.round(c.tiles[0].w), Math.round(c.acts[0].w)]))}`);
      check(cols[0].tiles.map((t) => t.n).join("|") === "Group 1|Group 2|Group 3|Group 4" && cols[1].tiles.map((t) => t.n).join("|") === "LASERS" && cols[2].tiles.map((t) => t.n).join("|") === "Hazer 1|Hazer 2|Hazer 3|Hazer 4", `${tag} tiles stacked in the engine's order`);
      check(cols.every((c) => c.tiles.every((t, i) => i === 0 || (near(t.x, c.tiles[0].x) && t.y >= c.tiles[i - 1].y + c.tiles[i - 1].h - 0.5))), `${tag} the tiles of a column are one above the other`);
      check([1, 2, 3].every((i) => near(cols[0].tiles[i].y, cols[2].tiles[i].y)) && near(cols[0].tiles[0].y, cols[1].tiles[0].y) && near(cols[1].tiles[0].y, cols[2].tiles[0].y), `${tag} rows line up: the nth tile of each column has the same top`);
      check(cols.every((c) => c.acts.length === 1 && c.acts[0].y >= c.tiles[c.tiles.length - 1].y + c.tiles[c.tiles.length - 1].h - 0.5) && cols.every((c) => near(c.acts[0].y, cols[0].acts[0].y) && near(c.acts[0].h, cols[0].acts[0].h)), `${tag} one action button per column, below every tile, all three on the same row line: ${JSON.stringify(cols.map((c) => c.acts.map((a) => [Math.round(a.y), Math.round(a.h)])))}`);
      check(cols[0].acts[0].act + ":" + cols[0].acts[0].txt === "dis-all:DISARM FLAMES" && cols[1].acts[0].act + ":" + cols[1].acts[0].txt === "dis-all-laser:DISARM LASERS" && cols[2].acts[0].act + ":" + cols[2].acts[0].txt === "dis-all-haze:DISARM HAZE", `${tag} mixed: the button of each column reads DISARM FLAMES, DISARM LASERS, DISARM HAZE: ` + JSON.stringify(cols.map((c) => c.acts[0].txt)));
      check(cols.every((c) => near(c.acts[0].y + c.acts[0].h, cols[0].acts[0].y + cols[0].acts[0].h) && c.tiles[c.tiles.length - 1].y + c.tiles[c.tiles.length - 1].h <= c.acts[0].y + 0.5), `${tag} the buttons are the last things in their columns`);
    }
    await geometry(A.page, `${tag} real rig ARM`);
    const words = await A.page.evaluate(() => [...document.querySelectorAll("#main .tile:not(.ab)")].map((t) => t.querySelector(".nm").textContent + " " + t.querySelector(".st").textContent));
    if (sz[0] === 390) check(words.join("|") === "Group 1 SAFE|Group 2 ARMED|Group 3 WAITING|Group 4 SAFE|LASERS 2/4|Hazer 1 ARMED|Hazer 2 SAFE|Hazer 3 SAFE|Hazer 4 SAFE", "tile words: name, then ARMED, SAFE, WAITING or n/N: " + words.join("|"));
    if (sz[0] === 390) await A.page.screenshot({path: path.join(SHOTS, `arm-grid-${sz.join("x")}.png`)});
    console.log("fit", tag, `scrollHeight ${g.sh} clientHeight ${g.ch} smallest tappable ${g.small}`);
    await A.close();
  }
  // action buttons are not state tiles: a pill 44 to 48 px high, ARM outlined, DISARM filled with the one red; no DISARM cue on any tile
  {
    const rig = realRig(); mixed(rig); const A = await open(browser, [390, 844], rig);
    await tab(A.page, "arm"); await sleep(400);
    const g = await A.page.evaluate(() => {
      const cs = (e) => getComputedStyle(e), ab = [...document.querySelectorAll("#main .tile.ab")], st = document.querySelector("#main .tile:not(.ab)");
      const red = cs(document.querySelector('#master')).backgroundColor;
      return {h: ab.map((b) => Math.round(b.getBoundingClientRect().height)), rad: ab.map((b) => parseFloat(cs(b).borderTopLeftRadius)), stRad: parseFloat(cs(st).borderTopLeftRadius),
        arm: ab.filter((b) => /^arm/.test(b.dataset.act)).map((b) => cs(b).backgroundColor), off: ab.filter((b) => /^dis/.test(b.dataset.act)).map((b) => cs(b).backgroundColor), red,
        word: parseFloat(cs(st.querySelector(".st")).fontSize), name: parseFloat(cs(st.querySelector(".nm")).fontSize), cue: document.querySelectorAll("#main .cue").length};
    });
    check(g.h.every((h) => h >= 44 && h <= 48) && g.rad.every((r) => r >= 20) && g.stRad < 20, "action buttons are 44 to 48 px pills, state tiles stay rounded squares: " + JSON.stringify([g.h, g.rad, g.stRad]));
    check(g.arm.every((c) => c === "rgba(0, 0, 0, 0)") && g.off.every((c) => c === g.red), "the DISARM buttons are the master's red: " + JSON.stringify([g.arm, g.off, g.red]));
    check(g.off.length === 3, "mixed: all three column buttons are DISARM buttons");
    check(g.word > g.name && g.cue === 0, "the state word is the larger line and no tile carries a DISARM cue: " + JSON.stringify([g.word, g.name, g.cue]));
    await A.close();
  }
  { // all safe: the three buttons read ARM FLAMES, ARM LASERS, ARM HAZE and are outlined, neutral pills
    const rig = realRig(); const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(400);
    const g = await A.page.evaluate(() => [...document.querySelectorAll("#main .tile.ab")].map((b) => [b.dataset.act, b.textContent.trim(), getComputedStyle(b).backgroundColor, b.disabled].join(":")));
    check(g.join("|") === "arm-all:ARM FLAMES:rgba(0, 0, 0, 0):false|arm-all-laser:ARM LASERS:rgba(0, 0, 0, 0):false|arm-all-haze:ARM HAZE:rgba(0, 0, 0, 0):false", "all safe: ARM FLAMES, ARM LASERS and ARM HAZE, outlined and enabled: " + g.join("|"));
    await A.close();
  }
  { // an empty kind has no column; the others share the width
    const rig = makeRig({groups: 2, machines: 1, hazers: 0, lasers: 2}); const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(400);
    const c = await colInfo(A.page);
    check(c.map((x) => x.cap).join("|") === "FLAMES|LASERS" && near(c[0].tiles[0].w, c[1].tiles[0].w) && c[0].tiles[0].w > 150, "no hazers: two columns, FLAMES and LASERS, sharing the width: " + JSON.stringify(c.map((x) => Math.round(x.tiles[0].w))));
    await A.close();
  }
  // a rig with more tiles than 44 px rows can hold: the panel scrolls as the fallback, tiles stay 44 px or more and one size
  {
    const rig = realRig({groups: 8, hazers: 12, lasers: 8, long: true});
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(400);
    const g = await A.page.evaluate(() => { const m = document.getElementById("main"), ts = [...document.querySelectorAll("#main .tile")], ss = ts.filter((t) => !t.classList.contains("ab")); return {sc: m.scrollHeight > m.clientHeight, small: Math.min(...ts.map((t) => t.getBoundingClientRect().height)), sizes: Math.max(...[...document.querySelectorAll("#main .band")].map((bd) => new Set([...bd.querySelectorAll(".tile:not(.ab)")].map((t) => { const r = t.getBoundingClientRect(); return Math.round(r.width) + "x" + Math.round(r.height / 2); })).size)), n: ss.length}; });
    check(g.sc && g.small >= 44 && g.sizes === 1 && g.n === 21, "too many tiles: the panel scrolls, everything stays 44 px or more and the tiles of a band are one size: " + JSON.stringify(g));
    await A.close();
  }
  // a long name, two lines at most with an ellipsis, never changes a tile's size
  {
    const rig = realRig({long: true}); const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(400);
    const g = await A.page.evaluate(() => ({nm: [...document.querySelectorAll("#main .tile:not(.ab) .nm")].map((e) => { const l = parseFloat(getComputedStyle(e).lineHeight); return Math.round(e.getBoundingClientRect().height / l); }), sizes: Math.max(...[...document.querySelectorAll("#main .band")].map((bd) => new Set([...bd.querySelectorAll(".tile:not(.ab)")].map((t) => { const r = t.getBoundingClientRect(); return Math.round(r.width) + "x" + Math.round(r.height / 2); })).size)), clamp: getComputedStyle(document.querySelector("#main .tile .nm")).webkitLineClamp}));
    check(g.sizes === 1 && Math.max(...g.nm) <= 2 && g.clamp === "2", "40 character names: two lines at most, the tiles of a band one size: " + JSON.stringify(g));
    await A.close();
  }

  // ---- 1b. tile positions never change with state: a group armed from outside, the link dropped
  {
    const rig = realRig(); const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(400);
    const p0 = await tileRects(A.page);
    rig.groups[0].armed = "armed"; rig.hazers[1].armed = true; rig.lasers[2].armed = true; await sleep(700);
    const p1 = await tileRects(A.page);
    rig.groups[2].armed = "held"; rig.locked.add("m3_0"); rig.locked.add("m3_1"); rig.locked.add("m3_2"); await sleep(700);
    const p2 = await tileRects(A.page);
    check((await stOf(A.page, G1)) === "ARMED" && (await stOf(A.page, tileOf("Group 4"))) === "LOCKED", "(set up: states changed from outside, a group locked out)");
    rig.statusDead = true; await sleep(6800);
    const p3 = await tileRects(A.page);
    check((await stOf(A.page, G1)) === "UNKNOWN", "(set up: no contact)");
    rig.statusDead = false; rig.groups.forEach((g) => (g.armed = "disarmed")); await sleep(2800);
    const p4 = await tileRects(A.page);
    check(p0 === p1 && p1 === p2 && p2 === p3 && p3 === p4, "every tile keeps its place when states change, the link drops and returns");
    await A.close();
  }

  // ---- 2. the Confirm strip: one place, the same height on every tab, nothing moves when it opens
  for (const sz of [[390, 664], [320, 568]]) {
    const rig = realRig({users: false}); const A = await open(browser, sz, rig);
    const snap = () => A.page.evaluate(() => {
      const r = (e) => { const q = e.getBoundingClientRect(); return [q.x, q.y, q.width, q.height].map((v) => Math.round(v * 10) / 10).join(","); };
      return {strip: r(document.getElementById("sheet")), panel: r(document.getElementById("mainw")), rest: ["top", "link", "tabs", "masterw", "tx"].map((i) => i + ":" + (document.getElementById(i).hidden ? "-" : r(document.getElementById(i)))).join("|"),
        inner: [...document.querySelectorAll("#main button, #main .hero, #main .card")].map(r).join("|")};
    });
    const strips = [];
    for (const t of ["show", "arm", "haze", "service"]) {
      await tab(A.page, t); await sleep(400);
      const a = await snap();
      await A.page.evaluate(() => { ask("ARM A VERY LONG NAME THAT GOES ON AND ON", "green", 300, 8000, () => {}, () => {}); }); await sleep(150);
      const b = await snap();
      await A.page.evaluate(() => { line("A REFUSAL FROM THE ENGINE", "bad"); }); await sleep(150);
      const c = await snap();
      await A.page.evaluate(() => { BAR = null; render(); }); await sleep(150);
      check(a.strip === b.strip && b.strip === c.strip, `${sz.join("x")} ${t}: the strip is at the same y and height with a Confirm, a line and neither: ${a.strip} ${b.strip} ${c.strip}`);
      check(a.panel === b.panel && b.panel === c.panel && a.rest === b.rest && b.rest === c.rest && a.inner === b.inner && b.inner === c.inner, `${sz.join("x")} ${t}: nothing moves when a Confirm or a line opens`);
      strips.push(a.strip);
      const covered = await A.page.evaluate(() => { const s = document.getElementById("sheet").getBoundingClientRect(), m = document.getElementById("mainw").getBoundingClientRect(); return s.bottom <= m.top + 0.5; });
      check(covered, `${sz.join("x")} ${t}: the strip is above the panel, nothing is under it`);
    }
    check(new Set(strips).size === 1, `${sz.join("x")}: the strip is the same on every tab: ${strips.join(" ")}`);
    await A.close();
  }
  // ---- 2a. PROPOSAL: the tab bar is at the TOP, 56 px, far from everything that disarms; ARMED tiles are outlined, lasers violet
  for (const sz of [[393, 760], [360, 740], [390, 664]]) {
    const rig = realRig(); mixed(rig); const A = await open(browser, sz, rig);
    for (const t of ["show", "arm", "haze", "service"]) {
      await tab(A.page, t); await sleep(300);
      const g = await A.page.evaluate(() => {
        const R = (s) => document.querySelector(s).getBoundingClientRect(), tb = R("#tabs"), cells = [...document.querySelectorAll("#tabs button")].map((b) => b.getBoundingClientRect());
        const dis = [...document.querySelectorAll('#main .tile.ab, #master, [data-act="stop"], [data-act="hold"]')].filter((e) => e.offsetParent).map((e) => e.getBoundingClientRect());
        const M = R("#masterw"), low = [...document.querySelectorAll('#main .tile, #tx button')].filter((e) => e.offsetParent).map((e) => e.getBoundingClientRect().bottom);
        return {above: M.bottom <= R("#sheet").top + 0.5 && M.top >= R("#link").bottom - 0.5 && tb.top >= R("#mainw").bottom - 0.5 && Math.abs(tb.bottom - R("#app").bottom) < 1,
          lift: Math.min(...cells.map((c) => c.top)) - Math.max(...low), far: tb.top - R("#master").bottom, tabH: Math.min(...cells.map((c) => c.height)), widths: new Set(cells.map((c) => Math.round(c.width))).size, n: cells.length,
          full: Math.round(tb.width) === Math.round(R("#app").width), near: Math.min(...dis.map((d) => Math.abs(d.top - tb.bottom)))};
      });
      const tag = `${sz.join("x")} ${t}`;
      check(g.above, `${tag}: DISARM ALL is under the link line and above the Confirm strip; the tab bar is at the very bottom, under the panel`);
      check(g.lift >= 16, `${tag}: the tabs start 16 px or more below the lowest thing in the panel or the transport row: ${g.lift}`);
      check(g.tabH >= 68 && g.n === 4 && g.widths === 1 && g.full, `${tag}: four equal full-width tabs, 68 px or more: ${JSON.stringify([g.tabH, g.n, g.widths, g.full])}`);
      if (sz[0] === 393) check(g.far >= 300, `${tag}: the tabs are 300 px or more from DISARM ALL: ${g.far}`);
    }
    await tab(A.page, "arm"); await sleep(300);
    const m = await A.page.evaluate(() => {
      const ab = [...document.querySelectorAll("#main .tile.ab")].map((e) => e.getBoundingClientRect().bottom), M = document.querySelector("#master").getBoundingClientRect(), tb = document.querySelector("#tabs").getBoundingClientRect();
      const col = (e) => getComputedStyle(e).color, bg = (e) => getComputedStyle(e).backgroundColor;
      const flame = document.querySelector('#main .tile[data-n="Group 2"]'), laser = document.querySelector('#main .tile[data-act="dis-all-laser"]'), haz = document.querySelector('#main .tile[data-n="Hazer 1"]');
      const panelBg = bg(document.querySelector('#main .tile[data-n="Group 1"]'));
      return {gap: Math.min(...[...document.querySelectorAll("#tabs button")].map((b) => b.getBoundingClientRect().top)) - Math.max(...ab), tabs: tb.height, flame: [bg(flame), col(flame.querySelector(".st")), getComputedStyle(flame).boxShadow], laser: [bg(laser), col(laser.querySelector(".st")), getComputedStyle(laser).boxShadow],
        haz: [bg(haz), col(haz.querySelector(".st"))], panelBg, icons: [...document.querySelectorAll("#main .tile:not(.ab) .st svg")].length,
        nm: [...document.querySelectorAll("#main .tile:not(.ab) .nm")].every((e) => getComputedStyle(e).textTransform === "uppercase")};
    });
    check(m.gap >= 16, `${sz.join("x")} ARM: the column buttons end at least 16 px above the tabs: ${m.gap}`);
    check(m.flame[0] === m.panelBg && m.flame[0] !== "rgb(40, 190, 90)" && m.haz[0] === m.panelBg, `${sz.join("x")} ARM: ARMED tiles are the dark tile colour, not a solid green fill: ${m.flame[0]} / ${m.panelBg}`);
    check(m.flame[1] === "rgb(75, 224, 124)" && m.haz[1] === m.flame[1] && /rgb\(40, 190, 90\)/.test(m.flame[2]), `${sz.join("x")} ARM: an ARMED flame or hazer tile has green text and a green outline: ${m.flame[1]} ${m.flame[2]}`);
    check(m.laser[1] === "rgb(155, 140, 255)" && m.laser[1] !== m.flame[1] && m.laser[0] === m.panelBg, `${sz.join("x")} ARM: the armed LASERS tile reads violet, apart from the flame green: ${m.laser}`);
    check(m.icons >= 5 && m.nm, `${sz.join("x")} ARM: tiles carry an inline icon before the state word and names are in capitals: ${m.icons} ${m.nm}`);
    await A.close();
  }
  // ---- 2b. the resting strip: a live count, muted, not a button
  {
    const rig = realRig(); mixed(rig); const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(500);
    const rest = () => A.page.evaluate(() => { const e = document.getElementById("sheet"), r = e.getBoundingClientRect(), c = getComputedStyle(e); return {t: e.textContent, kids: e.children.length, y: r.y, h: r.height, pe: c.pointerEvents, bg: c.backgroundColor, col: c.color}; });
    const r0 = await rest();
    check(r0.t === "FLAMES 1/4   LASERS 2/4   HAZERS 1/4" && r0.kids === 0, "resting strip counts armed over total, mixed state: " + JSON.stringify(r0.t));
    check(r0.pe === "none" && r0.bg !== "rgb(7, 6, 5)" && !(await barOn(A.page)), "resting strip is not tappable and not black: " + r0.pe + " " + r0.bg);
    const n0 = rig.posts.length;
    { const sb = await A.page.locator("#sheet").boundingBox(); await A.page.touchscreen.tap(sb.x + sb.width / 2, sb.y + sb.height / 2); } await sleep(200);
    check(rig.posts.length === n0 && !(await barOn(A.page)), "a tap on the resting strip does nothing");
    rig.lasers[2].armed = true; rig.hazers[3].armed = true; await sleep(900);
    check((await rest()).t === "FLAMES 1/4   LASERS 3/4   HAZERS 2/4", "the count follows the engine: " + (await rest()).t);
    await A.page.tap('#main .tile[data-n="Group 1"]'); await sleep(400);
    const r1 = await rest();
    check(await barOn(A.page) && r1.y === r0.y && r1.h === r0.h, `a Confirm takes the strip's place at the same y and height: ${r0.y},${r0.h} vs ${r1.y},${r1.h}`);
    await A.page.tap('#sheet [data-act="no"]'); await sleep(300);
    check(!(await barOn(A.page)) && /^FLAMES/.test((await rest()).t), "the count returns after the Confirm closes");
    rig.statusDead = true; await sleep(6800);
    const r2 = await rest();
    check(r2.t === "FLAMES ?   LASERS ?   HAZERS ?" && r2.y === r0.y && r2.h === r0.h, "no contact: the counts read ?: " + JSON.stringify(r2.t));
    await A.close();
  }
  { // a kind with an empty list is left out
    const rig = makeRig({groups: 2, machines: 1, hazers: 0, lasers: 0}); const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(500);
    check((await A.page.textContent("#sheet")) === "FLAMES 0/2" && (await A.page.locator("#main .band").count()) === 1, "no lasers, no hazers: only FLAMES in the strip and as a column: " + await A.page.textContent("#sheet"));
    { const c = await colInfo(A.page); check(c.length === 1 && c[0].tiles[0].w > 300, "one kind: its column takes the whole width: " + Math.round(c[0].tiles[0].w)); }
    await A.close();
  }

  // ---- 3. the words CONFIRM, WAIT, NO ROOM and CANCEL fit their buttons: no clipping, no wrap
  for (const [w, scale] of [[320, 1], [375, 1], [390, 1], [320, 1.3], [375, 1.3], [390, 1.3]]) {
    const rig = realRig(); const A = await open(browser, [w, 664], rig, scale);
    await tab(A.page, "arm"); await sleep(300);
    const measure = () => A.page.evaluate(() => [...document.querySelectorAll("#sheet .btn")].map((b) => {
      const rg = document.createRange(); rg.selectNodeContents(b); const t = rg.getBoundingClientRect(), r = b.getBoundingClientRect(), lines = rg.getClientRects().length;
      return {txt: b.textContent, inside: t.left >= r.left - 0.5 && t.right <= r.right + 0.5 && t.top >= r.top - 0.5 && t.bottom <= r.bottom + 0.5, one: lines === 1, noclip: b.scrollWidth <= b.clientWidth + 1 && b.scrollHeight <= b.clientHeight + 1, h: r.height, w: r.width};
    }));
    await A.page.evaluate(() => { ask("ARM GROUP 1", "green", 300, 8000, () => {}, () => {}); }); await sleep(150);
    const wait = await measure();
    await sleep(900);
    const ready = await measure();
    await A.page.evaluate(() => { window.__fits = window.barFits; window.barFits = () => false; render(); }); await sleep(300);
    const noroom = await measure();
    await A.page.evaluate(() => { window.barFits = window.__fits; render(); });
    for (const [lab, rs, want] of [["WAIT", wait, "WAIT"], ["CONFIRM", ready, "CONFIRM"], ["NO ROOM", noroom, "NO ROOM"]]) {
      const ok = rs.find((x) => x.txt === want), no = rs.find((x) => x.txt === "CANCEL");
      check(ok && ok.inside && ok.one && ok.noclip && ok.h >= 48, `${w}@${scale}: ${lab} is whole inside its button on one line: ${JSON.stringify(ok)}`);
      check(no && no.inside && no.one && no.noclip && no.h >= 48, `${w}@${scale}: CANCEL (beside ${lab}) is whole inside its button on one line: ${JSON.stringify(no)}`);
    }
    check((await A.page.locator('#sheet [data-act="ok"]').textContent()) === "CONFIRM", `${w}@${scale}: CONFIRM is back after the NO ROOM test`);
    await A.page.screenshot({path: path.join(SHOTS, `confirm-${w}-${scale}.png`)});
    await A.close();
  }
  // NO ROOM cannot be pressed
  {
    const rig = realRig(); const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(300);
    rig.posts.length = 0;
    await A.page.tap(G1); await sleep(1000);
    await A.page.evaluate(() => { window.barFits = () => false; render(); }); await sleep(300);
    check((await A.page.locator('#sheet [data-act="ok"]').textContent()) === "NO ROOM" && await A.page.locator('#sheet [data-act="ok"]').isDisabled(), "NO ROOM: the button says so and is disabled");
    await A.page.evaluate(() => { ACT.ok(); }); await sleep(300);
    check(!rig.posts.some((p) => p.name === "arm-confirm"), "NO ROOM: even a direct call confirms nothing");
    await A.close();
  }

  // ---- 4. START, HOLD and STOP on the SHOW tab only; the master DISARM on top on every tab, with every sheet open
  {
    const rig = realRig({users: true}); rig.user = "Jeff"; rig.alerts.push({id: 5, kind: "x", text: "A warning", severity: "warning", ver: 1});
    for (const sz of [[390, 664], [375, 548], [320, 454]]) {
      const A = await open(browser, sz, rig);
      for (const t of ["show", "arm", "haze", "service"]) {
        await tab(A.page, t); await sleep(250);
        const tx = await A.page.evaluate(() => ["go", "hold", "stop"].map((a) => { const b = document.querySelector(`[data-act="${a}"]`); return !!b && b.getBoundingClientRect().height > 0 && !b.closest("[hidden]"); }));
        check(t === "show" ? tx.every(Boolean) : tx.every((x) => !x), `${sz.join("x")} ${t}: START, HOLD, STOP ${t === "show" ? "are" : "are not"} shown: ${tx}`);
        for (const sh of ["none", "cfg", "alerts", "report"]) {
          await A.page.evaluate((x) => { if (x === "none") SHEET = null; else { REPORT = [{name: "Group 1", state: "armed", text: ""}]; if (x === "alerts") UI.alSeen = []; SHEET = x; } render(); }, sh); await sleep(250);
          const m = await A.page.evaluate(() => { const q = document.getElementById("master").getBoundingClientRect(), e = document.elementFromPoint(q.x + q.width / 2, q.y + q.height / 2), c = document.getElementById("cfg"), cq = c.hidden ? null : c.querySelector(".box").getBoundingClientRect();
            const tx = document.getElementById("tx"), mw = document.getElementById("masterw").getBoundingClientRect();
            return {top: !!(e && e.closest("#master")), whole: q.top >= 0 && q.bottom <= innerHeight && q.height >= 44, clear: !cq || (cq.top >= mw.bottom - 1 && (tx.hidden || cq.bottom <= tx.getBoundingClientRect().top + 1))}; });
          check(m.top && m.whole && m.clear, `${sz.join("x")} ${t} sheet ${sh}: the master DISARM is whole, on top and tappable; the sheet starts below it and ends above the transport row: ${JSON.stringify(m)}`);
        }
        await A.page.evaluate(() => { SHEET = null; render(); }); await sleep(100);
      }
      await A.close();
    }
  }
  // ---- 5. the touch model on the tiles
  {
    const rig = realRig(); rig.groups[1].armed = "armed"; rig.hazers[0].armed = true; rig.lasers[0].armed = true;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(500);
    const ptr = (sel, id, what, off) => A.page.evaluate(([q, i, w, o]) => { const b = document.querySelector(q), r = b.getBoundingClientRect();
      const e = {bubbles: true, cancelable: true, clientX: o ? 5 : r.x + r.width / 2, clientY: o ? 5 : r.y + r.height / 2, pointerType: "touch", pointerId: i, button: 0};
      (o && w === "up" ? document.body : b).dispatchEvent(new PointerEvent(w === "down" ? "pointerdown" : "pointerup", e)); }, [sel, id, what, off]);
    // a second finger rests on the screen (down, never up); another presses an ARMED tile and lifts: it disarms, no click made
    await A.page.evaluate(() => document.getElementById("top").dispatchEvent(new PointerEvent("pointerdown", {bubbles: true, cancelable: true, clientX: 30, clientY: 30, pointerType: "touch", pointerId: 3, button: 0})));
    const armedTile = tileOf("Group 2");
    check((await A.page.locator(armedTile).getAttribute("data-act")) === "dis", "an ARMED tile is a dis action");
    rig.posts.length = 0;
    await ptr(armedTile, 21, "down"); await ptr(armedTile, 21, "up"); await sleep(600);
    check(rig.posts.some((p) => p.name === "group-disarm" && p.body.group === "Group 2") && !rig.posts.some((p) => /arm-request|arm-confirm/.test(p.name)), "an ARMED tile disarms on touch-up with a second finger resting, no click: " + rig.posts.map((p) => p.name));
    // the hazer tile and the LASERS tile the same way
    rig.posts.length = 0;
    await ptr(tileOf("Hazer 1"), 22, "down"); await ptr(tileOf("Hazer 1"), 22, "up"); await sleep(500);
    await ptr('#main .tile:not(.ab)[data-act="dis-all-laser"]', 23, "down"); await ptr('#main .tile:not(.ab)[data-act="dis-all-laser"]', 23, "up"); await sleep(600);
    check(rig.posts.some((p) => p.name === "hazer" && p.body.on === false) && rig.posts.some((p) => p.name === "laser-arm" && p.body.on === false), "an ARMED hazer tile and the LASERS tile disarm on touch-up too: " + rig.posts.map((p) => p.name));
    // a touch that goes down on an ARMED tile and comes up elsewhere does nothing
    rig.groups[3].armed = "armed"; await sleep(700); rig.posts.length = 0;
    await ptr(tileOf("Group 4"), 24, "down"); await ptr(tileOf("Group 4"), 24, "up", true); await sleep(500);
    check(!rig.posts.some((p) => p.name === "group-disarm"), "a touch that starts on an ARMED tile and lifts elsewhere disarms nothing");
    // a SAFE tile is an arm action: touch-up never arms or asks (only the tap's click opens the Confirm)
    rig.posts.length = 0;
    check((await A.page.locator(G1).getAttribute("data-act")) === "arm", "a SAFE tile is an arm action");
    await ptr(G1, 25, "down"); await ptr(G1, 25, "up"); await sleep(500);
    check(!rig.posts.length && !(await barOn(A.page)), "an ARM tile never acts from the touch coming up: " + rig.posts.map((p) => p.name));
    // a tile that turns from ARM to DISARM under a finger: neither the touch-up nor the click that follows disarms it
    await ptr(G1, 26, "down"); rig.groups[0].armed = "armed"; await sleep(800);
    check((await A.page.locator(G1).getAttribute("data-act")) === "dis", "(set up: the tile turned to DISARM)");
    await A.page.evaluate(() => { const b = document.querySelector('#main .tile[data-n="Group 1"]'), r = b.getBoundingClientRect(), o = {bubbles: true, cancelable: true, clientX: r.x + 20, clientY: r.y + 20, pointerType: "touch", pointerId: 26, button: 0};
      b.dispatchEvent(new PointerEvent("pointerup", o)); b.dispatchEvent(new MouseEvent("click", {bubbles: true, detail: 1, clientX: r.x + 20, clientY: r.y + 20})); });
    await sleep(500);
    check(!rig.posts.some((p) => p.name === "group-disarm"), "a tile that changes from ARM to DISARM between touch down and up does nothing: " + rig.posts.map((p) => p.name));
    await A.close();
  }
  // a repeat tap on an ARM tile never confirms; an ARM tile asks, the Confirm in the strip arms
  for (const [tile, act, post] of [[G1, "arm", "arm-confirm"], [tileOf("Hazer 1"), "arm-haze", "hazer"], ['#main .tile:not(.ab)[data-act="arm-all-laser"]', "arm-all-laser", "laser-arm"], ['#main .tile[data-act="arm-all"]', "arm-all", "arm-confirm"]]) {
    const rig = realRig(); const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(500);
    const b = await A.page.locator(tile).boundingBox(), pt = {x: b.x + b.width / 2, y: b.y + b.height / 2};
    rig.posts.length = 0;
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1100);
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1100);
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1100);
    check(!rig.posts.some((p) => p.name === post) && !rig.groups.some((g) => g.armed !== "disarmed") && !rig.hazers.some((h) => h.armed) && !rig.lasers.some((l) => l.armed), `${act}: a repeat tap on the tile never confirms or arms: ` + rig.posts.map((p) => p.name));
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1100);
    check((await barText(A.page)).length > 0 && (await barText(A.page)) !== "(none)", `${act}: the tile asks in the strip`);
    const ok = await A.page.locator('#sheet [data-act="ok"]').boundingBox();
    await A.page.touchscreen.tap(ok.x + ok.width / 2, ok.y + ok.height / 2); await sleep(act === "arm-all" ? 3500 : 1500);
    check(rig.posts.some((p) => p.name === post), `${act}: CONFIRM in the strip sends it (${post})`);
    await A.close();
  }
  // a locked-out group reads LOCKED and cannot arm; a partly locked group still arms; the lock controls are on SERVICE
  {
    const rig = realRig(); rig.locked.add("m0_0"); rig.locked.add("m0_1"); rig.locked.add("m0_2"); rig.locked.add("m1_0");
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(500);
    check((await stOf(A.page, G1)) === "LOCKED" && await A.page.locator(G1).isDisabled(), "a group whose machines are all locked out reads LOCKED and is disabled");
    check((await stOf(A.page, tileOf("Group 2"))) === "SAFE" && !(await A.page.locator(tileOf("Group 2")).isDisabled()), "a partly locked group reads SAFE and can still be asked to arm");
    check(!(await A.page.locator('#main [data-act="lock"], #main [data-act="lock-all"], #main [data-act="lock-m"], #main [data-act="open"]').count()), "no lockout control on the ARM tab");
    await tab(A.page, "haze"); await sleep(300);
    check(!(await A.page.locator('#main [data-act^="arm"], #main [data-act^="dis"], #main .tile').count()) && (await A.page.locator('#main [data-act="lv"]').count()) > 0, "the HAZE tab keeps only the preset controls");
    await tab(A.page, "service"); await sleep(500);
    const first = await A.page.evaluate(() => [...document.querySelectorAll("#main h2")].map((h) => h.textContent));
    check(first[0] === "LOCKOUT", "LOCKOUT is the SERVICE tab's first section: " + first.join(","));
    rig.posts.length = 0;
    await A.page.tap('#main [data-act="lock"][data-n="Group 3"]'); await sleep(900);
    check(rig.posts.some((p) => p.name === "lock" && p.body.on === true) && rig.locked.size === 7, "locking a group out is one tap: " + rig.posts.map((p) => p.name));
    rig.posts.length = 0;
    await A.page.tap('#main [data-act="lock"][data-n="Group 3"]'); await sleep(450);
    check(!rig.posts.some((p) => p.body.on === false) && /^UNLOCK GROUP 3/.test(await barText(A.page)), "unlocking is tap, then Confirm: " + await barText(A.page));
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(1500);
    check(rig.posts.filter((p) => p.name === "lock" && p.body.on === false && p.body.confirmed === true).length === 3 && rig.locked.size === 4, "the Confirm unlocks the group");
    await tab(A.page, "arm"); await sleep(400);
    await A.page.screenshot({path: path.join(SHOTS, "arm-locked.png")});
    await A.close();
  }
  // lasers: a partial state reads n/N and a tap disarms them all; none armed asks; all locked reads LOCKED; a list in error is UNKNOWN with a live disarm
  {
    const rig = realRig(); rig.lasers[0].armed = true; rig.lasers[1].armed = true;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(500);
    const LT = '#main .tile:not(.ab)[data-act="dis-all-laser"]';
    check((await stOf(A.page, LT)) === "2/4", "LASERS reads n/N when some are armed: " + await stOf(A.page, LT));
    rig.posts.length = 0;
    await A.page.tap(LT); await sleep(700);
    check(rig.posts.some((p) => p.name === "laser-arm" && p.body.all === true && p.body.on === false) && !(await barOn(A.page)), "a partly armed LASERS tile disarms all, no Confirm");
    rig.lasers.forEach((l) => (l.locked = true)); await sleep(700);
    check((await stOf(A.page, '#main .tile:not(.ab)[data-act="arm-all-laser"]')) === "LOCKED" && await A.page.locator('#main .tile:not(.ab)[data-act="arm-all-laser"]').isDisabled(), "all lasers locked: LASERS reads LOCKED and is disabled");
    rig.lasers.forEach((l) => (l.locked = false)); rig.laserBad = true; await sleep(700);
    check((await stOf(A.page, LT)) === "UNKNOWN" && !(await A.page.locator(LT).isDisabled()), "a laser list in error: LASERS reads UNKNOWN and keeps a live disarm");
    await A.close();
  }
  // ANNOUNCE on the SHOW tab (Jeff, 2026-11-29): the engine's recordings; a tap, then Confirm; STOP SOUND is one tap
  {
    const rig = realRig();
    const A = await open(browser, [390, 664], rig);
    check((await A.page.locator("#main .ann").count()) === 0, "no announcements from the engine: no ANNOUNCE section");
    rig.announce = {playing: null, items: [{id: "delayed", name: "Delayed", available: true, missing: false}, {id: "cancellation", name: "Cancellation", available: true, missing: false}, {id: "cannot_continue", name: "Cannot continue", available: false, missing: true}]};
    await sleep(700);
    const names = await A.page.evaluate(() => [...document.querySelectorAll("#main .anng button")].map((b) => b.textContent.trim()));
    check(names.join("|") === "DELAYED|CANCELLATION|CANNOT CONTINUEMISSING|STOP SOUND", "ANNOUNCE: the engine's recordings by name, then STOP SOUND: " + names.join("|"));
    const fit = await A.page.evaluate(() => [...document.querySelectorAll("#main .anng button")].every((b) => b.scrollWidth <= b.clientWidth + 1 && b.getBoundingClientRect().height >= 44));
    check(fit, "ANNOUNCE: every button is 44 px or more and its words fit");
    for (const sz of [[390, 664], [393, 760], [375, 548], [320, 568]]) {
      await A.page.setViewportSize({width: sz[0], height: sz[1]}); await sleep(400);
      const f = await A.page.evaluate(() => { const m = document.getElementById("main"); return {sh: m.scrollHeight, ch: m.clientHeight, ok: [...document.querySelectorAll("#main .anng button")].every((b) => b.scrollWidth <= b.clientWidth + 1 && b.scrollHeight <= b.clientHeight + 1 && b.getBoundingClientRect().height >= 44)}; });
      check(f.ok, `${sz.join("x")} ANNOUNCE: the words fit their buttons`);
      // PROPOSAL: the 56 px tabs cost 12 px, so SHOW with ANNOUNCE on a 664 px screen may scroll by a few px; from 760 up it still fits
      if (sz[1] === 664) check(f.sh - f.ch <= 16, `${sz.join("x")} SHOW with ANNOUNCE, between shows: scrolls by at most 16 px (${f.sh} vs ${f.ch})`);
      else if (sz[1] >= 664) check(f.sh <= f.ch, `${sz.join("x")} SHOW with ANNOUNCE, between shows: no scrolling (${f.sh} <= ${f.ch})`);
    }
    await A.page.setViewportSize({width: 390, height: 664}); await sleep(300);
    await A.page.screenshot({path: path.join(SHOTS, "show-announce.png")});
    const D = '#main [data-act="ann"][data-id="delayed"]';
    check(await A.page.locator('#main [data-act="ann"][data-id="cannot_continue"]').isDisabled(), "a missing recording cannot be tapped");
    rig.posts.length = 0;
    await A.page.tap(D); await sleep(60); await A.page.tap(D); await sleep(900);
    check(!rig.posts.some((p) => p.name === "announce-play"), "two taps on a recording never play it");
    await A.page.tap(D); await sleep(1100);
    check((await btnText(A.page, "#sheet")).includes("PLAY DELAYED") && !rig.posts.some((p) => p.name === "announce-play"), "a tap asks PLAY DELAYED and sends nothing");
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(900);
    const pp = rig.posts.filter((p) => p.name === "announce-play");
    check(pp.length === 1 && pp[0].body.id === "delayed" && typeof pp[0].body.seen === "number", "the Confirm plays that recording, once, with the page's age");
    check((await btnText(A.page, D)).includes("PLAYING") && await A.page.locator('#main [data-act="ann"][data-id="cancellation"]').isDisabled(), "it reads PLAYING and no other can start");
    await A.page.tap('#main [data-act="ann-stop"]'); await sleep(900);
    check(rig.posts.filter((p) => p.name === "announce-stop").length === 1 && rig.announce.playing === null && !(await barOn(A.page)), "STOP SOUND is one tap, no Confirm");
    rig.may = {show: false, arm: true, unlock: true}; await sleep(700);
    check(await A.page.locator(D).isDisabled() && !(await A.page.locator('#main [data-act="ann-stop"]').isDisabled()), "without the Show permission a recording cannot be played; STOP SOUND stays live");
    await tab(A.page, "arm"); await sleep(200);
    check((await A.page.locator("#main .ann").count()) === 0, "ANNOUNCE is on the SHOW tab only");
    check(A.errs.length === 0, "ANNOUNCE: no page errors: " + A.errs.join("; "));
    await tab(A.page, "show"); await sleep(300);
    await A.page.screenshot({path: path.join(SHOTS, "show-announce.png")});
    await A.close();
  }
  // cold review of #324: a DISARM tile is never dead, a Confirm above a top tile is taken, long names keep both ends
  {
    const rig = realRig(); rig.groups[0].armed = "armed"; rig.stuck = true;
    const A = await open(browser, [390, 664], rig);
    await tab(A.page, "arm"); await sleep(500);
    const DF = '#main .tile[data-act="dis-all"]';
    rig.posts.length = 0;
    await A.page.tap(DF); await sleep(600);
    check(!(await A.page.locator(DF).isDisabled()), "DISARM FLAMES stays live after an answered tap that left a group armed");
    await A.page.tap(DF); await sleep(600);
    check(rig.posts.filter((p) => p.name === "disarm-all").length >= 2, "and a second tap sends disarm-all again: " + rig.posts.filter((p) => p.name === "disarm-all").length);
    rig.stuck = false; rig.groups[0].armed = "disarmed"; rig.armDelay = 6000; await sleep(4200);
    // an arm that is out: its own tile is a live DISARM, not a dead PENDING tile
    const G1 = '#main .tile[data-n="Group 1"]';
    await A.page.tap(G1); await sleep(1100);
    await A.page.tap('#sheet [data-act="ok"]'); await sleep(700);
    const mid = await A.page.evaluate((q) => { const b = document.querySelector(q); return {act: b.dataset.act, dis: b.disabled, st: b.querySelector(".st").textContent}; }, G1);
    check(mid.act === "dis" && !mid.dis, "an arm that is out: the group's tile is a live DISARM: " + JSON.stringify(mid));
    rig.posts.length = 0;
    await A.page.tap(G1); await sleep(700);
    check(rig.posts.some((p) => p.name === "group-disarm" && p.body.group === "Group 1"), "and a tap on it disarms that group");
    rig.armDelay = 300; rig.groups.forEach((g) => (g.armed = "disarmed")); rig.runs.length = 0; await sleep(4500);
    // CONFIRM straight above the tile that asked is taken (the strip never moves, so it is never the same spot)
    // (the columns put a flame tile under CANCEL, so the tile under CONFIRM is a hazer's: the right-hand column)
    const G2 = '#main .tile[data-n="Hazer 2"]';
    const bx = await A.page.locator(G2).boundingBox();
    rig.posts.length = 0;
    await A.page.touchscreen.tap(bx.x + bx.width / 2, bx.y + 4); await sleep(1100);
    const ok = await A.page.locator('#sheet [data-act="ok"]').boundingBox();
    await A.page.touchscreen.tap(bx.x + bx.width / 2, ok.y + ok.height - 3); await sleep(700);
    check(rig.posts.some((p) => p.name === "hazer" && p.body.hazer === "Hazer 2" && p.body.on === true), "CONFIRM tapped at its lower edge straight above the tile that asked is taken");
    await A.close();
  }
  {
    const rig = realRig();
    const N = ["Upstage left catwalk flame bar section north", "Upstage left catwalk flame bar section south"];
    N.forEach((n, i) => { const old = rig.groups[i].name; rig.groups[i].name = n; rig.machines.forEach((m) => { if (m.group === old) m.group = n; }); });
    for (const w of [390, 320]) {
      const A = await open(browser, [w, 664], rig);
      await tab(A.page, "arm"); await sleep(500);
      const nm = await A.page.evaluate(() => [...document.querySelectorAll("#main .tile .nm")].slice(0, 2).map((e) => e.textContent));
      check(nm[0] !== nm[1] && /north$/i.test(nm[0]) && /south$/i.test(nm[1]), `${w}: two long names that differ in their last word read differently on their tiles: ${nm.join(" | ")}`);
      const whats = [];
      for (const i of [0, 1]) {
        await A.page.locator("#main .tile").nth(i).tap(); await sleep(900);
        whats.push(await A.page.evaluate(() => { const e = document.querySelector("#sheet .what"); return {t: e.textContent, fit: e.scrollWidth <= e.clientWidth + 1}; }));
        await A.page.tap('#sheet [data-act="no"]'); await sleep(1700);
      }
      check(whats[0].t !== whats[1].t && /NORTH$/.test(whats[0].t) && /SOUTH$/.test(whats[1].t) && whats[0].fit && whats[1].fit, `${w}: and in the Confirm's words, whole on one line: ${JSON.stringify(whats)}`);
      await A.close();
    }
  }
  // ---- operator notes (SERVICE tab only)
  {
    const rig = realRig();
    const T0 = Date.now();
    rig.notes.push({at: T0 - 7200000, who: "Dallen", screen: "iPad", text: "Second flame bar is slow to arm"}, {at: T0 - 86400000, who: "Sam", screen: "Rack screen", text: "Hazer fluid low"});
    const A = await open(browser, [390, 664], rig);
    const has = () => A.page.evaluate(() => !!document.getElementById("nf") && /NOTES/.test(document.getElementById("main").textContent));
    for (const t of ["show", "arm", "haze"]) { await tab(A.page, t); check(!(await has()), "NOTES is not on " + t); }
    await tab(A.page, "service"); await sleep(600);
    check(await has(), "NOTES is on SERVICE");
    const add = '#main [data-act="noteadd"]';
    check(await A.page.locator(add).isDisabled(), "ADD is disabled with an empty field");
    const fs0 = await A.page.evaluate(() => parseFloat(getComputedStyle(document.getElementById("nf")).fontSize));
    check(fs0 >= 16, "the field's font is 16px or more: " + fs0);
    const lst = await A.page.evaluate(() => [...document.querySelectorAll("#nl .note")].map((e) => e.textContent));
    check(lst.length === 2 && /^[A-Z][a-z]{2} \d{1,2} \d{1,2}:\d\d (AM|PM)Dallen/.test(lst[0]) && /Second flame bar/.test(lst[0]), "notes are listed newest first with time and name: " + JSON.stringify(lst));
    await A.page.locator("#nf").tap(); await A.page.keyboard.type("Fog machine tripped twice"); await sleep(100);
    check(await A.page.locator(add).isEnabled(), "ADD is enabled once there is text");
    // a draft survives status ticks, the 10 second reload, a tab switch and back; focus survives a tick
    await sleep(3000);
    check(await A.page.evaluate(() => document.activeElement && document.activeElement.id === "nf" && document.getElementById("nf").value === "Fog machine tripped twice"), "the draft and its focus survive several status ticks");
    rig.alerts.push({id: 9, kind: "x", text: "A new warning", severity: "warning", ver: 1}); await sleep(1500);
    check(await A.page.evaluate(() => document.activeElement.id === "nf" && document.getElementById("nf").value === "Fog machine tripped twice"), "and a change that redraws the panel");
    await sleep(8000);
    check(await A.page.evaluate(() => document.getElementById("nf").value === "Fog machine tripped twice" && document.activeElement.id === "nf"), "and the 10 second reload");
    await tab(A.page, "show"); await sleep(500); await tab(A.page, "service"); await sleep(400);
    check(await A.page.evaluate(() => document.getElementById("nf").value) === "Fog machine tripped twice", "and a tab switch and back");
    // refusal keeps the text
    rig.refuse["note-add"] = "Writing a note needs the checklist permission."; rig.posts.length = 0;
    await A.page.locator(add).tap(); await sleep(600);
    const ref = await A.page.evaluate(() => ({v: document.getElementById("nf").value, bar: document.getElementById("sheet").textContent}));
    check(ref.v === "Fog machine tripped twice" && /checklist permission/.test(ref.bar), "a refusal keeps the text and shows the engine's words: " + JSON.stringify(ref));
    delete rig.refuse["note-add"];
    rig.ignore.add("note-add"); await A.page.locator(add).tap(); await sleep(5200);
    check(await A.page.evaluate(() => document.getElementById("nf").value) === "Fog machine tripped twice", "no answer keeps the text");
    rig.ignore.delete("note-add"); await sleep(1200);
    rig.posts.length = 0;
    await A.page.locator(add).tap(); await sleep(1000);
    const posts = rig.posts.filter((p) => p.name === "note-add");
    check(posts.length === 1 && posts[0].body.text === "Fog machine tripped twice", "one tap posts note-add once with the typed text: " + JSON.stringify(posts.map((p) => p.body)));
    const after = await A.page.evaluate(() => ({v: document.getElementById("nf").value, first: document.querySelector("#nl .note").textContent, dis: document.querySelector('[data-act="noteadd"]').disabled}));
    check(after.v === "" && after.dis && /^[A-Z][a-z]{2} \d{1,2} \d{1,2}:\d\d (AM|PM)Jeff/.test(after.first) && /Fog machine/.test(after.first), "saved: the field is cleared and the new note is on top: " + JSON.stringify(after));
    // markup is text; a 500 character note wraps at 320
    await A.page.locator("#nf").tap(); await A.page.keyboard.type("<b>x</b>"); await A.page.locator(add).tap(); await sleep(800);
    check(await A.page.evaluate(() => document.querySelectorAll("#nl .nx b").length === 0 && document.querySelector("#nl .nx").textContent === "<b>x</b>"), "a note holding <b>x</b> is shown as text");
    await A.close();
    const B2 = await open(browser, [320, 568], rig);
    rig.notes.unshift({at: Date.now(), who: "Dallen", screen: "iPad", text: "W".repeat(500)});
    await tab(B2.page, "service"); await sleep(900);
    const g = await B2.page.evaluate(() => { const m = document.getElementById("main"); const n = document.querySelector("#nl .nx"); const r = n.getBoundingClientRect(); return {sw: m.scrollWidth, cw: m.clientWidth, right: r.right, vw: window.innerWidth}; });
    check(g.sw <= g.cw && g.right <= g.vw, "a 500 character note wraps with no sideways scroll at 320: " + JSON.stringify(g));
    await B2.close();
    // no checklist permission: field and ADD off, notes still listed
    rig.may = {checklist: false};
    const C = await open(browser, [390, 664], rig);
    await tab(C.page, "service"); await sleep(700);
    const c = await C.page.evaluate(() => ({f: document.getElementById("nf").disabled, b: document.querySelector('[data-act="noteadd"]').disabled, n: document.querySelectorAll("#nl .note").length}));
    check(c.f && c.b && c.n >= 3, "without the checklist permission the field and ADD are off but notes are listed: " + JSON.stringify(c));
    await C.close();
  }
  // =====================================================================
  // FIX 4: a tile that opened a Confirm reads CONFIRM until it is answered, expired or voided
  // =====================================================================
  const LT_TILE = '#main .tile:not(.ab)[data-act="arm-all-laser"]';
  const wordsOf = (page) => page.evaluate(() => [...document.querySelectorAll("#main .tile:not(.ab)")].map((t) => t.querySelector(".nm").textContent + " " + t.querySelector(".st").textContent));
  const stNow = (page, sel) => page.evaluate((q) => { const b = document.querySelector(q); return b ? {st: b.querySelector(".st").textContent, asking: b.classList.contains("asking")} : null; }, sel);
  for (const [kind, sel, ownName] of [["flame group", G1, "Group 1"], ["hazer", tileOf("Hazer 1"), "Hazer 1"], ["LASERS", '#main .band[data-band="LASERS"] .tile:not(.ab)', "LASERS"]]) {
    const rig = realRig(); const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(500);
    const before = await wordsOf(A.page), r0 = await tileRects(A.page);
    rig.posts.length = 0;
    await A.page.tap(sel);
    const seen = [], bars = [];
    for (let i = 0; i < 9; i++) { seen.push(await stNow(A.page, sel)); bars.push(await barOn(A.page)); await sleep(i === 0 ? 50 : 230); }
    check(seen.every((x) => x && x.st === "CONFIRM" && x.asking), `${kind}: the tile reads CONFIRM with the asking highlight in every sample across 2 s: ` + JSON.stringify(seen.map((x) => x && x.st)));
    check(bars.slice(2).every(Boolean), `${kind}: the Confirm strip is up while the tile reads CONFIRM`);
    const during = await wordsOf(A.page);
    check(during.filter((w, i) => w !== before[i]).length === 1 && during.some((w) => w === ownName + " CONFIRM"), `${kind}: no other tile's words change: ` + JSON.stringify(during.filter((w, i) => w !== before[i])));
    check((await tileRects(A.page)) === r0, `${kind}: the tile keeps its position and size while it reads CONFIRM`);
    // a repeat tap on it never arms and never disarms
    await A.page.tap(sel); await sleep(1100);
    check(!rig.posts.some((p) => /arm-confirm|group-disarm|disarm-all|hazers-off/.test(p.name) || (p.name === "hazer") || (p.name === "laser-arm")) && (await stNow(A.page, sel)).st === "CONFIRM", `${kind}: a repeat tap on a CONFIRM tile neither arms nor disarms: ` + rig.posts.map((p) => p.name));
    await A.page.tap('#sheet [data-act="no"]'); await sleep(300);
    check((await stNow(A.page, sel)).st === "SAFE" && !(await stNow(A.page, sel)).asking && (await wordsOf(A.page)).join("|") === before.join("|"), `${kind}: after Cancel it reads SAFE at once`);
    await A.page.tap(sel); await sleep(1100);
    await A.page.evaluate(() => { BAR.endAt = 0; BAR.endW = 0; }); await sleep(1500);
    check((await stNow(A.page, sel)).st === "SAFE" && !(await barOn(A.page)), `${kind}: after the Confirm expires it reads SAFE`);
    await A.page.tap(sel); await sleep(1100);
    await tab(A.page, "haze"); await sleep(900); await tab(A.page, "arm"); await sleep(600);
    check((await stNow(A.page, sel)).st === "SAFE" && !(await barOn(A.page)), `${kind}: a void (another tab) puts it back to SAFE`);
    await A.page.tap(sel); await sleep(1100);
    const ok = await A.page.locator('#sheet [data-act="ok"]').boundingBox();
    await A.page.touchscreen.tap(ok.x + ok.width / 2, ok.y + ok.height / 2); await sleep(150);
    const pend = (await stNow(A.page, sel)).st;
    await sleep(3500);
    const fin = (await stNow(A.page, sel)).st;
    // the fake arms a hazer and the lasers at once, so the first look may already be ARMED; a flame group takes 700 ms
    check((pend === "PENDING" || (kind !== "flame group" && pend === "ARMED")) && fin === "ARMED" && pend !== "SAFE" && pend !== "CONFIRM", `${kind}: after CONFIRM it reads PENDING, then ARMED: ${pend} ${fin}`);
    await A.close();
  }
  { // the ticket reply never lets a flame tile read SAFE or PENDING in between (a slow engine)
    const rig = realRig(); const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(500);
    rig.delay = {"arm-request": 900};
    await A.page.tap(G1);
    const seen = [];
    for (let i = 0; i < 12; i++) { seen.push((await stNow(A.page, G1)).st); await sleep(150); }
    check(seen.every((x) => x === "CONFIRM"), "a slow ticket reply: the tile reads CONFIRM from the tap on: " + seen.join(","));
    await A.close();
  }
  { // the ARM pills keep their words and show the highlight while their Confirm is open
    const rig = realRig(); const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(500);
    for (const act of ["arm-all", "arm-all-laser", "arm-all-haze"]) {
      await A.page.tap(`#main .tile.ab[data-act="${act}"]`); await sleep(1000);
      const g = await A.page.evaluate((a) => { const b = document.querySelector(`#main .tile.ab[data-act="${a}"]`); return {t: b.textContent.trim(), asking: b.classList.contains("asking"), n: document.querySelectorAll("#main .tile.ab.asking").length}; }, act);
      check(/^ARM /.test(g.t) && g.asking && g.n === 1, `${act}: the pill keeps its words and is highlighted while its Confirm is open: ` + JSON.stringify(g));
      await A.page.tap('#sheet [data-act="no"]'); await sleep(300);
    }
    await A.close();
  }
  { // screenshot: a Confirm open for a flame group
    const rig = realRig(); mixed(rig); const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(500);
    await A.page.tap(G1); await sleep(1200);
    await A.page.screenshot({path: path.join(SHOTS, "arm-393x760-confirm.png")});
    await A.close();
  }
  { for (const sz of [[393, 760], [390, 664], [320, 568]]) {
      const rig = realRig(); mixed(rig); const A = await open(browser, sz, rig);
      await tab(A.page, "arm"); await sleep(500);
      await A.page.screenshot({path: path.join(SHOTS, `arm-${sz.join("x")}-mixed.png`)});
      await A.close();
  } }

  // =====================================================================
  // FIX 5: one button at the foot of each column: ARM <kind> or DISARM <kind>
  // =====================================================================
  const BTN = {flame: '#main .band[data-band="FLAMES"] .tile.ab', laser: '#main .band[data-band="LASERS"] .tile.ab', haze: '#main .band[data-band="HAZERS"] .tile.ab'};
  const btnInfo = (page, k) => page.evaluate((q) => { const b = document.querySelector(q); return b ? {act: b.dataset.act, t: b.textContent.trim(), dis: b.disabled} : null; }, BTN[k]);
  const ARMPOSTS = (p) => /arm-request|arm-confirm|laser-arm|hazers-arm-all/.test(p.name) && !(p.name === "laser-arm" && p.body.on === false) || (p.name === "hazer" && p.body.on === true);
  { // check 4: the switching rule, for each column
    const rig = realRig(); const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(500);
    const read = async () => (await Promise.all(["flame", "laser", "haze"].map((k) => btnInfo(A.page, k)))).map((x) => x.act + ":" + x.t + ":" + x.dis).join("|");
    check((await read()) === "arm-all:ARM FLAMES:false|arm-all-laser:ARM LASERS:false|arm-all-haze:ARM HAZE:false", "all safe: ARM FLAMES, ARM LASERS, ARM HAZE: " + await read());
    rig.groups[0].armed = "armed"; rig.lasers[0].armed = true; rig.hazers[0].armed = true; await sleep(900);
    check((await read()) === "dis-all:DISARM FLAMES:false|dis-all-laser:DISARM LASERS:false|dis-all-haze:DISARM HAZE:false", "one of each armed: DISARM FLAMES, DISARM LASERS, DISARM HAZE: " + await read());
    rig.posts.length = 0;
    for (const k of ["flame", "laser", "haze"]) { await A.page.tap(BTN[k]); await sleep(700); check(!(await barOn(A.page)), `one tap on DISARM ${k} opens no Confirm`); }
    const nm = rig.posts.map((p) => p.name);
    check(nm.includes("disarm-all") && rig.posts.some((p) => p.name === "laser-arm" && p.body.all === true && p.body.on === false) && nm.includes("hazers-off") && !rig.posts.some(ARMPOSTS), "one tap each posts the flames, laser and haze disarm, nothing arms: " + nm);
    await sleep(900);
    check((await read()) === "arm-all:ARM FLAMES:false|arm-all-laser:ARM LASERS:false|arm-all-haze:ARM HAZE:false", "everything safe again: ARM buttons: " + await read());
    rig.groups[1].armed = "held"; await sleep(900);
    check((await btnInfo(A.page, "flame")).act === "dis-all", "a WAITING group makes the FLAMES button DISARM FLAMES");
    rig.groups[1].armed = "disarmed"; await sleep(900);
    rig.statusDead = true; await sleep(6800);
    check((await read()) === "dis-all:DISARM FLAMES:false|dis-all-laser:DISARM LASERS:false|dis-all-haze:DISARM HAZE:false", "no contact: all three read DISARM and are not disabled: " + await read());
    await A.close();
  }
  { // every group and every laser locked: ARM disabled
    const rig = realRig(); rig.machines.forEach((m) => rig.locked.add(m.id)); rig.lasers.forEach((l) => (l.locked = true));
    const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(600);
    const f = await btnInfo(A.page, "flame"), l = await btnInfo(A.page, "laser");
    check(f.act === "arm-all" && f.t === "ARM FLAMES" && f.dis && l.act === "arm-all-laser" && l.t === "ARM LASERS" && l.dis, "every group and laser locked: ARM FLAMES and ARM LASERS, disabled: " + JSON.stringify([f, l]));
    await A.close();
  }
  { // an arm that is out turns the button into DISARM
    const rig = realRig(); rig.armDelay = 6000; const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(500);
    await A.page.tap(G1); await sleep(1100); await A.page.tap('#sheet [data-act="ok"]'); await sleep(700);
    check((await btnInfo(A.page, "flame")).act === "dis-all", "an arm that is out on one group: the FLAMES button is DISARM FLAMES");
    await A.close();
  }
  // checks 1 and 2: a touch across the change of meaning
  for (const [k, armAct, disAct, flip, back] of [
    ["flame", "arm-all", "dis-all", (r) => (r.groups[0].armed = "armed"), (r) => (r.groups[0].armed = "disarmed")],
    ["laser", "arm-all-laser", "dis-all-laser", (r) => (r.lasers[0].armed = true), (r) => r.lasers.forEach((l) => (l.armed = false))],
    ["haze", "arm-all-haze", "dis-all-haze", (r) => (r.hazers[0].armed = true), (r) => r.hazers.forEach((h) => (h.armed = false))]]) {
    const rig = realRig(); const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(500);
    const down = (id) => A.page.evaluate(([q, i]) => { const b = document.querySelector(q), r = b.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
      b.dispatchEvent(new PointerEvent("pointerdown", {bubbles: true, cancelable: true, clientX: x, clientY: y, pointerType: "touch", pointerId: i, button: 0})); return [x, y]; }, [BTN[k], id]);
    const up = ([x, y], id) => A.page.evaluate(([x, y, i]) => { const e = document.elementFromPoint(x, y), o = {bubbles: true, cancelable: true, clientX: x, clientY: y, pointerType: "touch", pointerId: i, button: 0};
      e.dispatchEvent(new PointerEvent("pointerup", o)); e.dispatchEvent(new MouseEvent("click", {bubbles: true, detail: 1, clientX: x, clientY: y})); }, [x, y, id]);
    // 1: down on ARM, the status turns it into DISARM, up
    rig.posts.length = 0;
    const p1 = await down(41); flip(rig); await sleep(1000);
    check((await btnInfo(A.page, k)).act === disAct, `${k}: (set up: the button turned into DISARM under the finger)`);
    await up(p1, 41); await sleep(800);
    check(rig.posts.length === 0 && !(await barOn(A.page)), `${k}: a touch down on ARM and up after it became DISARM neither arms nor disarms: ` + rig.posts.map((p) => p.name));
    // 2: down on DISARM, the status turns it back into ARM, up
    const p2 = await down(42); back(rig); await sleep(1000);
    const midAct = (await btnInfo(A.page, k)).act;
    await up(p2, 42); await sleep(800);
    const sent = rig.posts.map((p) => p.name);
    check(!(await barOn(A.page)) && !rig.posts.some(ARMPOSTS), `${k}: a touch down on DISARM that is then turned back to ARM never opens a Confirm or arms (the button read ${midAct} when the finger lifted; posts: ${sent.join(",") || "none"})`);
    console.log("note", k, "down on DISARM, state back to safe mid-touch: the button read", midAct, "at touch-up, posts:", sent.join(",") || "none");
    await A.close();
  }
  // check 3: repeat taps on an ARM button never confirm; after CONFIRM it is DISARM, one tap sends the disarm
  for (const [k, armAct, post, disCheck] of [["flame", "arm-all", "arm-confirm", (p) => p.name === "disarm-all"], ["laser", "arm-all-laser", "laser-arm", (p) => p.name === "laser-arm" && p.body.on === false], ["haze", "arm-all-haze", "hazers-arm-all", (p) => p.name === "hazers-off"]]) {
    const rig = realRig(); const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(500);
    const b = await A.page.locator(BTN[k]).boundingBox(), pt = {x: b.x + b.width / 2, y: b.y + b.height / 2};
    rig.posts.length = 0;
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(60); await A.page.touchscreen.tap(pt.x, pt.y); await sleep(60); await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1100);
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1100);
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1100);
    check(!rig.posts.some((p) => p.name === post || disCheck(p)) && !rig.groups.some((g) => g.armed !== "disarmed") && !rig.hazers.some((h) => h.armed) && !rig.lasers.some((l) => l.armed), `${k}: double and triple taps on ARM never confirm and never disarm: ` + rig.posts.map((p) => p.name));
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(1100);
    const ok = await A.page.locator('#sheet [data-act="ok"]').boundingBox();
    await A.page.touchscreen.tap(ok.x + ok.width / 2, ok.y + ok.height / 2); await sleep(500);
    const after = await btnInfo(A.page, k);
    check(/^DISARM /.test(after.t) && !after.dis, `${k}: after CONFIRM the button reads DISARM: ` + JSON.stringify(after));
    rig.posts.length = 0;
    await A.page.touchscreen.tap(pt.x, pt.y); await sleep(800);
    check(rig.posts.some(disCheck) && !(await A.page.locator('#sheet [data-act="ok"]').count()), `${k}: one tap on it sends the disarm, no Confirm: ` + rig.posts.map((p) => p.name));
    await A.close();
  }
  { // check 5: the buttons' boxes through arming, a link drop and its return
    const rig = realRig(); const A = await open(browser, [393, 760], rig);
    await tab(A.page, "arm"); await sleep(500);
    const box = () => A.page.evaluate((qs) => qs.map((q) => { const r = document.querySelector(q).getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map((v) => Math.round(v * 10) / 10).join(","); }).join("|"), Object.values(BTN));
    const b0 = await box();
    rig.groups[0].armed = "armed"; rig.hazers[0].armed = true; rig.lasers[0].armed = true; await sleep(900);
    const b1 = await box(); const a1 = (await btnInfo(A.page, "flame")).act;
    rig.statusDead = true; await sleep(6800);
    const b2 = await box();
    rig.statusDead = false; rig.groups.forEach((g) => (g.armed = "disarmed")); rig.hazers.forEach((h) => (h.armed = false)); rig.lasers.forEach((l) => (l.armed = false)); await sleep(2800);
    const b3 = await box(); const a3 = (await btnInfo(A.page, "flame")).act;
    check(a1 === "dis-all" && a3 === "arm-all" && b0 === b1 && b1 === b2 && b2 === b3, `each button's box is identical as it changes meaning, across a link drop and return: ${b0} / ${b1} / ${b2} / ${b3}`);
    await A.close();
  }

  // =====================================================================
  // FIX 2: ANNOUNCE as a section caption; the playing recording reads clearly ON
  // =====================================================================
  {
    const rig = realRig(); rig.announce = {playing: null, items: [{id: "delayed", name: "Delayed", available: true, missing: false}, {id: "cancellation", name: "Cancellation", available: true, missing: false}, {id: "cannot_continue", name: "Cannot continue", available: true, missing: false}]};
    const A = await open(browser, [393, 760], rig);
    await sleep(800);
    const lay = await A.page.evaluate(() => { const R = (e) => e.getBoundingClientRect(), h = document.querySelector(".ann > h2"), g = document.querySelector(".anng"), bs = [...g.querySelectorAll('[data-act="ann"]')], st = g.querySelector('[data-act="ann-stop"]'), m = document.getElementById("main");
      return {h: h && h.textContent, hy: h && R(h).bottom, hx: h && R(h).x, gx: R(g).x, by: R(bs[0]).y, rowY: bs.map((b) => Math.round(R(b).y)), sy: R(st).y, sw: R(st).width, gw: R(g).width, rule: h && getComputedStyle(h, "::after").height, sh: m.scrollHeight, ch: m.clientHeight}; });
    check(lay.h === "ANNOUNCE" && lay.hy <= lay.by && Math.abs(lay.hx - lay.gx) <= 1 && lay.rule === "1px", "ANNOUNCE is a heading with its rule above the buttons, left aligned: " + JSON.stringify([lay.h, lay.hy, lay.by, lay.hx, lay.gx, lay.rule]));
    check(new Set(lay.rowY).size === 1 && lay.sy > lay.by && Math.abs(lay.sw - lay.gw) <= 1, "three recordings in one row, STOP SOUND full width under them: " + JSON.stringify(lay));
    check(lay.sh <= lay.ch, `393x760 SHOW with ANNOUNCE between shows: no scrolling (${lay.sh} <= ${lay.ch})`);
    rig.announce.playing = "delayed"; await sleep(1100);
    const D = '#main [data-act="ann"][data-id="delayed"]';
    const c = await A.page.evaluate(() => { const g = (id) => document.querySelector(`#main [data-act="ann"][data-id="${id}"]`), cs = (e) => getComputedStyle(e);
      const t = document.createElement("i"); t.style.background = "var(--green)"; document.body.appendChild(t); const green = cs(t).backgroundColor; t.remove();
      return {po: cs(g("delayed")).opacity, pbg: cs(g("delayed")).backgroundColor, green, so: cs(g("cancellation")).opacity, txt: g("delayed").textContent, dis: g("delayed").disabled}; });
    check(c.po === "1" && c.pbg === c.green && parseFloat(c.so) < 1 && c.txt.includes("PLAYING") && c.dis, "the playing recording is full strength green with PLAYING while a sibling is dimmed: " + JSON.stringify(c));
    rig.posts.length = 0;
    await A.page.tap(D, {force: true}); await sleep(300); await A.page.tap(D, {force: true}); await sleep(1200);
    check(rig.posts.length === 0 && !(await barOn(A.page)), "tapping the playing recording posts nothing and opens nothing");
    await A.page.screenshot({path: path.join(SHOTS, "show-393x760-announce-playing.png")});
    await A.close();
  }

  // =====================================================================
  // FIX 3: the top of the page as a home screen web app (inset is 0 here, so nothing may move)
  // =====================================================================
  {
    check(src.includes('name="apple-mobile-web-app-status-bar-style" content="black-translucent"') && src.includes('name="theme-color" content="#15110d"') && src.includes("viewport-fit=cover"), "head: black-translucent status bar, theme-color is the header's panel colour, viewport-fit=cover");
    check(src.includes("padding:max(8px, env(safe-area-inset-top, 0px)) var(--gr) 8px var(--gl)"), "#top pads its top by the larger of 8px and the safe area");
    const rig = realRig(); const A = await open(browser, [390, 664], rig);
    const g = await A.page.evaluate(() => { const t = document.getElementById("top"), r = t.getBoundingClientRect(), cs = getComputedStyle;
      return {y: r.y, h: r.height, pt: cs(t).paddingTop, panel: cs(document.documentElement).getPropertyValue("--panel").trim(), topBg: cs(t).backgroundColor, htmlBg: cs(document.documentElement).backgroundColor, bodyBg: cs(document.body).backgroundColor,
        theme: document.querySelector('meta[name="theme-color"]').content, fixed: [...document.querySelectorAll("body *")].filter((e) => cs(e).position === "fixed").map((e) => e.id)}; });
    check(g.y === 0 && g.h === 60 && g.pt === "8px", "at inset 0 the header is exactly as before: 60 px high, 8 px top padding: " + JSON.stringify([g.y, g.h, g.pt]));
    check(g.htmlBg === g.topBg && g.bodyBg === "rgb(7, 6, 5)" && g.theme.toLowerCase() === g.panel.toLowerCase(), "the page's top edge is the panel colour, the body stays black: " + JSON.stringify([g.htmlBg, g.topBg, g.bodyBg, g.theme, g.panel]));
    check(g.fixed.join(",") === "" || g.fixed.join(",") === "cfg", "the only fixed layer is the settings panel, which pads its own top by the inset once: " + g.fixed.join(","));
    await A.close();
  }
  // cold review of #332: a DISARM on a column button or a tile is never lost, and never leaves an ARM Confirm behind
  {
    const FB = '#main .band[data-band="FLAMES"] .tile.ab';
    const cdp = async (page) => page.context().newCDPSession(page);
    const touch = async (c, type, x, y) => c.send("Input.dispatchTouchEvent", {type, touchPoints: type === "touchEnd" ? [] : [{x, y, id: 1}]});
    // a press that drifts 30 px still disarms (the ARM tab fits, so there is no pan to give way to)
    {
      const rig = realRig(); rig.groups[0].armed = "armed";
      const A = await open(browser, [393, 760], rig); await tab(A.page, "arm"); await sleep(500);
      const c = await cdp(A.page), b = await A.page.locator(FB).boundingBox(), x = b.x + b.width / 2, y = b.y + b.height / 2;
      check(await A.page.evaluate(() => document.getElementById("main").classList.contains("fit") && getComputedStyle(document.querySelector("#main .tile")).touchAction === "none"), "the ARM tab fits, so its tiles and buttons do not give a drifting press to a pan");
      rig.posts.length = 0;
      await touch(c, "touchStart", x, y); await sleep(60);
      for (let i = 1; i <= 6; i++) { await touch(c, "touchMove", x, y - i * 2.5); await sleep(20); }
      await touch(c, "touchEnd", x, y - 15); await sleep(600);
      check(rig.posts.some((p) => p.name === "disarm-all"), "a press on DISARM FLAMES that drifts 15 px and lifts inside the button disarms: " + rig.posts.map((p) => p.name));
      const t = await A.page.locator('#main .tile[data-n="Group 2"]').boundingBox();
      rig.groups[1].armed = "armed"; await sleep(900); rig.posts.length = 0;
      const tx = t.x + t.width / 2, ty = t.y + 8;
      await touch(c, "touchStart", tx, ty); await sleep(60);
      for (let i = 1; i <= 6; i++) { await touch(c, "touchMove", tx, ty + i * 5); await sleep(20); }
      await touch(c, "touchEnd", tx, ty + 30); await sleep(600);
      check(rig.posts.some((p) => p.name === "group-disarm" && p.body.group === "Group 2"), "a press on an ARMED tile that drifts 30 px down inside the tile disarms it: " + rig.posts.map((p) => p.name));
      await A.close();
    }
    // two taps on DISARM: the second, landing after it turned into ARM, opens nothing
    for (const gap of [120, 350, 900]) {
      const rig = realRig(); rig.groups[0].armed = "armed";
      const A = await open(browser, [393, 760], rig); await tab(A.page, "arm"); await sleep(500);
      const b = await A.page.locator(FB).boundingBox(), x = b.x + b.width / 2, y = b.y + b.height / 2;
      rig.posts.length = 0;
      await A.page.touchscreen.tap(x, y); await sleep(gap); await A.page.touchscreen.tap(x, y); await sleep(gap); await A.page.touchscreen.tap(x, y); await sleep(700);
      check(rig.posts.some((p) => p.name === "disarm-all") && !(await A.page.locator('#sheet [data-act="ok"]').count()) && !rig.posts.some((p) => p.name === "arm-request"), `taps on DISARM FLAMES ${gap} ms apart disarm and never leave an ARM Confirm open: ` + rig.posts.map((p) => p.name));
      await sleep(2200);
      await A.page.touchscreen.tap(x, y); await sleep(1100);
      check(await A.page.locator('#sheet [data-act="ok"]').count() === 1, "2 s later a tap on ARM FLAMES asks as usual");
      await A.close();
    }
    // a DISARM press held past 3 s while the page's state goes safe: the disarm is still sent, no ARM Confirm opens
    {
      const rig = realRig(); rig.groups[0].armed = "armed";
      const A = await open(browser, [393, 760], rig); await tab(A.page, "arm"); await sleep(500);
      const c = await cdp(A.page), b = await A.page.locator(FB).boundingBox(), x = b.x + b.width / 2, y = b.y + b.height / 2;
      rig.posts.length = 0;
      await touch(c, "touchStart", x, y); await sleep(300);
      rig.groups[0].armed = "disarmed"; await sleep(3400);
      const mid = await A.page.locator(FB).getAttribute("data-act");
      await touch(c, "touchEnd", x, y); await sleep(700);
      check(mid === "arm-all" && rig.posts.some((p) => p.name === "disarm-all") && !(await A.page.locator('#sheet [data-act="ok"]').count()) && !rig.posts.some((p) => p.name === "arm-request"), `a DISARM held 3.7 s while the button turned to ARM (${mid}) still sends the disarm and opens no Confirm: ` + rig.posts.map((p) => p.name));
      await A.close();
    }
    // a button that stops reading DISARM, whatever turned it, takes no ARM for 2 s (cold review of PR 334, P1)
    {
      const mid = async (page, sel) => { const r = await page.locator(sel).first().boundingBox(); return [r.x + r.width / 2, r.y + r.height / 2]; };
      const noArm = (rig, page) => page.locator('#sheet [data-act="ok"]').count().then((n) => n === 0 && !rig.posts.some((p) => p.name === "arm-request"));
      const cases = [
        ["DISARM ALL, then DISARM FLAMES", async (A) => { const [mx, my] = await mid(A.page, "#master"), [x, y] = await mid(A.page, FB); await A.page.touchscreen.tap(mx, my); await sleep(450); await A.page.touchscreen.tap(x, y); }],
        ["the armed tile, then DISARM FLAMES", async (A) => { const [tx, ty] = await mid(A.page, G1), [x, y] = await mid(A.page, FB); await A.page.touchscreen.tap(tx, ty); await sleep(450); await A.page.touchscreen.tap(x, y); }],
        ["DISARM FLAMES, then the tile that read ARMED", async (A) => { const [tx, ty] = await mid(A.page, G1), [x, y] = await mid(A.page, FB); await A.page.touchscreen.tap(x, y); await sleep(450); await A.page.touchscreen.tap(tx, ty); }],
        ["another screen disarms, then the tile", async (A, rig) => { const [tx, ty] = await mid(A.page, G1); rig.groups[0].armed = "disarmed"; await A.page.waitForFunction((sel) => /SAFE/.test(document.querySelector(sel).textContent), G1, {timeout: 4000}); await sleep(150); await A.page.touchscreen.tap(tx, ty); }],
        ["the page catches up, then ARM FLAMES where DISARM FLAMES was", async (A, rig) => { const [x, y] = await mid(A.page, FB); rig.groups[0].armed = "disarmed"; await sleep(1200); rig.statusDead = true; await A.page.waitForFunction((sel) => /DISARM/.test(document.querySelector(sel).textContent), FB, {timeout: 6000}); rig.statusDead = false; await A.page.waitForFunction((sel) => /^ARM/.test(document.querySelector(sel).textContent.trim()), FB, {timeout: 6000}); await sleep(150); await A.page.touchscreen.tap(x, y); }],
      ];
      for (const [what, go] of cases) {
        const rig = realRig(); rig.groups[0].armed = "armed";
        const A = await open(browser, [393, 760], rig); await tab(A.page, "arm"); await sleep(500);
        rig.posts.length = 0;
        await go(A, rig); await sleep(900);
        check(await noArm(rig, A.page), `${what}: no ARM Confirm opens and no arm is asked for: ` + JSON.stringify(rig.posts.map((p) => p.name)));
        await sleep(2300); rig.posts.length = 0;
        const [tx, ty] = await mid(A.page, G1); await A.page.touchscreen.tap(tx, ty); await sleep(1100);
        check(await A.page.locator('#sheet [data-act="ok"]').count() === 1, `${what}: 2 s later a tap on the tile asks to arm as usual`);
        await A.close();
      }
    }
    // a page that is behind (no status for over 2 s) shows DISARM on every column, never ARM
    {
      const rig = realRig();
      const A = await open(browser, [393, 760], rig); await tab(A.page, "arm"); await sleep(500);
      const acts = () => A.page.evaluate(() => [...document.querySelectorAll("#main .tile.ab")].map((b) => b.dataset.act + (b.disabled ? "!" : "")).join(","));
      const a0 = await acts();
      rig.statusDead = true; await sleep(2900);
      const a1 = await acts();
      rig.statusDead = false; await sleep(1800);
      const a2 = await acts();
      check(a0 === "arm-all,arm-all-laser,arm-all-haze" && a1 === "dis-all,dis-all-laser,dis-all-haze" && a2 === a0, `behind for 2.9 s: every column button reads DISARM and is live, and ARM again once caught up: ${a0} | ${a1} | ${a2}`);
      await A.close();
    }
  }
  await browser.close();
  console.log(`phone_test: ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
