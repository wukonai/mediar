#!/usr/bin/env node
/**
 * chrome_html_renderer.mjs — 零外部依赖的确定性无头 Chromium 渲染器（静帧、逐帧动画、透明视频片段）
 *
 * 吸收自：
 *   - heygen-com/hyperframes (Apache-2.0) & howseen-ai/claude-motion-design (MIT) 确定性 Chromium 旗标；
 *   - Vincentwei1021/mg-styles-15 (MIT) `renderAt(t)` 逐帧寻址与 FFmpeg 管道直编码协议。
 *
 * 三种作业（jobs.json 里每项一种）：
 *   1. HTML 静帧：`job.html` 或 `job.htmlPath` + `job.outPath`；
 *   2. 模板静帧：`job.templateSpec` + `job.stageShell`（模板页地址，同一个页面常驻复用）+ `job.outPath`；
 *   3. 模板逐帧视频：`job.mode === "clip"`、`job.templateSpec`、`job.stageShell`、`job.fps`、`job.durationS`、`job.outVideo`。
 * 模板页要提供 `window.__mediarConfigure(spec)`、`window.__mediarRenderAt(t)`，可选 `__mediarPreload`、`__mediarMeta`、`__mediarMotion`。
 */

import { spawn } from "node:child_process";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import zlib from "node:zlib";
import { pathToFileURL } from "node:url";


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
  "chromium-browser",
].filter(Boolean);

// mediar 起这个脚本时（studio/ffmpeg_compat.py 的 child_env）给：MEDIAR_FFMPEG_BIN 用哪个 ffmpeg；MEDIAR_H264_ARGS 是这个
// ffmpeg 没有 libx264（LGPL 版）时换上的 H.264 编码参数（JSON 数组），换的时候去掉 x264 专用的 -crf / -preset / -tune
const FFMPEG_BIN = process.env.MEDIAR_FFMPEG_BIN || "ffmpeg";
const H264_SWAP = (() => {
  try {
    const v = JSON.parse(process.env.MEDIAR_H264_ARGS || "null");
    return Array.isArray(v) && v.length ? v.map(String) : null;
  } catch {
    return null;
  }
})();
const X264_ONLY = new Set(["-crf", "-preset", "-tune", "-x264-params", "-x264opts"]);

function fixH264(args) {
  if (!H264_SWAP) return args;
  const out = [];
  let swapped = false;
  for (let i = 0; i < args.length; i++) {
    if ((args[i] === "-c:v" || args[i] === "-vcodec") && args[i + 1] === "libx264") {
      out.push(...H264_SWAP);
      i++;
      swapped = true;
    } else out.push(args[i]);
  }
  if (!swapped) return args;
  const kept = [];
  for (let i = 0; i < out.length; i++) {
    if (X264_ONLY.has(out[i])) i++;
    else kept.push(out[i]);
  }
  return kept;
}

/**
 * 截图字节是否完整、尺寸对得上（JPEG 看 SOF 尺寸和 EOI 结尾，PNG 看 IHDR 尺寸）。
 * 无头 Chrome 偶尔交出半截或尺寸不对的图，ffmpeg 解出来整帧是乱的；调用方拿到 false 就重截。
 */
function shotLooksValid(buf, width, height, fmt) {
  if (!buf || buf.length < 64) return false;
  if (fmt === "png") {
    if (buf.readUInt32BE(0) !== 0x89504e47) return false;
    return buf.readUInt32BE(16) === width && buf.readUInt32BE(20) === height;
  }
  if (buf[0] !== 0xff || buf[1] !== 0xd8) return false;
  if (buf[buf.length - 2] !== 0xff || buf[buf.length - 1] !== 0xd9) return false;
  let i = 2;
  while (i + 9 < buf.length) {
    if (buf[i] !== 0xff) { i += 1; continue; }
    const m = buf[i + 1];
    if (m === 0xff) { i += 1; continue; }
    if (m >= 0xc0 && m <= 0xcf && m !== 0xc4 && m !== 0xc8 && m !== 0xcc) {
      return buf.readUInt16BE(i + 5) === height && buf.readUInt16BE(i + 7) === width;
    }
    i += 2 + buf.readUInt16BE(i + 2);
  }
  return false;
}

const CRC_TABLE = (() => {
  const t = new Int32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c;
  }
  return t;
})();

function crc32(buf) {
  let c = -1;
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  return (c ^ -1) >>> 0;
}

function pngChunk(type, data) {
  const head = Buffer.alloc(8);
  head.writeUInt32BE(data.length, 0);
  head.write(type, 4, "latin1");
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([head.subarray(4), data])), 0);
  return Buffer.concat([head, data, crc]);
}

/**
 * 透明通道一路的截图一律交 RGBA 的 PNG。
 * 页面整幅不透明时 Chrome 交的是不带透明通道的 RGB PNG；同一条 image2pipe 里格式一变，
 * ffmpeg 重建滤镜图，叠到底片上时会丢一帧、后面补一帧（画面和帧号错开一格）。
 * 只认 8 位、不隔行的 RGB（Chrome 交的就是这种）；别的原样返回。
 */
function pngToRgba(buf) {
  if (buf.length < 33 || buf.readUInt32BE(0) !== 0x89504e47) return buf;
  const width = buf.readUInt32BE(16);
  const height = buf.readUInt32BE(20);
  const depth = buf[24];
  const colorType = buf[25];
  const interlace = buf[28];
  if (colorType !== 2 || depth !== 8 || interlace !== 0) return buf;
  const idat = [];
  let off = 8;
  while (off + 12 <= buf.length) {
    const len = buf.readUInt32BE(off);
    const type = buf.toString("latin1", off + 4, off + 8);
    if (type === "IDAT") idat.push(buf.subarray(off + 8, off + 8 + len));
    off += 12 + len;
    if (type === "IEND") break;
  }
  const raw = zlib.inflateSync(Buffer.concat(idat));
  const stride = width * 3;
  if (raw.length < (stride + 1) * height) return buf;
  const out = Buffer.alloc((width * 4 + 1) * height);
  let prev = Buffer.alloc(stride);
  const cur = Buffer.alloc(stride);
  for (let y = 0; y < height; y++) {
    const base = y * (stride + 1);
    const filter = raw[base];
    for (let i = 0; i < stride; i++) {
      const x = raw[base + 1 + i];
      const a = i >= 3 ? cur[i - 3] : 0;
      const b = prev[i];
      const c = i >= 3 ? prev[i - 3] : 0;
      let v;
      if (filter === 0) v = x;
      else if (filter === 1) v = x + a;
      else if (filter === 2) v = x + b;
      else if (filter === 3) v = x + ((a + b) >> 1);
      else {
        const p = a + b - c;
        const pa = Math.abs(p - a);
        const pb = Math.abs(p - b);
        const pc = Math.abs(p - c);
        v = x + (pa <= pb && pa <= pc ? a : pb <= pc ? b : c);
      }
      cur[i] = v & 0xff;
    }
    const ob = y * (width * 4 + 1);
    out[ob] = 0;
    for (let px = 0; px < width; px++) {
      out[ob + 1 + px * 4] = cur[px * 3];
      out[ob + 2 + px * 4] = cur[px * 3 + 1];
      out[ob + 3 + px * 4] = cur[px * 3 + 2];
      out[ob + 4 + px * 4] = 255;
    }
    prev = Buffer.from(cur);
  }
  const ihdr = Buffer.from(buf.subarray(16, 29));
  ihdr[9] = 6;
  return Buffer.concat([
    buf.subarray(0, 8),
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", zlib.deflateSync(out, { level: 1 })),
    pngChunk("IEND", Buffer.alloc(0)),
  ]);
}

async function findPlaywrightHeadlessShell() {
  const roots = [
    path.join(os.homedir(), "Library", "Caches", "ms-playwright"),
    path.join(os.homedir(), ".cache", "ms-playwright"),
    process.env.PLAYWRIGHT_BROWSERS_PATH,
  ].filter(Boolean);
  for (const root of roots) {
    let entries;
    try {
      entries = await fs.readdir(root);
    } catch {
      continue;
    }
    const dirs = entries
      .filter((d) => d.startsWith("chromium_headless_shell-"))
      .sort()
      .reverse();
    for (const d of dirs) {
      const base = path.join(root, d);
      const subCands = [
        path.join(base, "chrome-headless-shell-mac-arm64", "chrome-headless-shell"),
        path.join(base, "chrome-headless-shell-mac-x64", "chrome-headless-shell"),
        path.join(base, "chrome-linux", "headless_shell"),
        path.join(base, "chrome-headless-shell-linux64", "chrome-headless-shell"),
        path.join(base, "chrome-win", "headless_shell.exe"),
      ];
      for (const p of subCands) {
        try {
          await fs.access(p);
          return p;
        } catch {
          // continue
        }
      }
    }
  }
  return null;
}

async function resolveChromeBinary() {
  // Explicit user/env override always wins first
  for (const explicit of [process.env.MEDIAR_CHROME_BIN, process.env.CHROME_BIN].filter(Boolean)) {
    if (path.isAbsolute(explicit)) {
      try {
        await fs.access(explicit);
        return explicit;
      } catch {
        // continue
      }
    } else {
      return explicit;
    }
  }
  // On macOS, prefer lightweight chrome-headless-shell over full Google Chrome (avoids Metal CDP hangs)
  const pwShell = await findPlaywrightHeadlessShell();
  if (pwShell) return pwShell;

  for (const cand of CHROME_CANDIDATES) {
    if (path.isAbsolute(cand)) {
      try {
        await fs.access(cand);
        return cand;
      } catch {
        // continue
      }
    } else {
      return cand;
    }
  }
  throw new Error("未检测到 Google Chrome 或 Chromium，请设置环境变量 CHROME_BIN");
}

const CDP_TIMEOUT_MS = Math.max(5000, Number(process.env.MEDIAR_CDP_TIMEOUT_MS || 45000));

class CDPConnection {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.ready = new Promise((resolve, reject) => {
      this.ws.addEventListener("open", () => resolve());
      this.ws.addEventListener("error", (err) => reject(err));
    });
    this.ws.addEventListener("close", () => {
      for (const [, item] of this.pending) {
        clearTimeout(item.timer);
        item.reject(new Error("CDP WebSocket closed unexpectedly"));
      }
      this.pending.clear();
    });
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(typeof ev.data === "string" ? ev.data : ev.data.toString());
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject, timer } = this.pending.get(msg.id);
        clearTimeout(timer);
        this.pending.delete(msg.id);
        if (msg.error) {
          reject(new Error(`CDP Error (${msg.error.code}): ${msg.error.message}`));
        } else {
          resolve(msg.result);
        }
      }
    });
  }

  async send(method, params = {}, sessionId = undefined, timeoutMs = CDP_TIMEOUT_MS) {
    await this.ready;
    const id = this.nextId++;
    const payload = sessionId ? { id, method, params, sessionId } : { id, method, params };
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id);
          reject(new Error(`CDP timeout (${timeoutMs}ms) waiting for ${method}`));
        }
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify(payload));
    });
  }

  close() {
    try {
      this.ws.close();
    } catch {
      // ignore
    }
  }
}

async function launchHeadlessChrome(chromeBin, userDataDir) {
  const isHeadlessShell = /headless[_-]shell/i.test(path.basename(chromeBin));
  const useMetal = process.platform === "darwin" && process.env.MEDIAR_CHROME_USE_METAL === "1" && !isHeadlessShell;
  const gpuArgs = useMetal
    ? ["--use-angle=metal"]
    : ["--disable-gpu", "--use-gl=angle", "--use-angle=swiftshader-webgl", "--enable-unsafe-swiftshader"];
  const args = [
    ...(isHeadlessShell ? [] : ["--headless=new"]),
    "--remote-debugging-port=0",
    `--user-data-dir=${userDataDir}`,
    "--no-sandbox",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-background-networking",
    "--disable-sync",
    "--disable-gpu-sandbox",
    "--disable-dev-shm-usage",
    "--hide-scrollbars",
    "--mute-audio",
    "--force-color-profile=srgb",
    "--font-render-hinting=none",
    "--disable-lcd-text",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--allow-file-access-from-files",
    "--disable-crash-reporter",
    "--disable-breakpad",
    ...gpuArgs,
    "about:blank",
  ];

  const proc = spawn(chromeBin, args, { stdio: ["ignore", "pipe", "pipe"] });
  const wsUrl = await new Promise((resolve, reject) => {
    let stderrBuf = "";
    let done = false;
    const finish = (fn, v) => { if (done) return; done = true; clearTimeout(timer); clearInterval(poll); fn(v); };
    // 第一次起 Chrome（建字体缓存、慢电脑、CI 的冷启动）十几秒很常见，等 60 秒；超时把进程收掉，不留孤儿
    const timer = setTimeout(() => {
      try { proc.kill("SIGKILL"); } catch (e) { /* 已经退出：没有要收的 */ }
      finish(reject, new Error(`启动无头 Chrome 超时（60 秒），stderr: ${stderrBuf}`));
    }, 60000);
    // stderr 有时什么都不打（Windows 上常见）；Chrome 总会写 <user-data-dir>/DevToolsActivePort（端口 + 路径）
    const poll = setInterval(async () => {
      try {
        const [port, wsPath] = (await fs.readFile(path.join(userDataDir, "DevToolsActivePort"), "utf-8")).split(/\r?\n/);
        if (port && wsPath) finish(resolve, `ws://127.0.0.1:${port.trim()}${wsPath.trim()}`);
      } catch (e) {
        // 还没写出来
      }
    }, 100);

    proc.stderr.on("data", (chunk) => {
      stderrBuf += chunk.toString();
      const m = stderrBuf.match(/DevTools listening on (ws:\/\/[^\s]+)/);
      if (m) finish(resolve, m[1]);
    });
    proc.on("exit", (code) => {
      finish(reject, new Error(`Chrome 提前退出 code=${code}, stderr=${stderrBuf}`));
    });
  });

  return { proc, wsUrl };
}

class WarmStageSession {
  constructor(cdp) {
    this.cdp = cdp;
    this.targetId = null;
    this.sessionId = null;
    this.loadedShellPath = null;
    this.curW = 0;
    this.curH = 0;
    this.curOmit = null;
  }

  async ensureShell(shellPath = null) {
    if (!this.sessionId) {
      const { targetId } = await this.cdp.send("Target.createTarget", { url: "about:blank" });
      const { sessionId } = await this.cdp.send("Target.attachToTarget", { targetId, flatten: true });
      this.targetId = targetId;
      this.sessionId = sessionId;
      await this.cdp.send("Page.enable", {}, sessionId);
      await this.cdp.send("Runtime.enable", {}, sessionId);
    }
    if (!shellPath) throw new Error("作业缺少 stageShell（模板页地址）");
    const rawShell = shellPath;
    const isHttp = /^https?:\/\//i.test(String(rawShell));
    const targetShell = isHttp ? String(rawShell) : path.resolve(rawShell);
    if (this.loadedShellPath !== targetShell) {
      const shellUrl = isHttp ? targetShell : pathToFileURL(targetShell).href;
      const nav = await this.cdp.send("Page.navigate", { url: shellUrl }, this.sessionId);
      if (nav && nav.errorText) {
        throw new Error(`无法加载渲染舞台 (${shellUrl}): ${nav.errorText}`);
      }
      await this.cdp.send(
        "Runtime.evaluate",
        {
          awaitPromise: true,
          expression: `
            (async () => {
              for (let i = 0; i < 200; i++) {
                if (window.__mediarConfigure && window.__ready) break;
                await new Promise(r => setTimeout(r, 15));
              }
              if (document.fonts && document.fonts.ready) await document.fonts.ready;
              return true;
            })()
          `,
        },
        this.sessionId
      );
      this.loadedShellPath = targetShell;
    }
  }

  async setViewport(width, height, deviceScaleFactor, omitBackground) {
    if (this.curW !== width || this.curH !== height) {
      await this.cdp.send(
        "Emulation.setDeviceMetricsOverride",
        { width, height, deviceScaleFactor, mobile: false },
        this.sessionId
      );
      this.curW = width;
      this.curH = height;
    }
    if (this.curOmit !== omitBackground) {
      await this.cdp.send(
        "Emulation.setDefaultBackgroundColorOverride",
        omitBackground ? { color: { r: 0, g: 0, b: 0, a: 0 } } : {},
        this.sessionId
      );
      this.curOmit = omitBackground;
    }
  }

  async renderTemplateStill(job) {
    await this.ensureShell(job.stageShell);
    const spec = job.templateSpec;
    const width = Number(job.width || (spec.ratio === "16x9" ? 1920 : 1080));
    const height = Number(job.height || (spec.ratio === "16x9" ? 1080 : 1920));
    const dsf = Number(job.deviceScaleFactor || 1);
    const omitBackground = Boolean(job.omitBackground ?? spec.omit_background);
    const format = job.format || "png";
    const quality = format === "jpeg" ? Number(job.quality || 92) : undefined;

    await this.setViewport(width, height, dsf, omitBackground);

    const specJson = JSON.stringify(spec);
    const seekSec = typeof job.seekSec === "number" ? job.seekSec : Number(spec.duration_s || 3.0) * 0.82;
    await this.cdp.send(
      "Runtime.evaluate",
      {
        awaitPromise: true,
        expression: `
          (async () => {
            if (window.__mediarPreload) await window.__mediarPreload(${specJson});
            window.__mediarConfigure(${specJson});
            window.__mediarRenderAt(${seekSec}, ${Number(spec.duration_s || 3.0)});
            const imgs = Array.from(document.images || []);
            await Promise.all(imgs.map(img => img.complete ? (img.decode ? img.decode().catch(() => {}) : Promise.resolve()) : new Promise(r => { img.onload = () => (img.decode ? img.decode().catch(() => {}).finally(r) : r()); img.onerror = r; })));
            void document.body.offsetHeight;
            await Promise.race([
              new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))),
              new Promise(r => setTimeout(r, 24)),
            ]);
            return true;
          })()
        `,
      },
      this.sessionId
    );

    const shotParams = {
      format,
      omitBackground,
      captureBeyondViewport: false,
      clip: { x: 0, y: 0, width, height, scale: 1 },
    };
    if (quality !== undefined) shotParams.quality = quality;

    const { data } = await this.cdp.send("Page.captureScreenshot", shotParams, this.sessionId);
    const outPath = path.resolve(job.outPath);
    await fs.mkdir(path.dirname(outPath), { recursive: true });
    await fs.writeFile(outPath, Buffer.from(data, "base64"));

    if (job.metaOutPath) {
      const metaEval = await this.cdp.send(
        "Runtime.evaluate",
        {
          returnByValue: true,
          expression: `typeof window.__mediarMeta === "function" ? window.__mediarMeta() : null`,
        },
        this.sessionId
      );
      if (metaEval && metaEval.result && metaEval.result.value != null) {
        const metaPath = path.resolve(job.metaOutPath);
        await fs.mkdir(path.dirname(metaPath), { recursive: true });
        await fs.writeFile(metaPath, JSON.stringify(metaEval.result.value, null, 2), "utf-8");
      }
    }
    return outPath;
  }

  // 动效自检：配置舞台后在页内逐帧采样（不截图、不需要 ffmpeg），把事件统计写成 JSON
  async renderTemplateMotion(job) {
    await this.ensureShell(job.stageShell);
    const spec = job.templateSpec;
    const width = Number(job.width || (spec.ratio === "16x9" ? 1920 : 1080));
    const height = Number(job.height || (spec.ratio === "16x9" ? 1080 : 1920));
    const fps = Math.max(1, Number(job.fps || 30));
    const durationS = Math.max(0.2, Number(job.durationS || spec.duration_s || 3.0));
    await this.setViewport(width, height, 1, Boolean(job.omitBackground ?? spec.omit_background));
    const specJson = JSON.stringify(spec);
    const res = await this.cdp.send(
      "Runtime.evaluate",
      {
        awaitPromise: true,
        returnByValue: true,
        expression: `
          (async () => {
            if (window.__mediarPreload) await window.__mediarPreload(${specJson});
            window.__mediarConfigure(${specJson});
            return window.__mediarMotion(${durationS}, ${fps});
          })()
        `,
      },
      this.sessionId
    );
    if (res && res.exceptionDetails) {
      const ex = res.exceptionDetails;
      throw new Error(`motion audit failed: ${(ex.exception && ex.exception.description) || ex.text || "exception"}`);
    }
    const out = path.resolve(job.motionPath);
    await fs.mkdir(path.dirname(out), { recursive: true });
    await fs.writeFile(out, JSON.stringify(res.result.value), "utf-8");
    return out;
  }

  // 逐帧排版自检（不截图、不需要 ffmpeg）：采样 __mediarQA() 写到 qaPath
  async renderTemplateLayout(job) {
    await this.ensureShell(job.stageShell);
    const spec = job.templateSpec;
    const width = Number(job.width || (spec.ratio === "16x9" ? 1920 : 1080));
    const height = Number(job.height || (spec.ratio === "16x9" ? 1080 : 1920));
    const fps = Math.max(1, Number(job.fps || 15));
    const durationS = Math.max(0.2, Number(job.durationS || spec.duration_s || 3.0));
    const totalFrames = Number(job.frames || Math.max(1, Math.round(durationS * fps)));
    const qaEvery = Math.max(1, Number(job.qaEvery || 1));
    await this.setViewport(width, height, 1, Boolean(job.omitBackground ?? spec.omit_background));
    const specJson = JSON.stringify(spec);
    await this.cdp.send(
      "Runtime.evaluate",
      {
        awaitPromise: true,
        expression: `
          (async () => {
            if (window.__mediarPreload) await window.__mediarPreload(${specJson});
            window.__mediarConfigure(${specJson});
            return true;
          })()
        `,
      },
      this.sessionId
    );
    const qaHits = [];
    for (let f = 0; f < totalFrames; f += qaEvery) {
      const tSec = f / fps;
      const r = await this.cdp.send(
        "Runtime.evaluate",
        {
          returnByValue: true,
          expression: `(() => { window.__mediarRenderAt(${tSec.toFixed(5)}, ${durationS}); return window.__mediarQA ? window.__mediarQA() : []; })()`,
        },
        this.sessionId
      );
      const hits = r?.result?.value;
      if (Array.isArray(hits) && hits.length) {
        for (const h of hits) qaHits.push({ t: Number(tSec.toFixed(3)), ...h });
      }
    }
    const out = path.resolve(job.qaPath);
    await fs.mkdir(path.dirname(out), { recursive: true });
    await fs.writeFile(out, JSON.stringify({ frames: totalFrames, hits: qaHits }, null, 2), "utf-8");
    return out;
  }

  async renderTemplateClip(job, range = null) {
    await this.ensureShell(job.stageShell);
    const spec = job.templateSpec;
    const width = Number(job.width || (spec.ratio === "16x9" ? 1920 : 1080));
    const height = Number(job.height || (spec.ratio === "16x9" ? 1080 : 1920));
    const fps = Math.max(1, Number(job.fps || 30));
    const durationS = Math.max(0.2, Number(job.durationS || spec.duration_s || 3.0));
    const totalFrames = Number(job.frames || Math.max(1, Math.round(durationS * fps)));
    const startFrame = range ? Math.max(0, Number(range.startFrame || 0)) : 0;
    const endFrame = range ? Math.min(totalFrames, Number(range.endFrame || totalFrames)) : totalFrames;
    const omitBackground = Boolean(job.omitBackground ?? spec.omit_background);
    const outVideo = path.resolve((range && range.outVideo) || job.outVideo || job.outPath);
    await fs.mkdir(path.dirname(outVideo), { recursive: true });

    const hasBg = Boolean(job.bgVideo);
    const transparent = Boolean(omitBackground || hasBg || (typeof spec.canvas_alpha === "number" && spec.canvas_alpha < 1));
    await this.setViewport(width, height, 1, transparent);
    const clipSpecJson = JSON.stringify(spec);
    await this.cdp.send(
      "Runtime.evaluate",
      {
        awaitPromise: true,
        expression: `
          (async () => {
            if (window.__mediarPreload) await window.__mediarPreload(${clipSpecJson});
            window.__mediarConfigure(${clipSpecJson});
            return true;
          })()
        `,
      },
      this.sessionId
    );

    const isAlphaMov = omitBackground && outVideo.toLowerCase().endsWith(".mov") && !hasBg;
    const useProres = isAlphaMov && job.codec === "prores4444";
    const useJpegPipe = !transparent && !isAlphaMov && !hasBg;
    const outOverlayMov = hasBg && job.outOverlayMov ? path.resolve(job.outOverlayMov) : null;
    if (outOverlayMov) await fs.mkdir(path.dirname(outOverlayMov), { recursive: true });
    const ffArgs = [
      "-hide_banner",
      "-loglevel",
      "error",
      "-y",
      ...(hasBg ? ["-i", path.resolve(job.bgVideo)] : []),
      "-f",
      "image2pipe",
      "-vcodec",
      useJpegPipe ? "mjpeg" : "png",
      "-framerate",
      String(fps),
      "-i",
      "-",
      ...(hasBg
        ? [
            "-filter_complex",
            outOverlayMov
              ? `[0:v]scale=${width}:${height}:force_original_aspect_ratio=increase,crop=${width}:${height},fps=${fps},setsar=1[bg];[1:v]format=rgba,split=2[ov1][ov2];[bg][ov1]overlay=0:0:shortest=1:format=auto,format=yuv420p[v]`
              : `[0:v]scale=${width}:${height}:force_original_aspect_ratio=increase,crop=${width}:${height},fps=${fps},setsar=1[bg];[bg][1:v]overlay=0:0:shortest=1:format=auto,format=yuv420p[v]`,
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-crf",
            "17",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-colorspace",
            "bt709",
            "-movflags",
            "+faststart",
            outVideo,
            ...(outOverlayMov ? ["-map", "[ov2]", "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-qscale:v", "11", "-vendor", "apl0", outOverlayMov] : []),
          ]
        : useProres
        ? ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-vendor", "apl0", outVideo]
        : isAlphaMov
        ? ["-c:v", "png", "-pix_fmt", "rgba", outVideo]
        : [
            "-c:v",
            "libx264",
            "-crf",
            "17",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-colorspace",
            "bt709",
            "-movflags",
            "+faststart",
            outVideo,
          ]),
    ];

    const ff = spawn(FFMPEG_BIN, fixH264(ffArgs), { stdio: ["pipe", "inherit", "inherit"] });
    let ffClosed = false;
    const ffDone = new Promise((res, rej) =>
      ff.on("close", (code) => {
        ffClosed = true;
        code === 0 ? res() : rej(new Error(`ffmpeg exited ${code}`));
      })
    );
    ffDone.catch(() => {}); // 出错时下面自己收尾，不等它
    ff.stdin.on("error", () => {}); // 收尾时杀掉 ffmpeg 以后再写会 EPIPE

    const qaFrame = Math.min(totalFrames - 1, Math.round(totalFrames * 0.72));
    const qaEvery = job.qaEvery ? Math.max(1, Number(job.qaEvery)) : 0;
    const qaHits = [];
    const captureRetries = [];
    try {
    for (let f = startFrame; f < endFrame; f++) {
      const tSec = f / fps;
      const frameRes = await this.cdp.send(
        "Runtime.evaluate",
        {
          awaitPromise: true,
          expression: `
            (async () => {
              window.__mediarRenderAt(${tSec.toFixed(5)}, ${durationS});
              void document.body.offsetHeight;
              return true;
            })()
          `,
        },
        this.sessionId
      );
      if (frameRes && frameRes.exceptionDetails) {
        const ex = frameRes.exceptionDetails;
        ff.stdin.end();
        throw new Error(`Template render error (${spec.template_id || spec.component} @ ${tSec.toFixed(2)}s): ${(ex.exception && ex.exception.description) || ex.text || "JS exception"}`);
      }
      if (job.qaPath && qaEvery > 0 && f % qaEvery === 0) {
        const qaRes = await this.cdp.send(
          "Runtime.evaluate",
          { returnByValue: true, expression: "window.__mediarQA ? window.__mediarQA() : []" },
          this.sessionId
        );
        const hits = qaRes?.result?.value;
        if (Array.isArray(hits) && hits.length) {
          for (const h of hits) qaHits.push({ t: Number(tSec.toFixed(3)), ...h });
        }
      } else if (job.qaPath && !qaEvery && f === qaFrame) {
        const qaRes = await this.cdp.send(
          "Runtime.evaluate",
          { returnByValue: true, expression: "window.__mediarLayoutCheck ? window.__mediarLayoutCheck() : {issues:[]}" },
          this.sessionId
        );
        const qaOut = path.resolve(job.qaPath);
        await fs.mkdir(path.dirname(qaOut), { recursive: true });
        await fs.writeFile(qaOut, JSON.stringify(qaRes?.result?.value || { issues: [] }, null, 2), "utf-8");
      }
      const shotOpt = useJpegPipe
        ? {
            format: "jpeg",
            quality: 96,
            captureBeyondViewport: false,
            clip: { x: 0, y: 0, width, height, scale: 1 },
          }
        : {
            format: "png",
            omitBackground: transparent,
            captureBeyondViewport: false,
            clip: { x: 0, y: 0, width, height, scale: 1 },
          };
      let buf = null;
      for (let attempt = 0; attempt < 4; attempt++) {
        const { data } = await this.cdp.send("Page.captureScreenshot", shotOpt, this.sessionId);
        buf = Buffer.from(data, "base64");
        if (!shotLooksValid(buf, width, height, shotOpt.format)) {
          process.stderr.write(`[chrome_html_renderer] 第 ${f} 帧截图不完整（${buf.length} 字节），重截 ${attempt + 1}/3\n`);
          captureRetries.push({ frame: f, why: "incomplete", bytes: buf.length });
          continue;
        }
        // 同一页面状态连截两次应当逐字节一样；不一样说明其中一张是合成没跟上的坏图，再截一次取后两张一致的
        const again = Buffer.from((await this.cdp.send("Page.captureScreenshot", shotOpt, this.sessionId)).data, "base64");
        if (again.equals(buf)) break;
        process.stderr.write(`[chrome_html_renderer] 第 ${f} 帧两次截图不一致（${buf.length} / ${again.length} 字节），重截 ${attempt + 1}/3\n`);
        captureRetries.push({ frame: f, why: "mismatch", bytes: [buf.length, again.length] });
        buf = again;
      }
      if (shotOpt.format === "png" && transparent) buf = pngToRgba(buf);
      if (ffClosed || ff.exitCode !== null) {
        throw new Error("ffmpeg exited before all frames were written");
      }
      if (!ff.stdin.write(buf)) {
        // ffmpeg 中途退出时 drain 永远不会来：和进程退出、管道错误一起等，别挂死
        await Promise.race([
          new Promise((r) => ff.stdin.once("drain", r)),
          ffDone.then(() => { throw new Error("ffmpeg exited before all frames were written"); }),
          new Promise((_, rej) => ff.stdin.once("error", (e) => rej(new Error("ffmpeg stdin write failed: " + (e && e.message || e))))),
        ]);
      }
    }
    ff.stdin.end();
    await ffDone;
    } catch (err) {
      // 这一次没出完（截图卡住、模板报错）：把这次的 ffmpeg 杀掉、删掉写了一半的文件再往外抛。
      // 不杀的话它一直开着，等重试出好了，它在渲染器退出时收尾，把半截文件写回同一个位置
      if (!ffClosed) {
        ff.kill("SIGKILL");
        await new Promise((r) => (ffClosed ? r() : ff.once("close", r)));
      }
      await fs.rm(outVideo, { force: true }).catch(() => {});
      if (outOverlayMov) await fs.rm(outOverlayMov, { force: true }).catch(() => {});
      throw err;
    }
    if (captureRetries.length) {
      await fs.writeFile(`${outVideo}.capture_retries.json`, JSON.stringify(captureRetries), "utf-8");
    }
    if (job.qaPath && qaEvery > 0) {
      const qaOut = path.resolve(job.qaPath);
      await fs.mkdir(path.dirname(qaOut), { recursive: true });
      await fs.writeFile(qaOut, JSON.stringify({ frames: endFrame - startFrame, hits: qaHits }, null, 2), "utf-8");
    }
    return outVideo;
  }

  async close() {
    if (this.targetId) {
      await this.cdp.send("Target.closeTarget", { targetId: this.targetId }).catch(() => {});
      this.targetId = null;
      this.sessionId = null;
      this.loadedShellPath = null;
      // 视口和透明底是跟着页面的：新开的页面要重新设，不然重试的那一页底是白的、尺寸是默认的
      this.curW = 0;
      this.curH = 0;
      this.curOmit = null;
    }
  }
}

async function renderWebShotJob(cdp, job) {
  const width = Number(job.width || 1280);
  const maxHeight = Number(job.maxHeight || 2400);
  const waitMs = Math.max(0, Math.round(Number(job.waitS ?? 2.0) * 1000));
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  try {
    await cdp.send("Page.enable", {}, sessionId);
    await cdp.send("Runtime.enable", {}, sessionId);
    await cdp.send("Emulation.setDeviceMetricsOverride", { width, height: Math.min(900, maxHeight), deviceScaleFactor: Number(job.deviceScaleFactor || 1), mobile: false }, sessionId);
    let navErr = null;
    const nav = await cdp.send("Page.navigate", { url: job.url }, sessionId);
    if (nav && nav.errorText) navErr = nav.errorText;
    if (navErr) throw new Error(`网页打开失败 (${job.url}): ${navErr}`);
    await cdp.send(
      "Runtime.evaluate",
      {
        awaitPromise: true,
        expression: `
          (async () => {
            for (let i = 0; i < 80; i++) {
              if (document.readyState === "complete") break;
              await new Promise(r => setTimeout(r, 150));
            }
            if (document.fonts && document.fonts.ready) await document.fonts.ready;
            await new Promise(r => setTimeout(r, ${waitMs}));
            return { title: document.title || "", textLen: (document.body?.innerText || "").trim().length };
          })()
        `,
      },
      sessionId
    );
    const hideList = Array.isArray(job.hide) ? job.hide : [];
    if (hideList.length) {
      await cdp.send(
        "Runtime.evaluate",
        {
          expression: `${JSON.stringify(hideList)}.forEach(sel => { try { document.querySelectorAll(sel).forEach(e => e.style.display = "none"); } catch {} })`,
        },
        sessionId
      );
    }
    let clip = { x: 0, y: 0, width, height: maxHeight, scale: 1 };
    const geom = await cdp.send(
      "Runtime.evaluate",
      {
        returnByValue: true,
        expression: `(() => {
          const sel = ${JSON.stringify(job.selector || "")};
          if (sel) {
            const el = document.querySelector(sel);
            if (el) {
              const r = el.getBoundingClientRect();
              return { x: Math.max(0, Math.floor(r.left + window.scrollX)), y: Math.max(0, Math.floor(r.top + window.scrollY)), w: Math.min(${width}, Math.ceil(r.width)), h: Math.min(${maxHeight}, Math.ceil(r.height)) };
            }
          }
          const sh = Math.max(document.documentElement.scrollHeight || 0, document.body?.scrollHeight || 0, 900);
          return { x: 0, y: 0, w: ${width}, h: Math.min(${maxHeight}, sh) };
        })()`,
      },
      sessionId
    );
    const g = geom?.result?.value || { x: 0, y: 0, w: width, h: Math.min(1400, maxHeight) };
    const shotH = Math.max(200, Math.min(maxHeight, Number(g.h || 1200)));
    await cdp.send("Emulation.setDeviceMetricsOverride", { width, height: shotH, deviceScaleFactor: Number(job.deviceScaleFactor || 1), mobile: false }, sessionId);
    clip = { x: g.x || 0, y: g.y || 0, width: Math.max(200, g.w || width), height: shotH, scale: 1 };
    const { data } = await cdp.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true, clip }, sessionId);
    const outPath = path.resolve(job.outPng || job.outPath);
    await fs.mkdir(path.dirname(outPath), { recursive: true });
    await fs.writeFile(outPath, Buffer.from(data, "base64"));
    return outPath;
  } finally {
    await cdp.send("Target.closeTarget", { targetId }).catch(() => {});
  }
}

async function renderLegacyHtmlJob(cdp, job, scratchDir) {
  const width = Number(job.width || 1080);
  const height = Number(job.height || 1920);
  const deviceScaleFactor = Number(job.deviceScaleFactor || 1);
  const omitBackground = Boolean(job.omitBackground);
  const format = job.format || "png";
  const quality = format === "jpeg" ? Number(job.quality || 92) : undefined;

  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });

  try {
    await cdp.send("Page.enable", {}, sessionId);
    await cdp.send("Runtime.enable", {}, sessionId);
    await cdp.send(
      "Emulation.setDeviceMetricsOverride",
      { width, height, deviceScaleFactor, mobile: false },
      sessionId
    );
    if (omitBackground) {
      await cdp.send(
        "Emulation.setDefaultBackgroundColorOverride",
        { color: { r: 0, g: 0, b: 0, a: 0 } },
        sessionId
      );
    }

    if (job.htmlPath) {
      await cdp.send("Page.navigate", { url: pathToFileURL(path.resolve(job.htmlPath)).href }, sessionId);
    } else if (job.html) {
      const safeId = String(job.id || Math.random().toString(36).slice(2)).replace(/[^a-zA-Z0-9_-]/g, "_");
      const tempHtmlFile = path.join(scratchDir, `${safeId}.html`);
      await fs.writeFile(tempHtmlFile, job.html, "utf-8");
      await cdp.send("Page.navigate", { url: pathToFileURL(tempHtmlFile).href }, sessionId);
    } else {
      throw new Error(`Job ${job.id || "?"} 缺少 templateSpec / html / htmlPath`);
    }

    const seekMs = typeof job.seekMs === "number" ? job.seekMs : null;
    const seekSec = typeof job.seekSec === "number" ? job.seekSec : seekMs !== null ? seekMs / 1000 : null;

    await cdp.send(
      "Runtime.evaluate",
      {
        awaitPromise: true,
        expression: `
          (async () => {
            if (document.fonts && document.fonts.ready) await document.fonts.ready;
            const imgs = Array.from(document.images || []);
            await Promise.all(imgs.map(img => img.complete ? Promise.resolve() : new Promise(r => {
              img.onload = r; img.onerror = r;
            })));
            const tSec = ${seekSec !== null ? seekSec : "null"};
            if (tSec !== null) {
              if (typeof window.__mediarRenderAt === "function") await window.__mediarRenderAt(tSec);
              else if (typeof window.renderAt === "function") await window.renderAt(tSec);
              else if (typeof window.seek === "function") await window.seek(tSec);
              if (document.getAnimations) {
                for (const anim of document.getAnimations()) {
                  try { anim.pause(); anim.currentTime = tSec * 1000; } catch {}
                }
              }
            }
            await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            return true;
          })()
        `,
      },
      sessionId
    );

    const shotParams = {
      format,
      omitBackground,
      captureBeyondViewport: Boolean(job.captureBeyondViewport),
      clip: { x: 0, y: 0, width, height, scale: 1 },
    };
    if (quality !== undefined) shotParams.quality = quality;

    const { data } = await cdp.send("Page.captureScreenshot", shotParams, sessionId);
    const outPath = path.resolve(job.outPath);
    await fs.mkdir(path.dirname(outPath), { recursive: true });
    await fs.writeFile(outPath, Buffer.from(data, "base64"));
    return outPath;
  } finally {
    await cdp.send("Target.closeTarget", { targetId }).catch(() => {});
  }
}

function parseArgs(argv) {
  const out = { jobs: "", concurrency: 6 };
  for (let i = 2; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--jobs" && argv[i + 1]) out.jobs = argv[++i];
    else if (a === "--concurrency" && argv[i + 1]) out.concurrency = Math.max(1, Math.min(12, Number(argv[++i]) || 6));
  }
  return out;
}

async function main() {
  const args = parseArgs(process.argv);
  if (!args.jobs) {
    console.error("用法: node chrome_html_renderer.mjs --jobs <jobs.json> [--concurrency 6]");
    process.exit(2);
  }

  const raw = JSON.parse(await fs.readFile(path.resolve(args.jobs), "utf-8"));
  const jobList = Array.isArray(raw) ? raw : raw.jobs || [];
  if (!jobList.length) {
    console.log("[chrome_html_renderer v6.13] 0 jobs, nothing to do.");
    return;
  }

  const chromeBin = await resolveChromeBinary();
  const tmpProfile = await fs.mkdtemp(path.join(os.tmpdir(), "mediar-chrome-stage-"));
  const t0 = Date.now();
  const { proc, wsUrl } = await launchHeadlessChrome(chromeBin, tmpProfile);
  const cdp = new CDPConnection(wsUrl);

  let idx = 0;
  let completed = 0;
  const errors = [];

  async function worker() {
    const warm = new WarmStageSession(cdp);
    try {
      while (true) {
        const myIdx = idx++;
        if (myIdx >= jobList.length) break;
        const job = jobList[myIdx];
        let lastErr = null;
        for (let attempt = 0; attempt < 2; attempt++) {
          try {
            if (job.templateSpec) {
              if (job.mode === "clip") {
                const spec = job.templateSpec;
                const fps = Math.max(1, Number(job.fps || 30));
                const durationS = Math.max(0.2, Number(job.durationS || spec.duration_s || 3.0));
                const totalFrames = Number(job.frames || Math.max(1, Math.round(durationS * fps)));
                const omitBg = Boolean(job.omitBackground ?? spec.omit_background);
                const outVideo = path.resolve(job.outVideo || job.outPath);
                const canParallelChunk =
                  !job.bgVideo &&
                  !job.qaEvery &&
                  !omitBg &&
                  !(typeof spec.canvas_alpha === "number" && spec.canvas_alpha < 1) &&
                  !outVideo.toLowerCase().endsWith(".mov") &&
                  totalFrames >= 180 &&
                  jobList.length <= 2;
                const chunkK = canParallelChunk ? Math.min(Math.max(2, args.concurrency), 6, Math.floor(totalFrames / 90)) : 1;
                if (chunkK >= 2) {
                  const chunkDir = await fs.mkdtemp(path.join(path.dirname(outVideo), ".mediar_chunks_"));
                  try {
                    const step = Math.ceil(totalFrames / chunkK);
                    const chunkPaths = [];
                    const tasks = [];
                    for (let c = 0; c < chunkK; c++) {
                      const sF = c * step;
                      const eF = Math.min(totalFrames, (c + 1) * step);
                      if (sF >= eF) break;
                      const cOut = path.join(chunkDir, `chunk_${String(c).padStart(2, "0")}.mp4`);
                      chunkPaths.push(cOut);
                      tasks.push((async () => {
                        const subWarm = new WarmStageSession(cdp);
                        try {
                          await subWarm.renderTemplateClip(job, { startFrame: sF, endFrame: eF, outVideo: cOut });
                        } finally {
                          await subWarm.close();
                        }
                      })());
                    }
                    await Promise.all(tasks);
                    const listPath = path.join(chunkDir, "concat.txt");
                    await fs.writeFile(listPath, chunkPaths.map((p) => `file '${p.replace(/'/g, "'\\''")}'`).join("\n") + "\n", "utf-8");
                    await new Promise((res, rej) => {
                      const ffC = spawn(FFMPEG_BIN, ["-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", listPath, "-c", "copy", "-movflags", "+faststart", outVideo], { stdio: ["ignore", "inherit", "inherit"] });
                      ffC.on("close", (code) => (code === 0 ? res() : rej(new Error(`ffmpeg concat exited ${code}`))));
                    });
                  } finally {
                    await fs.rm(chunkDir, { recursive: true, force: true }).catch(() => {});
                  }
                } else {
                  await warm.renderTemplateClip(job);
                }
              } else if (job.mode === "motion") {
                await warm.renderTemplateMotion(job);
              } else if (job.mode === "layout") {
                await warm.renderTemplateLayout(job);
              } else {
                await warm.renderTemplateStill(job);
              }
            } else if (job.mode === "shot" && job.url) {
              await renderWebShotJob(cdp, job);
            } else {
              await renderLegacyHtmlJob(cdp, job, tmpProfile);
            }
            lastErr = null;
            completed++;
            break;
          } catch (err) {
            lastErr = err;
            process.stderr.write(`[chrome_html_renderer] 任务 ${job.id || myIdx} 第 ${attempt + 1} 次失败：${err && err.message}\n`);
            await warm.close().catch(() => {});
          }
        }
        if (lastErr) {
          errors.push({ id: job.id || myIdx, error: lastErr.message });
        }
      }
    } finally {
      await warm.close();
    }
  }

  try {
    const workers = Array.from(
      { length: Math.min(args.concurrency, jobList.length) },
      () => worker()
    );
    await Promise.all(workers);
  } finally {
    cdp.close();
    try { proc.stdout?.destroy(); } catch {}
    try { proc.stderr?.destroy(); } catch {}
    try { proc.kill("SIGTERM"); } catch {}
    await new Promise((resolve) => {
      if (proc.exitCode !== null || proc.killed) {
        const t = setTimeout(() => {
          try { proc.kill("SIGKILL"); } catch {}
          resolve();
        }, 250);
        proc.once("exit", () => { clearTimeout(t); resolve(); });
      } else {
        resolve();
      }
    });
    await fs.rm(tmpProfile, { recursive: true, force: true }).catch(() => {});
  }

  const elapsedS = ((Date.now() - t0) / 1000).toFixed(2);
  if (errors.length) {
    console.error(`[chrome_html_renderer v6.13] FAIL: ${errors.length}/${jobList.length} failed:`, errors.slice(0, 5));
    process.exit(1);
  }
  console.log(`[chrome_html_renderer v6.13] OK: rendered ${completed}/${jobList.length} jobs in ${elapsedS}s`);
  process.exit(0);
}

main().catch((err) => {
  console.error("[chrome_html_renderer v6.13] Fatal:", err);
  process.exit(1);
});
