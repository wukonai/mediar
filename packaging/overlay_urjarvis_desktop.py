#!/usr/bin/env python3
"""Overlay Mediar CN standalone desktop identity & pre-bundled plugins onto `wukonai/urjarvis`.

Used by `.github/workflows/mediar-release.yml` (and local desktop packaging):
1. Generates `@mediar/urjarvis-mediar-shell` into `<urjarvis>/mediar-bundles/mediar-shell` and
   `@mediar/urjarvis-mediar` (`--dist --edition cn --mode standalone`) into `<urjarvis>/mediar-bundles/mediar-plugin`,
   registering `mediar-bundles/*` in `pnpm-workspace.yaml` and `package.json` (outside `packages/*/*` so
   `tsdown.config.ts` does not treat pre-built JS bundles as TypeScript compiler outputs), and rewriting
   `@deepseek-ai/*` / `@urjarvis/*` peer/runtime dependencies to `workspace:*` / `workspace:~`.
2. Registers both `@mediar/*` workspace bundles in `<urjarvis>/apps/desktop-host/package.json` and adds
   `--filter @mediar/*` to `<urjarvis>/apps/desktop/scripts/package-target.ts`.
3. Updates `JARVIS_CN_BRAND` in `<urjarvis>/apps/desktop/src/jarvis-brand.ts` to the sealed Mediar CN desktop
   identity (`productName: 'Mediar'`, `appId: 'cn.wukonai.mediar'`, `artifactPrefix: 'mediar'`,
   `updateOrigin: 'https://mediar.wukonai.cn'`, `updatePathPrefix: 'downloads/mediar-app'`, pre-bundling
   `@mediar/urjarvis-mediar-shell` and `@mediar/urjarvis-mediar`).
4. Applies `shell/patches/0003-mediar-video-picker.patch` (normalizing CRLF to LF first so Windows checkouts
   apply cleanly) so `__MEDIAR_VIDEO_PICKER__` works natively.
5. Renders `editor/brand/mediar-mark.svg` into `<urjarvis>/apps/desktop/resources/` PNGs, SVGs,
   `tray-windows.ico`, and `<urjarvis>/apps/desktop/installer/assets/*.png` via ESM `sharp`
   (call `--icons-only` or `--render-icons` after `pnpm install`).
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PICKER_PATCH_TARGETS = (
    "apps/desktop/src/directory-picker.ts",
    "apps/desktop/src/ipc.ts",
    "apps/desktop/src/preload-app.ts",
    "apps/desktop/tests/directory-picker.spec.ts",
)


def _discover_workspace_specs(urjarvis: Path) -> dict[str, str]:
    """Map workspace package names in `<urjarvis>` to their expected pnpm workspace range (`workspace:~` vs `workspace:*`)."""
    specs: dict[str, str] = {}
    for manifest in sorted((urjarvis / "vendor").glob("*/package.json")):
        name = json.loads(manifest.read_text("utf-8")).get("name")
        if isinstance(name, str) and name:
            specs[name] = "workspace:~"
    for pattern in ("packages/*/*/package.json", "apps/*/package.json"):
        for manifest in sorted(urjarvis.glob(pattern)):
            name = json.loads(manifest.read_text("utf-8")).get("name")
            if isinstance(name, str) and name and name not in specs:
                specs[name] = "workspace:*"
    return specs


def _register_mediar_workspace_glob(urjarvis: Path) -> None:
    """Register `mediar-bundles/*` in `pnpm-workspace.yaml` and root `package.json`."""
    ws_yaml = urjarvis / "pnpm-workspace.yaml"
    ws_txt = ws_yaml.read_text("utf-8").replace("\r\n", "\n")
    if "  - mediar-bundles/*\n" not in ws_txt:
        needle = "  - packages/*/*\n"
        if needle not in ws_txt:
            raise RuntimeError("Could not locate '  - packages/*/*' in pnpm-workspace.yaml")
        ws_txt = ws_txt.replace(needle, needle + "  - mediar-bundles/*\n", 1)
        ws_yaml.write_text(ws_txt, encoding="utf-8", newline="\n")

    root_pkg_path = urjarvis / "package.json"
    root_pkg = json.loads(root_pkg_path.read_text("utf-8"))
    workspaces = list(root_pkg.get("workspaces") or [])
    if "mediar-bundles/*" not in workspaces:
        workspaces.append("mediar-bundles/*")
        root_pkg["workspaces"] = workspaces
        root_pkg_path.write_text(json.dumps(root_pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def _patch_workspace_bundle_manifest(pkg_dir: Path, dsh_version: str, ws_specs: dict[str, str]) -> None:
    manifest_path = pkg_dir / "package.json"
    doc = json.loads(manifest_path.read_text("utf-8"))
    doc["version"] = dsh_version
    doc["private"] = True
    doc["license"] = "MIT"

    deps: dict[str, str] = {}
    for k, v in (doc.get("dependencies") or {}).items():
        deps[k] = ws_specs.get(k, v)

    peers: dict[str, str] = {}
    for k, v in (doc.get("peerDependencies") or {}).items():
        if k == "@deepseek-ai/schemastery" and k in ws_specs:
            deps[k] = ws_specs[k]
        else:
            peers[k] = ws_specs.get(k, v)
    if "@deepseek-ai/cordis" in ws_specs:
        peers.setdefault("@deepseek-ai/cordis", ws_specs["@deepseek-ai/cordis"])

    if deps:
        doc["dependencies"] = dict(sorted(deps.items()))
    else:
        doc.pop("dependencies", None)
    if peers:
        doc["peerDependencies"] = dict(sorted(peers.items()))
    else:
        doc.pop("peerDependencies", None)
    # Remove optional peer metadata so pnpm links workspace peers directly without hitting npmjs.org
    doc.pop("peerDependenciesMeta", None)

    files = sorted(
        p.relative_to(pkg_dir).as_posix()
        for p in pkg_dir.rglob("*")
        if p.is_file() and p.name != "package.json"
    )
    doc["files"] = files
    manifest_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def apply_overlay(urjarvis: Path, *, edition: str = "cn", seed_core: Path | None = None) -> None:
    urjarvis = urjarvis.resolve()
    root_pkg = json.loads((urjarvis / "package.json").read_text("utf-8"))
    dsh_version = str(root_pkg["version"])
    ws_specs = _discover_workspace_specs(urjarvis)
    _register_mediar_workspace_glob(urjarvis)

    # Clean up any legacy packages/jarvis/mediar-* directories if re-running on an existing tree
    for legacy in ("mediar-shell", "mediar-plugin"):
        legacy_dir = urjarvis / "packages" / "jarvis" / legacy
        if legacy_dir.exists():
            shutil.rmtree(legacy_dir)

    # 1. Generate @mediar/urjarvis-mediar-shell and @mediar/urjarvis-mediar into mediar-bundles/
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "shell"))
    sys.path.insert(0, str(ROOT / "integrations" / "urjarvis"))
    import make_bundle  # type: ignore
    import make_shell  # type: ignore

    bundles_root = urjarvis / "mediar-bundles"
    shell_dir = bundles_root / "mediar-shell"
    plugin_dir = bundles_root / "mediar-plugin"
    if shell_dir.exists():
        shutil.rmtree(shell_dir)
    if plugin_dir.exists():
        shutil.rmtree(plugin_dir)
    bundles_root.mkdir(parents=True, exist_ok=True)

    make_shell.build(str(shell_dir))
    make_bundle.build(
        str(plugin_dir),
        dist=True,
        edition=edition,
        mode="standalone",
        seed_core=str(seed_core.resolve()) if seed_core else None,
    )
    _patch_workspace_bundle_manifest(shell_dir, dsh_version, ws_specs)
    _patch_workspace_bundle_manifest(plugin_dir, dsh_version, ws_specs)

    # 2. Register @mediar/* workspace packages in apps/desktop-host/package.json
    host_pkg_path = urjarvis / "apps" / "desktop-host" / "package.json"
    host_pkg = json.loads(host_pkg_path.read_text("utf-8"))
    deps = dict(host_pkg.get("dependencies") or {})
    deps.pop("@mediar/dsh-mediar-shell", None)
    deps.pop("@mediar/dsh-mediar", None)
    deps["@mediar/urjarvis-mediar-shell"] = "workspace:*"
    deps["@mediar/urjarvis-mediar"] = "workspace:*"
    host_pkg["dependencies"] = deps
    host_pkg_path.write_text(json.dumps(host_pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    # 3. Ensure apps/desktop/scripts/package-target.ts packs @mediar/* alongside @urjarvis/*
    pkg_target_path = urjarvis / "apps" / "desktop" / "scripts" / "package-target.ts"
    pt_txt = pkg_target_path.read_text("utf-8").replace("\r\n", "\n")
    target_needle = "'--filter', '@urjarvis/*',"
    replacement = "'--filter', '@urjarvis/*', '--filter', '@mediar/*',"
    if replacement not in pt_txt:
        if target_needle not in pt_txt:
            raise RuntimeError("Could not locate @urjarvis/* pack filter in package-target.ts")
        pt_txt = pt_txt.replace(target_needle, replacement, 1)
        pkg_target_path.write_text(pt_txt, encoding="utf-8", newline="\n")

    # 4. Seal JARVIS_CN_BRAND in apps/desktop/src/jarvis-brand.ts as Mediar CN
    brand_path = urjarvis / "apps" / "desktop" / "src" / "jarvis-brand.ts"
    brand_txt = brand_path.read_text("utf-8").replace("\r\n", "\n")
    old_cn_block = """export const JARVIS_CN_BRAND: DesktopBrand = Object.freeze({
  ...JARVIS_BRAND,
  edition: 'cn',
  productName: '贾维斯',
  executableName: undefined,
  windowsExecutableName: 'Jiaweisi',
  applicationName: 'Jiaweisi Agent',
  displayName: '贾维斯',
  displayNameZh: '贾维斯',
  appId: 'cn.urjarvis.agent',
  protocolScheme: 'jiaweisi-agent',
  artifactPrefix: 'jiaweisi',
  homeDirName: '.jiaweisi-agent',
  updateOrigin: 'https://wukonai.cn',
  commandOwner: 'JiaweisiAgent',
  bootWordmark: '贾维斯',
})"""
    new_cn_block = """export const JARVIS_CN_BRAND: DesktopBrand = Object.freeze({
  ...JARVIS_BRAND,
  edition: 'cn',
  productName: 'Mediar',
  executableName: 'Mediar',
  windowsExecutableName: 'Mediar',
  applicationName: 'Mediar',
  displayName: 'mediar',
  displayNameZh: 'mediar',
  company: 'WukonAI',
  copyrightHolder: 'WukonAI',
  appId: 'cn.wukonai.mediar',
  protocolScheme: 'mediar',
  artifactPrefix: 'mediar',
  homeDirName: '.mediar-app',
  bundles: Object.freeze([
    '@urjarvis/dsh-jarvis-bundle',
    '@mediar/urjarvis-mediar-shell',
    '@mediar/urjarvis-mediar',
  ]),
  updateOrigin: 'https://mediar.wukonai.cn',
  updatePathPrefix: 'downloads/mediar-app',
  commandOwner: 'MediarApp',
  bootWordmark: 'mediar',
  nativeWelcome: false,
})"""
    # Earlier overlay revisions also listed the forge bundle or uppercase MEDIAR; upgrade such trees in place
    legacy_variants = [
        new_cn_block.replace("displayName: 'mediar',\n  displayNameZh: 'mediar',", "displayName: 'Mediar',\n  displayNameZh: 'Mediar',")
                    .replace("bootWordmark: 'mediar',", "bootWordmark: 'MEDIAR',"),
    ]
    legacy_variants.append(
        legacy_variants[0].replace(
            "  bundles: Object.freeze([\n",
            "  bundles: Object.freeze([\n    '@deepseek-ai/dsh-experimental-forge-bundle',\n", 1)
    )
    legacy_variants.append(
        new_cn_block.replace(
            "  bundles: Object.freeze([\n",
            "  bundles: Object.freeze([\n    '@deepseek-ai/dsh-experimental-forge-bundle',\n", 1)
    )
    if new_cn_block not in brand_txt:
        replaced = False
        for cand in [*legacy_variants, old_cn_block]:
            if cand in brand_txt:
                brand_txt = brand_txt.replace(cand, new_cn_block, 1)
                replaced = True
                break
        if not replaced:
            raise RuntimeError("Could not locate JARVIS_CN_BRAND block in jarvis-brand.ts")
        brand_path.write_text(brand_txt, encoding="utf-8", newline="\n")

    # 4b. Desktop Host resolves profile plugin modules from the bundled runtime project manifest
    #     (`<runtime>/package.json`, `@deepseek-ai/dsh-desktop-runtime`, which lists every packed package
    #     incl. @urjarvis/* and @mediar/*) instead of the dsh CLI manifest (`@deepseek-ai/dsh`).
    #     Keep falling back to `@deepseek-ai/dsh` when running in an unpackaged development checkout.
    #     urjarvis 0.4.9 moved this resolution into `install-anchor.ts` (`resolveDesktopInstallAnchor`) with the same
    #     packaged-runtime check; skip patching then.
    host_index = urjarvis / "apps" / "desktop-host" / "src" / "index.ts"
    host_txt = host_index.read_text("utf-8").replace("\r\n", "\n")
    anchor_file = urjarvis / "apps" / "desktop-host" / "src" / "install-anchor.ts"
    anchor_impl = anchor_file.read_text("utf-8").replace("\r\n", "\n") if anchor_file.is_file() else ""
    anchor_old = "  const installAnchor = join(runtimeDir, 'node_modules', '@deepseek-ai', 'dsh', 'package.json')\n"
    anchor_prev = (
        "  // Mediar: resolve from the runtime project manifest so pre-bundled @mediar/* bundles are loader-visible\n"
        "  const installAnchor = join(runtimeDir, 'package.json')\n"
    )
    anchor_new = (
        "  // Mediar: resolve from the runtime project manifest when packaged so pre-bundled @mediar/* bundles are loader-visible\n"
        "  const runtimeManifest = join(runtimeDir, 'package.json')\n"
        "  const isDesktopRuntime = existsSync(runtimeManifest)\n"
        "    && (JSON.parse(readFileSync(runtimeManifest, 'utf8')) as { name?: unknown }).name === '@deepseek-ai/dsh-desktop-runtime'\n"
        "  const installAnchor = isDesktopRuntime\n"
        "    ? runtimeManifest\n"
        "    : join(runtimeDir, 'node_modules', '@deepseek-ai', 'dsh', 'package.json')\n"
    )
    upstream_anchor = (
        "const installAnchor = resolveDesktopInstallAnchor(runtimeDir)" in host_txt
        and "DESKTOP_RUNTIME_PACKAGE_NAME = '@deepseek-ai/dsh-desktop-runtime'" in anchor_impl
        and "return packagedAnchor" in anchor_impl
    )
    if anchor_new not in host_txt and not upstream_anchor:
        fs_imp_line = "import { existsSync, readFileSync } from 'node:fs'\n"
        if fs_imp_line not in host_txt:
            m_imp = re.search(r"^import \{[^}]+\} from 'node:path'\n", host_txt, flags=re.M)
            if not m_imp:
                raise RuntimeError("Could not locate node:path import in apps/desktop-host/src/index.ts")
            host_txt = host_txt[: m_imp.end()] + fs_imp_line + host_txt[m_imp.end() :]
        if anchor_prev in host_txt:
            host_txt = host_txt.replace(anchor_prev, anchor_new, 1)
        elif anchor_old in host_txt:
            host_txt = host_txt.replace(anchor_old, anchor_new, 1)
        else:
            raise RuntimeError("Could not locate installAnchor in apps/desktop-host/src/index.ts")
        host_index.write_text(host_txt, encoding="utf-8", newline="\n")

    # 4c. Repair Desktop profiles written by earlier Mediar development builds on every launch
    shutil.copyfile(ROOT / "packaging" / "desktop" / "mediar-profile-migration.ts",
                    urjarvis / "apps" / "desktop" / "src" / "mediar-profile-migration.ts")
    pm_path = urjarvis / "apps" / "desktop" / "src" / "project-manager.ts"
    pm_txt = pm_path.read_text("utf-8").replace("\r\n", "\n")
    if "migrateMediarProfile" not in pm_txt:
        imp_old = "import { offerBrandBundles } from './jarvis-profile-bundles.ts'\n"
        call_old = "      createPluginProfile(this.paths.profile)\n"
        if imp_old not in pm_txt or call_old not in pm_txt:
            raise RuntimeError("Could not locate profile preparation hooks in project-manager.ts")
        pm_txt = pm_txt.replace(imp_old, imp_old + "import { migrateMediarProfile } from './mediar-profile-migration.ts'\n", 1)
        pm_txt = pm_txt.replace(call_old, call_old + "      migrateMediarProfile(this.paths.profile)\n", 1)
        pm_path.write_text(pm_txt, encoding="utf-8", newline="\n")

    # 4d. Retire legacy dev bundle names in RETIRED_BUNDLES & hide built-in Mediar core bundles in Plugin Manager
    ob_bundles_path = urjarvis / "packages" / "util" / "official-bundles" / "src" / "bundles.ts"
    ob_bundles_txt = ob_bundles_path.read_text("utf-8").replace("\r\n", "\n")
    if "'@mediar/dsh-mediar'" not in ob_bundles_txt:
        m_ret = re.search(r"(export const RETIRED_BUNDLES[^\n]*new Set\(\[\n[\s\S]*?)(\n\]\))", ob_bundles_txt)
        if not m_ret:
            raise RuntimeError("Could not locate RETIRED_BUNDLES closing bracket in bundles.ts")
        ob_bundles_path.write_text(
            ob_bundles_txt[: m_ret.start(2)]
            + "\n  '@mediar/dsh-mediar-shell',\n  '@mediar/dsh-mediar',"
            + ob_bundles_txt[m_ret.start(2) :],
            encoding="utf-8",
            newline="\n",
        )

    ob_pm_path = urjarvis / "packages" / "util" / "official-bundles" / "src" / "plugin-manager.ts"
    ob_pm_txt = ob_pm_path.read_text("utf-8").replace("\r\n", "\n")
    if "'@mediar/urjarvis-mediar'" not in ob_pm_txt:
        m_hid = re.search(r"(export const HIDDEN_BUNDLES[^\n]*new Set\(\[\n[\s\S]*?)(\n\]\))", ob_pm_txt)
        if not m_hid:
            raise RuntimeError("Could not locate HIDDEN_BUNDLES closing bracket in plugin-manager.ts")
        ob_pm_path.write_text(
            ob_pm_txt[: m_hid.start(2)]
            + "\n  '@mediar/urjarvis-mediar-shell',\n  '@mediar/urjarvis-mediar',"
            + ob_pm_txt[m_hid.start(2) :],
            encoding="utf-8",
            newline="\n",
        )

    # 5. Apply video picker patch (0003-mediar-video-picker.patch) if not already applied.
    #    urjarvis 0.4.9 ships the generic file picker (`__DSH_FILE_PICKER__` in preload-app.ts + `filePick` in ipc.ts,
    #    wired from main.ts); then the web side falls back to it instead of adding a second picker IPC.
    picker_patch = ROOT / "shell" / "patches" / "0003-mediar-video-picker.patch"
    ipc_txt = (urjarvis / "apps" / "desktop" / "src" / "ipc.ts").read_text("utf-8")
    preload_txt = (urjarvis / "apps" / "desktop" / "src" / "preload-app.ts").read_text("utf-8")
    upstream_file_picker = "__DSH_FILE_PICKER__" in preload_txt and "filePick: 'dsh-desktop:file-pick'" in ipc_txt
    if "mediarVideoPick" not in ipc_txt and not upstream_file_picker:
        # Normalize target files & patch to LF so Windows core.autocrlf=true checkouts apply cleanly
        for rel in PICKER_PATCH_TARGETS:
            target_file = urjarvis / rel
            if target_file.is_file():
                normalized = target_file.read_text("utf-8").replace("\r\n", "\n")
                target_file.write_text(normalized, encoding="utf-8", newline="\n")
        patch_lf = picker_patch.read_text("utf-8").replace("\r\n", "\n")
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", suffix=".patch", delete=False) as tf:
            tf.write(patch_lf)
            tmp_patch = Path(tf.name)
        try:
            subprocess.run(
                ["git", "-C", str(urjarvis), "apply", "--ignore-space-change", "--ignore-whitespace", str(tmp_patch)],
                check=True,
            )
        finally:
            tmp_patch.unlink(missing_ok=True)


def render_icons(urjarvis: Path) -> None:
    """Render editor/brand/mediar-mark.svg into apps/desktop/resources/ & installer/assets/ via ESM sharp."""
    urjarvis = urjarvis.resolve()
    svg_src = ROOT / "editor" / "brand" / "mediar-mark.svg"
    res_dir = urjarvis / "apps" / "desktop" / "resources"
    inst_dir = urjarvis / "apps" / "desktop" / "installer" / "assets"
    for name in ("icon.svg", "icon-macos.svg", "icon-windows.svg"):
        shutil.copyfile(svg_src, res_dir / name)

    # Extract viewBox & inner SVG content of mediar-mark.svg so we can compose crisp Windows installer banners too
    svg_raw = svg_src.read_text("utf-8")
    vb_match = re.search(r'viewBox="([^"]+)"', svg_raw)
    svg_viewbox = vb_match.group(1).strip() if vb_match else "0 0 512 512"
    inner_match = re.search(r"<svg[^>]*>(.*)</svg>", svg_raw, flags=re.S)
    svg_inner = inner_match.group(1).strip() if inner_match else ""

    node_script = r"""
import fs from 'node:fs';
import path from 'node:path';
import sharp from 'sharp';

const [resDir, instDir, svgViewBox, svgInner] = process.argv.slice(1);
const svgBuf = fs.readFileSync(path.join(resDir, 'icon.svg'));

function packIco(entries) {
  const header = Buffer.alloc(6 + 16 * entries.length);
  header.writeUInt16LE(0, 0);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(entries.length, 4);
  let offset = header.length;
  entries.forEach((e, idx) => {
    const at = 6 + 16 * idx;
    header.writeUInt8(e.size % 256, at);
    header.writeUInt8(e.size % 256, at + 1);
    header.writeUInt8(0, at + 2);
    header.writeUInt8(0, at + 3);
    header.writeUInt16LE(1, at + 4);
    header.writeUInt16LE(32, at + 6);
    header.writeUInt32LE(e.png.length, at + 8);
    header.writeUInt32LE(offset, at + 12);
    offset += e.png.length;
  });
  return Buffer.concat([header, ...entries.map(e => e.png)]);
}

function bannerSvg(width, height, dark) {
  const bg = dark ? '#151517' : '#FFFFFF';
  const fg = dark ? '#F5F6F8' : '#141518';
  const sub = dark ? '#9CA3AF' : '#6B7280';
  const scale = height / 196;
  const iconSize = Math.round(76 * scale);
  const iconX = Math.round(64 * scale);
  const iconY = Math.round((height - iconSize) / 2);
  const textX = iconX + iconSize + Math.round(22 * scale);
  const titleY = Math.round(height * 0.49);
  const subY = Math.round(height * 0.67);
  return Buffer.from(
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">` +
    `<rect width="${width}" height="${height}" fill="${bg}"/>` +
    `<svg x="${iconX}" y="${iconY}" width="${iconSize}" height="${iconSize}" viewBox="${svgViewBox}">${svgInner}</svg>` +
    `<text x="${textX}" y="${titleY}" fill="${fg}" font-family="-apple-system,Segoe UI,Arial,sans-serif" font-size="${Math.round(38 * scale)}" font-weight="700" letter-spacing="1.5">MEDIAR</text>` +
    `<text x="${textX}" y="${subY}" fill="${sub}" font-family="-apple-system,Segoe UI,Arial,sans-serif" font-size="${Math.round(15 * scale)}" font-weight="500">AI Video Creation Studio</text>` +
    `</svg>`,
    'utf8'
  );
}

function sidebarSvg(width, height) {
  const iconSize = 64;
  const iconX = Math.round((width - iconSize) / 2);
  const iconY = 64;
  return Buffer.from(
    `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">` +
    `<rect width="${width}" height="${height}" fill="#FFFFFF"/>` +
    `<svg x="${iconX}" y="${iconY}" width="${iconSize}" height="${iconSize}" viewBox="${svgViewBox}">${svgInner}</svg>` +
    `<text x="${Math.round(width / 2)}" y="${iconY + iconSize + 28}" text-anchor="middle" fill="#141518" font-family="-apple-system,Segoe UI,Arial,sans-serif" font-size="18" font-weight="700" letter-spacing="1">MEDIAR</text>` +
    `</svg>`,
    'utf8'
  );
}

for (const out of ['icon.png', 'icon-macos.png', 'icon-windows.png']) {
  const png = await sharp(svgBuf, { density: 300 }).resize(1024, 1024).png().toBuffer();
  fs.writeFileSync(path.join(resDir, out), png);
}
const sizes = [16, 20, 24, 32, 40, 48, 64];
const entries = [];
for (const size of sizes) {
  const png = await sharp(svgBuf, { density: 300 }).resize(size, size).png().toBuffer();
  entries.push({ size, png });
}
fs.writeFileSync(path.join(resDir, 'tray-windows.ico'), packIco(entries));

if (fs.existsSync(instDir) && svgInner) {
  const banners = [
    ['brand.png', 600, 196, false],
    ['brand-2x.png', 1200, 392, false],
    ['brand-dark.png', 600, 196, true],
    ['brand-dark.png' && 'brand-dark-2x.png', 1200, 392, true],
  ];
  for (const [file, w, h, dark] of banners) {
    const png = await sharp(bannerSvg(w, h, dark)).resize(w, h).png().toBuffer();
    fs.writeFileSync(path.join(instDir, file), png);
  }
  const sidePng = await sharp(sidebarSvg(164, 314)).resize(164, 314).png().toBuffer();
  fs.writeFileSync(path.join(instDir, 'uninstaller-sidebar.png'), sidePng);
}
console.log('Rendered Mediar desktop icons, tray-windows.ico, and Windows installer brand assets');
"""
    subprocess.run(
        ["node", "--input-type=module", "-e", node_script, str(res_dir), str(inst_dir), svg_viewbox, svg_inner],
        cwd=str(urjarvis / "apps" / "desktop"),
        check=True,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Overlay Mediar CN desktop brand & bundles onto wukonai/urjarvis checkout")
    ap.add_argument("--urjarvis", required=True, type=Path, help="Path to wukonai/urjarvis checkout")
    ap.add_argument("--edition", default="cn", choices=("cn", "global"))
    ap.add_argument("--seed-core", default=None, type=Path, help="Optional mediar-core-*.tar.gz to embed for zero-download first-run init")
    ap.add_argument("--render-icons", action="store_true", help="Render PNG & ICO icons via sharp (run after pnpm install)")
    ap.add_argument("--icons-only", action="store_true", help="Only render icons (when overlay was already applied)")
    args = ap.parse_args()

    if not args.icons_only:
        apply_overlay(args.urjarvis, edition=args.edition, seed_core=args.seed_core)
        print(f"[overlay] Applied Mediar ({args.edition}) desktop overlay onto {args.urjarvis}")
    if args.render_icons or args.icons_only:
        render_icons(args.urjarvis)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
