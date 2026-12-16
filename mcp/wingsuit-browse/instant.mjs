// Instant commands ported from Freefall (MIT): src/freefall/instant.py
// A small English grammar matched before any model/planner round-trip.
// Browser-flavoured: scroll / next-tab / zoom / press / type / open URL /
// again. Anything that reads like a multi-step task returns null and is
// left to the host model, exactly like upstream.

const TASKY = /\b(and|then|into|onto|with|for|from|about|after|before|until|so|that|which|if)\b|[,;:!?]/
const ARTICLE = /^(a|an|the|my|some|this|that|new)\b/i
const POLITE = /^(?:please\s+|hey\s+freefall[,\s]+|freefall[,\s]+|can you\s+|could you\s+)+/i
const NOTCH_PX = 120
const DEFAULT_NOTCHES = 3
export const REPEAT_WINDOW_MS = 15000

function clean(text) {
  return String(text).trim().replace(POLITE, "").replace(/\s+please$/i, "").replace(/[.!]+$/, "").trim()
}

function quoted(s) {
  if (s.length >= 2 && ((s[0] === '"' && s.endsWith('"')) || (s[0] === "'" && s.endsWith("'")))) return s.slice(1, -1)
  return null
}

/**
 * Match a phrase. lastScroll: {at, deltaY} from a previous instant scroll.
 * Returns an Intent or null:
 *  {kind:"scroll", deltaY} | {kind:"press", key} | {kind:"type", text}
 *  | {kind:"open", url} | {kind:"repeat", scale}
 */
export function matchInstant(raw, { lastScroll = null, now = Date.now() } = {}) {
  if (typeof raw !== "string" || /[\r\n]/.test(raw.trim()) && raw.trim().includes("\n")) return null
  const s = clean(raw)
  if (!s) return null
  const m = s.match(/^(\S+)\s*(.*)$/)
  if (!m) return null
  const verb = m[1].toLowerCase()
  const rest = (m[2] || "").trim()

  if (verb === "scroll") {
    const sm = rest.match(/^(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$/i)
    if (!sm) return null
    let notches = DEFAULT_NOTCHES
    if (sm[2]) notches = Math.min(parseInt(sm[2], 10) || DEFAULT_NOTCHES, 30)
    else if (sm[3] && /little|bit/i.test(sm[3])) notches = 1
    else if (sm[3] && /lot|more/i.test(sm[3])) notches = 10
    const dir = /^down$/i.test(sm[1]) ? 1 : -1
    return { kind: "scroll", deltaY: dir * notches * NOTCH_PX }
  }

  const tabM = s.match(/^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$/i)
  if (tabM) return { kind: "press", key: /^next$/i.test(tabM[1]) ? "Control+Tab" : "Control+Shift+Tab" }

  const zoomM = s.match(/^zoom\s+(in|out)$/i)
  if (zoomM) return { kind: "press", key: /^in$/i.test(zoomM[1]) ? "Control+Equal" : "Control+Minus" }

  if (verb === "press" && rest) {
    if (TASKY.test(rest)) return null
    const key = rest.replace(/^cmd\+/i, "ControlOrMeta+").replace(/^ctrl\+/i, "Control+")
    return { kind: "press", key: key.split("+").map((p) => p.length === 1 ? p.toUpperCase() : p).join("+") }
  }

  if (verb === "type" && rest) {
    const q = quoted(rest)
    let body = q
    if (body === null) {
      body = rest
      if (ARTICLE.test(body) || TASKY.test(body)) return null
    }
    if (!body || body.length > 2000 || /[\r\n]/.test(body)) return null
    return { kind: "type", text: body }
  }

  if (verb === "open" && rest) {
    const name = rest.replace(/^(the|my)\s+/i, "").replace(/\s+(app|application)$/i, "").trim()
    if (!name || name.length > 200 || TASKY.test(name)) return null
    // Browser analogue of Freefall's open "App": a URL or bare host.
    if (/^[^\s]+\.[^\s]+$/.test(name) && !/\s/.test(name)) {
      const url = /^https?:\/\//i.test(name) ? name : `https://${name}`
      return { kind: "open", url }
    }
    return null
  }

  if (/^(again|once more|one more time|keep going|keep scrolling|scroll more|more)$/i.test(s)) {
    if (lastScroll && now - lastScroll.at <= REPEAT_WINDOW_MS) return { kind: "repeat", scale: 1, deltaY: lastScroll.deltaY }
    return null
  }
  if (/^(?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more$/i.test(s)) {
    if (lastScroll && now - lastScroll.at <= REPEAT_WINDOW_MS) return { kind: "repeat", scale: 0.5, deltaY: Math.round(lastScroll.deltaY * 0.5) }
    return null
  }

  return null
}
