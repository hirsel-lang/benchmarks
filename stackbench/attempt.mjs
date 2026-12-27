// One live StackBench attempt: a model builds the app level by level in upstream's coding
// container, and hidden checks grade copies of it in parallel shards.
// STACKBENCH_RELAY_TOKEN=... HIRSEL_KIT=... node attempt.mjs --model M --relay-socket PATH [--effort high] [--out DIR] [--shards 6]
// --opencode BINARY codes with OpenCode instead of the image's Claude Code.
// An interrupted attempt continues from its last graded level with the same --out.
// --follow-up FILE sends that text after the last graded level and grades only its failed suites again.
import assert from 'node:assert/strict'
import { execFile, spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { createWriteStream, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { createInterface } from 'node:readline'
import { parseArgs, promisify } from 'node:util'
import { advance, finish, initial, plan, select } from './benchmark.mjs'
import {
  PLAYWRIGHT_IMAGE, STACKBENCH_DIR, buildStoreImage, docker, dockerQuiet, stageReadableKit, startHirselPair,
} from './live-harness.mjs'
import {
  CODING_CONTAINER_AGENT, codingContainerAgentExecOptions, codingContainerAgentStopCommand,
  codingContainerWorkspaceHandoffCommands,
} from './.upstream/tools/stack-bench/dist/src/runtime/coding-container-policy.js'
import { leasedDatabaseEnvironment } from './.upstream/tools/stack-bench/dist/src/stacks/stack-adapters.js'
import { GRADER_TIME_LIMIT_RESERVE_MS, gradingSourceTimeoutMs } from './.upstream/tools/stack-bench/dist/src/runtime/grading-timeout.js'

const { values } = parseArgs({ options: {
  model: { type: 'string' }, effort: { type: 'string', default: 'high' }, out: { type: 'string' },
  shards: { type: 'string', default: '6' }, image: { type: 'string', default: 'stackbench-agent' },
  'relay-socket': { type: 'string' }, opencode: { type: 'string' }, 'follow-up': { type: 'string' },
} })
const { STACKBENCH_RELAY_TOKEN: token, HIRSEL_KIT } = process.env
assert(values.model && values['relay-socket'] && token, '--model, --relay-socket and STACKBENCH_RELAY_TOKEN are required')
const run = promisify(execFile)
const PORT = 8000
const RELAY_PORT = 18317
const SESSION_MS = 120 * 60_000
const out = resolve(values.out ?? join(STACKBENCH_DIR, 'runs', `${values.model}-${Date.now()}`))
const appDir = join(out, 'app')
mkdirSync(appDir, { recursive: true })
const save = (name, value) => writeFileSync(join(out, name), JSON.stringify(value, null, 1) + '\n')
const load = name => JSON.parse(readFileSync(join(out, name), 'utf8'))
const log = text => console.log(`${new Date().toISOString().slice(11, 19)} ${text}`)

const { uid, gid, home } = CODING_CONTAINER_AGENT
const tmpfs = {
  '/tmp': 'rw,nosuid,nodev,mode=1777',
  [home]: `rw,nosuid,nodev,uid=${uid},gid=${gid},mode=0700`,
  [`${home}/.claude`]: `rw,nosuid,nodev,uid=${uid},gid=${gid},mode=0700`,
  '/deps': 'rw,exec,nosuid,nodev,mode=0755',
  '/run/application': 'rw,nosuid,nodev,mode=0700',
}
const appRunArgs = dir => ['--cap-drop=ALL',
  ...['CHOWN', 'DAC_OVERRIDE', 'FOWNER', 'KILL', 'SETGID', 'SETUID'].flatMap(c => ['--cap-add', c]),
  '--security-opt=no-new-privileges:true', '--read-only', ...clientMount, '-v', `${dir}:/app`, '-w', '/app',
  ...Object.entries(tmpfs).flatMap(([path, options]) => ['--tmpfs', `${path}:${options}`])]
const storeTag = `stackbench-attempt-store-${randomUUID().slice(0, 8)}`
const open = []
async function startPair(dir, options) {
  const pair = await startHirselPair({ storeImage: storeTag, appImage: values.image, appHostDir: dir, port: PORT,
    publish: false, lifetimeSeconds: 12 * 3600, appLimits: { cpuCount: 2, memoryBytes: 4 * 1024 ** 3, pids: 2048 },
    appRunArgs: appRunArgs(dir), ...options })
  open.push(pair)
  handoff(pair)
  return pair
}
const handoff = pair => {
  for (const command of codingContainerWorkspaceHandoffCommands(process.getgid())) docker(['exec', '-u', '0', pair.appId, ...command])
}
function closePair(pair) {
  try { docker(['exec', pair.appId, ...codingContainerAgentStopCommand()]); handoff(pair) } catch (error) { log(`cleanup: ${error.message}`) }
  if (pair.sidecar) dockerQuiet(['rm', '-f', pair.sidecar])
  pair.cleanup()
  open.splice(open.indexOf(pair), 1)
}

// Each client sends every call, background ones too, to the model under test.
const relayUrl = `http://127.0.0.1:${RELAY_PORT}`
const client = values.opencode ? {
  environment: { STACKBENCH_RELAY_TOKEN: token, OPENCODE_CONFIG_CONTENT: JSON.stringify({
    model: `relay/${values.model}`, small_model: `relay/${values.model}`, autoupdate: false, share: 'disabled', permission: 'allow',
    provider: { relay: { npm: '@ai-sdk/openai-compatible', options: { baseURL: `${relayUrl}/v1`, apiKey: '{env:STACKBENCH_RELAY_TOKEN}' },
      models: { [values.model]: { reasoning: true, tool_call: true, limit: { context: 1_000_000, output: 65_536 } } } } } }) },
  version: ['opencode', '--version'],
  command: ['opencode', 'run', '--standalone', '--auto', '--format', 'json', '-m', `relay/${values.model}`],
  result(events) {
    const steps = events.filter(e => e.type === 'step_finish').map(e => e.part.tokens)
    const sum = pick => steps.reduce((total, tokens) => total + (pick(tokens) ?? 0), 0)
    return { turns: steps.length, errors: events.filter(e => e.type === 'error').map(e => e.error),
      usage: { input_tokens: sum(t => t.input), output_tokens: sum(t => t.output), reasoning_tokens: sum(t => t.reasoning),
        cache_read_input_tokens: sum(t => t.cache?.read) }, reply: events.findLast(e => e.type === 'text')?.part.text }
  },
} : {
  environment: { ANTHROPIC_BASE_URL: relayUrl, ANTHROPIC_AUTH_TOKEN: token,
    ANTHROPIC_SMALL_FAST_MODEL: values.model, ANTHROPIC_DEFAULT_HAIKU_MODEL: values.model,
    DISABLE_AUTOUPDATER: '1', FORCE_PROMPT_CACHING_5M: '1', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: '1' },
  version: ['claude', '--version'],
  command: ['claude', '--print', '--verbose', '--output-format', 'stream-json', '--bare', '--permission-mode', 'acceptEdits',
    '--settings', '{"permissions":{"allow":["Bash"]}}', '--effort', values.effort, '--model', values.model, '--add-dir', '/app'],
  result(events) {
    const end = events.findLast(e => e.type === 'result') ?? {}
    return { subtype: end.subtype, isError: end.is_error, turns: end.num_turns, usage: end.usage,
      models: Object.keys(end.modelUsage ?? {}), reply: end.result }
  },
}
const clientMount = values.opencode ? ['-v', `${resolve(values.opencode)}:/usr/local/bin/opencode:ro`] : []

const MARKER = /(DEPLOY|UPGRADE)_COMPLETE/
async function session(pair, level, prompt) {
  const environment = { ...leasedDatabaseEnvironment(pair.adapter, { database: pair.lease.resources.database,
    networkMode: pair.lease.resources.buildContainer.networkMode, lease: pair.lease }),
    ...client.environment }
  writeFileSync(join(out, `prompt-L${level}.md`), prompt)
  const transcript = createWriteStream(join(out, `transcript-L${level}.jsonl`))
  const child = spawn('docker', ['exec', '-i', '-w', '/app', ...codingContainerAgentExecOptions(),
    ...Object.keys(environment).flatMap(key => ['-e', key]), pair.appId, 'sh', '-c', 'umask 022; exec "$@"', 'agent',
    ...client.command],
  { env: { ...process.env, ...environment }, stdio: ['pipe', 'pipe', 'pipe'] })
  const started = Date.now()
  let stderr = '', timedOut = false
  child.stdout.on('data', chunk => transcript.write(chunk))
  // OpenCode stays up for as long as the app server the agent left running.
  let reply = ''
  createInterface({ input: child.stdout }).on('line', line => {
    if (line.startsWith('{"type":"text"')) reply = line
    if (line.startsWith('{"type":"background_wait"') && MARKER.test(reply)) docker(['exec', pair.appId, ...codingContainerAgentStopCommand()])
  })
  child.stderr.on('data', chunk => { stderr = (stderr + chunk).slice(-4000) })
  child.stdin.end(prompt)
  const timer = setTimeout(() => { timedOut = true; child.kill() }, SESSION_MS)
  const code = await new Promise(done => child.on('close', done))
  clearTimeout(timer)
  await new Promise(done => transcript.end(done))
  docker(['exec', pair.appId, ...codingContainerAgentStopCommand()])
  handoff(pair)
  const events = readFileSync(join(out, `transcript-L${level}.jsonl`), 'utf8').split('\n').flatMap(line => {
    try { return [JSON.parse(line)] } catch { return [] }
  })
  const result = client.result(events)
  return { ms: Date.now() - started, code, timedOut, stderr, ...result,
    marker: MARKER.exec(result.reply ?? '')?.[0] ?? null }
}

// The agent's home and /deps live in memory; shards and a resumed attempt start from this copy.
const container = level => join(out, `container-L${level}.tgz`)
const saveContainer = (pair, level) => run('sh', ['-c', 'docker exec -u 0 "$1" tar -C / -czf - home/developer deps > "$2"', 'save', pair.appId, container(level)])
const restore = (pair, level) => run('sh', ['-c', 'docker exec -i -u 0 "$1" tar -C / -xpzf - < "$2"', 'restore', pair.appId, container(level)])

async function startShard(level, index) {
  const dir = join(out, 'shards', `L${level}-${index}-${randomUUID().slice(0, 4)}`)
  mkdirSync(dir, { recursive: true })
  await run('cp', ['-a', '--no-preserve=ownership', `${appDir}/.`, dir])
  const pair = await startPair(dir, { withBrowserContainer: true })
  await restore(pair, level)
  // Grade with this Node: the image's 24.18 asserts when an app closes a readiness response that nobody read.
  pair.sidecar = docker(['run', '-d', '--init', '--user', `${process.getuid()}:${process.getgid()}`,
    '-v', `${process.execPath}:/usr/local/bin/node:ro`, '--network', `container:${pair.dbId}`, '-e', 'HOME=/tmp', '-e', 'STACK_BENCH_LEASE', '-e', 'STACK_BENCH_LEASE_TOKEN',
    '--shm-size=1g', '-v', '/var/run/docker.sock:/var/run/docker.sock', '-v', '/usr/bin/docker:/usr/bin/docker:ro',
    '-v', `${STACKBENCH_DIR}:${STACKBENCH_DIR}:ro`, '-v', `${out}:${out}`, '-v', `${resolve(pair.leasePath, '..')}:${resolve(pair.leasePath, '..')}`,
    PLAYWRIGHT_IMAGE, 'sleep', String(12 * 3600)], { env: pair.env })
  return pair
}

async function gradeSuite(pair, state, work, label, suite, attempt) {
  const name = `L${label}-${suite.id}${attempt ? `-retry${attempt}` : ''}`
  const files = join(out, 'grades')
  mkdirSync(files, { recursive: true })
  const keys = suite.checks.map(c => c.stableKey)
  const timeoutMs = gradingSourceTimeoutMs(work.binding.plan.packs, suite.checks)
  // Upstream waits for `/`; the track's own probe path is for its reference app.
  const restartSpec = { ...pair.restartSpec, probe: '' }
  const job = { result: join(files, `${name}.result.json`), report: join(files, `${name}.grade.json`), checks: keys,
    restartSpec, timeoutMs }
  job.argv = ['--url', pair.url, '--level', String(state.level), '--label', name, '--out', job.report,
    '--spec', join(pair.track.dir, suite.source), '--backend', 'hirsel', '--track', plan.track,
    '--expected-recipe-sha256', work.binding.release.contentSha256, '--recipe', work.binding.release.id,
    '--recipe-task-json', JSON.stringify(work.grader.request), ...keys.flatMap(key => ['--selected-check', key]),
    '--credential-aliases-json', JSON.stringify(work.credentialAliases), '--selection-sha256', work.grader.selectionSha256,
    '--parent-attempt-id', `attempt-L${state.level}`, '--db-name', pair.lease.resources.database,
    '--restart-spec', JSON.stringify(restartSpec), '--app', restartSpec.app,
    '--failure-media', join(files, 'media'), '--time-limit-ms', String(timeoutMs - GRADER_TIME_LIMIT_RESERVE_MS)]
  const jobFile = join(files, `${name}.job.json`)
  writeFileSync(jobFile, JSON.stringify(job))
  try {
    await run('docker', ['exec', pair.sidecar, 'node', join(STACKBENCH_DIR, 'attempt-grade.mjs'), jobFile],
      { timeout: timeoutMs + 1_200_000, maxBuffer: 32 * 1024 * 1024 })
    return JSON.parse(readFileSync(job.result, 'utf8'))
  } catch (error) {
    return { error: String(error.stderr || error.message).slice(-1500), checks: keys.map(key => ({ key, status: 'harness_failure' })) }
  }
}

const measured = check => ['passed', 'failed', 'blocked'].includes(check.status)
async function grade(state, work, label = state.level) {
  const started = Date.now()
  const queue = work.suites.map(suite => ({ suite, attempt: 0 }))
  const results = []
  await Promise.all(Array.from({ length: Math.min(Number(values.shards), queue.length) }, async (_, index) => {
    const pair = await startShard(label, index)
    for (let next; (next = queue.shift());) {
      const result = await gradeSuite(pair, state, work, label, next.suite, next.attempt)
      const open = result.checks.filter(check => !measured(check))
      log(`  L${label} ${next.suite.source.replace('scenarios/', '')}: ${result.checks.map(c => c.status).join(' ')}${result.error ? ` ${result.error.slice(-200)}` : ''}`)
      if (open.length && next.attempt < 2) queue.push({ suite: next.suite, attempt: next.attempt + 1 })
      else results.push({ source: next.suite.source, attempts: next.attempt + 1, ...result })
    }
    closePair(pair)
  }))
  return { level: state.level, ms: Date.now() - started, suites: results }
}

const kit = stageReadableKit(HIRSEL_KIT)
function stop() {
  for (const pair of [...open]) closePair(pair)
  dockerQuiet(['image', 'rm', storeTag])
  kit.cleanup()
}
for (const signal of ['SIGTERM', 'SIGINT']) process.on(signal, () => { stop(); process.exit(1) })
let state = initial(), coding, resumed = existsSync(join(out, 'session-L1.json'))
const levels = []
try {
  buildStoreImage(kit.path, storeTag)
  if (!existsSync(join(out, 'meta.json'))) save('meta.json', { model: values.model, effort: values.effort,
    client: `${client.version[0]} ${docker(['run', '--rm', ...clientMount, values.image, ...client.version])}`, image: docker(['image', 'inspect', '--format', '{{.Id}}', values.image]),
    hirsel: docker(['run', '--rm', values.image, 'hirsel', '--version']).split('\n')[0], startedAt: new Date().toISOString() })
  coding = await startPair(appDir)
  const socketDir = resolve(values['relay-socket'], '..')
  coding.sidecar = docker(['run', '-d', '--init', '--cap-drop=ALL', '--user', `${process.getuid()}:${process.getgid()}`,
    '--network', `container:${coding.dbId}`, '-v', `${socketDir}:/relay`, '--entrypoint', 'node', values.image, '-e',
    `const net=require('net');net.createServer(a=>{const b=net.connect('/relay/${values['relay-socket'].split('/').at(-1)}');`
    + `a.pipe(b).pipe(a);a.on('error',()=>b.destroy());b.on('error',()=>a.destroy())}).listen(${RELAY_PORT},'127.0.0.1')`])
  while (state.phase !== 'terminal') {
    const level = state.level
    process.env.STACK_BENCH_APPLIANCE = '1'
    const work = await coding.withLeaseEnv(() => select(state))
    delete process.env.STACK_BENCH_APPLIANCE
    if (values['follow-up'] && existsSync(join(out, `grade-L${level}.json`)) && !existsSync(join(out, `grade-L${level + 1}.json`))) {
      const label = `${level}-follow-up`
      const failed = load(`grade-L${level}.json`).suites.filter(s => s.checks.some(c => c.status !== 'passed')).map(s => s.source)
      const suites = work.suites.filter(suite => failed.includes(suite.source))
      await restore(coding, level)
      log(`L${label}: ${values.model} starts, ${suites.length} suites wait`)
      const result = await session(coding, label, `${readFileSync(values['follow-up'], 'utf8')}\n${work.prompt}`)
      save(`session-L${label}.json`, result)
      await saveContainer(coding, label)
      log(`L${label}: session ended code=${result.code} turns=${result.turns} ${Math.round(result.ms / 1000)}s marker=${result.marker}`)
      const grades = await grade(state, { ...work, suites }, label)
      save(`grade-L${label}.json`, grades)
      const checks = grades.suites.flatMap(suite => suite.checks)
      log(`L${label}: ${checks.filter(c => c.status === 'passed').length}/${checks.length} checks`)
      break
    }
    if (!existsSync(join(out, `session-L${level}.json`))) {
      if (resumed) await restore(coding, level - 1)
      resumed = false
      log(`L${level}: ${values.model} starts, ${work.suites.length} suites wait`)
      const result = await session(coding, level, work.prompt)
      save(`session-L${level}.json`, result)
      await saveContainer(coding, level)
      await run('tar', ['-C', appDir, '--exclude=node_modules', '--exclude=.hirsel', '-czf', join(out, `source-L${level}.tgz`), '.'])
      log(`L${level}: session ended code=${result.code} turns=${result.turns} ${Math.round(result.ms / 1000)}s marker=${result.marker}`)
    }
    if (!existsSync(join(out, `grade-L${level}.json`))) save(`grade-L${level}.json`, await grade(state, work))
    const grades = load(`grade-L${level}.json`)
    const checks = grades.suites.flatMap(suite => suite.checks)
    const unmeasured = checks.filter(check => !measured(check))
    if (unmeasured.length) throw Error(`L${level} left unmeasured checks; delete grade-L${level}.json to grade again: ${unmeasured.map(c => c.key).join(', ')}`)
    state = advance(state, checks)
    const session_ = load(`session-L${level}.json`)
    levels.push({ level, sessionMs: session_.ms, turns: session_.turns, usage: session_.usage, marker: session_.marker, gradeMs: grades.ms,
      passed: checks.filter(c => c.status === 'passed').length, checks: checks.length,
      failures: checks.filter(c => c.status !== 'passed') })
    log(`L${level}: ${levels.at(-1).passed}/${checks.length} checks`)
  }
  if (state.phase === 'terminal') {
    const score = finish(state)
    const nodes = state.definition.nodes.map(node => node.id)
    save('summary.json', { ...load('meta.json'), levels, score, nodes, state })
    log(JSON.stringify(score).slice(0, 1500))
  }
} finally {
  stop()
}
