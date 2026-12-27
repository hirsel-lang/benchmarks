import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { cpSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { homedir, hostname, tmpdir } from 'node:os';
import { basename, join } from 'node:path';
import { parseArgs } from 'node:util';
import { criterionEvidence, evidenceDisposition } from './.upstream/tools/stack-bench/dist/src/evidence/check-evidence.js';
import { classifyMutationResult, readMutationManifest } from './.upstream/tools/stack-bench/dist/src/evidence/mutation-analysis.js';
import { hashDirectory, hashFiles, sha256 } from './.upstream/tools/stack-bench/dist/src/evidence/provenance.js';
import {
  REF_APP_DIR, STACKBENCH_DIR, UPSTREAM_ROOT, PLAYWRIGHT_IMAGE, applyMutation, buildReferenceAppImage,
  buildStoreImage, dockerQuiet, recipeCliArgs, resolveEcommerceL3Recipe, runGrade, startHirselPair,
} from './live-harness.mjs';

const pathOption = { type: 'string' };
const { values } = parseArgs({ options: {
  'baseline-kit': pathOption, 'candidate-kit': pathOption,
  'baseline-app': pathOption, 'candidate-app': pathOption,
  repeat: { type: 'string', default: '1' }, negative: { type: 'boolean' }, help: { type: 'boolean' },
} });
if (values.help) {
  console.log(`node loop.mjs [--repeat PAIRS] [--negative]
  --baseline-kit DIR   complete Linux kit (default HIRSEL_KIT or shared self-host)
  --candidate-kit DIR  defaults to baseline kit
  --baseline-app DIR   default installed reference
  --candidate-app DIR  default working reference-app
  --negative           disable candidate stock polling, expect upstream CAUGHT`);
  process.exit(0);
}
const repeat = Number(values.repeat);
assert(Number.isSafeInteger(repeat) && repeat > 0, 'expected a positive pair count');
const baselineKit = realpathSync(values['baseline-kit'] ?? process.env.HIRSEL_KIT ?? join(homedir(), '.cache/hirsel/self-host'));
const candidateKit = realpathSync(values['candidate-kit'] ?? baselineKit);
const git = (...args) => execFileSync('git', args, { cwd: UPSTREAM_ROOT, encoding: 'utf8' }).trim();
const pin = git('rev-parse', 'HEAD^');
assert.equal(pin, '5c35bf8d33ec8566dab439035e1adacbd672d089');
assert.equal(git('status', '--porcelain', '--', '.'), '', 'expected clean installed StackBench sources');

const started = performance.now();
const recipe = resolveEcommerceL3Recipe();
const suite = recipe.suites.find(s => basename(s.spec) === '01-external-live-sync.json');
assert.deepEqual(suite.checks.map(c => c.criterionId), ['901a']);
const [check] = suite.checks;
const { release } = recipe.qualification.binding;
const mutation = readMutationManifest(join(UPSTREAM_ROOT, 'grader/mutations/hirsel-ecommerce.json'))
  .mutations.find(m => m.id === 'external-stock-polling-disabled');
assert.deepEqual(mutation.targets, [check.stableKey]);

const id = randomUUID();
const dir = join(STACKBENCH_DIR, 'runs/loop', id);
mkdirSync(dir, { recursive: true });
console.log('Model-free StackBench ·', check.stableKey, '·', dir);
const storeDir = join(dir, 'store');
const tags = [];
const kits = new Map();
const apps = new Map();
const warmup = 8;
const requests = 100;
const summary = {
  kind: 'stackbench-reference-loop', modelFree: true, host: hostname(), node: process.version,
  pin, overlay: git('rev-parse', 'HEAD'), browser: PLAYWRIGHT_IMAGE,
  harnessSha256: hashFiles(['loop.mjs', 'live-harness.mjs'].map(p => join(STACKBENCH_DIR, p)), { base: STACKBENCH_DIR }).sha256,
  graderSha256: hashDirectory(join(UPSTREAM_ROOT, 'dist')).sha256,
  scenarioSha256: sha256(readFileSync(suite.spec)),
  recipe: release.id, recipeSha256: release.contentSha256, selectionSha256: recipe.qualification.selectionSha256,
  level: suite.level, scenario: check.source, check: check.stableKey, points: check.points,
  mutation: values.negative ? mutation.id : null, repeat, warmup, requests, inputs: {}, buildsMs: {}, samples: [], deltas: null,
};
const scratch = mkdtempSync(join(tmpdir(), 'stackbench-loop-'));
const save = () => writeFileSync(join(dir, 'summary.json'), JSON.stringify(summary, null, 2) + '\n');

function build(label, fn) {
  const tag = 'stackbench-loop-' + id + '-' + label;
  tags.push(tag);
  const start = performance.now();
  const image = fn(tag);
  summary.buildsMs[label] = performance.now() - start;
  return image;
}

function prepare(label, kit, source) {
  if (!kits.has(kit)) {
    const cli = join(kit, 'hirsel');
    const kitSha256 = hashDirectory(kit).sha256;
    const storeImage = build(label + '-store', tag => buildStoreImage(kit, tag, { release: true, storeDir }));
    kits.set(kit, { kitSha256, version: execFileSync(cli, ['--version'], { encoding: 'utf8' }).split('\n')[0], storeImage });
  }
  const app = join(scratch, label);
  const copy = (from, to) => cpSync(from, to, { recursive: true, filter(path) {
    if (/^(node_modules|dist|\.git|\.env(?:\..*)?)$/.test(basename(path))) return false;
    assert(!lstatSync(path).isSymbolicLink(), 'expected self-contained app sources: ' + path);
    return true;
  } });
  copy(realpathSync(source), app);
  if (!existsSync(join(app, 'client'))) copy(join(REF_APP_DIR, 'client'), join(app, 'client'));
  if (label === 'candidate' && values.negative) applyMutation(app, mutation);
  const { sha256: appSha256, files } = hashDirectory(app);
  const modeKey = files.map(file => lstatSync(join(app, file)).mode).join(',');
  const key = appSha256 + modeKey;
  if (!apps.has(key)) apps.set(key, build(label + '-app', tag => buildReferenceAppImage(app, tag)));
  summary.inputs[label] = { ...kits.get(kit), appSha256, appImage: apps.get(key) };
  return app;
}

const expected = recipe.resolved.plan.fixture.items.map(({ name, price, stock }) =>
  [name, Number(price), Object.values(stock).reduce((a, b) => a + b, 0)]).sort();
async function catalog(url) {
  const times = [];
  for (let i = -warmup; i < requests; i++) {
    const t = performance.now();
    const response = await fetch(url + '/api/items', { signal: AbortSignal.timeout(5000), redirect: 'error' });
    assert.equal(response.status, 200);
    const { items } = await response.json();
    const elapsed = performance.now() - t;
    assert.deepEqual(items.map(({ name, price, stock }) => [name, price, stock]).sort(), expected, 'catalog fixture mismatch');
    if (i >= 0) times.push(elapsed);
  }
  return times;
}

async function measure(label, app, round) {
  const { storeImage, appImage } = summary.inputs[label];
  const pair = await startHirselPair({ storeImage, appImage, appHostDir: app, withBrowserContainer: true });
  const east = () => pair.adapter.databaseRead.getStock({ lease: pair.lease, item: 'Desk Lamp', warehouse: 'East' }).quantity;
  try {
    await pair.startApp();
    const before = east();
    assert.equal(before, 55, 'expected fresh Store');
    const catalogMs = await catalog(pair.url);
    const grade = label + '-' + round + '.grade.json';
    const start = performance.now();
    const { report } = await runGrade({
      url: pair.url, spec: suite.spec, level: suite.level, appDir: app, outPath: join(dir, grade),
      restartSpec: pair.restartSpec, recipeArgs: recipeCliArgs(recipe, suite), env: pair.env,
    });
    const gradeMs = performance.now() - start;
    const { identities } = report.artifactEnvelope;
    assert.equal(identities.stackAdapter.id, 'hirsel');
    summary.identities ??= identities;
    assert.deepEqual(identities, summary.identities, 'incompatible grade inputs');
    assert.equal(report.recipeRelease.contentSha256, summary.recipeSha256);
    assert.equal(report.selection.sha256, summary.selectionSha256);
    const criteria = report.features.flatMap(f => f.criteria);
    assert.deepEqual(criteria.map(c => c.stableKey), [check.stableKey]);
    assert.equal(report.max, check.points);
    const evidence = criterionEvidence(criteria[0]);
    const { status, measured, passed } = evidenceDisposition(evidence);
    const after = east();
    summary.samples.push({ label, round, grade, status, points: report.total, before, after,
      catalogMs, gradeMs, criterionMs: evidence.timing.durationMs });
    save();
    console.log(label, round, status, report.total + '/' + report.max, 'East', before, '→', after);
    assert(measured && !report.cleanupEvidence && !report.inconclusive?.length, 'unmeasured grade or cleanup failure');
    assert.equal(after, 5, 'missing external Store write');
    assert.equal(report.total, passed ? report.max : 0);
    return report;
  } finally {
    pair.cleanup();
  }
}

function percentile(values, p) {
  return values.toSorted((a, b) => a - b)[Math.ceil(p * values.length) - 1];
}

function metrics(label) {
  const samples = summary.samples.filter(s => s.label === label);
  const times = samples.flatMap(s => s.catalogMs);
  return { catalogP50Ms: percentile(times, .5), catalogP95Ms: percentile(times, .95),
    gradeP50Ms: percentile(samples.map(s => s.gradeMs), .5) };
}

try {
  cpSync(join(UPSTREAM_ROOT, 'appliance/hirsel-store'), storeDir, { recursive: true });
  execFileSync(join(baselineKit, 'hirsel'), ['lock', storeDir, '--offline']);
  summary.storeSha256 = hashDirectory(storeDir).sha256;
  summary.lockSha256 = sha256(readFileSync(join(storeDir, 'hirsel.lock')));
  const baseline = prepare('baseline', baselineKit, values['baseline-app'] ?? REF_APP_DIR);
  const candidate = prepare('candidate', candidateKit, values['candidate-app'] ?? join(STACKBENCH_DIR, 'reference-app'));
  summary.setupMs = performance.now() - started;
  save();
  for (let round = 1; round <= repeat; round++) {
    const a = await measure('baseline', baseline, round);
    assert.equal(a.total, a.max, 'baseline failed');
    const b = await measure('candidate', candidate, round);
    if (values.negative) {
      const verdict = classifyMutationResult(a, b, mutation);
      summary.samples.at(-1).mutationStatus = verdict.status;
      console.log(mutation.id, verdict.status);
      assert.equal(verdict.status, 'CAUGHT');
    } else {
      assert.equal(b.total, b.max, 'candidate regression');
    }
  }
  if (!values.negative) {
    const a = metrics('baseline'), b = metrics('candidate');
    summary.deltas = {};
    for (const [key, baseline] of Object.entries(a)) {
      const candidate = b[key], change = candidate - baseline;
      const percent = baseline ? change * 100 / baseline : null;
      summary.deltas[key] = { baseline, candidate, change, percent };
      console.log(key, baseline.toFixed(3), '→', candidate.toFixed(3), 'Δ', change.toFixed(3), percent?.toFixed(1) + '%');
    }
  }
  summary.status = values.negative ? 'CAUGHT' : 'passed';
} catch (error) {
  summary.status = 'failed';
  summary.error = error.message.slice(-2000);
  throw error;
} finally {
  for (const tag of tags) dockerQuiet(['image', 'rm', tag]);
  rmSync(scratch, { recursive: true, force: true });
  summary.elapsedMs = performance.now() - started;
  save();
  console.log('setup', Math.round(summary.setupMs ?? summary.elapsedMs), 'ms · total', Math.round(summary.elapsedMs), 'ms');
}
