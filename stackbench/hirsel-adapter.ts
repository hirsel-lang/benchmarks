import { HIRSEL_RUNTIME, activateHirsel, deployHirselReference, hirselConnectionUrl,
  hirselSetupMetadata } from './hirsel-runtime.js';
import type { GradingCapabilityId } from '../../actions/action-contract.js';
import type { BackendLease } from '../../runtime/backend-lease.js';
import type { TextCommandExecutor } from '../../runtime/command-executor.js';
import { createHttpGradingContext, httpNamedActionRequest } from '../stack-grading-operations.js';
import { captureHostedDiagnostics } from '../hosted-lifecycle.js';
import { standardBuildContainerPlan } from '../stack-agent-operations.js';
import { standardOrchestratorConfig } from '../stack-orchestrator-operations.js';
import { HOSTED_REFERENCE_LAYOUT } from '../stack-reference-operations.js';
import { stopHostedHost } from '../stack-teardown-operations.js';
import { stackLeaseOperations } from '../stack-lease-capabilities.js';
import { getHirselCheckoutState, getHirselStock, prepareHirselDatabase, proveHirselUse, resetHirsel,
  setHirselStock } from './hirsel-operations.js';
import { requireLeasedDatabase } from '../backend-reset-guard.js';
import { controlHostedFor, defineStackAdapter } from '../stack-adapter-common.js';

const HIRSEL_GRADING_CAPABILITIES = [
  'actors',
  'application-lifecycle',
  'backend-lifecycle',
  'browser-interaction',
  'browser-observation',
  'clock',
  'concurrency',
  'database-write',
  'database-read',
  'named-actions',
  'process-crash',
  'response-loss',
  'transport-observation',
] as const satisfies readonly GradingCapabilityId[];

const hirselAdapter = defineStackAdapter('hirsel', {
  activate: activateHirsel,
  control: input => controlHostedFor('hirsel', hirselConnectionUrl, input),
}, {
  lease: stackLeaseOperations('hirsel'),
  reset: { run: ({ lease, exec }: { lease: BackendLease; exec?: TextCommandExecutor }) =>
    resetHirsel({ lease: requireLeasedDatabase(lease), exec }), requiresReseed: true },
  databaseWrite: { setStock: setHirselStock },
  databaseRead: { getStock: getHirselStock, getCheckoutState: getHirselCheckoutState },
  diagnostics: { capture: captureHostedDiagnostics },
  database: { prepare: prepareHirselDatabase, proveUse: ({ lease, marker, exec }: { lease: BackendLease; marker: unknown;
    exec?: TextCommandExecutor }) => proveHirselUse({ lease: requireLeasedDatabase(lease), marker, exec }) },
  grading: { context: createHttpGradingContext,
    transport: 'http', capabilities: HIRSEL_GRADING_CAPABILITIES, databaseLease: requireLeasedDatabase },
  namedAction: { request: httpNamedActionRequest },
  teardown: { host: stopHostedHost },
  runPolicy: { resetEnabled: true, retainHostSupported: false,
    supervisorEnvironment: (_input: { spacetimePort: number | null }) => ({}) },
  agent: {
    connectionUrl: hirselConnectionUrl,
    minimalGuidanceSupported: true,
    defaultSkills: [],
    linuxCliRequired: false,
    setupMetadata: hirselSetupMetadata,
    serverDirectory: 'server',
    findDatabaseUrls: ({ text }: { text: string }) =>
      text.match(/http:\/\/appuser:[^\s'"`]+/g) ?? [],
  },
  buildContainer: { plan: standardBuildContainerPlan },
  orchestrator: { config: standardOrchestratorConfig, serverUriVariable: null },
  reference: { layout: HOSTED_REFERENCE_LAYOUT, deploy: deployHirselReference },
  runtime: HIRSEL_RUNTIME,
}, { version: '1.0.0' });

export { hirselAdapter };
