import { createHash } from 'node:crypto'
import { copyFileSync, cpSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join, relative } from 'node:path'

const bench = join(import.meta.dirname, '.upstream/tools/stack-bench')
process.chdir(bench)
function change(path, before, after) {
  const text = readFileSync(path, 'utf8')
  if (text.split(before).length !== 2) throw Error('unexpected upstream code: ' + before)
  writeFileSync(path, text.replace(before, () => after))
}
const json = file => JSON.parse(readFileSync(file, 'utf8'))
const save = (file, value) => writeFileSync(file, JSON.stringify(value, null, 2) + '\n')

function hashReferenceTree(dir) {
  const files = []
  const walk = current => {
    for (const entry of readdirSync(current, { withFileTypes: true })) {
      if (entry.isDirectory() && (entry.name === 'node_modules' || entry.name === 'dist')) continue
      const full = join(current, entry.name)
      if (entry.isDirectory()) walk(full)
      else files.push(full)
    }
  }
  walk(dir)
  const items = files
    .map(full => ({ full, name: relative(dir, full).replaceAll('\\', '/') }))
    .sort((a, b) => a.name.localeCompare(b.name))
  const hash = createHash('sha256')
  for (const item of items) {
    const bytes = readFileSync(item.full)
    hash.update(`${item.name.length}:${item.name}:${bytes.length}:`)
    hash.update(bytes)
  }
  return hash.digest('hex')
}

copyFileSync(join(import.meta.dirname, 'hirsel-adapter.ts'), 'src/stacks/backends/hirsel-adapter.ts')
copyFileSync(join(import.meta.dirname, 'hirsel.md'), 'backends/minimal/hirsel.md')
for (const guidance of ['conditions/guidance/neutral-no-sdk.json', 'conditions/guidance/neutral.json']) {
  const profile = json(guidance)
  profile.documents.hirsel = 'backends/minimal/hirsel.md'
  profile.applicationInterfaces.hirsel = 'http'
  profile.skills.hirsel = []
  save(guidance, profile)
}
const baseline = json('appliance/plans/leaderboard.json')
const model = 'gpt-6.3-astra'
const plan = {
  ...baseline, id: 'hirsel', title: 'Hirsel · Astra 6.3 medium',
  stacks: [{ id: 'hirsel', adapterVersion: '1.0.0' }],
  agents: [{ adapter: 'codex', adapterVersion: '1.0.0', model, effort: 'medium', maxOutputTokens: 128000 }],
  pricing: {
    ...baseline.pricing,
    source: 'https://developers.openai.com/api/docs/pricing read 2026-12-17. GPT-6.3 Astra standard rates. Short-context comparison cost excludes long-context premiums.',
    models: { [model]: { cacheRead: 0.4, cacheWrite1h: 10, cacheWrite5m: 10, input: 8, output: 40 } },
  },
}
save('appliance/plans/hirsel.json', plan)
change('appliance/seed-plans.ts', '  const paid =',
  "  install(join(root, 'results/plans/hirsel.json'), readPlan('hirsel.json'));\n  const paid =")
change('appliance/start.compose.yaml', '      context: ../container',
  '      context: ../container\n      additional_contexts:\n        hirsel: ${HIRSEL_KIT:?Set HIRSEL_KIT to the verified Hirsel install}')
change('src/stacks/stack-identities.ts', 'const IDENTITIES =', `import { hostedLease } from './stack-lease-helpers.js';

const IDENTITIES =`)
change('src/stacks/stack-identities.ts', "  ['mongodb', MONGODB_IDENTITY],", `  ['hirsel', { version: '1.0.0', applicationInterface: 'http', ports: { vite: 7700, express: 7800, db: 6538 }, lease: hostedLease('hirsel') }],
  ['mongodb', MONGODB_IDENTITY],`)
change('src/stacks/stack-adapters.ts', '  stubAdapter,', '  stubAdapter,\n  hirselAdapter,')
change('src/stacks/stack-adapters.ts', 'export const STACK_ADAPTER_REGISTRY', `import { hirselAdapter } from './backends/hirsel-adapter.js';

export const STACK_ADAPTER_REGISTRY`)
writeFileSync('container/Dockerfile', `
COPY --from=hirsel --chown=0:0 / /opt/hirsel/
RUN chmod -R u+w,go-w,a+rX /opt/hirsel && ln -s /opt/hirsel/hirsel /usr/local/bin/hirsel \\
    && su -s /bin/sh developer -c 'hirsel --help >/dev/null && hirsel explain index >/dev/null'
`, { flag: 'a' })
for (const part of ['operations', 'runtime']) {
  const name = 'hirsel-' + part + '.ts'
  copyFileSync(join(import.meta.dirname, name), 'src/stacks/backends/' + name)
}
change('src/stacks/stack-adapter-common.ts', "adapterId: 'postgres' | 'mongodb'",
  "adapterId: 'postgres' | 'mongodb' | 'hirsel'")
change('src/stacks/hosted-database-identity.ts', "  if (backend === 'postgres')",
  "  if (backend === 'hirsel') return `http://${user}:${password}@127.0.0.1:6538/${database}`;\n  if (backend === 'postgres')")
change('appliance/start.compose.yaml', '      context: ../../..',
  '      context: ../../..\n      additional_contexts:\n        hirsel: ${HIRSEL_KIT:?Set HIRSEL_KIT to the verified Hirsel install}')
mkdirSync('appliance/hirsel-store', { recursive: true })
for (const file of ['main.hirsel', 'hirsel.hdata', 'hirsel.lock'])
  copyFileSync(join(import.meta.dirname, 'store', file), 'appliance/hirsel-store/' + file)
const controller = 'appliance/Controller.Dockerfile'
const base = readFileSync(controller, 'utf8').match(/^FROM mcr\.microsoft\.com\/playwright:\S+$/m)[0]
change(controller, base + "\n", `FROM source AS hirsel-store
WORKDIR /workspace/tools/stack-bench/appliance/hirsel-store
COPY --from=hirsel --chown=0:0 / /opt/hirsel/
RUN chmod -R u+w,go-w,a+rX /opt/hirsel
RUN --network=none /opt/hirsel/hirsel build --offline --frozen -o /hirsel-store --approve sha256:417bc0d5690ec28653996c24dc7af464a86349e32affec8a4c5760546f12712b

${base}
COPY --from=hirsel-store /hirsel-store /usr/local/bin/hirsel-store
RUN mkdir -p /var/lib/hirsel/data && chown 10001:10001 /var/lib/hirsel/data
`)
change('commands/agent.ts', "adapter.id === 'postgres' || adapter.id === 'mongodb'",
  "adapter.id === 'postgres' || adapter.id === 'mongodb' || adapter.id === 'hirsel'")
change('src/runtime/preflight.ts', "smokeLease.lease.backend === 'mongodb' ? [27017]",
  "smokeLease.lease.backend === 'mongodb' ? [27017]\n      : smokeLease.lease.backend === 'hirsel' ? [6538]")

// Install the Hirsel ecommerce L3 reference application and its mutation manifest.
const refDest = 'reference-apps/ecommerce/hirsel'
cpSync(join(import.meta.dirname, 'reference-app'), refDest, {
  recursive: true,
  filter: src => !/(?:^|[\\/])(node_modules|dist)(?:$|[\\/])/.test(src),
})
cpSync('reference-apps/ecommerce/mongodb/client', join(refDest, 'client'), {
  recursive: true,
  filter: src => !/(?:^|[\\/])(node_modules|dist)(?:$|[\\/])/.test(src),
})
const refSha = hashReferenceTree(refDest)
const mutManifest = json(join(import.meta.dirname, 'hirsel-ecommerce-mutations.json'))
mutManifest.fixtureSha256 = refSha
const mutDest = 'grader/mutations/hirsel-ecommerce.json'
save(mutDest, mutManifest)
const mutSha = createHash('sha256').update(readFileSync(mutDest)).digest('hex')

const registry = json('reference-apps/registry.json')
registry.fixtures.push({
  id: 'ecommerce-reference-hirsel',
  backend: 'hirsel',
  track: 'ecommerce',
  level: 3,
  actionLevels: [1, 2, 3],
  recipes: ['ecommerce.progression-catalog'],
  targetPath: refDest,
  origin: {
    kind: 'authored',
    note: 'Hirsel Store ecommerce reference through dependency depth 3; draft until appliance qualification evidence is archived.',
  },
  imported: {
    path: refDest,
    sourceSha256: refSha,
  },
  mutationManifests: [mutDest],
})
save('reference-apps/registry.json', registry)

const calPath = 'tracks/ecommerce/composition/calibrations/dependency-l3.json'
const cal = json(calPath)
cal.references.entries.push({
  backend: 'hirsel',
  id: 'ecommerce-reference-hirsel',
  sourceSha256: refSha,
})
cal.mutations.push({
  backend: 'hirsel',
  path: mutDest,
  sha256: mutSha,
  referenceId: 'ecommerce-reference-hirsel',
})
cal.qualification.stacks.push('hirsel')
save(calPath, cal)
