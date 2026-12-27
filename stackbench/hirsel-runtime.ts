import { execFileSync } from 'node:child_process';
import type { BackendLease } from '../../runtime/backend-lease.js';
import { readBackendLease, updateBackendLease, leaseFromEnv } from '../../runtime/backend-lease.js';
import { attemptControllerImage, attemptDocker, createAttemptBrowser, createAttemptContainer,
  createAttemptNetwork, dockerHostServiceAddress, installAttemptFirewall } from '../../runtime/docker-network.js';
import { CODING_CONTAINER_APP_ROOT } from '../../runtime/coding-container-policy.js';
import { sleepSync } from '../../runtime/platform.js';
import { assertLeasedContainer, requireLeasedDatabase } from '../backend-reset-guard.js';
import { attemptDatabaseIdentity, attemptDatabaseUrl } from '../hosted-database-identity.js';
import type { StackDatabaseRuntime } from '../process-crash.js';
import type { StackLifecycle } from '../stack-adapter-contract.js';
import type { postgresSetupMetadata, postgresConnectionUrl } from '../stack-agent-operations.js';
import type { HostedReferenceMetadata, ReferenceDeployInput } from '../stack-reference-operations.js';
import { resetHirsel } from './hirsel-operations.js';

export const hirselConnectionUrl: typeof postgresConnectionUrl = ({ dbPort, database, hostUrl }) =>
  hostUrl(`http://appuser:local-app-password@localhost:${dbPort}/${database}`);

export const hirselSetupMetadata: typeof postgresSetupMetadata = ({ helpers, env = process.env }) => ({
  spacetime: null, spacetimeBindings: null,
  database: helpers.containerImage(leaseFromEnv(env, { backend: 'hirsel', active: true }).lease.resources.container!.id),
});

export function storeOptions(lease: BackendLease) {
  const name = lease.resources.database;
  if (!name || !/^[a-zA-Z0-9_]+$/.test(name)) throw new Error('invalid Store database name');
  const { user, password } = attemptDatabaseIdentity(lease.ownershipToken);
  const auth = Buffer.from(user + ':' + password).toString('base64');
  return ['--mount', 'type=volume,destination=/var/lib/hirsel/data',
    '-e', 'STORE_PATH=/' + name, '-e', 'STORE_AUTH=Basic ' + auth];
}

function start(lease: BackendLease) {
  const container = lease.resources.container;
  if (lease.backend !== 'hirsel' || !container?.owned) throw new Error('Store requires an owned backend');
  const id = assertLeasedContainer(container, execFileSync, 5000, 'start Store');
  attemptDocker(['exec', '-d', '-u', '10001:10001', '-w', '/var/lib/hirsel', id,
    'sh', '-c', 'exec /usr/local/bin/hirsel-store >/tmp/hirsel-store.log 2>&1']);
}

// One snapshot crosses the single writer's queue. Close this probe's own TCP
// socket before reading the post-snapshot count so it never counts itself,
// while still reporting any other live connections from a crashed application.
const probe = `
const fs=require('node:fs'),http=require('node:http');
const sockets=()=>fs.readFileSync('/proc/net/tcp','utf8').trim().split('\\n').slice(1)
  .map(line=>line.trim().split(/\\s+/)).filter(row=>row[1].endsWith(':198A') &&
    ['01','03','08'].includes(row[3])).length;
const before=sockets();
const req=http.get({host:'127.0.0.1',port:6538,path:process.env.STORE_PATH,agent:false,
  headers:{authorization:process.env.STORE_AUTH,connection:'close'}},res=>{
  let body='';res.setEncoding('utf8');res.on('data',c=>body+=c);
  res.on('end',()=>{
    try{if(res.statusCode!==200||!JSON.parse(body).tables)process.exit(1);}catch{process.exit(1);}
    const done=()=>console.log(Math.max(before,sockets()));
    if(req.socket&&!req.socket.destroyed){req.socket.once('close',done);req.socket.destroy();}
    else done();
  });
});
req.on('error',()=>process.exit(1));`;

function ready(lease: BackendLease) {
  try {
    attemptDocker(['exec', lease.resources.container!.id, 'node', '-e', probe]);
    return true;
  } catch { return false; }
}

export const HIRSEL_RUNTIME: StackDatabaseRuntime = {
  combinedBoundary: false, databaseUser: '10001', processRecord: null,
  recoverDatabase: ({ lease }) => start(lease),
  async databaseReady(lease) { return ready(lease); },
  drainCommand: () => ['node', '-e', probe],
};

export async function deployHirselReference(input: ReferenceDeployInput): Promise<void> {
  const { args, track, container, ports, buildNetworkMode, helpers } = input;
  const metadata = input.metadata as HostedReferenceMetadata;
  const lease = requireLeasedDatabase(input.lease);
  helpers.phase('preparing database');
  const expected = helpers.dbName(track, args.runIndex);
  if (lease.resources.database !== expected) throw new Error(`lease database is not ${expected}`);
  const service = lease.resources.container;
  if (!service) throw new Error('lease has no database container');
  const actual = helpers.runSync('inspecting leased database container', 'docker',
    ['inspect', '--format', '{{.Id}}', service.name],
    { encoding: 'utf8', stdio: 'pipe' }).trim();
  if (actual !== service.id) throw new Error(`${service.name} no longer matches its lease`);
  resetHirsel({ lease, exec: (command, execArgs, options) =>
    helpers.runSync('resetting Hirsel reference database', command, execArgs, { ...options }) });
  const databaseUrl = lease.resources.network
    ? attemptDatabaseUrl({ backend: 'hirsel', database: lease.resources.database, ownershipToken: lease.ownershipToken ?? '' })
    : `http://appuser:local-app-password@${dockerHostServiceAddress(buildNetworkMode)}:${ports.dbPort}/${lease.resources.database}`;
  const applicationEnv = {
    DATABASE_URL: databaseUrl,
    PORT: String(ports.vite),
    JWT_SECRET: process.env.JWT_SECRET ?? '',
  };
  for (const directory of metadata.installDirectories) {
    helpers.phase(`installing ${directory}`);
    helpers.docker(container, `${CODING_CONTAINER_APP_ROOT}/${directory}`,
      'npm', ['ci', '--no-audit', '--no-fund']);
  }
  helpers.phase('building reference client');
  helpers.docker(container, `${CODING_CONTAINER_APP_ROOT}/${metadata.client.directory}`,
    'npm', ['run', 'build']);
  helpers.phase('starting reference application');
  helpers.startDetached(container, CODING_CONTAINER_APP_ROOT,
    'reference-application', applicationEnv, { script: 'start' });
  await helpers.waitFor(`http://127.0.0.1:${ports.vite}${track.restartProbe}`, 180_000,
    `${args.backend} API`, () => helpers.containerLogs(container, 'reference-application'));
  helpers.phase('reference API ready');
  await helpers.waitFor(`http://127.0.0.1:${ports.vite}`, 180_000,
    `${args.backend} application`, () => helpers.containerLogs(container, 'reference-application'));
  helpers.phase('reference application ready');
}

export const activateHirsel: StackLifecycle['activate'] = ({ leasePath, lease, ports }) => {
  if (process.env.STACK_BENCH_APPLIANCE !== '1') throw new Error('Store requires the Docker appliance');
  let current = createAttemptNetwork(leasePath, lease);
  const publish = [ports.vite, ports.express].filter((port): port is number => port !== null)
    .flatMap(port => ['--publish', `127.0.0.1:${port}:${port}`]);
  createAttemptContainer(leasePath, current, 'backend', attemptControllerImage(),
    current.resources.network!.id, [...publish, ...storeOptions(lease)]);
  const owned = { token: lease.ownershipToken };
  current = installAttemptFirewall(leasePath, readBackendLease(leasePath, owned));
  start(current);
  const deadline = Date.now() + 60_000;
  while (!ready(current)) {
    if (Date.now() >= deadline) throw new Error('owned Store did not become ready');
    sleepSync(250);
  }
  createAttemptBrowser(leasePath, current);
  updateBackendLease(leasePath, owned, next => { next.state = 'active'; return next; });
};
