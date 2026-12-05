const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/

export function isValidName(value: string): boolean {
  return NAME_RE.test(value)
}

export function slug(text: string, fallback = 'node'): string {
  const s = text
    .toLowerCase()
    .replace(/[^a-z0-9_.-]+/g, '-')
    .replace(/^[^a-z0-9]+/, '')
    .replace(/-+$/, '')
    .slice(0, 50)
  return s || fallback
}

/** A name not in ``taken``: ``base``, then ``base-2``, ``base-3`` ... Deterministic. */
export function uniqueName(base: string, taken: Iterable<string>): string {
  const used = new Set(taken)
  const clean = slug(base)
  if (!used.has(clean)) return clean
  for (let i = 2; ; i++) {
    const candidate = `${clean}-${i}`
    if (!used.has(candidate)) return candidate
  }
}
