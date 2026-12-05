import { type VNode, defineComponent, h } from 'vue'
import { safeHref, sanitizeRenderedScriptHtml } from '../model/markdownSafe'

const ALLOWED_TAGS = new Set([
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

const VOID_TAGS = new Set(['hr', 'br'])

function decodeEntities(escaped: string): string {
  return escaped
    .replace(/&#x([0-9a-f]+);/gi, (_m, hex: string) => String.fromCodePoint(Number.parseInt(hex, 16)))
    .replace(/&#([0-9]+);/g, (_m, dec: string) => String.fromCodePoint(Number.parseInt(dec, 10)))
    .replace(/&quot;/gi, '"')
    .replace(/&#x27;/gi, "'")
    .replace(/&apos;/gi, "'")
    .replace(/&gt;/gi, '>')
    .replace(/&lt;/gi, '<')
    .replace(/&amp;/gi, '&')
}

interface TreeFrame {
  tag: string
  attrs: Record<string, string>
  children: Array<VNode | string>
}

export function sanitizedHtmlToVNodes(rawHtml: string): Array<VNode | string> {
  const clean = sanitizeRenderedScriptHtml(rawHtml)
  if (!clean) return []

  const root: TreeFrame = { tag: 'root', attrs: {}, children: [] }
  const stack: TreeFrame[] = [root]
  const TAG_RE = /<\/?([a-z0-9]+)(?:\s+([^<>]*))?>/gi
  let lastIndex = 0

  for (const match of clean.matchAll(TAG_RE)) {
    const start = match.index ?? 0
    const token = match[0]
    const tag = (match[1] ?? '').toLowerCase()
    const rawAttrs = match[2] ?? ''
    const isClosing = token.startsWith('</')

    if (start > lastIndex) {
      const textSegment = decodeEntities(clean.slice(lastIndex, start))
      if (textSegment) {
        stack[stack.length - 1]!.children.push(textSegment)
      }
    }
    lastIndex = start + token.length

    if (!ALLOWED_TAGS.has(tag)) continue

    if (VOID_TAGS.has(tag)) {
      if (!isClosing) {
        stack[stack.length - 1]!.children.push(h(tag))
      }
      continue
    }

    if (isClosing) {
      if (stack.length > 1 && stack[stack.length - 1]!.tag === tag) {
        const finished = stack.pop()!
        stack[stack.length - 1]!.children.push(h(finished.tag, finished.attrs, finished.children))
      }
      continue
    }

    const attrs: Record<string, string> = {}
    if (tag === 'a') {
      const hrefMatch = /href="([^"]*)"/i.exec(rawAttrs)
      const decodedHref = hrefMatch?.[1] ? decodeEntities(hrefMatch[1]) : ''
      const checked = safeHref(decodedHref)
      if (!checked) continue
      attrs.href = checked
      attrs.rel = 'noopener noreferrer nofollow'
      if (!checked.startsWith('#')) {
        attrs.target = '_blank'
      }
    }

    stack.push({ tag, attrs, children: [] })
  }

  if (lastIndex < clean.length) {
    const tail = decodeEntities(clean.slice(lastIndex))
    if (tail) {
      stack[stack.length - 1]!.children.push(tail)
    }
  }

  while (stack.length > 1) {
    const finished = stack.pop()!
    stack[stack.length - 1]!.children.push(h(finished.tag, finished.attrs, finished.children))
  }

  return root.children
}

/**
 * Renders sanitized Markdown HTML strictly as Vue VNodes (`h(...)`) without `v-html` or `innerHTML`.
 */
export default defineComponent({
  name: 'SafeHtmlProse',
  props: {
    html: {
      type: String,
      required: true,
    },
  },
  setup(props) {
    return () => h('div', { class: 'kc-markdown-prose' }, sanitizedHtmlToVNodes(props.html))
  },
})
