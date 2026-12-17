// Minimal dependency-free MCP stdio server (newline-delimited JSON-RPC 2.0).
// OpenCode connects local MCP servers over stdio; this module implements the
// small slice of the protocol we need: initialize, ping, tools/list,
// tools/call, and empty resources/prompts catalogs.

function send(message) {
  process.stdout.write(JSON.stringify(message) + "\n")
}

export function textResult(text, isError = false) {
  return {
    content: [{ type: "text", text: String(text) }],
    ...(isError ? { isError: true } : {}),
  }
}

export function jsonResult(value, isError = false) {
  return textResult(typeof value === "string" ? value : JSON.stringify(value, null, 2), isError)
}

export function startMcpServer({ name, version, instructions, tools }) {
  const byName = new Map(tools.map((tool) => [tool.name, tool]))

  async function handle(line) {
    let message
    try {
      message = JSON.parse(line)
    } catch {
      return
    }
    if (message.id === undefined) return // notification

    const base = { jsonrpc: "2.0", id: message.id }
    try {
      let result
      switch (message.method) {
        case "initialize":
        case "server/discover":
          result = {
            protocolVersion: message.params?.protocolVersion || "2025-11-25",
            capabilities: {
              tools: { listChanged: false },
              logging: {},
            },
            serverInfo: { name, version },
            ...(instructions ? { instructions } : {}),
          }
          break
        case "ping":
          result = {}
          break
        case "tools/list":
          result = {
            tools: tools.map((tool) => ({
              name: tool.name,
              description: tool.description,
              inputSchema: tool.inputSchema,
            })),
          }
          break
        case "tools/call": {
          const tool = byName.get(message.params?.name)
          if (!tool) throw new Error(`Unknown tool: ${message.params?.name}`)
          result = await tool.handler(message.params?.arguments || {})
          if (!result || !Array.isArray(result.content)) {
            result = textResult(typeof result === "string" ? result : JSON.stringify(result))
          }
          break
        }
        case "resources/list":
          result = { resources: [] }
          break
        case "prompts/list":
          result = { prompts: [] }
          break
        case "logging/setLevel":
          result = {}
          break
        default:
          send({ ...base, error: { code: -32601, message: `Method not found: ${message.method}` } })
          return
      }
      send({ ...base, result })
    } catch (error) {
      // Tool errors go back as a successful protocol response with isError so
      // the calling model can read and recover from them.
      if (message.method === "tools/call") {
        send({
          ...base,
          result: textResult(`Error: ${error?.message || String(error)}`, true),
        })
      } else {
        send({
          ...base,
          error: { code: -32000, message: error?.message || String(error) },
        })
      }
    }
  }

  let buffer = ""
  process.stdin.setEncoding("utf8")
  process.stdin.on("data", (chunk) => {
    buffer += chunk
    let index
    while ((index = buffer.indexOf("\n")) !== -1) {
      const line = buffer.slice(0, index).trim()
      buffer = buffer.slice(index + 1)
      if (line) void handle(line)
    }
  })
  process.stdin.on("end", () => process.exit(0))
  process.on("SIGINT", () => process.exit(0))
  process.on("SIGTERM", () => process.exit(0))
}
