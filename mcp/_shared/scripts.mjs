// Compose a browse `execute` script from a JSON config, shared helpers, and a
// per-action body. String.raw keeps generated regexes/escape sequences intact.
export function script(cfg, helpers, action) {
  return `const CFG = ${JSON.stringify(cfg)};\n${helpers}\n${action}\n`
}
