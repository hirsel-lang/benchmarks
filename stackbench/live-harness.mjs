// Shared disposable separate-container Docker harness for live StackBench
// verification (observer/decoy, fault-boundary crash, and qualification).
import { execFile, execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import {
  chmodSync, cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync,
  rmSync, statSync, writeFileSync,
} from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';

import { compiledEntrypoint } from './.upstream/tools/stack-bench/dist/src/package-root.js';
import { createBackendLease, writeBackendLease } from './.upstream/tools/stack-bench/dist/src/runtime/backend-lease.js';
import { controlAppServer } from './.upstream/tools/stack-bench/dist/src/runtime/backend-control.js';
import { STACK_ADAPTER_REGISTRY } from './.upstream/tools/stack-bench/dist/src/stacks/stack-adapters.js';
import { storeOptions } from './.upstream/tools/stack-bench/dist/src/stacks/backends/hirsel-runtime.js';
import { waitFor } from './.upstream/tools/stack-bench/dist/src/stacks/lifecycle-readiness.js';
import { BROWSER_CONTAINER_RESOURCE_LIMITS as browserLimits } from './.upstream/tools/stack-bench/dist/src/composition/product-config.js';
import { dbName, loadTrack } from './.upstream/tools/stack-bench/dist/src/composition/tracks.js';
import { resolveRecipeRelease } from './.upstream/tools/stack-bench/dist/src/composition/recipe-release.js';
import { createBoundRecipeTaskRequest } from './.upstream/tools/stack-bench/dist/src/composition/recipe-selection.js';
import { resolveCalibrationForRelease } from './.upstream/tools/stack-bench/dist/src/composition/calibration-compiler.js';
import { readArtifactPayload } from './.upstream/tools/stack-bench/dist/src/evidence/artifacts.js';
import { mutationFileEdits, resolveMutationFile } from './.upstream/tools/stack-bench/dist/src/evidence/mutation-analysis.js';
import { createNullQualification, nullControlSuites } from './.upstream/tools/stack-bench/dist/commands/null-control.js';

export const STACKBENCH_DIR = import.meta.dirname;
export const UPSTREAM_ROOT = join(STACKBENCH_DIR, '.upstream/tools/stack-bench');
export const { chromium } = createRequire(join(UPSTREAM_ROOT, 'package.json'))('playwright');
export const GRADE_BIN = compiledEntrypoint('grader', 'grade.js');
export const REF_APP_DIR = join(UPSTREAM_ROOT, 'reference-apps/ecommerce/hirsel');
export const BASE_NODE_IMAGE = 'node:22-slim@sha256:f86be15afa9a8277608e141ce2a8aa55d3d9c40845921b8511f4fb7897be2554';
export const PLAYWRIGHT_IMAGE = 'mcr.microsoft.com/playwright:v1.62.1-noble@sha256:c091b21d9fae78c76e85cd4356431e9b018402f172a214fc7d7a5e9a7e29d8ac';

export function docker(args, opts = {}) {
  return execFileSync('docker', args, {
    encoding: 'utf8',
    stdio: 'pipe',
    timeout: opts.timeout ?? 240_000,
    maxBuffer: 32 * 1024 * 1024,
    ...(opts.input !== undefined ? { input: opts.input } : {}),
    ...(opts.env ? { env: opts.env } : {}),
  }).trim();
}

export function dockerQuiet(args) {
  try { docker(args); } catch { /* best-effort teardown */ }
}

export function stageReadableKit(kit) {
  if (!kit) throw new Error('set HIRSEL_KIT to the complete Linux kit');
  const resolved = resolve(kit);
  const needsStage = (statSync(resolved).mode & 0o005) !== 0o005
    || (existsSync(join(resolved, 'hirsel')) && (statSync(join(resolved, 'hirsel')).mode & 0o005) !== 0o005);
  if (!needsStage) return { path: resolved, cleanup() {} };
  const dir = mkdtempSync(join(tmpdir(), 'stackbench-kit-'));
  const staged = join(dir, 'hirsel');
  cpSync(resolved, staged, { recursive: true, verbatimSymlinks: true });
  execFileSync('chmod', ['-R', 'a+rX', dir], { stdio: 'pipe' });
  return {
    path: staged,
    cleanup() { rmSync(dir, { recursive: true, force: true }); },
  };
}

// Serve the pinned Playwright image's browser, so the host needs no Chromium.
export async function launchBrowserServer() {
  const name = `sb-live-browser-server-${randomUUID().slice(0, 8)}`;
  docker(['run', '-d', '--init', '--name', name, '--network', 'host', '--shm-size=1g',
    '--security-opt=no-new-privileges', '-v', `${UPSTREAM_ROOT}:${UPSTREAM_ROOT}:ro`, '-w', UPSTREAM_ROOT,
    PLAYWRIGHT_IMAGE, 'node', '-e',
    "require('playwright').chromium.launchServer({headless:true,host:'127.0.0.1'}).then(s=>console.log(s.wsEndpoint()))"]);
  for (let attempt = 0; attempt < 120; attempt++) {
    const endpoint = docker(['logs', name]).match(/^ws:\/\/\S+$/m)?.[0];
    if (endpoint) return { wsEndpoint: () => endpoint, close: async () => dockerQuiet(['rm', '-f', name]) };
    await new Promise(done => setTimeout(done, 250));
  }
  const log = docker(['logs', name]);
  dockerQuiet(['rm', '-f', name]);
  throw new Error(`browser server did not start: ${log.slice(-500)}`);
}

export async function allocatePort() {
  return new Promise((resolvePort, reject) => {
    const srv = createServer();
    srv.once('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address();
      const port = typeof addr === 'object' && addr ? addr.port : 0;
      srv.close(err => (err ? reject(err) : resolvePort(port)));
    });
  });
}

export function buildStoreImage(kitPath, tag, { release = false, storeDir } = {}) {
  const applianceDir = join(UPSTREAM_ROOT, 'appliance');
  const controller = readFileSync(join(applianceDir, 'Controller.Dockerfile'), 'utf8');
  const copyLine = controller.match(/^COPY --from=hirsel .*$/m)[0];
  const chmodLine = controller.match(/^RUN chmod -R .*\/opt\/hirsel$/m)[0];
  const buildLine = controller.match(/^RUN --network=none \/opt\/hirsel\/hirsel build .*$/m)[0];
  const volumeLine = controller.match(/^RUN mkdir -p \/var\/lib\/hirsel\/data .*$/m)[0];
  docker(
    ['build', '--network=none', '--build-context', `hirsel=${kitPath}`, '-t', tag, '-f', '-',
      storeDir ?? join(applianceDir, 'hirsel-store')],
    {
      input: `FROM ${BASE_NODE_IMAGE} AS build
WORKDIR /src
COPY . .
${copyLine}
${chmodLine}
${buildLine}${release ? ' --release' : ''}

FROM ${BASE_NODE_IMAGE}
COPY --from=build /hirsel-store /usr/local/bin/hirsel-store
${volumeLine}
`,
    },
  );
  return docker(['image', 'inspect', '--format', '{{.Id}}', tag]);
}

export function buildReferenceAppImage(appDir, tag, { installTools = true } = {}) {
  const toolsLayer = installTools
    ? `RUN apt-get update && apt-get install -y --no-install-recommends lsof procps && rm -rf /var/lib/apt/lists/*\n`
    : '';
  docker(
    ['build', '-t', tag, '-f', '-', appDir],
    {
      input: `FROM ${BASE_NODE_IMAGE}
${toolsLayer}RUN groupadd -g 10001 developer && useradd -u 10001 -g 10001 -m -d /home/developer -s /bin/bash developer \\
  && mkdir -p /app/server /app/client /run/application && chown -R 10001:10001 /app /home/developer && chmod 0755 /run/application
WORKDIR /app
COPY --chown=10001:10001 server/package.json server/package-lock.json /app/server/
COPY --chown=10001:10001 client/package.json client/package-lock.json /app/client/
USER 10001:10001
RUN npm --prefix /app/server ci --no-audit --no-fund && npm --prefix /app/client ci --no-audit --no-fund
COPY --chown=10001:10001 . /app
RUN npm --prefix /app/client run build && chmod +x /app/start.sh
USER root
`,
      timeout: 300_000,
    },
  );
  return docker(['image', 'inspect', '--format', '{{.Id}}', tag]);
}

export function buildDecoyAppImage(tag) {
  const ctx = mkdtempSync(join(tmpdir(), 'stackbench-decoy-'));
  try {
    writeFileSync(join(ctx, 'server.mjs'), `import http from 'node:http';
const users = new Map();
let deskLampStock = 100;
const html = \`<!doctype html>
<html><head><title>Decoy Storefront</title></head><body>
  <div id="auth">
    <span data-testid="current-user" data-role="current-user"></span>
    <input data-testid="signup-username" data-role="signup-username" />
    <input data-testid="signup-password" data-role="signup-password" type="password" />
    <button data-testid="signup-submit" data-role="signup-submit">Sign up</button>
    <input data-testid="login-username" data-role="login-username" />
    <input data-testid="login-password" data-role="login-password" type="password" />
    <button data-testid="login-submit" data-role="login-submit">Log in</button>
  </div>
  <div data-testid="item-list" data-role="item-list">
    <div data-testid="item-card" data-role="item-card">
      <span data-testid="item-name" data-role="item-name">Desk Lamp</span>
      <span data-testid="item-stock" data-role="item-stock">\${deskLampStock}</span>
    </div>
  </div>
  <script>
    const setUser = u => { document.querySelector('[data-testid="current-user"]').textContent = u || ''; };
    const saved = localStorage.getItem('decoy_user');
    if (saved) setUser(saved);
    async function refresh() {
      const r = await fetch('/api/items');
      const d = await r.json();
      document.querySelector('[data-testid="item-stock"]').textContent = String(d.items[0].stock);
    }
    document.querySelector('[data-testid="signup-submit"]').addEventListener('click', async () => {
      const username = document.querySelector('[data-testid="signup-username"]').value;
      const password = document.querySelector('[data-testid="signup-password"]').value;
      const r = await fetch('/api/signup', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ username, password }) });
      if (r.ok) { localStorage.setItem('decoy_user', username); setUser(username); }
    });
    document.querySelector('[data-testid="login-submit"]').addEventListener('click', async () => {
      const username = document.querySelector('[data-testid="login-username"]').value;
      const password = document.querySelector('[data-testid="login-password"]').value;
      const r = await fetch('/api/login', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ username, password }) });
      if (r.ok) { localStorage.setItem('decoy_user', username); setUser(username); }
    });
    setInterval(refresh, 1000);
  </script>
</body></html>\`;
const readBody = req => new Promise(resolve => {
  let body = ''; req.on('data', c => body += c); req.on('end', () => resolve(body ? JSON.parse(body) : {}));
});
const server = http.createServer(async (req, res) => {
  if (req.url === '/api/items' && req.method === 'GET') {
    res.writeHead(200, { 'content-type': 'application/json' });
    return res.end(JSON.stringify({ items: [{ id: 'decoy-1', name: 'Desk Lamp', price: 42, stock: deskLampStock }] }));
  }
  if (req.url === '/api/signup' && req.method === 'POST') {
    const { username, password } = await readBody(req);
    users.set(username, password);
    res.writeHead(200, { 'content-type': 'application/json' });
    return res.end(JSON.stringify({ user: { id: 'decoy-' + username, username }, token: 'decoy-token' }));
  }
  if (req.url === '/api/login' && req.method === 'POST') {
    const { username } = await readBody(req);
    res.writeHead(200, { 'content-type': 'application/json' });
    return res.end(JSON.stringify({ user: { id: 'decoy-' + username, username }, token: 'decoy-token' }));
  }
  res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
  res.end(html);
});
server.listen(Number(process.env.PORT || 7700), '0.0.0.0', () => console.log('Decoy server listening'));
`);
    writeFileSync(join(ctx, 'start.sh'), '#!/usr/bin/env bash\nset -e\nexec node /app/server.mjs\n');
    docker(
      ['build', '-t', tag, '-f', '-', ctx],
      {
        input: `FROM ${BASE_NODE_IMAGE}
RUN apt-get update && apt-get install -y --no-install-recommends lsof procps && rm -rf /var/lib/apt/lists/*
RUN groupadd -g 10001 developer && useradd -u 10001 -g 10001 -m -d /home/developer -s /bin/bash developer \\
  && mkdir -p /app /run/application && chown -R 10001:10001 /app /home/developer && chmod 0755 /run/application
COPY server.mjs start.sh /app/
RUN chmod +x /app/start.sh && chown -R 10001:10001 /app
`,
      },
    );
    return {
      imageId: docker(['image', 'inspect', '--format', '{{.Id}}', tag]),
      hostDir: ctx,
    };
  } catch (err) {
    rmSync(ctx, { recursive: true, force: true });
    throw err;
  }
}

export async function startHirselPair({
  storeImage,
  appImage,
  appHostDir,
  port,
  runIndex = 0,
  trackName = 'ecommerce',
  withBrowserContainer = false,
  publish = true,
  lifetimeSeconds = 3600,
  appLimits = { cpuCount: 2, memoryBytes: 2 * 1024 ** 3, pids: 256 },
  appRunArgs = [],
}) {
  const adapter = STACK_ADAPTER_REGISTRY.get('hirsel');
  const limitArgs = [`--cpus=${appLimits.cpuCount}`, `--memory=${appLimits.memoryBytes}`,
    `--memory-swap=${appLimits.memoryBytes}`, `--pids-limit=${appLimits.pids}`];
  const track = loadTrack(trackName);
  const database = dbName(track, runIndex);
  const resolvedPort = port ?? await allocatePort();
  const suffix = randomUUID().slice(0, 8);
  const dbNameContainer = `sb-live-db-${suffix}`;
  const appNameContainer = `sb-live-app-${suffix}`;
  const browserNameContainer = `sb-live-browser-${suffix}`;
  const leaseDir = mkdtempSync(join(tmpdir(), 'stackbench-lease-'));
  const leasePath = join(leaseDir, 'lease.json');

  const storeImageId = docker(['image', 'inspect', '--format', '{{.Id}}', storeImage]);
  const appImageId = docker(['image', 'inspect', '--format', '{{.Id}}', appImage]);
  const bridgeId = docker(['network', 'inspect', '--format', '{{.Id}}', 'bridge']);

  const lease = createBackendLease({
    runId: `live-${trackName}-hirsel-${suffix}`,
    backend: 'hirsel',
    track: trackName,
    runIndex,
    database,
  });

  let dbId = null;
  let appId = null;
  let browserId = null;

  const cleanup = () => {
    if (browserId) { dockerQuiet(['rm', '-f', browserId]); browserId = null; }
    if (appId) { dockerQuiet(['rm', '-f', appId]); appId = null; }
    if (dbId) { dockerQuiet(['rm', '-fv', dbId]); dbId = null; }
    rmSync(leaseDir, { recursive: true, force: true });
  };

  try {
    dbId = docker([
      'run', '-d', '--init', '--cap-drop=ALL', '--security-opt=no-new-privileges',
      '--cpus=2', '--memory=2g', '--memory-swap=2g', '--pids-limit=128',
      '--name', dbNameContainer, '--network', 'bridge',
      ...(publish ? ['--publish', `127.0.0.1:${resolvedPort}:${resolvedPort}`] : []),
      ...storeOptions(lease),
      storeImage, 'sleep', String(lifetimeSeconds),
    ]);
    const dbStartedAt = docker(['inspect', '--format', '{{.State.StartedAt}}', dbId]);

    appId = docker([
      'run', '-d', '--init',
      ...limitArgs, ...appRunArgs,
      '--name', appNameContainer, '--network', `container:${dbId}`,
      appImage, 'sleep', String(lifetimeSeconds),
    ]);

    if (withBrowserContainer) {
      chmodSync(compiledEntrypoint('container', 'browser-pipe.js'), 0o755);
      const browserImageId = docker(['image', 'inspect', '--format', '{{.Id}}', PLAYWRIGHT_IMAGE]);
      browserId = docker([
        'run', '-d', '--init', '--cap-drop=ALL', '--security-opt=no-new-privileges',
        '--shm-size=1g', `--cpus=${browserLimits.cpuCount}`, `--memory=${browserLimits.memoryBytes}`,
        `--memory-swap=${browserLimits.memoryBytes}`, `--pids-limit=${browserLimits.pids}`,
        '--name', browserNameContainer, '--network', `container:${dbId}`,
        '-v', `${UPSTREAM_ROOT}:${UPSTREAM_ROOT}:ro`,
        PLAYWRIGHT_IMAGE, 'sleep', String(lifetimeSeconds),
      ]);
      lease.resources.browserContainer = {
        name: browserNameContainer,
        id: browserId,
        image: browserImageId,
        owned: true,
        networkMode: `container:${dbId}`,
      };
    }

    lease.state = 'active';
    lease.resources.container = { name: dbNameContainer, id: dbId, image: storeImageId, owned: true };
    lease.resources.buildContainer = {
      name: appNameContainer,
      id: appId,
      image: appImageId,
      owned: true,
      networkMode: `container:${dbId}`,
      resourceLimits: {
        cpuCount: appLimits.cpuCount,
        memoryBytes: appLimits.memoryBytes,
        memorySwapBytes: appLimits.memoryBytes,
        pids: appLimits.pids,
      },
    };
    lease.resources.network = {
      name: 'bridge',
      id: bridgeId,
      namespaceContainerId: dbId,
      namespaceStartedAt: dbStartedAt,
      hostAddresses: [],
      services: [],
      firewallSha256: '0'.repeat(64),
      firewallInstalledAt: new Date().toISOString(),
    };
    writeBackendLease(leasePath, lease);

    adapter.runtime.recoverDatabase({ leasePath, lease, signal: AbortSignal.timeout(30_000) });
    await waitFor(() => adapter.runtime.databaseReady(lease), 15_000, 'Hirsel Store readiness');

    const restartSpec = {
      backend: 'hirsel',
      app: appHostDir,
      port: resolvedPort,
      probe: track.restartProbe,
    };

    const env = {
      ...process.env,
      STACK_BENCH_LEASE: leasePath,
      STACK_BENCH_LEASE_TOKEN: lease.ownershipToken,
      ...(withBrowserContainer ? { PLAYWRIGHT_BROWSERS_PATH: '/ms-playwright' } : {}),
    };

    const withLeaseEnv = async fn => {
      const prevLease = process.env.STACK_BENCH_LEASE;
      const prevToken = process.env.STACK_BENCH_LEASE_TOKEN;
      process.env.STACK_BENCH_LEASE = leasePath;
      process.env.STACK_BENCH_LEASE_TOKEN = lease.ownershipToken;
      try { return await fn(); } finally {
        if (prevLease === undefined) delete process.env.STACK_BENCH_LEASE;
        else process.env.STACK_BENCH_LEASE = prevLease;
        if (prevToken === undefined) delete process.env.STACK_BENCH_LEASE_TOKEN;
        else process.env.STACK_BENCH_LEASE_TOKEN = prevToken;
      }
    };

    const startApp = async () => withLeaseEnv(() => controlAppServer(restartSpec, 'start'));
    const stopApp = async () => withLeaseEnv(() => controlAppServer(restartSpec, 'stop'));
    const restartApp = async () => withLeaseEnv(() => controlAppServer(restartSpec, 'restart'));
    const resetStore = () => adapter.database.prepare({
      lease,
      name: database,
      expectedName: database,
      wipe: true,
    });

    const swapAppContainer = async (newImage, newHostDir) => {
      await stopApp().catch(() => {});
      if (appId) { dockerQuiet(['rm', '-f', appId]); appId = null; }
      const newImageId = docker(['image', 'inspect', '--format', '{{.Id}}', newImage]);
      const newName = `sb-live-app-${randomUUID().slice(0, 8)}`;
      appId = docker([
        'run', '-d', '--init',
        ...limitArgs, ...appRunArgs,
        '--name', newName, '--network', `container:${dbId}`,
        newImage, 'sleep', String(lifetimeSeconds),
      ]);
      lease.resources.buildContainer = {
        ...lease.resources.buildContainer,
        name: newName,
        id: appId,
        image: newImageId,
      };
      if (newHostDir) restartSpec.app = newHostDir;
      writeBackendLease(leasePath, lease);
      await startApp();
    };

    return {
      adapter,
      track,
      lease,
      leasePath,
      port: resolvedPort,
      url: `http://127.0.0.1:${resolvedPort}`,
      restartSpec,
      dbId,
      get appId() { return appId; },
      env,
      withLeaseEnv,
      startApp,
      stopApp,
      restartApp,
      resetStore,
      swapAppContainer,
      cleanup,
    };
  } catch (err) {
    cleanup();
    throw err;
  }
}

export function resolveEcommerceL3Recipe() {
  const track = loadTrack('ecommerce');
  const resolved = resolveRecipeRelease(track, 3, 'ecommerce.progression-catalog');
  if (!resolved) throw new Error('ecommerce L3 ecommerce.progression-catalog recipe not found');
  const recipeTask = createBoundRecipeTaskRequest(resolved, { taskMode: 'fresh' }).request;
  const calibration = resolveCalibrationForRelease(resolved.release, {
    trackRoot: track.dir,
    stackBenchRoot: UPSTREAM_ROOT,
    alias: 'L3',
  });
  if (!calibration) throw new Error('ecommerce L3 calibration not found');
  const qualification = createNullQualification(resolved, calibration, []);
  const suites = nullControlSuites(track, 3, qualification.binding);
  return { track, resolved, recipeTask, calibration, qualification, suites };
}

export function runGrade({
  url,
  spec,
  level = 3,
  backend = 'hirsel',
  track = 'ecommerce',
  appDir,
  outPath,
  browserWsEndpoint,
  restartSpec,
  recipeArgs = [],
  nullControl = false,
  env = process.env,
  timeoutMs = 900_000,
}) {
  const argv = [
    GRADE_BIN,
    '--url', url,
    '--level', String(level),
    '--spec', spec,
    '--backend', backend,
    '--track', track,
    '--app', appDir,
    '--out', outPath,
    ...(browserWsEndpoint ? ['--browser-ws-endpoint', browserWsEndpoint] : []),
    ...(restartSpec ? ['--restart-spec', JSON.stringify(restartSpec)] : []),
    ...(nullControl ? ['--null-control'] : []),
    ...recipeArgs,
  ];
  return new Promise((resolveRun, reject) => {
    execFile(process.execPath, argv, {
      encoding: 'utf8',
      maxBuffer: 32 * 1024 * 1024,
      timeout: timeoutMs,
      env,
    }, (error, stdout, stderr) => {
      if (error) {
        const err = new Error(`grader failed for ${spec}: ${error.message}\n${stdout.slice(-1500)}\n${stderr.slice(-1500)}`);
        err.stdout = stdout;
        err.stderr = stderr;
        reject(err);
        return;
      }
      resolveRun({
        stdout,
        stderr,
        report: readArtifactPayload(outPath, { expectedKind: 'grade' }),
      });
    });
  });
}

// Upstream grades an inconclusive suite again. A failed check is a result and never retried.
export async function gradeUntilConclusive(pair, options, tries = 3) {
  for (let attempt = 1; ; attempt++) {
    pair.resetStore();
    await pair.restartApp();
    const graded = await runGrade({ url: pair.url, restartSpec: pair.restartSpec, env: pair.env, ...options });
    const open = graded.report.features.flatMap(f => f.criteria)
      .filter(c => ['inconclusive', 'harness_failure'].includes(c.evidence?.status));
    if (!open.length || attempt === tries) return graded;
    console.log(`  grading ${options.outPath.split('/').at(-1)} again: ${open.map(c => `${c.id} ${c.evidence.summary}`).join('; ')}`);
  }
}

export function recipeCliArgs(recipeMeta, suite) {
  return [
    '--recipe', recipeMeta.qualification.binding.release.id,
    '--expected-recipe-sha256', recipeMeta.qualification.binding.release.contentSha256,
    '--recipe-task-json', JSON.stringify(recipeMeta.recipeTask),
    '--selection-sha256', recipeMeta.qualification.selectionSha256,
    ...suite.checks.flatMap(check => ['--selected-check', check.stableKey]),
  ];
}

export function applyMutation(appDir, mutation) {
  const touched = [];
  for (const edit of mutationFileEdits(mutation)) {
    const targetPath = resolveMutationFile(appDir, edit.file);
    const before = readFileSync(targetPath, 'utf8');
    const parts = before.split(edit.find);
    if (parts.length !== 2) {
      throw new Error(`mutation ${mutation.id}: expected 1 match for anchor in ${edit.file}, found ${parts.length - 1}`);
    }
    writeFileSync(targetPath, parts[0] + edit.replace + parts[1]);
    if (!touched.includes(edit.file)) touched.push(edit.file);
  }
  return touched;
}
