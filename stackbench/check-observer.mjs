// Live separate-container observer UI + decoy verification for Hirsel Store.
// Proves through upstream grader/grade.js + real Playwright Chromium that:
//   1. Positive control (real Hirsel reference app in a separate container):
//      - Browser signup lands in the leased Hirsel Store (proveHirselUse === true).
//      - External setHirselStock writes propagate through UI live (901a), across
//        reload (901b), and across offline/reconnect (901d).
//   2. Negative control (separate-container decoy app ignoring DATABASE_URL):
//      - Browser signup succeeds in the decoy UI, yet proveHirselUse === false.
//      - External setHirselStock writes update the real leased Hirsel Store, yet
//        901a, 901b, and 901d all fail conclusively on the decoy.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  REF_APP_DIR,
  UPSTREAM_ROOT,
  buildDecoyAppImage,
  buildReferenceAppImage,
  buildStoreImage,
  chromium,
  dockerQuiet,
  launchBrowserServer,
  recipeCliArgs,
  resolveEcommerceL3Recipe,
  runGrade,
  stageReadableKit,
  startHirselPair,
} from './live-harness.mjs';

const kit = stageReadableKit(process.env.HIRSEL_KIT);
const suffix = randomUUID().slice(0, 8);
const storeTag = `stackbench-test-obs-store-${suffix}`;
const refTag = `stackbench-test-obs-ref-${suffix}`;
const decoyTag = `stackbench-test-obs-decoy-${suffix}`;
const workDir = mkdtempSync(join(tmpdir(), 'stackbench-observer-'));

let browserServer = null;
let pair = null;
let decoy = null;
let builtStore = false;
let builtRef = false;
let builtDecoy = false;

const scenariosDir = join(UPSTREAM_ROOT, 'tracks/ecommerce/scenarios');
const SCENARIOS = [
  { id: '901a', file: '01-external-live-sync.json', expectedEastAfter: 5, diagnostic: false },
  { id: '901b', file: '01-external-reload-sync.json', expectedEastAfter: 5, diagnostic: true },
  { id: '901d', file: '01-external-reconnect-sync.json', expectedEastAfter: 7, diagnostic: false },
];

function criterionPassed(report, id) {
  const criteria = report.features.flatMap(f => f.criteria);
  const found = criteria.find(c => c.id === id);
  assert(found, `criterion ${id} missing from grade report`);
  return found.evidence?.status === 'passed';
}

async function signUpInBrowser(wsEndpoint, url, username, password) {
  const browser = await chromium.connect(wsEndpoint);
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30_000 });
    const byId = id => page.locator(`[data-testid="${id}"], [data-role="${id}"]`);
    if (await byId('auth-open').count()) await byId('auth-open').first().click();
    await byId('signup-username').first().fill(username);
    await byId('signup-password').first().fill(password);
    await byId('signup-submit').first().click();
    await byId('current-user').filter({ hasText: username }).first().waitFor({ timeout: 15_000 });
    await context.close();
  } finally {
    await browser.close();
  }
}

try {
  const recipeMeta = resolveEcommerceL3Recipe();
  const argsForScenario = scenario => {
    if (scenario.diagnostic) return { level: 1, recipeArgs: ['--diagnostic'] };
    const suite = recipeMeta.suites.find(s => s.spec.endsWith(`/${scenario.file}`));
    assert(suite, `missing recipe suite for ${scenario.file}`);
    return { level: 3, recipeArgs: recipeCliArgs(recipeMeta, suite) };
  };

  console.log('Building disposable Hirsel Store, reference app, and decoy images...');
  buildStoreImage(kit.path, storeTag);
  builtStore = true;
  buildReferenceAppImage(REF_APP_DIR, refTag);
  builtRef = true;
  decoy = buildDecoyAppImage(decoyTag);
  builtDecoy = true;

  browserServer = await launchBrowserServer();
  const wsEndpoint = browserServer.wsEndpoint();

  pair = await startHirselPair({
    storeImage: storeTag,
    appImage: refTag,
    appHostDir: REF_APP_DIR,
    withBrowserContainer: true,
  });
  await pair.startApp();

  // --- Positive control: real Hirsel reference app ---
  const realMarker = `obs-real-${suffix}`;
  await signUpInBrowser(wsEndpoint, pair.url, realMarker, 'observer-pass-123');
  const realProvenance = pair.adapter.database.proveUse({ lease: pair.lease, marker: realMarker });
  assert.equal(realProvenance.ok, true, `expected real app signup to prove Hirsel Store use: ${JSON.stringify(realProvenance)}`);
  assert.equal(realProvenance.verified, true);
  assert(realProvenance.matches >= 1, `expected >= 1 matching tables, got ${realProvenance.matches}`);
  console.log(`Positive provenance PASS: marker=${realMarker} matches=${realProvenance.matches}`);

  for (const scenario of SCENARIOS) {
    pair.resetStore();
    await pair.restartApp();
    const outPath = join(workDir, `real-${scenario.id}.json`);
    const { level, recipeArgs } = argsForScenario(scenario);
    const { report } = await runGrade({
      url: pair.url,
      spec: join(scenariosDir, scenario.file),
      level,
      appDir: REF_APP_DIR,
      outPath,
      recipeArgs,
      env: pair.env,
    });
    assert.equal(
      criterionPassed(report, scenario.id),
      true,
      `real Hirsel app failed ${scenario.id}: ${JSON.stringify(report.features)}`,
    );
    const eastAfter = pair.adapter.databaseRead.getStock({
      lease: pair.lease, item: 'Desk Lamp', warehouse: 'East',
    }).quantity;
    assert.equal(eastAfter, scenario.expectedEastAfter);
    console.log(`Positive observer UI PASS (${scenario.id}): total=${report.total}/${report.max}, Desk Lamp East=${eastAfter}`);
  }

  // --- Negative control: separate-container decoy ignoring DATABASE_URL ---
  // Seed real Hirsel Store first (so setHirselStock targets live Store rows),
  // then swap ONLY the app container to the decoy image.
  pair.resetStore();
  await pair.restartApp();
  assert.equal(
    pair.adapter.databaseRead.getStock({ lease: pair.lease, item: 'Desk Lamp', warehouse: 'East' }).quantity,
    55,
  );
  await pair.swapAppContainer(decoyTag, decoy.hostDir);

  const decoyMarker = `obs-decoy-${suffix}`;
  await signUpInBrowser(wsEndpoint, pair.url, decoyMarker, 'decoy-pass-123');
  const decoyProvenance = pair.adapter.database.proveUse({ lease: pair.lease, marker: decoyMarker });
  assert.equal(decoyProvenance.ok, false, `decoy signup unexpectedly matched Hirsel Store: ${JSON.stringify(decoyProvenance)}`);
  assert.equal(decoyProvenance.matches, 0);
  console.log(`Negative provenance PASS (decoy caught): marker=${decoyMarker} matches=${decoyProvenance.matches}`);

  for (const scenario of SCENARIOS) {
    // Restore Desk Lamp East=55 in the real Store before each decoy run.
    pair.adapter.databaseWrite.setStock({
      lease: pair.lease, item: 'Desk Lamp', warehouse: 'East', quantity: 55,
    });
    const outPath = join(workDir, `decoy-${scenario.id}.json`);
    const { level, recipeArgs } = argsForScenario(scenario);
    const { report } = await runGrade({
      url: pair.url,
      spec: join(scenariosDir, scenario.file),
      level,
      appDir: decoy.hostDir,
      outPath,
      recipeArgs,
      env: pair.env,
    });
    assert.equal(
      criterionPassed(report, scenario.id),
      false,
      `decoy unexpectedly passed ${scenario.id}`,
    );
    assert.equal(report.total, 0, `decoy scored ${report.total}/${report.max} on ${scenario.id}`);
    const eastAfter = pair.adapter.databaseRead.getStock({
      lease: pair.lease, item: 'Desk Lamp', warehouse: 'East',
    }).quantity;
    assert.equal(eastAfter, scenario.expectedEastAfter, 'setHirselStock must have updated the real Hirsel Store');
    console.log(`Negative observer UI PASS (decoy caught on ${scenario.id}): total=${report.total}/${report.max}, real Store East=${eastAfter}`);
  }

  console.log('Observer UI + decoy verification PASSED (real provenance + 901a/901b/901d pass; decoy provenance + 901a/901b/901d rejected)');
} finally {
  if (browserServer) await browserServer.close().catch(() => {});
  if (pair) pair.cleanup();
  if (decoy) rmSync(decoy.hostDir, { recursive: true, force: true });
  rmSync(workDir, { recursive: true, force: true });
  if (builtDecoy) dockerQuiet(['image', 'rm', decoyTag]);
  if (builtRef) dockerQuiet(['image', 'rm', refTag]);
  if (builtStore) dockerQuiet(['image', 'rm', storeTag]);
  kit.cleanup();
}
