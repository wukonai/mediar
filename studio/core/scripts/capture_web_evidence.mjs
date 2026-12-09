#!/usr/bin/env node
/**
 * capture_web_evidence.mjs — Zero-dependency headless Chrome CDP official web evidence capturer.
 *
 * Launches local Chrome/Chromium via CDP, navigates to an official URL, dismisses cookie/onboarding
 * popups & floating feedback toasts, optionally highlights matching text on the live DOM in yellow
 * highlighter, and crops tightly to a target CSS selector (or clean retina viewport PNG).
 */
import { spawn } from "node:child_process";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const WIN_DIRS = [process.env.PROGRAMFILES, process.env["PROGRAMFILES(X86)"], process.env.LOCALAPPDATA].filter(Boolean);
const MEDIAR_HOME = process.env.MEDIAR_HOME || path.join(os.homedir(), ".mediar");
const CHROME_CANDIDATES = [
  process.env.MEDIAR_CHROME_BIN,
  process.env.CHROME_BIN,
  process.env.MEDIAR_RUNTIME_ROOT ? path.join(process.env.MEDIAR_RUNTIME_ROOT, "chromium", "chrome") : null,
  path.join(MEDIAR_HOME, "runtime", "chromium", "chrome"),
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  ...WIN_DIRS.map((d) => path.win32.join(d, "Google", "Chrome", "Application", "chrome.exe")),
  ...WIN_DIRS.map((d) => path.win32.join(d, "Microsoft", "Edge", "Application", "msedge.exe")),
  "/Applications/Chromium.app/Contents/MacOS/Chromium",
  "google-chrome",
  "chromium",
].filter(Boolean);

async function findChrome() {
  for (const cand of CHROME_CANDIDATES) {
    if (!cand) continue;
    if (cand.includes("/") || cand.includes("\\")) {
      try { await fs.access(cand); return cand; } catch {}
    } else {
      return cand;
    }
  }
  throw new Error("未找到本机 Chrome / Chromium 可执行文件");
}

function parseArgs(argv) {
  const out = { width: 1440, height: 960, scale: 2.0, waitMs: 2500, dismissPopups: true };
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i];
    if (k === "--url") out.url = argv[++i];
    else if (k === "--out") out.out = argv[++i];
    else if (k === "--selector") out.selector = argv[++i];
    else if (k === "--highlight") out.highlight = argv[++i];
    else if (k === "--width") out.width = Number(argv[++i]);
    else if (k === "--height") out.height = Number(argv[++i]);
    else if (k === "--scale") out.scale = Number(argv[++i]);
    else if (k === "--wait-ms") out.waitMs = Number(argv[++i]);
    else if (k === "--no-dismiss") out.dismissPopups = false;
  }
  if (!out.url || !out.out) throw new Error("需要 --url 与 --out 参数");
  return out;
}

class CDPClient {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.id = 0;
    this.pending = new Map();
  }
  async connect() {
    this.ws = new WebSocket(this.wsUrl);
    await new Promise((resolve, reject) => {
      this.ws.addEventListener("open", resolve, { once: true });
      this.ws.addEventListener("error", reject, { once: true });
    });
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(String(ev.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message || JSON.stringify(msg.error)));
        else resolve(msg.result || {});
      }
    });
  }
  send(method, params = {}, sessionId = undefined) {
    const id = ++this.id;
    const payload = { id, method, params };
    if (sessionId) payload.sessionId = sessionId;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify(payload));
    });
  }
  close() {
    try { this.ws.close(); } catch {}
  }
}

async function main() {
  const cfg = parseArgs(process.argv.slice(2));
  const chromeBin = await findChrome();
  const userDir = await fs.mkdtemp(path.join(os.tmpdir(), "mediar_ev_chrome_"));
  const proc = spawn(chromeBin, [
    "--headless=new",
    "--remote-debugging-port=0",
    `--user-data-dir=${userDir}`,
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-gpu-sandbox",
    "--hide-scrollbars",
    "--mute-audio",
    "--force-color-profile=srgb",
    "about:blank",
  ], { stdio: ["ignore", "pipe", "pipe"] });

  try {
    const wsUrl = await new Promise((resolve, reject) => {
      let stderr = "";
      const timer = setTimeout(() => reject(new Error("Chrome 启动超时: " + stderr)), 30000);
      const poll = setInterval(async () => {
        try {
          const [port, wsPath] = (await fs.readFile(path.join(userDir, "DevToolsActivePort"), "utf-8")).split(/\r?\n/);
          if (port && wsPath) { clearTimeout(timer); clearInterval(poll); resolve(`ws://127.0.0.1:${port.trim()}${wsPath.trim()}`); }
        } catch {}
      }, 100);
      proc.stderr.on("data", (d) => {
        stderr += d.toString();
        const m = stderr.match(/DevTools listening on (ws:\/\/[^\s]+)/);
        if (m) { clearTimeout(timer); clearInterval(poll); resolve(m[1]); }
      });
    });

    const cdp = new CDPClient(wsUrl);
    await cdp.connect();
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    await cdp.send("Page.enable", {}, sessionId);
    await cdp.send("Runtime.enable", {}, sessionId);
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: cfg.width, height: cfg.height, deviceScaleFactor: cfg.scale, mobile: false,
    }, sessionId);

    await cdp.send("Page.navigate", { url: cfg.url }, sessionId);
    await new Promise((r) => setTimeout(r, Math.max(800, cfg.waitMs)));

    const prepExpr = `(function() {
      let dismissed = 0;
      if (${JSON.stringify(cfg.dismissPopups)}) {
        const btnWords = ["我知道了", "知道了", "同意", "接受", "关闭", "Accept", "Got it", "Close"];
        for (const el of document.querySelectorAll("button, [role='button'], a")) {
          const tx = (el.innerText || "").trim();
          if (tx && tx.length <= 12 && btnWords.some((w) => tx === w || tx.includes(w))) {
            const st = getComputedStyle(el);
            if (st.display !== "none" && st.visibility !== "hidden") {
              try { el.click(); dismissed++; } catch {}
            }
          }
        }
        for (const el of document.querySelectorAll("*")) {
          const st = getComputedStyle(el);
          if ((st.position === "fixed" || st.position === "sticky") && parseInt(st.zIndex || "0", 10) >= 50) {
            const r = el.getBoundingClientRect();
            if (r.height < 420 && r.width < 520 && (r.bottom > window.innerHeight - 160 || r.right > window.innerWidth - 160)) {
              el.style.display = "none";
              dismissed++;
            }
          }
        }
      }
      let hlCount = 0;
      let firstHlEl = null;
      const needle = ${JSON.stringify(cfg.highlight || "")}.trim();
      if (needle) {
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        const hits = [];
        let node;
        while ((node = walker.nextNode())) {
          if (node.nodeValue && node.nodeValue.includes(needle)) hits.push(node);
        }
        for (const tn of hits.slice(0, 6)) {
          const p = tn.parentElement;
          if (!p || ["SCRIPT", "STYLE"].includes(p.tagName)) continue;
          p.style.backgroundColor = "rgba(255, 224, 51, 0.58)";
          p.style.outline = "3px solid #DC2626";
          p.style.borderRadius = "4px";
          hlCount++;
          if (!firstHlEl) firstHlEl = p;
        }
      }
      let clip = null;
      const sel = ${JSON.stringify(cfg.selector || "")}.trim();
      if (sel) {
        const target = document.querySelector(sel);
        if (target) {
          // Hide sticky top navbars when cropping an inner table/article so nothing overlaps the evidence
          for (const nav of document.querySelectorAll("nav, header")) {
            const st = getComputedStyle(nav);
            if (st.position === "fixed" || st.position === "sticky") nav.style.display = "none";
          }
          const r = target.getBoundingClientRect();
          const absX = r.left + window.scrollX;
          const absY = r.top + window.scrollY;
          if (r.width > 80 && r.height > 60) {
            let cy = Math.max(0, absY - 16);
            let ch = Math.min(1400, r.height + 32);
            if (firstHlEl && r.height > 760) {
              const hr = firstHlEl.getBoundingClientRect();
              const hAbsY = hr.top + window.scrollY;
              cy = Math.max(absY - 12, hAbsY - 260);
              ch = Math.min(absY + r.height + 24 - cy, 680);
            }
            clip = { x: Math.max(0, absX - 16), y: cy, width: Math.min(cfgW, r.width + 32), height: Math.max(240, ch), scale: 1 };
          }
        }
      }
      return { title: document.title || "", dismissed, hlCount, clip };
    })()`.replace("cfgW", String(cfg.width));

    const evalRes = await cdp.send("Runtime.evaluate", { expression: prepExpr, returnByValue: true }, sessionId);
    const meta = (evalRes.result && evalRes.result.value) || {};
    await new Promise((r) => setTimeout(r, 350));

    const shotParams = { format: "png", fromSurface: true, captureBeyondViewport: Boolean(meta.clip) };
    if (meta.clip) shotParams.clip = meta.clip;
    const { data } = await cdp.send("Page.captureScreenshot", shotParams, sessionId);
    await fs.mkdir(path.dirname(path.resolve(cfg.out)), { recursive: true });
    await fs.writeFile(cfg.out, Buffer.from(data, "base64"));
    cdp.close();
    console.log(JSON.stringify({ ok: true, out: path.resolve(cfg.out), title: meta.title || "", dismissed_popups: meta.dismissed || 0, highlighted_matches: meta.hlCount || 0, clipped: Boolean(meta.clip) }));
  } finally {
    try { proc.kill("SIGTERM"); } catch {}
    await fs.rm(userDir, { recursive: true, force: true }).catch(() => {});
  }
}

main().catch((err) => {
  console.error(JSON.stringify({ ok: false, error: String(err && err.message || err) }));
  process.exit(1);
});
