#!/usr/bin/env node
/**
 * capture_web_evidence.mjs — Zero-dependency headless Chrome CDP official web evidence capturer.
 *
 * Launches local Chrome/Chromium via CDP, navigates to an official URL, dismisses cookie/onboarding
 * popups & floating feedback toasts, optionally highlights matching text on the live DOM in yellow
 * highlighter, and crops tightly to a target CSS selector (or clean retina viewport PNG).
 */
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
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
  const out = {
    width: 1440,
    height: 960,
    scale: 2.0,
    waitMs: 2500,
    timeoutMs: 45000,
    dismissPopups: true,
  };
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
    else if (k === "--timeout-ms") out.timeoutMs = Number(argv[++i]);
    else if (k === "--ready-selector") out.readySelector = argv[++i];
    else if (k === "--no-dismiss") out.dismissPopups = false;
  }
  if (!out.url || !out.out) throw new Error("需要 --url 与 --out 参数");
  if (!Number.isFinite(out.waitMs) || out.waitMs < 0) throw new Error("--wait-ms 不能小于 0");
  if (!Number.isFinite(out.timeoutMs) || out.timeoutMs < 1000) throw new Error("--timeout-ms 不能小于 1000");
  if (out.waitMs + 1000 > out.timeoutMs) throw new Error("--wait-ms 必须比 --timeout-ms 至少短 1000ms");
  return out;
}

class CDPClient {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.id = 0;
    this.pending = new Map();
    this.mainStatus = 0; // 主文档最后一次响应的 HTTP 状态（跳转后取最后一个）
  }
  async connect() {
    this.ws = new WebSocket(this.wsUrl);
    await new Promise((resolve, reject) => {
      this.ws.addEventListener("open", resolve, { once: true });
      this.ws.addEventListener("error", reject, { once: true });
    });
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(String(ev.data));
      // 只认顶层框架的文档响应（页面目标的主框架 id 就是 targetId）
      if (msg.method === "Network.responseReceived" && msg.params && msg.params.type === "Document"
          && msg.params.frameId === this.mainFrameId) {
        this.mainStatus = Number(msg.params.response && msg.params.response.status) || 0;
      }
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

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function withTimeout(promise, timeoutMs, label) {
  let timer;
  try {
    return await Promise.race([
      promise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error(`${label} 超时（${timeoutMs}ms）`)), timeoutMs);
      }),
    ]);
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function evaluatePage(cdp, expression, sessionId, timeoutMs, label) {
  const result = await withTimeout(
    cdp.send("Runtime.evaluate", { expression, returnByValue: true }, sessionId),
    timeoutMs,
    label,
  );
  if (result.exceptionDetails) {
    throw new Error(`${label} 失败: ${result.exceptionDetails.text || "页面脚本异常"}`);
  }
  return (result.result && result.result.value) || {};
}

async function waitForReady(cdp, sessionId, cfg) {
  const deadline = cfg.deadline;
  const selector = JSON.stringify((cfg.readySelector || "").trim());
  const expression = `(function() {
    const selector = ${selector};
    return {
      readyState: document.readyState,
      selectorFound: !selector || Boolean(document.querySelector(selector)),
      href: location.href,
    };
  })()`;
  let last = {};
  while (Date.now() < deadline) {
    last = await evaluatePage(cdp, expression, sessionId, Math.min(5000, Math.max(1, deadline - Date.now())), "页面就绪检查");
    if (last.readyState !== "loading" && last.selectorFound) return last;
    await sleep(Math.min(200, Math.max(25, deadline - Date.now())));
  }
  if (cfg.readySelector && !last.selectorFound) {
    throw new Error(`页面就绪检查失败：未找到 ready_selector ${cfg.readySelector}`);
  }
  throw new Error(`页面就绪检查失败：readyState=${last.readyState || "unknown"}`);
}

async function main() {
  const cfg = parseArgs(process.argv.slice(2));
  cfg.deadline = Date.now() + cfg.timeoutMs;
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
      let settled = false;
      const remaining = () => Math.max(1, cfg.deadline - Date.now());
      const timer = setTimeout(() => {
        settled = true;
        clearInterval(poll);
        reject(new Error("Chrome 启动超时: " + stderr));
      }, remaining());
      const poll = setInterval(async () => {
        if (settled) return;
        try {
          const [port, wsPath] = (await fs.readFile(path.join(userDir, "DevToolsActivePort"), "utf-8")).split(/\r?\n/);
          if (port && wsPath) {
            settled = true;
            clearTimeout(timer);
            clearInterval(poll);
            resolve(`ws://127.0.0.1:${port.trim()}${wsPath.trim()}`);
          }
        } catch {}
      }, 100);
      proc.stderr.on("data", (d) => {
        if (settled) return;
        stderr += d.toString();
        const m = stderr.match(/DevTools listening on (ws:\/\/[^\s]+)/);
        if (m) {
          settled = true;
          clearTimeout(timer);
          clearInterval(poll);
          resolve(m[1]);
        }
      });
    });

    const cdp = new CDPClient(wsUrl);
    const remaining = () => Math.max(1, cfg.deadline - Date.now());
    await withTimeout(cdp.connect(), remaining(), "连接 Chrome CDP");
    const { targetId } = await withTimeout(cdp.send("Target.createTarget", { url: "about:blank" }), remaining(), "创建页面");
    const { sessionId } = await withTimeout(cdp.send("Target.attachToTarget", { targetId, flatten: true }), remaining(), "连接页面");
    cdp.mainFrameId = targetId;
    await withTimeout(cdp.send("Network.enable", {}, sessionId), remaining(), "启用网络事件");
    await withTimeout(cdp.send("Page.enable", {}, sessionId), remaining(), "启用页面调试");
    await withTimeout(cdp.send("Runtime.enable", {}, sessionId), remaining(), "启用页面脚本");
    await withTimeout(cdp.send("Emulation.setDeviceMetricsOverride", {
      width: cfg.width, height: cfg.height, deviceScaleFactor: cfg.scale, mobile: false,
    }, sessionId), remaining(), "设置截图尺寸");

    await withTimeout(cdp.send("Page.navigate", { url: cfg.url }, sessionId), remaining(), "打开网页");
    await sleep(Math.min(Math.max(800, cfg.waitMs), remaining()));
    if (Date.now() >= cfg.deadline) throw new Error(`页面加载超过 ${cfg.timeoutMs}ms`);
    const ready = await waitForReady(cdp, sessionId, cfg);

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
      let targetFound = !sel;
      let targetUsable = !sel;
      if (sel) {
        const target = document.querySelector(sel);
        if (target) {
          targetFound = true;
          // Hide sticky top navbars when cropping an inner table/article so nothing overlaps the evidence
          for (const nav of document.querySelectorAll("nav, header")) {
            const st = getComputedStyle(nav);
            if (st.position === "fixed" || st.position === "sticky") nav.style.display = "none";
          }
          const r = target.getBoundingClientRect();
          const absX = r.left + window.scrollX;
          const absY = r.top + window.scrollY;
          if (r.width > 80 && r.height > 60) {
            targetUsable = true;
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
      const text = (document.body && document.body.innerText || "").replace(/\s+/g, " ").trim();
      const canonical = document.querySelector("link[rel='canonical']");
      const warnings = [];
      if (sel && !targetFound) warnings.push("selector 未找到: " + sel);
      if (sel && targetFound && !targetUsable) warnings.push("selector 内容尺寸过小，未生成裁剪区域: " + sel);
      if (needle && hlCount === 0) warnings.push("highlight_text 未命中: " + needle);
      return {
        title: document.title || "",
        final_url: location.href,
        canonical_url: canonical && canonical.href || "",
        dismissed,
        hlCount,
        clip,
        targetFound,
        targetUsable,
        readySelectorFound: ${JSON.stringify(Boolean(cfg.readySelector))} ? Boolean(document.querySelector(${JSON.stringify(cfg.readySelector || "")})) : true,
        content_excerpt: text.slice(0, 4000),
      content_hash_scope: "excerpt_4000_chars",
        warnings,
      };
    })()`.replace("cfgW", String(cfg.width));

    const meta = await evaluatePage(cdp, prepExpr, sessionId, remaining(), "页面证据准备");
    if (cfg.selector && (!meta.targetFound || !meta.targetUsable)) {
      throw new Error(`页面证据准备失败：selector 不存在或内容尺寸不足 ${cfg.selector}`);
    }
    if (cdp.mainStatus >= 400) {
      throw new Error(`网页返回 HTTP ${cdp.mainStatus}（${meta.title || "无标题"}），截到的是错误页，不能当证据：${cfg.url}`);
    }
    await sleep(350);

    const shotParams = { format: "png", fromSurface: true, captureBeyondViewport: Boolean(meta.clip) };
    if (meta.clip) shotParams.clip = meta.clip;
    const { data } = await withTimeout(cdp.send("Page.captureScreenshot", shotParams, sessionId), remaining(), "截取网页证据");
    await fs.mkdir(path.dirname(path.resolve(cfg.out)), { recursive: true });
    await fs.writeFile(cfg.out, Buffer.from(data, "base64"));
    cdp.close();
    const contentExcerpt = meta.content_excerpt || "";
    const contentSha256 = createHash("sha256").update(contentExcerpt, "utf8").digest("hex");
    console.log(JSON.stringify({
      ok: true,
      http_status: cdp.mainStatus || null,
      out: path.resolve(cfg.out),
      title: meta.title || "",
      final_url: meta.final_url || ready.href || cfg.url,
      canonical_url: meta.canonical_url || "",
      dismissed_popups: meta.dismissed || 0,
      highlighted_matches: meta.hlCount || 0,
      clipped: Boolean(meta.clip),
      target_found: meta.targetFound !== false,
      target_usable: meta.targetUsable !== false,
      ready_selector_found: meta.readySelectorFound !== false,
      content_excerpt: contentExcerpt,
      content_sha256: contentSha256,
      content_hash_scope: meta.content_hash_scope || "excerpt_4000_chars",
      warnings: meta.warnings || [],
    }));
  } finally {
    try { proc.kill("SIGTERM"); } catch {}
    await fs.rm(userDir, { recursive: true, force: true }).catch(() => {});
  }
}

main().catch((err) => {
  console.error(JSON.stringify({ ok: false, error: String(err && err.message || err) }));
  process.exit(1);
});
