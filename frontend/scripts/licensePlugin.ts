import fs from 'node:fs'
import path from 'node:path'
import type { Plugin } from 'vite'

export interface LicenseInventoryEntry {
  name: string
  version: string
  license: string
}

export interface LicenseInventoryDocument {
  schemaVersion: number
  description?: string
  packages: LicenseInventoryEntry[]
}

const ALLOWED_LICENSES = new Set([
  'MIT',
  'ISC',
  'BSD-2-Clause',
  'BSD-3-Clause',
  'Apache-2.0',
  '0BSD',
])

export function readLicenseInventory(inventoryPath: string): LicenseInventoryDocument {
  if (!fs.existsSync(inventoryPath)) {
    throw new Error(`Licence inventory file not found: ${inventoryPath}`)
  }
  const raw = JSON.parse(fs.readFileSync(inventoryPath, 'utf-8')) as LicenseInventoryDocument
  if (!raw || !Array.isArray(raw.packages)) {
    throw new Error(`Invalid licence inventory format in ${inventoryPath}`)
  }
  return raw
}

export function resolvePackageInfoFromFile(filePath: string): LicenseInventoryEntry | null {
  const clean = filePath.replace(/^\0/, '').split('?')[0]
  if (!clean.includes('node_modules')) return null

  let dir = path.dirname(clean)
  while (dir && dir !== path.dirname(dir)) {
    if (path.basename(dir) === 'node_modules') break
    const pkgJsonPath = path.join(dir, 'package.json')
    if (fs.existsSync(pkgJsonPath)) {
      try {
        const parsed = JSON.parse(fs.readFileSync(pkgJsonPath, 'utf-8')) as {
          name?: string
          version?: string
          license?: string | { type?: string }
        }
        if (parsed.name && parsed.version) {
          const lic =
            typeof parsed.license === 'string'
              ? parsed.license
              : (parsed.license?.type ?? 'UNKNOWN')
          return {
            name: parsed.name,
            version: parsed.version,
            license: lic,
          }
        }
      } catch {
        /* continue walking upwards if nested sub-package.json has no name/version */
      }
    }
    dir = path.dirname(dir)
  }
  return null
}

export function collectRuntimePackagesFromManifest(frontendRoot: string): LicenseInventoryEntry[] {
  const pkgPath = path.join(frontendRoot, 'package.json')
  const pkg = JSON.parse(fs.readFileSync(pkgPath, 'utf-8')) as {
    dependencies?: Record<string, string>
  }
  const results: LicenseInventoryEntry[] = []
  for (const depName of Object.keys(pkg.dependencies ?? {}).sort()) {
    const depPkgJson = path.join(frontendRoot, 'node_modules', depName, 'package.json')
    if (!fs.existsSync(depPkgJson)) {
      throw new Error(`Declared runtime dependency "${depName}" is not installed in node_modules`)
    }
    const depMeta = JSON.parse(fs.readFileSync(depPkgJson, 'utf-8')) as {
      name: string
      version: string
      license?: string
    }
    results.push({
      name: depMeta.name,
      version: depMeta.version,
      license: depMeta.license ?? 'UNKNOWN',
    })
  }
  return results
}

export function verifyBundledLicenses(
  bundledPackages: readonly LicenseInventoryEntry[],
  inventory: LicenseInventoryDocument,
): void {
  const byName = new Map<string, LicenseInventoryEntry[]>()
  for (const entry of inventory.packages) {
    if (!entry.name || !entry.version || !entry.license) {
      throw new Error(`Incomplete licence inventory entry: ${JSON.stringify(entry)}`)
    }
    if (!ALLOWED_LICENSES.has(entry.license)) {
      throw new Error(
        `Package ${entry.name}@${entry.version} has unapproved licence "${entry.license}" in LICENSES.json`,
      )
    }
    const list = byName.get(entry.name) ?? []
    list.push(entry)
    byName.set(entry.name, list)
  }

  const missing: string[] = []
  const mismatched: string[] = []

  const uniqueBundled = new Map<string, LicenseInventoryEntry>()
  for (const pkg of bundledPackages) {
    uniqueBundled.set(`${pkg.name}@${pkg.version}`, pkg)
  }

  for (const pkg of [...uniqueBundled.values()].sort((a, b) => a.name.localeCompare(b.name))) {
    const candidates = byName.get(pkg.name)
    if (!candidates || candidates.length === 0) {
      missing.push(`${pkg.name}@${pkg.version} (${pkg.license})`)
      continue
    }
    const exact = candidates.find((c) => c.version === pkg.version)
    if (!exact) {
      mismatched.push(
        `${pkg.name}: bundled ${pkg.version}, LICENSES.json has ${candidates.map((c) => c.version).join(', ')}`,
      )
      continue
    }
    if (exact.license !== pkg.license) {
      mismatched.push(
        `${pkg.name}@${pkg.version}: bundled licence "${pkg.license}" != LICENSES.json "${exact.license}"`,
      )
    }
  }

  if (missing.length > 0 || mismatched.length > 0) {
    const lines: string[] = ['Bundled package licence inventory verification failed (LICENSES.json):']
    if (missing.length > 0) {
      lines.push(`  Missing from LICENSES.json: ${missing.join('; ')}`)
    }
    if (mismatched.length > 0) {
      lines.push(`  Version/licence mismatch: ${mismatched.join('; ')}`)
    }
    throw new Error(lines.join('\n'))
  }
}

export function licenseInventoryPlugin(inventoryPath: string, frontendRoot: string): Plugin {
  const seenFiles = new Set<string>()

  return {
    name: 'cyberrange-license-inventory',
    apply: 'build',
    load(id) {
      if (id.includes('node_modules')) {
        seenFiles.add(id)
      }
      return null
    },
    generateBundle() {
      for (const modId of this.getModuleIds()) {
        if (modId.includes('node_modules')) {
          seenFiles.add(modId)
        }
      }
      const bundled: LicenseInventoryEntry[] = [
        ...collectRuntimePackagesFromManifest(frontendRoot),
      ]
      for (const file of seenFiles) {
        const info = resolvePackageInfoFromFile(file)
        if (info) bundled.push(info)
      }
      const inventory = readLicenseInventory(inventoryPath)
      verifyBundledLicenses(bundled, inventory)
    },
  }
}
