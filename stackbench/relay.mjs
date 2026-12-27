// Holds the model credential on the operator's machine. A coding container gets
// only a random session token and reaches this relay through an SSH reverse tunnel.
// Usage: STACKBENCH_RELAY_TOKEN=... node relay.mjs --upstream URL --key-file FILE --log FILE --allow MODEL... [--port N]
import { timingSafeEqual } from 'node:crypto'
import { appendFileSync, readFileSync } from 'node:fs'
import { createServer, request as httpRequest } from 'node:http'
import { request as httpsRequest } from 'node:https'
import { parseArgs } from 'node:util'

const { values } = parseArgs({ options: {
  upstream: { type: 'string' },
  'key-file': { type: 'string' }, log: { type: 'string' }, port: { type: 'string', default: '18317' },
  allow: { type: 'string', multiple: true },
} })
const token = process.env.STACKBENCH_RELAY_TOKEN
if (!token || token.length < 32) throw Error('set STACKBENCH_RELAY_TOKEN to at least 32 random characters')
if (!values.upstream || !values['key-file'] || !values.log || !values.allow?.length) throw Error('--upstream, --key-file, --log and --allow are required')
const allowed = new Set(values.allow)
const upstream = new URL(values.upstream)
const send = upstream.protocol === 'https:' ? httpsRequest : httpRequest
const paths = new Set(['/v1/messages', '/v1/messages/count_tokens', '/v1/chat/completions'])

function authorized(req) {
  const given = Buffer.from(String(req.headers.authorization ?? '').replace(/^Bearer /, '') || String(req.headers['x-api-key'] ?? ''))
  const wanted = Buffer.from(token)
  return given.length === wanted.length && timingSafeEqual(given, wanted)
}
function refuse(res, status, message) {
  res.writeHead(status, { 'content-type': 'application/json' })
  res.end(JSON.stringify({ type: 'error', error: { type: 'invalid_request_error', message } }))
}
// The last value of each counter wins: message_start opens it, message_delta closes it.
function usageOf(text) {
  const usage = {}
  for (const [, key, value] of text.matchAll(/"(input_tokens|output_tokens|cache_read_input_tokens|cache_creation_input_tokens|prompt_tokens|completion_tokens|cached_tokens|reasoning_tokens)":(\d+)/g))
    usage[key] = Number(value)
  return usage
}

createServer((req, res) => {
  const url = new URL(req.url, 'http://relay')
  if (!authorized(req)) return refuse(res, 401, 'unknown session token')
  if (req.method !== 'POST' || !paths.has(url.pathname)) return refuse(res, 404, 'not relayed')
  const chunks = []
  req.on('data', chunk => chunks.push(chunk))
  req.on('end', () => {
    const body = Buffer.concat(chunks)
    let model
    try { model = JSON.parse(body).model } catch { return refuse(res, 400, 'invalid JSON') }
    if (!allowed.has(model)) return refuse(res, 403, `model ${model} is not in this run's allowlist`)
    const started = Date.now()
    const headers = { ...req.headers, host: upstream.host, 'content-length': body.length,
      'accept-encoding': 'identity', authorization: `Bearer ${readFileSync(values['key-file'], 'utf8').trim()}` }
    delete headers['x-api-key']; delete headers.connection; delete headers['transfer-encoding']
    const record = extra => appendFileSync(values.log, JSON.stringify({ at: new Date(started).toISOString(),
      path: url.pathname, model, ms: Date.now() - started, ...extra }) + '\n')
    const out = send(new URL(url.pathname + url.search, upstream), { method: 'POST', headers }, answer => {
      const seen = []
      res.writeHead(answer.statusCode, answer.headers)
      answer.on('data', chunk => seen.push(chunk))
      answer.pipe(res)
      answer.on('end', () => {
        const text = Buffer.concat(seen).toString()
        record({ status: answer.statusCode, served: /"model":\s*"([^"]+)"/.exec(text)?.[1], usage: usageOf(text), ...(answer.statusCode >= 400 ? { error: text.slice(0, 400) } : {}) })
      })
    })
    out.on('error', error => { record({ status: 502, error: error.message }); if (!res.headersSent) refuse(res, 502, 'upstream unreachable'); else res.destroy() })
    res.on('close', () => { if (!res.writableFinished) out.destroy() })
    out.end(body)
  })
}).listen(Number(values.port), '127.0.0.1', () => console.log(`relay on 127.0.0.1:${values.port} for ${[...allowed].join(', ')}`))
