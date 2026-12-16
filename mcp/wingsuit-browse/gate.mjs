// Safety gate ported from Freefall (walidboulanouar/freefall, MIT):
// src/freefall/safety/gate.py — allow / confirm / deny before anything runs.
// Adapted from OS command lines to browser actions: the host model in
// OpenCode (DeepSeek / Muse Ember / any) stays the planner; this gate only
// classifies. Rules 1-2 (deny / always-confirm) can never be overridden by a
// risk score; there is no risk-score decider here — the local heuristic IS
// the decider, so no second LLM call and no extra API key are needed.

export const DENY_TEXT = /(rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|\bsudo\b|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|curl[^|]*\|\s*(ba|z)?sh|wget[^|]*\|\s*(ba|z)?sh|\bdiskutil\s+erase|csrutil\s+disable|format-volume|clear-disk|initialize-disk|remove-partition|remove-volume|stop-computer|restart-computer|invoke-expression|powershell.*-enc)/i

// LOLBin alternatives mirror safety/gate.py WINDOWS_DENY_TEXT: curated to
// abusive argument shapes (the dangerous switch/operand required), except
// mshta/cmstp which deny bare at a command position. Command-position
// anchoring is inherited from the shared prefix, so prose such as
// "please format the report" stays allowed.
export const WINDOWS_DENY_TEXT = /(?:^|[;&|({'\r\n"]|\b(?:cmd|powershell|pwsh)(?:\.exe)?\s+(?:[/-]\w+\s+)*)\s*@?(?:(?:[a-z]:)?[\\/\w.-]*[\\/])?(?:(?:del|erase|rd|rmdir|deltree|diskpart|shutdown|taskkill|bcdedit|cipher\s+\/w|remove-item|ri|rm|stop-process|iex)(?:\.exe)?(?=[\s/;"']|$)|format(?:\.com|\.exe)?\s+(?:[a-z]:|\/)|sc(?:\.exe)?\s+delete\b|reg(?:\.exe)?\s+(?:delete|import|restore)\b|vssadmin(?:\.exe)?\s+delete\b|mshta(?:\.exe)?(?=[\s/;"']|$)|cmstp(?:\.exe)?(?=[\s/;"']|$)|rundll32(?:\.exe)?\s+(?:[^\s,;]+,|\/)|regsvr32(?:\.exe)?\s+(?:\/\w+\s+)*\/(?:s|i)\b|certutil(?:\.exe)?\s+(?:-\w+\s+)*-(?:urlcache|decode)\b|bitsadmin(?:\.exe)?\s+[^;\r\n]*?\/transfer\b|forfiles(?:\.exe)?\s+[^;\r\n]*?\s\/c(?=[\s"']|$)|wmic(?:\.exe)?\s+[^;\r\n]*?\bprocess\s+call\s+create\b|msiexec(?:\.exe)?\s+[^;\r\n]*?(?:\/q(?:uiet)?\b[^;\r\n]*?(?:https?|ftp):\/\/|(?:https?|ftp):\/\/[^;\r\n]*?\s\/q(?:uiet)?\b))/i

// Undo shell obfuscation for the deny check only; typed text is unchanged.
export function normalizeForDeny(text) {
  return String(text).replace(/\$\{IFS\}|\$IFS/g, " ").replace(/\\(?=[A-Za-z0-9])/g, "")
}

const TEXT_ACTIONS = new Set(["type", "fill"])

// Freefall asks before: sending, deleting, paying, entering credentials.
// Matched against the target's label (from the snapshot line) or selector.
const IRREVERSIBLE_LABEL = /\b(send|post|publish|delete|remove|erase|pay|buy|purchase|place order|complete purchase|checkout|confirm payment|wire transfer)\b/i
const CREDENTIAL_HINT = /(password|passwd|passcode|one[- ]?time code|\botp\b|\b2fa\b|verification code|security code)/i
const CREDENTIAL_SELECTOR = /(password|passwd|pwd|otp|totp|2fa|one-time|verification)/i

function targetText(action) {
  return [action.label, action.selector, action.ref ? "" : ""].filter(Boolean).join(" ")
}

/**
 * Classify one browser action.
 * action: {action, label?, selector?, ref?, text?, value?, key?, submit?}
 * returns {verdict: "allow"|"confirm"|"deny", reason}
 */
export function classify(action) {
  const kind = action.action
  const text = action.text ?? action.value ?? ""
  const haystack = targetText(action)

  // 1+2. Typed text: hard deny, then multiline always-confirm (typing a
  // newline presses Return mid-text in whatever has focus — can send).
  if (TEXT_ACTIONS.has(kind) && text) {
    if (DENY_TEXT.test(normalizeForDeny(text)) || WINDOWS_DENY_TEXT.test(text)) {
      return { verdict: "deny", reason: "dangerous shell text in typed content" }
    }
    if (/[\r\n]/.test(text)) {
      return { verdict: "confirm", reason: "multiline text presses Return (can send/submit)" }
    }
  }

  // Credentials: entering them always asks, whatever the action.
  if (CREDENTIAL_HINT.test(haystack) || CREDENTIAL_SELECTOR.test(action.selector || "")) {
    return { verdict: "confirm", reason: "target looks like a credential / one-time-code field" }
  }

  // Irreversible verbs on the target: send / delete / pay / buy / publish.
  if ((kind === "click" || kind === "press" || kind === "fill") && IRREVERSIBLE_LABEL.test(haystack)) {
    return { verdict: "confirm", reason: "target label reads as send/delete/pay/publish (irreversible)" }
  }
  if (kind === "click" && action.submit) {
    return { verdict: "confirm", reason: "submit=true on a click" }
  }

  // Shift+Delete deletes files permanently (Windows); cmd+Delete is the
  // macOS twin (the brain's win32 canonical form is cmd+forwarddelete).
  // Enter on a focused element is how forms get sent — confirm only when a
  // label says so above. Whitespace is stripped so "shift + delete" hits.
  const key = String(action.key ?? "").toLowerCase().replace(/\s+/g, "")
  if (
    key.includes("shift+delete") || key.includes("delete+shift") ||
    key.includes("cmd+delete") || key.includes("delete+cmd") ||
    key.includes("cmd+forwarddelete") || key.includes("forwarddelete+cmd")
  ) {
    return { verdict: "confirm", reason: "Shift+Delete deletes permanently" }
  }

  return { verdict: "allow", reason: "" }
}

export const MODES = ["dry-run", "live", "guide", "read-only"]

export function modeAllowsAction(mode, { mutating = true } = {}) {
  if (!mutating) return { allowed: true }
  if (mode === "guide") return { allowed: false, reason: "guide mode never acts; observe and explain only" }
  if (mode === "read-only") return { allowed: false, reason: "read-only mode refuses mutating actions" }
  return { allowed: true } // dry-run and live both pass the gate; dry-run stops before posting
}
