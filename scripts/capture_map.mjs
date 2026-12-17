// Capture a full-resolution PNG of the web map with headless Chrome (no extra packages).
//
// Usage:
//   node scripts/capture_map.mjs --out outputs/screenshots/live_map.png \
//     [--url https://ahotimski00.github.io/chm-3dep/] [--lon -78.14 --lat 38.89 --res 2] \
//     [--hover 900,420] [--layer chm|change] [--theme light|dark] [--width 1280 --height 800]
//
// It opens the page, sets the view, moves the pointer so the height readout shows a real
// value, waits for the map to finish drawing, and saves a screenshot.

import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

const CHROME = process.env.CHROME_PATH
  || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const PORT = 9333;

function parseArgs(argv) {
  const a = {
    url: "https://ahotimski00.github.io/chm-3dep/",
    out: "outputs/screenshots/live_map.png",
    width: 1280, height: 800, theme: "light", layer: "chm",
    lon: null, lat: null, res: null, hover: null,
  };
  for (let i = 2; i < argv.length; i += 2) a[argv[i].replace(/^--/, "")] = argv[i + 1];
  for (const k of ["width", "height", "lon", "lat", "res"]) if (a[k] !== null) a[k] = Number(a[k]);
  if (a.hover) a.hover = a.hover.split(",").map(Number);
  return a;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitForJson(url, tries = 50) {
  for (let i = 0; i < tries; i++) {
    try {
      const r = await fetch(url, { method: url.includes("/json/new") ? "PUT" : "GET" });
      if (r.ok) return await r.json();
    } catch { /* Chrome still starting */ }
    await sleep(200);
  }
  throw new Error(`No answer from ${url}`);
}

function cdp(wsUrl) {
  const ws = new WebSocket(wsUrl);
  let id = 0;
  const pending = new Map();
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      msg.error ? reject(new Error(msg.error.message)) : resolve(msg.result);
    }
  };
  const ready = new Promise((r) => { ws.onopen = r; });
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const n = ++id;
    pending.set(n, { resolve, reject });
    ws.send(JSON.stringify({ id: n, method, params }));
  });
  return { ready, send, close: () => ws.close() };
}

async function evaluate(send, expression) {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text + " " + JSON.stringify(r.exceptionDetails.exception?.description ?? ""));
  return r.result.value;
}

async function main() {
  const a = parseArgs(process.argv);
  const profile = mkdtempSync(join(tmpdir(), "chm-capture-"));
  const chrome = spawn(CHROME, [
    "--headless=new", `--remote-debugging-port=${PORT}`, `--user-data-dir=${profile}`,
    `--window-size=${a.width},${a.height}`, "--hide-scrollbars", "--no-first-run",
    "--enable-unsafe-swiftshader", "about:blank",
  ], { stdio: "ignore" });
  try {
    await waitForJson(`http://127.0.0.1:${PORT}/json/version`);
    const target = await waitForJson(`http://127.0.0.1:${PORT}/json/new?about:blank`);
    const { ready, send, close } = cdp(target.webSocketDebuggerUrl);
    await ready;
    await send("Page.enable");
    await send("Emulation.setDeviceMetricsOverride", {
      width: a.width, height: a.height, deviceScaleFactor: 1, mobile: false,
    });
    await send("Emulation.setEmulatedMedia", {
      features: [{ name: "prefers-color-scheme", value: a.theme }],
    });
    await send("Page.navigate", { url: a.url });
    await evaluate(send, `new Promise((res, rej) => { const t0 = Date.now();
      (function poll() { if (window.chmMap) return res(true);
        if (Date.now() - t0 > 30000) return rej(new Error("map did not load")); setTimeout(poll, 200); })(); })`);
    const view = await evaluate(send, `(async () => {
      const m = window.chmMap;
      // The page swaps in the COG's own view after the first draw; set ours after that.
      await new Promise(r => m.once("rendercomplete", r));
      const v = m.getView();
      if (${a.lon !== null && a.lat !== null}) v.setCenter(ol.proj.fromLonLat([${a.lon}, ${a.lat}]));
      if (${a.res !== null}) v.setResolution(${a.res});
      if ("${a.layer}" === "change") document.querySelector('[data-layer="change"]').click();
      await new Promise(r => m.once("rendercomplete", r));
      return { res: v.getResolution(), center: ol.proj.toLonLat(v.getCenter()) };
    })()`);
    if (a.hover) {
      await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: a.hover[0], y: a.hover[1] });
      await sleep(400);
    }
    await sleep(1500); // let late tiles and the readout settle
    const readout = await evaluate(send, `document.getElementById("readout").textContent`);
    const shot = await send("Page.captureScreenshot", { format: "png" });
    mkdirSync(dirname(a.out), { recursive: true });
    writeFileSync(a.out, Buffer.from(shot.data, "base64"));
    console.log(`${a.out}  view ${JSON.stringify(view)}  readout "${readout}"`);
    close();
  } finally {
    chrome.kill();
    await sleep(300);
    rmSync(profile, { recursive: true, force: true });
  }
}

main().catch((e) => { console.error(e.message); process.exit(1); });
