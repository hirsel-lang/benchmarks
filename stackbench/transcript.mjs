// Lists what a coding session ran and where it stumbled. Reads Claude Code and OpenCode transcripts.
// node transcript.mjs FILE [--calls | --failures]   (default: a JSON summary)
import { readFileSync } from 'node:fs'
import { parseArgs } from 'node:util'

const { values, positionals } = parseArgs({ allowPositionals: true,
  options: { calls: { type: 'boolean' }, failures: { type: 'boolean' } } })

export function toolCalls(text) {
  const calls = [], pending = new Map()
  for (const line of text.split('\n')) {
    let event
    try { event = JSON.parse(line) } catch { continue }
    if (event.type === 'tool_use') {
      const { input, output, error, status, metadata } = event.part.state
      const exit = metadata?.metadata?.exit
      calls.push({ tool: event.part.tool, input, output: String(output ?? error ?? ''), failed: status === 'error' || (exit ?? 0) !== 0 })
    }
    for (const block of Array.isArray(event.message?.content) ? event.message.content : []) {
      if (block.type === 'tool_use') { const call = { tool: block.name, input: block.input, output: '', failed: false }; pending.set(block.id, call); calls.push(call) }
      if (block.type === 'tool_result' && pending.has(block.tool_use_id)) Object.assign(pending.get(block.tool_use_id), { failed: Boolean(block.is_error),
        output: typeof block.content === 'string' ? block.content : (block.content ?? []).map(c => c.text ?? '').join('\n') })
    }
  }
  return calls
}
// `src/db.hirsel:16:9-12: LANG-17 unknown variant`
const codes = output => [...output.matchAll(/^\s*\S+:\d+:[\d:-]+: ([A-Z]+-\d+) /gm)].map(m => m[1])
const tally = items => Object.fromEntries([...items.reduce((m, x) => m.set(x, (m.get(x) ?? 0) + 1), new Map())].sort((a, b) => b[1] - a[1]))
const commandOf = call => call.input?.command ?? call.input?.filePath ?? call.input?.file_path ?? JSON.stringify(call.input)

const calls = toolCalls(readFileSync(positionals[0], 'utf8'))
if (values.calls || values.failures) {
  calls.forEach((call, index) => {
    if (values.failures && !call.failed && !codes(call.output).length) return
    console.log(`#${index} ${call.failed ? 'FAILED ' : ''}${call.tool}: ${commandOf(call).slice(0, 400)}`)
    if (values.failures) console.log(call.output.slice(0, 1200).replace(/^/gm, '    '))
  })
} else {
  const hirsel = calls.flatMap(call => [...String(call.input?.command ?? '').matchAll(/\bhirsel\s+([a-z][a-z-]*)(?:\s+([^\s|;&>]+))?/g)])
  console.log(JSON.stringify({ calls: calls.length, failed: calls.filter(c => c.failed).length, tools: tally(calls.map(c => c.tool)),
    hirselCommands: tally(hirsel.map(m => m[1])),
    docLookups: tally(hirsel.filter(m => ['explain', 'docs', 'inspect', 'help'].includes(m[1])).map(m => `${m[1]} ${m[2] ?? ''}`.trim())),
    diagnostics: tally(calls.flatMap(c => codes(c.output))) }, null, 1))
}
