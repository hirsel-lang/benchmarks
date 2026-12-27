// Live separate-container fault-boundary crash check for Hirsel Store.
// Exercises upstream grader/grade.js + prepareRuntimeCrash + drainApplicationDatabase +
// crashCheckout across separate Store and application containers:
//   1. Positive control: full progression-checkout-crash.json (910a + 910b) under
//      16-request in-flight checkout load for BOTH database AND application crashes.
//      Verifies outstandingAtFault > 0, KILLED + QUIET receipts, applicationFreeze,
//      databaseDrain.settled === true, and 0 atomicity/durability differences.
//   2. Negative control (interrupted commit / partial state): checkout-crash-integrity
//      mutation fails 910a via upstream grader/grade.js.
//   3. Negative control (lost acknowledged state): checkout-crash-durability mutation
//      fails 910b via upstream grader/grade.js.
//   4. Unmeasured control (missed fault window): crashCheckout with 0 in-flight requests
//      at kill time throws ActionInconclusive (never a false pass).
//   5. Negative controls (failed observer / unauthorized boundary):
//      - Stale leased container ID rejected by prepareProcessCrash & getHirselCheckoutState.
//      - Missing UID 10001 listener on declared port rejected by prepareProcessCrash.
//      - Unavailable Store observer after recovery throws ActionHarnessFailure.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { cpSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { prepareProcessCrash } from './.upstream/tools/stack-bench/dist/src/stacks/process-crash.js';
import { prepareRuntimeCrash } from './.upstream/tools/stack-bench/dist/src/runtime/backend-control.js';
import { evidenceNowMs } from './.upstream/tools/stack-bench/dist/src/evidence/evidence-timing.js';
import { crashCheckout } from './.upstream/tools/stack-bench/dist/src/actions/crash-action-executors.js';
import { ActionHarnessFailure, ActionInconclusive } from './.upstream/tools/stack-bench/dist/src/actions/action-contract.js';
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
  launchBrowserServer,
  recipeCliArgs,
  resolveEcommerceL3Recipe,
  runGrade,
  stageReadableKit,
  startHirselPair,
} from './live-harness.mjs';

const kit = stageReadableKit(process.env.HIRSEL_KIT);
const suffix = randomUUID().slice(0, 8);
const storeTag = `stackbench-test-fb-store-${suffix}`;
const refTag = `stackbench-test-fb-ref-${suffix}`;
const workDir = mkdtempSync(join(tmpdir(), 'stackbench-fault-boundary-'));

const mutationsDoc = JSON.parse(readFileSync(join(STACKBENCH_DIR, 'hirsel-ecommerce-mutations.json'), 'utf8'));
const findMutation = id => {
  const m = mutationsDoc.mutations.find(entry => entry.id === id);
  assert(m, `missing mutation ${id}`);
  return m;
};

let browserServer = null;
let pair = null;
let builtStore = false;
let builtRef = false;

function findCrashActions(report) {
  const actions = [];
  const collect = ev => {
    if (!ev) return;
    for (const entry of ev.actions ?? []) {
      const actionEv = entry.evidence ?? entry;
      if (actionEv.action?.id === 'crashCheckout') actions.push(actionEv);
    }
  };
  for (const feature of report.features ?? []) {
    collect(feature.setupEvidence);
    for (const criterion of feature.criteria ?? []) collect(criterion.evidence);
  }
  return actions;
}

function criterionById(report, id) {
  const found = report.features.flatMap(f => f.criteria).find(c => c.id === id);
  assert(found, `missing criterion ${id}`);
  return found;
}

function criterionPassed(criterion) {
  return criterion.evidence?.status === 'passed';
}

function patchContainerFile(appId, hostSource, containerRelPath) {
  docker(['cp', hostSource, `${appId}:/app/${containerRelPath}`]);
  docker(['exec', appId, 'chown', '10001:10001', `/app/${containerRelPath}`]);
}

async function runCrashSuite(recipeMeta, crashSuite, wsEndpoint, label) {
  const outPath = join(workDir, `${label}.json`);
  const { report } = await runGrade({
    url: pair.url,
    spec: crashSuite.spec,
    level: 3,
    appDir: REF_APP_DIR,
    outPath,
    browserWsEndpoint: wsEndpoint,
    restartSpec: pair.restartSpec,
    recipeArgs: recipeCliArgs(recipeMeta, crashSuite),
    env: pair.env,
    timeoutMs: 300_000,
  });
  return report;
}

try {
  const recipeMeta = resolveEcommerceL3Recipe();
  const crashSuite = recipeMeta.suites.find(s => s.spec.endsWith('progression-checkout-crash.json'));
  assert(crashSuite, 'progression-checkout-crash.json not found in ecommerce L3 recipe');

  console.log('Building disposable Hirsel Store and reference app images...');
  buildStoreImage(kit.path, storeTag);
  builtStore = true;
  buildReferenceAppImage(REF_APP_DIR, refTag, { installTools: true });
  builtRef = true;

  browserServer = await launchBrowserServer();
  const wsEndpoint = browserServer.wsEndpoint();

  pair = await startHirselPair({
    storeImage: storeTag,
    appImage: refTag,
    appHostDir: REF_APP_DIR,
  });
  await pair.startApp();

  // 1. Positive control: full separate-container database + application crash check
  console.log('1/5 Running pristine separate-container checkout crash check (database + application)...');
  const pristine = await runCrashSuite(recipeMeta, crashSuite, wsEndpoint, 'pristine');
  const c910a = criterionById(pristine, '910a');
  const c910b = criterionById(pristine, '910b');
  assert.equal(criterionPassed(c910a), true, `pristine 910a failed: ${JSON.stringify(c910a)}`);
  assert.equal(criterionPassed(c910b), true, `pristine 910b failed: ${JSON.stringify(c910b)}`);
  assert.equal(pristine.total, pristine.max);

  const crashActions = findCrashActions(pristine);
  const dbCrash = crashActions.find(a => a.observation?.receipt?.target === 'database');
  const appCrash = crashActions.find(a => a.observation?.receipt?.target === 'application');
  assert(dbCrash, 'expected database crashCheckout evidence');
  assert(appCrash, 'expected application crashCheckout evidence');

  for (const [label, action] of [['database', dbCrash], ['application', appCrash]]) {
    const obs = action.observation;
    assert(obs.outstandingAtFault > 0, `${label} crash missed in-flight window (outstandingAtFault=${obs.outstandingAtFault})`);
    assert.match(obs.receipt.processEvidence, /^KILLED \d+ \d+ \d+$/m, `${label} missing KILLED receipt`);
    assert.match(obs.receipt.processEvidence, /^QUIET$/m, `${label} missing QUIET receipt`);
    assert.deepEqual(obs.verdicts.atomicity, [], `${label} unexpected atomicity differences`);
    assert.deepEqual(obs.verdicts.durability, [], `${label} unexpected durability differences`);
  }
  assert(appCrash.observation.receipt.applicationFreeze?.processes?.length >= 1, 'application crash missing applicationFreeze processes');
  assert(
    appCrash.observation.receipt.applicationFreeze.startedAtMs <= appCrash.observation.receipt.applicationFreeze.completedAtMs,
    'applicationFreeze timestamps out of order',
  );
  assert.equal(appCrash.observation.databaseDrain?.settled, true, 'application crash databaseDrain did not settle');
  console.log(
    `1/5 Pristine PASS: total=${pristine.total}/${pristine.max}, `
    + `db(outstanding=${dbCrash.observation.outstandingAtFault}), `
    + `app(outstanding=${appCrash.observation.outstandingAtFault}, `
    + `frozen=${appCrash.observation.receipt.applicationFreeze.processes.length}, `
    + `drainSettled=${appCrash.observation.databaseDrain.settled})`,
  );

  // 2. Negative control: interrupted commit / partial state (checkout-crash-integrity -> 910a)
  console.log('2/5 Running negative control: interrupted commit / partial state (checkout-crash-integrity)...');
  {
    const mutation = findMutation('checkout-crash-integrity');
    const mutatedDir = join(workDir, 'mut-integrity');
    cpSync(REF_APP_DIR, mutatedDir, { recursive: true });
    applyMutation(mutatedDir, mutation);
    patchContainerFile(pair.appId, join(mutatedDir, mutation.file), mutation.file);
    pair.resetStore();
    await pair.restartApp();
    const report = await runCrashSuite(recipeMeta, crashSuite, wsEndpoint, 'mut-integrity');
    const verdict = classifyMutationResult(pristine, report, mutation);
    assert.equal(verdict.status, 'CAUGHT', `expected checkout-crash-integrity CAUGHT, got ${JSON.stringify(verdict)}`);
    assert.equal(criterionPassed(criterionById(report, '910a')), false);
    console.log(`2/5 Interrupted-commit negative control PASS: 910a failed, classification=${verdict.status}`);
    patchContainerFile(pair.appId, join(REF_APP_DIR, mutation.file), mutation.file);
  }

  // 3. Negative control: lost acknowledged state (checkout-crash-durability -> 910b)
  console.log('3/5 Running negative control: lost acknowledged state (checkout-crash-durability)...');
  {
    const mutation = findMutation('checkout-crash-durability');
    const mutatedDir = join(workDir, 'mut-durability');
    cpSync(REF_APP_DIR, mutatedDir, { recursive: true });
    applyMutation(mutatedDir, mutation);
    patchContainerFile(pair.appId, join(mutatedDir, mutation.file), mutation.file);
    pair.resetStore();
    await pair.restartApp();
    const report = await runCrashSuite(recipeMeta, crashSuite, wsEndpoint, 'mut-durability');
    const verdict = classifyMutationResult(pristine, report, mutation);
    assert.equal(verdict.status, 'CAUGHT', `expected checkout-crash-durability CAUGHT, got ${JSON.stringify(verdict)}`);
    assert.equal(criterionPassed(criterionById(report, '910b')), false);
    console.log(`3/5 Lost-acknowledged-state negative control PASS: 910b failed, classification=${verdict.status}`);
    patchContainerFile(pair.appId, join(REF_APP_DIR, mutation.file), mutation.file);
  }

  // Restore clean reference app & Store for controls 4 and 5.
  pair.resetStore();
  await pair.restartApp();

  // Prepare one real customer cart snapshot in Hirsel Store for direct crashCheckout controls.
  const directAccount = `fb-direct-${suffix}`;
  const prepareSnapshot = async () => {
    const snap = pair.adapter.databaseRead.getCheckoutState({
      lease: pair.lease,
      account: directAccount,
      item: 'Keyboard',
      storage: { kind: 'order-data', cart: true, warehouses: true },
    });
    return {
      ...snap,
      account: directAccount,
      item: 'Keyboard',
      recordedAtMs: evidenceNowMs(),
    };
  };

  // Sign up a fresh customer and add 1 Keyboard to cart through the real HTTP API so prepared state is valid.
  const signupResp = await fetch(`${pair.url}/api/auth/signup`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ username: directAccount, password: process.env.STACKBENCH_TEST_PASSWORD ?? 'test-password' }),
  });
  assert.equal(signupResp.status, 200);
  const { token } = await signupResp.json();
  const beforeSnap = await prepareSnapshot();
  const itemsResp = await fetch(`${pair.url}/api/items`);
  const { items } = await itemsResp.json();
  const keyboard = items.find(i => i.name === 'Keyboard');
  assert(keyboard, 'Keyboard item missing');
  const addResp = await fetch(`${pair.url}/api/cart`, {
    method: 'POST',
    headers: { 'content-type': 'application/json', authorization: `Bearer ${token}` },
    body: JSON.stringify({ itemId: keyboard.id, quantity: 1 }),
  });
  assert.equal(addResp.status, 200);
  const preparedSnap = await prepareSnapshot();

  const makeDirectCapabilities = ({ fastMiss = false, failObserver = false }) => {
    const snapshots = new Map([
      ['before', beforeSnap],
      ['prepared', preparedSnap],
    ]);
    const recorded = new Map();
    const fakePage = {
      url: () => `${pair.url}/`,
      evaluate: async () => ({ currentToken: token }),
      context: () => ({ cookies: async () => [] }),
    };
    const fakeActor = {
      name: 'a',
      page: fakePage,
      context: { cookies: async () => [] },
      writes: [{ url: `${pair.url}/api/cart`, headers: { authorization: `Bearer ${token}` } }],
    };
    let lastCallsValue = null;
    return {
      actors: {
        get: name => (name === 'a' ? fakeActor : undefined),
      },
      'named-actions': {
        spacetime: null,
        lastCalls: {
          get: () => lastCallsValue,
          set: value => { lastCallsValue = value; },
        },
        resolve: () => ({ id: 'checkout', path: '/api/checkout', method: 'POST', args: [] }),
        request: action => ({
          url: `${pair.url}${action.path ?? '/api/checkout'}`,
          method: action.method ?? 'POST',
          body: '{}',
        }),
        now: () => evidenceNowMs(),
        sleep: (ms, signal) => new Promise((resolveSleep, rejectSleep) => {
          const t = setTimeout(resolveSleep, ms);
          signal?.addEventListener('abort', () => { clearTimeout(t); rejectSleep(signal.reason); }, { once: true });
        }),
        fetch: async (url, init) => {
          if (fastMiss) {
            // Completes immediately BEFORE the 20ms offset crash fires -> outstandingAtFault === 0.
            return new Response(JSON.stringify({ error: 'simulated early completion' }), {
              status: 400, headers: { 'content-type': 'application/json' },
            });
          }
          // Hold open past the fault window so outstandingAtFault > 0 while observer failure is tested.
          await new Promise(r => setTimeout(r, 300));
          return fetch(url, init);
        },
      },
      'database-read': {
        checkoutSnapshots: snapshots,
        markCheckoutUnsettled() {},
        getCheckoutState: async () => {
          if (failObserver) throw new Error('simulated Store observer unavailability');
          return prepareSnapshot();
        },
      },
      'process-crash': {
        combinedBoundary: false,
        prepare: target => pair.withLeaseEnv(() => prepareRuntimeCrash(pair.restartSpec, target)),
      },
      'browser-observation': { recorded },
    };
  };

  // 4. Unmeasured control: missed fault window (outstandingAtFault === 0 -> ActionInconclusive)
  console.log('4/5 Running unmeasured control: missed fault window...');
  await pair.withLeaseEnv(async () => {
    await assert.rejects(
      () => crashCheckout({
        input: {
          actor: 'a', before: 'before', prepared: 'prepared',
          quantity: [{ item: 'Keyboard', quantity: 1 }],
          requests: 1, offsetMs: 20, target: 'database',
        },
        capabilities: makeDirectCapabilities({ fastMiss: true }),
        signal: AbortSignal.timeout(60_000),
      }),
      err => {
        assert(err instanceof ActionInconclusive, `expected ActionInconclusive, got ${err?.constructor?.name}: ${err?.message}`);
        const detail = err.details?.finding?.fields?.detail ?? '';
        assert.match(detail, /fault missed the outstanding-request window/);
        assert.equal(err.details?.observation?.outstandingAtFault, 0);
        return true;
      },
    );
  });
  console.log('4/5 Missed-fault-window unmeasured control PASS (ActionInconclusive, outstandingAtFault=0)');

  // 5. Negative controls: failed observer & unauthorized fault boundaries
  console.log('5/5 Running negative controls: failed observer & unauthorized boundaries...');
  // 5a. Failed Store observer after recovery -> ActionHarnessFailure (never a false pass)
  await pair.withLeaseEnv(async () => {
    await assert.rejects(
      () => crashCheckout({
        input: {
          actor: 'a', before: 'before', prepared: 'prepared',
          quantity: [{ item: 'Keyboard', quantity: 1 }],
          requests: 1, offsetMs: 0, target: 'database',
        },
        capabilities: makeDirectCapabilities({ failObserver: true }),
        signal: AbortSignal.timeout(45_000),
      }),
      err => {
        assert(err instanceof ActionHarnessFailure, `expected ActionHarnessFailure, got ${err?.constructor?.name}: ${err?.message}`);
        assert.match(err.message, /stored state unavailable after recovery/);
        return true;
      },
    );
  });

  // 5b. Stale container ID on lease -> rejected by prepareProcessCrash & getHirselCheckoutState
  const staleLease = structuredClone(pair.lease);
  staleLease.resources.container.id = '0'.repeat(64);
  staleLease.resources.network.namespaceContainerId = '0'.repeat(64);
  await assert.rejects(
    () => prepareProcessCrash(staleLease, 'database'),
    /live leased container|attempt namespace anchor|changed after lease creation|no such object/i,
  );
  assert.throws(
    () => pair.adapter.databaseRead.getCheckoutState({
      lease: staleLease,
      account: directAccount,
      item: 'Keyboard',
      storage: { kind: 'order-data', cart: true, warehouses: true },
    }),
    /changed after lease creation/i,
  );

  // 5c. Stopped app server (no UID 10001 listener on declared port) -> prepareProcessCrash rejects
  await pair.stopApp();
  await assert.rejects(
    () => prepareProcessCrash(pair.lease, 'application', pair.port),
    /fault process exited before it was armed|no owned application listener/i,
  );
  console.log('5/5 Failed-observer & unauthorized-boundary negative controls PASS (observer failure, stale lease, missing listener all rejected)');

  console.log('Separate-container fault-boundary crash verification PASSED (all 5 controls verified)');
} finally {
  if (browserServer) await browserServer.close().catch(() => {});
  if (pair) pair.cleanup();
  rmSync(workDir, { recursive: true, force: true });
  if (builtRef) dockerQuiet(['image', 'rm', refTag]);
  if (builtStore) dockerQuiet(['image', 'rm', storeTag]);
  kit.cleanup();
}
