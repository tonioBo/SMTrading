/**
 * TV layout check: every TV screen of the «SMTrading TV» app (tv-app.html, src/tvapp) with
 * heavy data (scripts/tv-fixtures.mjs), at 1920×1080 and 1280×720 (the Tizen web app's
 * usual CSS viewports). For each one it saves a screenshot and reports:
 *   - the page wider or taller than the screen (scrollWidth / scrollHeight);
 *   - any element past the right or bottom edge of the screen (inside a slow-scroll box
 *     only the right edge counts: the bottom scrolls by design);
 *   - any element cut on the right by a box that hides its overflow without an ellipsis
 *     (text that just stops at a panel's edge);
 *   - numbers (.num) that do not fit their own box.
 * Exit code 1 when something overflows.
 *
 *   npm run check:tv-layout -- [--out DIR] [--tag NAME] …   (default DIR: <tmp>/smt-tv-shots)
 *   node scripts/tv-overflow.mjs [--out DIR] [--tag NAME] [--screens a,b] [--sizes 1920x1080,1280x720]
 *
 * Playwright's chromium needs libnss3, libnspr4 and libasound2 on the machine (without
 * root: `apt-get download` them, `dpkg-deb -x` into a folder, LD_LIBRARY_PATH=<it>/usr/lib/x86_64-linux-gnu).
 * It starts its own Vite dev server on the TV app's config and answers every
 * /api/tv-display/* call itself: no backend, no TV.
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";
import { createServer } from "vite";
import { SCREENS, selection } from "./tv-fixtures.mjs";

const WEB = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const args = process.argv.slice(2);
const opt = (name, def) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : def;
};
// default outside the repository: screenshots are never committed
const OUT = path.resolve(opt("out", path.join(os.tmpdir(), "smt-tv-shots")));
const TAG = opt("tag", "");
const ONLY = opt("screens", "") ? opt("screens").split(",") : Object.keys(SCREENS);
const SIZES = opt("sizes", "1920x1080,1280x720")
  .split(",")
  .map((s) => s.split("x").map(Number));

fs.mkdirSync(OUT, { recursive: true });

/** runs in the page: what leaves the screen or is cut on the right */
function inspect() {
  const W = window.innerWidth;
  const H = window.innerHeight;
  const doc = document.documentElement;
  const out = { scroll: { w: doc.scrollWidth, h: doc.scrollHeight, W, H }, issues: [], boxes: [] };
  const desc = (el) => {
    const cls = typeof el.className === "string" ? el.className.split(/\s+/).slice(0, 4).join(".") : "";
    const sec = el.closest("section[aria-label]")?.getAttribute("aria-label");
    const text = (el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 70);
    return `${sec ? `[${sec}] ` : ""}<${el.tagName.toLowerCase()}${cls ? "." + cls : ""}> «${text}»`;
  };
  /** the boxes that hide what passes their edge, nearest first */
  const clippers = (el) => {
    const out = [];
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (cs.overflowX !== "visible") out.push({ el: p, rect: p.getBoundingClientRect(), ellipsis: cs.textOverflow === "ellipsis" });
    }
    return out;
  };
  const root = document.querySelector("#root");
  const all = root ? root.querySelectorAll("*") : [];
  const seen = new Set();
  for (const el of all) {
    if (el.closest("svg") && el.tagName.toLowerCase() !== "svg") continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden" || cs.position === "fixed") continue;
    const inScroll = el.closest("[data-autoscroll] > div");
    const kinds = [];
    const clip = clippers(el);
    // what is visible of it: its box within every box that clips it
    const visibleRight = Math.min(r.right, ...clip.map((c) => c.rect.right));
    if (visibleRight > W + 1) kinds.push(`destra +${Math.round(visibleRight - W)}px`);
    if (!inScroll && r.bottom > H + 1) kinds.push(`sotto +${Math.round(r.bottom - H)}px`);
    // the first box it passes on the right: with «…» it is meant, without it the text is cut
    const first = clip.find((c) => r.right > c.rect.right + 1 && r.left < c.rect.right);
    if (first && !first.ellipsis) kinds.push(`tagliato a destra +${Math.round(r.right - first.rect.right)}px`);
    if (el.classList.contains("num") && el.scrollWidth > el.clientWidth + 1 && cs.display !== "inline") kinds.push(`numero tagliato (${el.scrollWidth}>${el.clientWidth})`);
    if (cs.textOverflow === "ellipsis" && el.classList.contains("num") && el.scrollWidth > el.clientWidth + 1) kinds.push("numero con puntini");
    if (kinds.length === 0) continue;
    // report the outermost offender only (its children follow it out)
    let p = el.parentElement;
    let parentFlagged = false;
    while (p) {
      if (seen.has(p)) {
        parentFlagged = true;
        break;
      }
      p = p.parentElement;
    }
    seen.add(el);
    if (!parentFlagged) out.issues.push(`${kinds.join(", ")}: ${desc(el)}`);
  }
  for (const b of document.querySelectorAll("[data-autoscroll]")) {
    const inner = b.firstElementChild;
    const label = b.getAttribute("aria-label") || b.closest("section[aria-label]")?.getAttribute("aria-label") || "?";
    out.boxes.push({ label, state: b.getAttribute("data-autoscroll"), box: b.clientHeight, content: inner ? inner.offsetHeight : 0, width: b.clientWidth, contentWidth: inner ? inner.scrollWidth : 0 });
  }
  return out;
}

const server = await createServer({
  root: WEB,
  configFile: path.join(WEB, "vite.tv-app.config.ts"),
  logLevel: "error",
  // node_modules may be a link to a shared folder (the fonts are served from there)
  server: { host: "127.0.0.1", port: 5391, strictPort: false, fs: { strict: false } },
});
await server.listen();
const base = server.resolvedUrls.local[0].replace(/\/$/, "");
const origin = new URL(base).origin;

const browser = await chromium.launch();
let failures = 0;
const report = [];
try {
  for (const [w, h] of SIZES) {
    for (const key of ONLY) {
      const ctx = await browser.newContext({ viewport: { width: w, height: h }, reducedMotion: "reduce", locale: "it-IT", timezoneId: "Europe/Rome" });
      await ctx.addInitScript(
        ([o]) => {
          localStorage.setItem("smt.tvapp.base", o);
          localStorage.setItem("smt.tvapp.token", "token-di-prova");
        },
        [origin],
      );
      const page = await ctx.newPage();
      await page.route("**/api/tv-display/**", (route) => {
        const u = new URL(route.request().url());
        const name = u.pathname.replace("/api/tv-display/", "");
        const body = name === "selection" ? selection(key) : SCREENS[name];
        if (!body) return route.fulfill({ status: 404, body: "{}" });
        return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
      });
      await page.goto(`${base}/tv-app.html`);
      await page.waitForSelector("main");
      await page.waitForFunction(() => {
        const m = document.querySelector("main");
        return m && !/Caricamento…|Dati non disponibili/.test(m.textContent || "") && m.textContent.trim().length > 0;
      }, null, { timeout: 15_000 }).catch(() => {});
      // the legend in the footer goes away after 12 s: measure with and without it
      await page.waitForTimeout(800);
      const name = `${TAG ? TAG + "-" : ""}${key}-${w}x${h}.png`;
      await page.screenshot({ path: path.join(OUT, name) });
      const res = await page.evaluate(inspect);
      const pageWide = res.scroll.w > res.scroll.W || res.scroll.h > res.scroll.H;
      const issues = [...(pageWide ? [`pagina ${res.scroll.w}×${res.scroll.h} su ${res.scroll.W}×${res.scroll.H}`] : []), ...res.issues];
      if (issues.length) failures++;
      report.push({ screen: key, size: `${w}x${h}`, shot: path.join(OUT, name), issues, boxes: res.boxes });
      await ctx.close();
    }
  }
} finally {
  await browser.close();
  await server.close();
}

for (const r of report) {
  console.log(`\n== ${r.screen} ${r.size}: ${r.issues.length ? `${r.issues.length} problemi` : "ok"}  (${r.shot})`);
  for (const i of r.issues.slice(0, 25)) console.log(`   ✗ ${i}`);
  if (r.issues.length > 25) console.log(`   … e altri ${r.issues.length - 25}`);
  for (const b of r.boxes) console.log(`   scroll ${b.state.padEnd(3)} ${b.label}: contenuto ${b.content}px in ${b.box}px, largo ${b.contentWidth}/${b.width}px`);
}
fs.writeFileSync(path.join(OUT, `${TAG ? TAG + "-" : ""}report.json`), JSON.stringify(report, null, 2));
console.log(`\n${failures ? `${failures} schermate fuori misura` : "tutte le schermate entrano nello schermo"}`);
process.exit(failures ? 1 : 0);
