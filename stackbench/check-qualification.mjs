// Live qualification verification for Hirsel on ecommerce L3
// (recipe: ecommerce.progression-catalog):
//   1. Structural checks via upstream tools:
//      - reference-fixtures.js (ecommerce-reference-hirsel ok, 0 failures)
//      - check-calibration.js (ecommerce.dependency-l3-calibration ok with hirsel)
//      - check-mutations.js --quiet (all 162 mutation anchors unique)
//      - qualification-cli.js status (hirsel covers 113/113 checks, 177/177 points)
//   2. Live empty-404 null control across ALL ecommerce L3 suites (113/113 checks)
//      using upstream createNullQualification + nullControlSuites + grader/grade.js
//      --null-control + analyseNullReports (0 false passes).
//   3. Live separate-container Hirsel reference + seeded-bug mutation verification
//      using upstream applyMutation + grader/grade.js + classifyMutationResult
//      across representative core, pricing, concurrency, cancellation, transfer,
//      and external-sync L3 suites.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { basename, join, relative } from 'node:path';

import { compiledEntrypoint } from './.upstream/tools/stack-bench/dist/src/package-root.js';
import { analyseNullReports } from './.upstream/tools/stack-bench/dist/src/evidence/null-control-analysis.js';
import { classifyMutationResult } from './.upstream/tools/stack-bench/dist/src/evidence/mutation-analysis.js';

import {
  REF_APP_DIR,
  STACKBENCH_DIR,
  UPSTREAM_ROOT,
  applyMutation,
  buildReferenceAppImage,
  buildStoreImage,
  docker,
  dockerQuiet,
  gradeUntilConclusive,
  launchBrowserServer,
  recipeCliArgs,
  resolveEcommerceL3Recipe,
  runGrade,
  stageReadableKit,
  startHirselPair,
} from './live-harness.mjs';

// With no argument every part runs; name parts to run them side by side.
const parts = process.argv.slice(2);
for (const part of parts) assert(['null', 'live'].includes(part), `unknown part ${part}`);
const runs = part => parts.length === 0 || parts.includes(part);

const kit = stageReadableKit(process.env.HIRSEL_KIT);
const suffix = randomUUID().slice(0, 8);
const storeTag = `stackbench-test-qual-store-${suffix}`;
const refTag = `stackbench-test-qual-ref-${suffix}`;
const workDir = mkdtempSync(join(tmpdir(), 'stackbench-qualification-'));

const mutationsDoc = JSON.parse(readFileSync(join(STACKBENCH_DIR, 'hirsel-ecommerce-mutations.json'), 'utf8'));
const findMutation = id => {
  const m = mutationsDoc.mutations.find(entry => entry.id === id);
  assert(m, `missing mutation ${id}`);
  return m;
};

const LIVE_PROBES = [
  { scenario: '01-core.json', mutationId: 'purchase-counts-never-affect-ranking' },
  { scenario: '01-server-price.json', mutationId: 'direct-purchase-total-ignores-store-price' },
  { scenario: '01-last-unit.json', mutationId: 'last-unit-allows-negative-stock' },
  { scenario: '02-order-cancellation-core.json', mutationId: 'cancel-does-not-restore-stock-feature' },
  { scenario: '02-transfer-overdraw.json', mutationId: 'overdraw-transfer-is-accepted' },
  { scenario: '01-external-live-sync.json', mutationId: 'external-stock-polling-disabled' },
];

let browserServer = null;
let nullServer = null;
const pairs = [];
const LIVE_PAIRS = 3;
let builtStore = false;
let builtRef = false;

function nodeCmd(scriptRel, args = []) {
  return execFileSync(process.execPath, [compiledEntrypoint(...scriptRel), ...args], {
    encoding: 'utf8',
    stdio: 'pipe',
    maxBuffer: 16 * 1024 * 1024,
  });
}

function patchContainerFile(appId, hostSource, containerRelPath) {
  docker(['cp', hostSource, `${appId}:/app/${containerRelPath}`]);
  docker(['exec', appId, 'chown', '10001:10001', `/app/${containerRelPath}`]);
}

async function runProbe(pair, probe) {
  const suite = recipeMeta.suites.find(s => basename(s.spec) === probe.scenario);
  assert(suite, `suite ${probe.scenario} not found in ecommerce L3 recipe`);
  const mutation = findMutation(probe.mutationId);
  const grade = async (label, appDir) => (await gradeUntilConclusive(pair, {
    spec: suite.spec, level: 3, appDir, outPath: join(workDir, `${label}-${probe.mutationId}.json`),
    recipeArgs: recipeCliArgs(recipeMeta, suite),
  })).report;

  const pristine = await grade('pristine', REF_APP_DIR);
  assert.equal(pristine.total, pristine.max,
    `pristine reference failed ${probe.scenario}: ${pristine.total}/${pristine.max} ${JSON.stringify(pristine.features)}`);

  const mutDir = join(workDir, `app-${probe.mutationId}`);
  cpSync(REF_APP_DIR, mutDir, { recursive: true });
  const touched = applyMutation(mutDir, mutation);
  assert(touched.length > 0, `mutation ${mutation.id} did not name target files`);
  try {
    for (const rel of touched) patchContainerFile(pair.appId, join(mutDir, rel), rel);
    const report = await grade('mut', mutDir);
    const verdict = classifyMutationResult(pristine, report, mutation);
    assert.equal(verdict.status, 'CAUGHT', `mutation ${mutation.id} was not CAUGHT: ${JSON.stringify(verdict)}`);
    console.log(`  Live probe PASS (${probe.scenario}): pristine=${pristine.total}/${pristine.max}, `
      + `mutation=${mutation.id} -> ${verdict.status} (${report.total}/${report.max})`);
  } finally {
    for (const rel of touched) patchContainerFile(pair.appId, join(REF_APP_DIR, rel), rel);
  }
}

let recipeMeta;
try {
  // 1. Upstream structural & coverage qualification gates
  console.log('1/3 Running upstream structural qualification checks...');
  const fixtures = JSON.parse(nodeCmd(['src', 'references', 'reference-fixtures.js']));
  assert.equal(fixtures.validation?.ok, true, `reference-fixtures validation failed: ${JSON.stringify(fixtures.validation)}`);
  const hirselFixture = fixtures.imports.find(f => f.id === 'ecommerce-reference-hirsel');
  assert(hirselFixture?.available && hirselFixture?.ok && hirselFixture.failures.length === 0,
    `ecommerce-reference-hirsel fixture failed: ${JSON.stringify(hirselFixture)}`);

  nodeCmd(['commands', 'check-calibration.js']);
  nodeCmd(['commands', 'check-mutations.js'], [
    '--quiet',
    '--app', REF_APP_DIR,
    '--mutations', join(UPSTREAM_ROOT, 'grader/mutations/hirsel-ecommerce.json'),
  ]);
  const statusOut = JSON.parse(nodeCmd(['commands', 'qualification-cli.js'], [
    'status', '--track', 'ecommerce', '--level', '3', '--recipe', 'ecommerce.progression-catalog',
  ]));
  const hirselCoverage = statusOut.defectChecks.stacks.find(s => s.stack === 'hirsel');
  assert(hirselCoverage, 'hirsel missing from qualification-cli defectChecks');
  assert.equal(hirselCoverage.coveredChecks, statusOut.defectChecks.totalChecks);
  assert.equal(hirselCoverage.coveredPoints, statusOut.defectChecks.totalPoints);
  assert.deepEqual(hirselCoverage.missingChecks, []);
  console.log(
    `1/3 Structural qualification PASS: fixture ok (${hirselFixture.sourceFiles} files), `
    + `calibration ok, mutations unique (${mutationsDoc.mutations.length}), `
    + `coverage ${hirselCoverage.coveredChecks}/${statusOut.defectChecks.totalChecks} checks `
    + `(${hirselCoverage.coveredPoints}/${statusOut.defectChecks.totalPoints} points)`,
  );

  // 2. Live empty-404 null control across ALL ecommerce L3 suites (113/113 checks)
  recipeMeta = resolveEcommerceL3Recipe();
  if (runs('null')) {
    browserServer = await launchBrowserServer();
    const wsEndpoint = browserServer.wsEndpoint();

    console.log(`2/3 Running live empty-404 null control across all ${recipeMeta.suites.length} ecommerce L3 suites...`);
    const nullAppDir = join(workDir, 'null-app');
    const nullReportsDir = join(workDir, 'null-reports');
    mkdirSync(nullAppDir, { recursive: true });
    mkdirSync(nullReportsDir, { recursive: true });
    nullServer = createServer((req, res) => {
      if (req.method === 'GET' && (req.url === '/' || req.headers.accept?.includes('text/html'))) {
        res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
        res.end('<!doctype html><html><head><title>Null control</title></head><body></body></html>');
      } else {
        res.writeHead(404, { 'content-type': 'application/json' });
        res.end('{"error":"not implemented"}');
      }
    });
    const nullPort = await new Promise((resolvePort, reject) => {
      nullServer.once('error', reject);
      nullServer.listen({ port: 0, host: '127.0.0.1' }, () => resolvePort(nullServer.address().port));
    });
    const nullUrl = `http://127.0.0.1:${nullPort}`;
    const nullAttemptId = `hirsel-null-control-${suffix}`;
    const suiteReports = new Array(recipeMeta.suites.length);
    const WORKERS = 32;
    let nextIndex = 0;
    let completed = 0;
    const runWorker = async () => {
      while (true) {
        const idx = nextIndex++;
        if (idx >= recipeMeta.suites.length) return;
        const suite = recipeMeta.suites[idx];
        const outPath = join(nullReportsDir, `ecommerce-l3-${suite.id.replaceAll('@', '-')}.json`);
        const { report } = await runGrade({
          url: nullUrl,
          spec: suite.spec,
          level: suite.level,
          backend: 'hirsel',
          track: 'ecommerce',
          appDir: nullAppDir,
          outPath,
          browserWsEndpoint: wsEndpoint,
          nullControl: true,
          recipeArgs: [
            '--parent-attempt-id', nullAttemptId,
            ...recipeCliArgs(recipeMeta, suite),
          ],
        });
        suiteReports[idx] = {
          track: 'ecommerce',
          level: suite.level,
          id: suite.id,
          scenario: relative(recipeMeta.track.dir, suite.spec).replaceAll('\\', '/'),
          report,
        };
        completed += 1;
        if (completed % 20 === 0 || completed === recipeMeta.suites.length) {
          console.log(`  null-control progress: ${completed}/${recipeMeta.suites.length} suites`);
        }
      }
    };
    await Promise.all(Array.from({ length: Math.min(WORKERS, recipeMeta.suites.length) }, runWorker));
    const nullAnalysis = analyseNullReports(suiteReports);
    assert.equal(nullAnalysis.ok, true, `null control analysis failed: ${JSON.stringify(nullAnalysis.summary)}`);
    assert.equal(
      nullAnalysis.summary.vacuousPasses.criteria,
      0,
      `null control had vacuous passes: ${JSON.stringify(nullAnalysis.summary.vacuousPasses)}`,
    );
    assert.equal(
      nullAnalysis.summary.oracleGaps.criteria,
      0,
      `null control had oracle gaps: ${JSON.stringify(nullAnalysis.summary.oracleGaps)}`,
    );
    assert.equal(
      nullAnalysis.summary.criteria,
      statusOut.defectChecks.totalChecks,
      `null control check count mismatch: ${nullAnalysis.summary.criteria} vs ${statusOut.defectChecks.totalChecks}`,
    );
    assert.equal(
      nullAnalysis.summary.points,
      statusOut.defectChecks.totalPoints,
      `null control point count mismatch: ${nullAnalysis.summary.points} vs ${statusOut.defectChecks.totalPoints}`,
    );
    console.log(
      `2/3 Live empty-404 null control PASS: ${suiteReports.length} suites, `
      + `${nullAnalysis.summary.criteria} scored checks (${nullAnalysis.summary.points} points), `
      + `${nullAnalysis.summary.expectedFailures.criteria} expected failures `
      + `(setup=${nullAnalysis.summary.expectedFailureStages.setup.criteria}, `
      + `assertion=${nullAnalysis.summary.expectedFailureStages.assertion.criteria}), `
      + `${nullAnalysis.summary.vacuousPasses.criteria} vacuous passes, `
      + `${nullAnalysis.summary.oracleGaps.criteria} oracle gaps`,
    );
  }

  if (runs('live')) {
    // 3. Live separate-container Hirsel reference + seeded-bug mutation verification
    console.log(`3/3 Building disposable Store + Hirsel reference app for ${LIVE_PROBES.length} live reference + seeded-bug checks...`);
    buildStoreImage(kit.path, storeTag);
    builtStore = true;
    buildReferenceAppImage(REF_APP_DIR, refTag, { installTools: true });
    builtRef = true;

    const queue = [...LIVE_PROBES];
    const settled = await Promise.allSettled(Array.from({ length: LIVE_PAIRS }, async () => {
      const pair = await startHirselPair({
        storeImage: storeTag,
        appImage: refTag,
        appHostDir: REF_APP_DIR,
        withBrowserContainer: true,
      });
      pairs.push(pair);
      await pair.startApp();
      for (let probe; (probe = queue.shift());) await runProbe(pair, probe);
    }));
    for (const { reason } of settled) if (reason) throw reason;
  }

  console.log('Ecommerce L3 + ecommerce.progression-catalog qualification verification PASSED');
} finally {
  if (nullServer) await new Promise(r => nullServer.close(() => r()));
  if (browserServer) await browserServer.close().catch(() => {});
  for (const pair of pairs) pair.cleanup();
  rmSync(workDir, { recursive: true, force: true });
  if (builtRef) dockerQuiet(['image', 'rm', refTag]);
  if (builtStore) dockerQuiet(['image', 'rm', storeTag]);
  kit.cleanup();
}
