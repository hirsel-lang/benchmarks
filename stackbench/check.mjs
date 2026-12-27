import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { STACK_ADAPTER_REGISTRY } from './.upstream/tools/stack-bench/dist/src/stacks/stack-adapters.js'
import { compileCampaignFile } from './.upstream/tools/stack-bench/dist/src/campaigns/campaign-compiler.js'
import { initial, select, advance, finish } from './benchmark.mjs'

const plans = join(import.meta.dirname, '.upstream/tools/stack-bench/appliance/plans')
const read = id => JSON.parse(readFileSync(join(plans, id + '.json')))
// Only registration, the Hirsel adapter, toolchain and study plan may differ.
const root = join(import.meta.dirname, '.upstream')
const git = (...args) => execFileSync('git', ['-C', root, ...args], { encoding: 'utf8' })
const pin = '5c35bf8d33ec8566dab439035e1adacbd672d089'
assert.equal(git('rev-parse', 'HEAD^').trim(), pin)
const added = new Set([
  'appliance/plans/hirsel.json', 'appliance/seed-plans.ts', 'appliance/start.compose.yaml',
  'backends/minimal/hirsel.md', 'conditions/guidance/neutral-no-sdk.json',
  'conditions/guidance/neutral.json', 'container/Dockerfile',
  'src/stacks/stack-identities.ts', 'src/stacks/stack-adapters.ts',
  'src/stacks/backends/hirsel-adapter.ts',
  'src/stacks/backends/hirsel-runtime.ts', 'src/stacks/backends/hirsel-operations.ts',
  'src/stacks/stack-adapter-common.ts', 'src/stacks/hosted-database-identity.ts',
  'commands/agent.ts', 'src/runtime/preflight.ts',
  'appliance/Controller.Dockerfile', 'appliance/hirsel-store/main.hirsel',
  'appliance/hirsel-store/hirsel.hdata', 'appliance/hirsel-store/hirsel.lock',
  'reference-apps/registry.json', 'grader/mutations/hirsel-ecommerce.json',
  'tracks/ecommerce/composition/calibrations/dependency-l3.json',
])
const changed = git('diff', '--name-only', pin, '--', 'tools/stack-bench').trim().split('\n')
for (const path of changed) {
  const rel = path.slice('tools/stack-bench/'.length)
  assert(added.has(rel) || rel.startsWith('reference-apps/ecommerce/hirsel/'), path)
}
const original = path => git('show', pin + ':tools/stack-bench/' + path)
const current = path => readFileSync(join(root, 'tools/stack-bench', path), 'utf8')
assert.deepEqual(STACK_ADAPTER_REGISTRY.get('hirsel').grading.capabilities,
  STACK_ADAPTER_REGISTRY.get('postgres').grading.capabilities)
assert.equal(STACK_ADAPTER_REGISTRY.get('hirsel').reference.layout.kind, 'node-api')
const reg = JSON.parse(current('reference-apps/registry.json'))
reg.fixtures = reg.fixtures.filter(f => f.backend !== 'hirsel')
assert.deepEqual(reg, JSON.parse(original('reference-apps/registry.json')))
const cal = JSON.parse(current('tracks/ecommerce/composition/calibrations/dependency-l3.json'))
cal.references.entries = cal.references.entries.filter(e => e.backend !== 'hirsel')
cal.mutations = cal.mutations.filter(m => m.backend !== 'hirsel')
cal.qualification.stacks = cal.qualification.stacks.filter(s => s !== 'hirsel')
assert.deepEqual(cal, JSON.parse(original('tracks/ecommerce/composition/calibrations/dependency-l3.json')))
assert.equal(current('commands/agent.ts').replace(" || adapter.id === 'hirsel'", ''), original('commands/agent.ts'))
assert.equal(current('src/runtime/preflight.ts').replace("\n      : smokeLease.lease.backend === 'hirsel' ? [6538]", ''),
  original('src/runtime/preflight.ts'))
const controller = current('appliance/Controller.Dockerfile')
const stages = [' AS source\n', 'FROM source AS hirsel-store\n', 'hirsel build --offline --frozen -o /hirsel-store',
  'FROM mcr.microsoft.com/playwright:', 'COPY --from=hirsel-store /hirsel-store /usr/local/bin/hirsel-store']
let last = -1
for (const stage of stages) {
  const pos = controller.indexOf(stage, last + 1)
  assert(pos > last, 'missing or misplaced controller stage ' + stage)
  last = pos
}
for (const file of ['main.hirsel', 'hirsel.hdata', 'hirsel.lock'])
  assert.equal(git('show', 'HEAD:tools/stack-bench/appliance/hirsel-store/' + file),
    readFileSync(join(import.meta.dirname, 'store', file), 'utf8'))
for (const name of ['neutral', 'neutral-no-sdk']) {
  const path = 'conditions/guidance/' + name + '.json'
  const profile = JSON.parse(current(path))
  for (const key of ['documents', 'applicationInterfaces', 'skills']) delete profile[key].hirsel
  assert.deepEqual(profile, JSON.parse(original(path)))
}
assert.equal(current('appliance/seed-plans.ts').replace(/^  install.*hirsel\.json.*\n/m, ''),
  original('appliance/seed-plans.ts'))
const upstream = read('leaderboard')
const study = read('hirsel')
for (const k of Object.keys(upstream)) {
  if (!['id', 'title', 'agents', 'stacks', 'pricing'].includes(k))
    assert.deepEqual(study[k], upstream[k], k)
}
assert.deepEqual(study.agents, [{adapter: 'codex', adapterVersion: '1.0.0', model: 'gpt-6.3-astra',
  effort: 'medium', maxOutputTokens: 128000}])
assert.deepEqual(study.stacks, [{id: 'hirsel', adapterVersion: '1.0.0'}])
assert.deepEqual(study.pricing.models, {
  'gpt-6.3-astra': { cacheRead: 0.4, cacheWrite1h: 10, cacheWrite5m: 10, input: 8, output: 40 },
})
const result = compileCampaignFile(join(plans, 'hirsel.json'))
assert.equal(result.attempts.length, 3)
console.log(result.contentSha256, result.attempts.length, 'attempts')
const start = initial()
const {grader} = select(start)
const rows = grader.checkKeys.map(key => ({ key, status: 'passed' }))
assert.throws(() => advance(start, rows.slice(1)), assert.AssertionError)
assert.throws(() => advance(start, [...rows, rows[0]]), /duplicate evidence/)
for (const status of ['passed', 'failed']) {
  let state = initial()
  for (let depth = 1; depth <= (status === 'passed' ? 3 : 1); ++depth) {
    const {prompt, grader} = select(state)
    assert.doesNotMatch(prompt, /data\.sh|set-stock|test hook|grading script/i)
    assert.doesNotMatch(prompt, /PostgreSQL|<APP_PORT>|<DATABASE_URL>/)
    state = advance(state, grader.checkKeys.map(key => ({ key, status })))
  }
  const score = finish(state)
  const success = status === 'passed'
  assert.equal(score.nodes.length, 27)
  assert.equal(score.nodes.filter(n => n.status === 'passed').length, success ? 27 : 0)
  assert.equal(score.nodes.filter(n => n.status === 'blocked').length, success ? 0 : 23)
  assert.deepEqual(score.completion, {
    selected: 113, passed: success ? 113 : 0, failed: success ? 0 : 6,
    blocked: success ? 0 : 107, unmeasured: 0, rate: success ? 1 : 0,
  })
  console.log('synthetic', status, score.completion)
}
