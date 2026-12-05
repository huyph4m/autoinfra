/**
 * XSS-safe Markdown renderer & defense-in-depth HTML fragment sanitizer (T62 Criterion 3, Invariant 14).
 *
 * Mirrors `src/cyberrange/knowledge/markdown.py` 1-for-1 for live split-pane preview AND
 * enforces a strict tag/attribute/scheme allow-list over server-returned `ScriptView.html`
 * before rendering:
 * - Every source character in Markdown is HTML-escaped first; `<script>`, `<iframe>`, `<svg>`,
 *   event handlers (`onerror=`, `onclick=`), and raw HTML render only as inert escaped text.
 * - Links allow ONLY `http`, `https`, `mailto`, and `#anchor` (no credentials, no whitespace or
 *   control-character obfuscation, never `javascript:`, `data:`, `vbscript:`, or `file:`).
 * - Images are rendered as `[image: alt]` text placeholders so rendering a script never triggers
 *   external network requests (`default-src 'none'`).
 */

const ALLOWED_LINK_SCHEMES = new Set(['http', 'https', 'mailto'])
export const MAX_SCRIPT_BYTES = 256 * 1024
const MAX_LINES = 5000
const MAX_URL_LENGTH = 2048

const ALLOWED_HTML_TAGS = new Set([
  'h1',
  'h2',
  'h3',
  'h4',
  'h5',
  'h6',
  'p',
  'strong',
  'em',
  'code',
  'pre',
  'blockquote',
  'ul',
  'ol',
  'li',
  'hr',
  'br',
  'a',
])

export function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#x27;')
}

function unescapeBasicEntities(escaped: string): string {
  return escaped
    .replace(/&#x27;/gi, "'")
    .replace(/&quot;/gi, '"')
    .replace(/&gt;/gi, '>')
    .replace(/&lt;/gi, '<')
    .replace(/&amp;/gi, '&')
}

function hasControlOrWhitespace(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i)
    if (code <= 32 || code === 127) return true
  }
  return false
}

/**
 * Positive-listed href check matching `src/cyberrange/knowledge/markdown.py::safe_href`.
 */
export function safeHref(url: string): string | null {
  if (!url || url.length > MAX_URL_LENGTH) return null
  if (hasControlOrWhitespace(url)) return null
  if (url.startsWith('#') && url.length > 1) {
    return url
  }
  const colonIdx = url.indexOf(':')
  if (colonIdx <= 0) return null
  const scheme = url.slice(0, colonIdx).toLowerCase()
  const rest = url.slice(colonIdx + 1)
  if (!ALLOWED_LINK_SCHEMES.has(scheme)) return null

  if (scheme === 'http' || scheme === 'https') {
    if (!rest.startsWith('//') || rest.length <= 2) return null
    const authority = rest.slice(2).split('/')[0]?.split('?')[0]?.split('#')[0] ?? ''
    if (!authority || authority.includes('@')) return null
  } else if (!rest || rest.startsWith('//')) {
    return null
  }
  return url
}

/**
 * Validate an external video URL (`http` or `https` only, with hostname, no credentials,
 * no whitespace or control characters, max 2048 chars — matching `KnowledgeService.validate_link`).
 */
export function safeExternalVideoUrl(raw: string | null | undefined): string | null {
  if (!raw) return null
  const trimmed = raw.trim()
  if (!trimmed || trimmed.length > MAX_URL_LENGTH || hasControlOrWhitespace(trimmed)) {
    return null
  }
  try {
    const parsed = new URL(trimmed)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null
    if (!parsed.hostname) return null
    if (parsed.username || parsed.password || trimmed.split('/')[2]?.includes('@')) return null
    return trimmed
  } catch {
    return null
  }
}

const LINK_RE = /\[([^\[\]\n]{0,300})\]\(([^()\s]{1,2048})(?:\s+&quot;[^\n]{0,200}?&quot;)?\)/g
const IMAGE_RE = /!\[([^\[\]\n]{0,300})\]\(([^()\s]{1,2048})\)/g
const CODE_RE = /`([^`\n]+)`/g
const BOLD_RE = /\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__/g
const ITALIC_RE =
  /(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])|(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])/g
const HEADING_RE = /^(#{1,6})[ \t]+(.+?)[ \t#]*$/
const BULLET_RE = /^[ \t]{0,3}[-*+][ \t]+(.*)$/
const NUMBERED_RE = /^[ \t]{0,3}\d{1,9}[.)][ \t]+(.*)$/
const RULE_RE = /^[ \t]{0,3}([-*_])([ \t]*\1){2,}[ \t]*$/
const FENCE_RE = /^[ \t]{0,3}(```|~~~)/

function renderEmphasis(text: string): string {
  const withBold = text.replace(
    BOLD_RE,
    (_m, g1: string | undefined, g2: string | undefined) => `<strong>${g1 ?? g2 ?? ''}</strong>`,
  )
  return withBold.replace(
    ITALIC_RE,
    (_m, g1: string | undefined, g2: string | undefined) => `<em>${g1 ?? g2 ?? ''}</em>`,
  )
}

function resolveEscapedLinkTarget(escapedUrl: string): string | null {
  const original = unescapeBasicEntities(escapedUrl)
  const safe = safeHref(original)
  if (!safe) return null
  return escapeHtml(safe)
}

function renderInlineNoCode(text: string): string {
  const stash: string[] = []
  const hold = (markup: string): string => {
    stash.push(markup)
    return `\x00${stash.length - 1}\x00`
  }

  let next = text.replace(IMAGE_RE, (_m, alt: string) =>
    hold(alt ? `[image: ${alt}]` : '[image]'),
  )
  next = next.replace(LINK_RE, (_m, label: string, rawTarget: string) => {
    const target = resolveEscapedLinkTarget(rawTarget)
    if (!target) return label
    const targetAttr = target.startsWith('#') ? '' : ' target="_blank"'
    return hold(
      `<a href="${target}" rel="noopener noreferrer nofollow"${targetAttr}>${renderEmphasis(label)}</a>`,
    )
  })
  next = renderEmphasis(next)
  return next.replace(/\x00(\d+)\x00/g, (_m, idx: string) => stash[Number(idx)] ?? '')
}

function renderInline(escaped: string): string {
  const parts: string[] = []
  let last = 0
  for (const match of escaped.matchAll(CODE_RE)) {
    const start = match.index ?? 0
    parts.push(renderInlineNoCode(escaped.slice(last, start)))
    parts.push(`<code>${match[1] ?? ''}</code>`)
    last = start + match[0].length
  }
  parts.push(renderInlineNoCode(escaped.slice(last)))
  return parts.join('')
}

/**
 * Pure client-side safe Markdown renderer matching `src/cyberrange/knowledge/markdown.py`.
 */
export function renderSafeMarkdown(source: string): string {
  const cleaned = source.replace(/\x00/g, '')
  const lines = cleaned.replace(/\r\n/g, '\n').replace(/\r/g, '\n').split('\n').slice(0, MAX_LINES)
  const out: string[] = []
  let paragraph: string[] = []
  let index = 0

  const flush = () => {
    if (paragraph.length > 0) {
      const joined = paragraph.join(' ')
      out.push(`<p>${renderInline(escapeHtml(joined))}</p>`)
      paragraph = []
    }
  }

  while (index < lines.length) {
    const line = lines[index] ?? ''
    const fence = FENCE_RE.exec(line)
    if (fence) {
      flush()
      const marker = fence[1] ?? '```'
      const body: string[] = []
      index += 1
      while (index < lines.length && !(lines[index] ?? '').trimStart().startsWith(marker)) {
        body.push(lines[index] ?? '')
        index += 1
      }
      index += 1
      out.push(`<pre><code>${escapeHtml(body.join('\n'))}</code></pre>`)
      continue
    }

    if (!line.trim()) {
      flush()
      index += 1
      continue
    }

    const heading = HEADING_RE.exec(line)
    if (heading) {
      flush()
      const level = (heading[1] ?? '#').length
      out.push(`<h${level}>${renderInline(escapeHtml(heading[2] ?? ''))}</h${level}>`)
      index += 1
      continue
    }

    if (RULE_RE.test(line)) {
      flush()
      out.push('<hr>')
      index += 1
      continue
    }

    if (line.trimStart().startsWith('>')) {
      flush()
      const quoted: string[] = []
      while (index < lines.length && (lines[index] ?? '').trimStart().startsWith('>')) {
        quoted.push((lines[index] ?? '').trimStart().slice(1).trimStart())
        index += 1
      }
      const inner = renderInline(escapeHtml(quoted.join(' ')))
      out.push(`<blockquote><p>${inner}</p></blockquote>`)
      continue
    }

    const bullet = BULLET_RE.exec(line)
    const numbered = NUMBERED_RE.exec(line)
    if (bullet || numbered) {
      flush()
      const pattern = bullet ? BULLET_RE : NUMBERED_RE
      const tag = bullet ? 'ul' : 'ol'
      const items: string[] = []
      while (index < lines.length) {
        const found = pattern.exec(lines[index] ?? '')
        if (!found) break
        items.push(`<li>${renderInline(escapeHtml(found[1] ?? ''))}</li>`)
        index += 1
      }
      out.push(`<${tag}>${items.join('')}</${tag}>`)
      continue
    }

    paragraph.push(line.trim())
    index += 1
  }

  flush()
  return out.join('\n')
}

/**
 * Defense-in-depth sanitizer over server-rendered `ScriptView.html`.
 * Allows ONLY `ALLOWED_HTML_TAGS`, strips every event handler or unexpected attribute,
 * and validates `<a href>` with `safeHref` (converting disallowed links to plain text).
 */
export function sanitizeRenderedScriptHtml(rawHtml: string): string {
  if (!rawHtml) return ''

  // Tokenize tags vs text without ever evaluating active DOM scripts or loading resources.
  const TAG_TOKEN_RE = /<\/?([a-zA-Z0-9]+)(?:\s+([^<>]*))?>/g
  const output: string[] = []
  let lastIndex = 0
  let skipDepth = 0
  let skipTag = ''
  const FORBIDDEN_CONTAINER_TAGS = new Set(['script', 'style', 'iframe', 'object', 'embed', 'svg'])
  const VOID_TAGS = new Set(['hr', 'br'])
  const openAnchorStack: boolean[] = []

  for (const match of rawHtml.matchAll(TAG_TOKEN_RE)) {
    const start = match.index ?? 0
    const fullToken = match[0]
    const rawTag = (match[1] ?? '').toLowerCase()
    const rawAttrs = match[2] ?? ''
    const isClosing = fullToken.startsWith('</')

    const betweenText = rawHtml.slice(lastIndex, start)
    if (skipDepth === 0 && betweenText) {
      // Preserve already-escaped entities while escaping any stray raw `<` or `>`
      output.push(betweenText.replace(/</g, '&lt;').replace(/>/g, '&gt;'))
    }
    lastIndex = start + fullToken.length

    if (skipDepth > 0) {
      if (rawTag === skipTag) {
        skipDepth += isClosing ? -1 : 1
        if (skipDepth <= 0) {
          skipDepth = 0
          skipTag = ''
        }
      }
      continue
    }

    if (FORBIDDEN_CONTAINER_TAGS.has(rawTag) && !isClosing && !fullToken.endsWith('/>')) {
      skipDepth = 1
      skipTag = rawTag
      continue
    }

    if (!ALLOWED_HTML_TAGS.has(rawTag)) {
      continue
    }

    if (rawTag === 'a') {
      if (isClosing) {
        const hadValidHref = openAnchorStack.pop() ?? false
        if (hadValidHref) {
          output.push('</a>')
        }
      } else {
        const hrefMatch = /(?:^|\s)href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))/i.exec(rawAttrs)
        const candidateHref = unescapeBasicEntities(
          hrefMatch?.[1] ?? hrefMatch?.[2] ?? hrefMatch?.[3] ?? '',
        )
        const checked = safeHref(candidateHref)
        if (checked) {
          openAnchorStack.push(true)
          const targetAttr = checked.startsWith('#') ? '' : ' target="_blank"'
          output.push(
            `<a href="${escapeHtml(checked)}" rel="noopener noreferrer nofollow"${targetAttr}>`,
          )
        } else {
          openAnchorStack.push(false)
        }
      }
      continue
    }

    if (VOID_TAGS.has(rawTag)) {
      if (!isClosing) output.push(`<${rawTag}>`)
      continue
    }

    output.push(isClosing ? `</${rawTag}>` : `<${rawTag}>`)
  }

  const trailing = rawHtml.slice(lastIndex)
  if (skipDepth === 0 && trailing) {
    output.push(trailing.replace(/</g, '&lt;').replace(/>/g, '&gt;'))
  }

  while (openAnchorStack.length > 0) {
    if (openAnchorStack.pop()) output.push('</a>')
  }

  return output.join('')
}
