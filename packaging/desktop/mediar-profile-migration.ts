/**
 * Mediar CN standalone desktop: repair Desktop profiles written by earlier development builds.
 * (Copied into `<urjarvis>/apps/desktop/src/` by mediar's packaging/overlay_urjarvis_desktop.py.)
 *
 * Early Mediar development builds linked `@mediar/dsh-mediar` and `@mediar/dsh-mediar-shell` into the
 * profile from a source checkout, and a later build also selected DeepSeek's experimental forge bundle
 * (code review, issues). Both leave the standalone video studio without its own shell: the stale links
 * fail to resolve, their rows in the person's patch layer shadow the bundled `@mediar/urjarvis-mediar*`
 * rows, and the sidebar shows coding entries. Every launch strips the retired names; the forge bundle is
 * dropped once (recorded in {@link MIGRATION_FILE}) so a person who switches it back on keeps it.
 * Sessions, credentials, model keys, and workspaces are never touched.
 */

import { existsSync, lstatSync, readFileSync, unlinkSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

/** Retired development packages that must never stay in a Mediar profile. */
export const RETIRED_MEDIAR_PACKAGES: readonly string[] = ['@mediar/dsh-mediar', '@mediar/dsh-mediar-shell']

/** Bundles the standalone studio drops once from profiles that earlier builds selected them in. */
const ONCE_DROPPED_BUNDLES: readonly string[] = ['@deepseek-ai/dsh-experimental-forge-bundle']

/** Record of the one-time migration steps already applied to a profile. */
export const MIGRATION_FILE = 'mediar-profile-migration.json'
const MIGRATION_VERSION = 1

interface Manifest {
  dependencies?: Record<string, string>
  dsh?: { profile?: { bundles?: string[] } & Record<string, unknown> } & Record<string, unknown>
  [key: string]: unknown
}

function readJson<T>(path: string): T | undefined {
  try {
    return JSON.parse(readFileSync(path, 'utf8')) as T
  } catch {
    return undefined
  }
}

/** Remove top-level patch entries that name a retired package; returns the new text or undefined when unchanged. */
export function stripRetiredPatchEntries(text: string): string | undefined {
  if (!RETIRED_MEDIAR_PACKAGES.some(name => text.includes(name))) return undefined
  const lines = text.replaceAll('\r\n', '\n').split('\n')
  const out: string[] = []
  let block: string[] = []
  const flush = (): void => {
    const joined = block.join('\n')
    const retired = RETIRED_MEDIAR_PACKAGES.some(name =>
      new RegExp(`["']?${name.replace(/[/-]/g, '\\$&')}(?:/[\\w-]+)?["']?\\s*$`, 'm').test(joined))
    if (!retired) out.push(...block)
    block = []
  }
  for (const line of lines) {
    if (line.startsWith('- ')) flush()
    if (line.startsWith('- ') || block.length > 0) block.push(line)
    else out.push(line)
  }
  flush()
  const next = out.join('\n')
  return next === text ? undefined : next
}

/**
 * Repair one initialized Mediar Desktop profile. The caller holds the profile lock.
 * @param profileDir - the Desktop profile directory.
 * @returns names of what was changed, for diagnostics.
 */
export function migrateMediarProfile(profileDir: string): string[] {
  const changed: string[] = []
  const manifestPath = join(profileDir, 'package.json')
  const manifest = readJson<Manifest>(manifestPath)
  if (manifest === undefined) return changed
  const record = readJson<{ version?: number }>(join(profileDir, MIGRATION_FILE))
  const firstRun = (record?.version ?? 0) < MIGRATION_VERSION

  let dirty = false
  if (manifest.dependencies !== undefined) {
    for (const name of RETIRED_MEDIAR_PACKAGES) {
      if (name in manifest.dependencies) {
        delete manifest.dependencies[name]
        changed.push(`dependency ${name}`)
        dirty = true
      }
    }
    if (Object.keys(manifest.dependencies).length === 0) {
      delete manifest.dependencies
    }
  }
  const bundles = manifest.dsh?.profile?.bundles
  if (Array.isArray(bundles)) {
    const drop = new Set([...RETIRED_MEDIAR_PACKAGES, ...(firstRun ? ONCE_DROPPED_BUNDLES : [])])
    const kept = bundles.filter(name => !drop.has(name))
    if (kept.length !== bundles.length) {
      changed.push(...bundles.filter(name => drop.has(name)).map(name => `bundle ${name}`))
      manifest.dsh = { ...manifest.dsh, profile: { ...manifest.dsh?.profile, bundles: kept } }
      dirty = true
    }
  }
  if (dirty) writeFileSync(manifestPath, `${JSON.stringify(manifest, undefined, 2)}\n`)

  for (const name of RETIRED_MEDIAR_PACKAGES) {
    const link = join(profileDir, 'node_modules', ...name.split('/'))
    try {
      if (lstatSync(link).isSymbolicLink()) {
        unlinkSync(link)
        changed.push(`link ${name}`)
      }
    } catch {
      // absent
    }
  }

  const patchPath = join(profileDir, 'cordis.patch.yml')
  if (existsSync(patchPath)) {
    const next = stripRetiredPatchEntries(readFileSync(patchPath, 'utf8'))
    if (next !== undefined) {
      writeFileSync(`${patchPath}.mediar-backup`, readFileSync(patchPath))
      writeFileSync(patchPath, next)
      changed.push('patch rows')
    }
  }

  if (firstRun) {
    writeFileSync(join(profileDir, MIGRATION_FILE), `${JSON.stringify({ version: MIGRATION_VERSION }, undefined, 2)}\n`, { mode: 0o600 })
  }
  return changed
}
