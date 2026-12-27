import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { buildPrompt, parseAgentArgs } from './.upstream/tools/stack-bench/dist/commands/agent.js'
import { loadTrack, portsFor } from './.upstream/tools/stack-bench/dist/src/composition/tracks.js'
import { requireRecipeRelease } from './.upstream/tools/stack-bench/dist/src/composition/recipe-release.js'
import { assertAgentVisibleText } from './.upstream/tools/stack-bench/dist/src/composition/agent-visible-contract.js'
import { materializeScenarioCredentials } from './.upstream/tools/stack-bench/dist/src/composition/credential-aliases.js'
import { selectScenarioChecks } from './.upstream/tools/stack-bench/dist/src/composition/recipe-selection.js'
import { compileScenarioDefinition } from './.upstream/tools/stack-bench/dist/src/composition/definition-compiler.js'
import { resolveFeatureCatalog } from './.upstream/tools/stack-bench/dist/src/progression/feature-catalog-selection.js'
import { compileDependencyPolicyInput, dependencyRuntimeDefinition } from './.upstream/tools/stack-bench/dist/src/progression/progression-definition.js'
import { progressionEngine as engine } from './.upstream/tools/stack-bench/dist/src/progression/progression-engine.js'
import { priorProgressionContractIds, resolveProgressionRecipeAction } from './.upstream/tools/stack-bench/dist/src/progression/progression-recipe-selection.js'
import { dependencyCompletionBreakdown } from './.upstream/tools/stack-bench/dist/src/progression/dependency-score.js'

const root = join(import.meta.dirname, '.upstream/tools/stack-bench')
const json = path => JSON.parse(readFileSync(path, 'utf8'))
export const plan = json(join(root, 'appliance/plans/hirsel.json'))
export const track = loadTrack(plan.track)
const catalog = resolveFeatureCatalog(plan.featureCatalog, track)
const policy = compileDependencyPolicyInput(plan.repair, catalog, {
  selectedLevels: plan.levels, workSelection: plan.mode.workSelection,
  unchangedFailureLimit: plan.mode.unchangedFailureLimit,
})
const bindings = new Map(plan.selection.levels.map(({ level, recipe }) =>
  [level, requireRecipeRelease(track, level, recipe)]))
const condition = plan.conditions[0]
const { credentialAliases } = json(join(root, 'conditions/guidance', condition.guidanceProfile + '.json'))

export function initial() {
  const state = engine.initialize(dependencyRuntimeDefinition(catalog, policy))
  assert.equal(state.definition.nodes.length, 27)
  return state
}

function promptFor(level, task, fixture) {
  const mode = level === 1 ? 'build' : 'upgrade'
  const args = parseAgentArgs(['node', 'agent', '--mode', mode, '--backend', 'hirsel',
    '--app', '/app', '--level', String(level), '--guidance', 'neutral'])
  const { warehouses, items } = fixture
  return assertAgentVisibleText(buildPrompt({ ...args, credentialAliases, productionQuality: condition.productionQuality },
    portsFor(track, 'hirsel', 0), track, { ...task, skillIds: [],
      startingCatalog: JSON.stringify({ warehouses, items }, null, 2) }))
}

export function select(state) {
  const binding = bindings.get(state.level)
  const prior = priorProgressionContractIds(state, bindings, binding)
  const { agent, grader, action } = resolveProgressionRecipeAction(binding, state, prior)
  assert.equal(action.type, 'build')
  const checks = grader.selection.scoredChecks
  const suites = []
  for (const { id, source } of binding.execution) {
    const chosen = checks.filter(c => c.executionId === id)
    if (!chosen.length) continue
    const raw = compileScenarioDefinition(json(join(track.dir, source)), { source })
    const spec = materializeScenarioCredentials(raw, credentialAliases)
    const { features } = selectScenarioChecks(spec, { checks: chosen }, chosen.map(c => c.stableKey))
    suites.push({ id, source, checks: chosen, features, pattern: spec.writeUrlPattern })
  }
  assert.deepEqual(suites.flatMap(s => s.checks.map(c => c.stableKey)).sort(), [...grader.checkKeys].sort())
  assert(suites.length)
  return { agent, grader, action, binding, suites, credentialAliases, prompt: promptFor(state.level, agent.task, binding.plan.fixture) }
}

export function advance(state, observations) {
  const { nodeIds, checks } = engine.gradingSelection(state)
  const evidence = new Map()
  for (const { key, status } of observations) {
    assert(!evidence.has(key), 'duplicate evidence for ' + key)
    assert(['passed', 'failed', 'blocked'].includes(status), key + ': ' + status)
    evidence.set(key, { passed: 'pass', failed: 'fail', blocked: 'blocked' }[status])
  }
  assert.deepEqual([...evidence.keys()].sort(), checks.map(c => c.id).sort())
  return engine.recordResult(state, {
    attemptId: 'step-' + (state.attempts.length + 1), outcome: 'conclusive',
    nodes: nodeIds.map(id => ({ id, checks: checks.filter(c => c.nodeId === id)
      .map(c => ({ id: c.id, outcome: evidence.get(c.id) })) })),
  })
}

export function finish(state) {
  const score = engine.score(state)
  assert.equal(score.status, 'final')
  assert.equal(score.completion.unmeasured, 0)
  return { ...dependencyCompletionBreakdown(state), ...score }
}
