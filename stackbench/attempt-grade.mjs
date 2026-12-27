// Grades one scenario inside a shard's network namespace: stop, empty the Store, start, grade.
import { spawnSync } from 'node:child_process'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { controlAppServer } from './.upstream/tools/stack-bench/dist/src/runtime/backend-control.js'
import { readBackendLease } from './.upstream/tools/stack-bench/dist/src/runtime/backend-lease.js'
import { STACK_ADAPTER_REGISTRY } from './.upstream/tools/stack-bench/dist/src/stacks/stack-adapters.js'
import { criterionEvidence } from './.upstream/tools/stack-bench/dist/src/evidence/check-evidence.js'
import { readArtifactPayload } from './.upstream/tools/stack-bench/dist/src/evidence/artifacts.js'
import { compiledEntrypoint } from './.upstream/tools/stack-bench/dist/src/package-root.js'

const job = JSON.parse(readFileSync(process.argv[2], 'utf8'))
const lease = readBackendLease(process.env.STACK_BENCH_LEASE, { token: process.env.STACK_BENCH_LEASE_TOKEN })
const { database } = lease.resources
const started = Date.now()
const done = result => writeFileSync(job.result, JSON.stringify({ ms: Date.now() - started, ...result }, null, 1))

async function start() {
  await controlAppServer(job.restartSpec, 'stop')
  STACK_ADAPTER_REGISTRY.get('hirsel').database.prepare({ lease, name: database, expectedName: database, wipe: true })
  await controlAppServer(job.restartSpec, 'start')
}
try {
  await start()
} catch (error) {
  if (error.code !== 'generated_app_not_restartable') throw error
  done({ startFailure: error.message, startLog: error.startLog,
    checks: job.checks.map(key => ({ key, status: 'failed', summary: 'the application did not start' })) })
  process.exit()
}
const startMs = Date.now() - started
const child = spawnSync(process.execPath, [compiledEntrypoint('grader', 'grade.js'), ...job.argv],
  { encoding: 'utf8', timeout: job.timeoutMs, maxBuffer: 32 * 1024 * 1024 })
if (!existsSync(job.report) || child.status !== 0)
  throw Error(`no grade (${child.signal ?? child.status}): ${(child.stderr || child.stdout).slice(-1500)}`)
const report = readArtifactPayload(job.report, { expectedKind: 'grade' })
done({ startMs, checks: report.features.flatMap(f => f.criteria).map(c => {
  const { status, code, phase, summary, finding } = criterionEvidence(c)
  return { key: c.stableKey, status, code, phase, summary, finding }
}) })
