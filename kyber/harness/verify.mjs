import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { gunzipSync, gzipSync } from 'node:zlib';
import { resolve } from 'node:path';
import { pin, trials } from './plan.mjs';
import { percentiles, summarize } from './stats.mjs';
import { trace } from './trace.mjs';

export const root = resolve(import.meta.dirname, '../..');
export const digest = data => createHash('sha256').update(data).digest('hex');
export const identity = {
  schema:'hirsel-kyber/results/1', suite:'kyber', upstream_repo:'https://github.com/reylosql/kyber', upstream_commit:pin,
};
export const clock = {
  source:'node:perf_hooks.performance.now',shared_monotonic:true,separate_writer_reader_clients:true,
};
export const durability = {
  storage_backend:'store.Directory',
  ack_contract:'runner.transact_recovered awaits store.durable (O_DSYNC journal commit) before releasing reply and subscription diff',
  fsync_equivalent:'on', synchronous_commit_equivalent:'on',
};
const backpressure = {
  max_pending_default:64,max_pending_saturation:256,
  drop_policy:'coalesce_intermediate_verify_final_exact_skip_overdue_slots_counted_in_offered',
};
const invariants = ['upstream_commit_pinned','evidence_tier_valid','clock_monotonic','final_write_delivered',
  'zero_extra_snapshots','zero_spurious_unwatched_notifications','all_table_cells_match_raw_archives',
  'fresh_storage_per_trial','same_host_pair','full_snapshot_replay'];
const positive = n => Number.isSafeInteger(n) && n > 0;
const text = s => typeof s === 'string' && s.trim().length > 0;
export function checkHost(h) {
  assert(text(h.hostname) && text(h.cpu_model) && text(h.kernel) && positive(h.cpus) && positive(h.memory_bytes),
    'incomplete host metadata');
}
const shortName = host=>host.hostname.toLowerCase().split('.')[0];
export function checkPair(c,client,server) {
  checkHost(client);
  checkHost(server);
  if (c.evidence_tier === 'local_functional') {
    assert.deepEqual(client,server,'cross-machine local evidence');
  } else {
    const [driver,box] = [client,server].map(shortName);
    assert(driver!==box && ![driver,box].includes('turbo2-sam'),'public run requires separate dedicated hosts');
    if (c.evidence_tier==='self_hosted_paired') {
      for (const host of [client,server]) {
        assert(['bazelbox-02','bazelbox-04'].includes(shortName(host)),'unapproved paired host');
        assert.match(host.machine_sha256,/^[a-f0-9]{64}$/,'missing machine identity');
      }
      assert.notEqual(client.machine_sha256,server.machine_sha256,'same physical host');
    }
  }
}
function checkMeta(meta) {
  const {harness:h, subject:s, environment:e, config:c} = meta;
  for (const [k,v] of Object.entries(identity)) assert.equal(meta[k],v,'wrong '+k);
  assert.equal(meta.evidence_tier, c.evidence_tier);
  assert.match(meta.run_id,/^[0-9a-f-]{36}$/);
  assert.equal(new Date(meta.measured_at).toISOString(),meta.measured_at);
  assert(text(h.repo) && typeof h.dirty === 'boolean');
  if (c.evidence_tier !== 'local_functional') assert.equal(h.dirty,false,'dirty public harness');
  assert.match(h.commit,/^[a-f0-9]{40}$/);
  assert.equal(s.name,'hirsel');
  assert.match(s.hirsel_commit,/^[a-f0-9]{40}$/);
  assert.match(s.hirsel_bin_sha256,/^[a-f0-9]{64}$/);
  assert.equal(s.release.source_commit,s.hirsel_commit,'mismatched release commit');
  assert(text(s.release.tag) && text(s.version) && text(s.node_version));
  assert.equal(s.sdk_runtime,'hirsel-ts-sdk');
  checkPair(c,e.client_host,e.server_host);
  assert.equal(e.topology,c.topology);
  assert.equal(e.network.tcp_rtt_ms,undefined,'RTT summary belongs only in the verified report');
  assert.deepEqual(e.clock,clock);
  assert.deepEqual(e.durability,durability);
  assert.deepEqual(e.backpressure,backpressure);
  assert.equal(e.network.transport,c.transport);
  assert.equal(e.network.tls,c.transport === 'wss');
}
export function environment(c,client,server) {
  checkPair(c,client,server);
  return {topology:c.topology,client_host:client,server_host:server,clock,durability,backpressure,
    network:{transport:c.transport,tls:c.transport === 'wss'}};
}

export function pack(header, events) {
  return gzipSync([header,...events].map(e=>JSON.stringify(e)+'\n').join(''));
}
export function archive(meta,t,index,data) {
  return {workload:t.workload,path:'kyber/results/raw/'+meta.run_id+'/'+index+'-'+t.workload+'.jsonl.gz',
    sha256:digest(data),bytes:data.length};
}
export function checkProvision({trial,storage_id,provision:p}) {
  assert(p && p.store,'missing paired storage proof');
  const s = p.store;
  assert.equal(s.directory,storage_id);
  assert.equal(storage_id.split('/')[0],trial.place);
  assert.match(storage_id,/^(leaderboard|rooms)\/store-[a-zA-Z0-9]{6}$/);
  assert.match(p.nonce,/^[a-f0-9-]{36}$/);
  assert.match(p.place_sha256,/^[a-f0-9]{64}$/);
  assert(Number.isFinite(p.load1) && p.load1>=0,'server load1 missing');
  assert(Number.isFinite(p.client_load1) && p.client_load1>=0,'client load1 missing');
  assert.match(s.device,/^\d+$/);
  assert.match(s.inode,/^[1-9]\d*$/);
  assert.equal(s.empty_before_install,true);
  assert.equal(s.manifest,'MANIFEST.a');
  assert.match(s.journal,/^j-\d+$/);
  assert.equal(s.o_dsync,true,'missing O_DSYNC proof');
}

export function replay(meta, archives, read = path=>readFileSync(resolve(root,path))) {
  checkMeta(meta);
  const plan = Array.from(trials(meta.config)), generations = new Set(), rtts = [];
  const nonces = new Set(), images = new Map();
  assert.equal(archives.length,plan.length,'incomplete raw archives');
  const runs = plan.map((t,i) => {
    const ref = archives[i];
    assert.equal(ref.path,archive(meta,t,i,Buffer.alloc(0)).path,'wrong raw path');
    const data = read(ref.path);
    assert.deepEqual(ref,archive(meta,t,i,data),'archive digest or size mismatch');
    const lines = gunzipSync(data).toString('utf8').split('\n');
    assert.equal(lines.pop(),'','truncated JSONL');
    const header = JSON.parse(lines.shift());
    assert.deepEqual(header.meta,meta,'cross-machine, commit or run mismatch in raw header');
    assert.deepEqual(header.trial,t,'wrong trial, round or rotation');
    assert.equal(header.fresh_storage,true);
    assert(text(header.storage_id) && !generations.has(header.storage_id),'missing or reused storage');
    generations.add(header.storage_id);
    if (meta.evidence_tier==='self_hosted_paired') {
      checkProvision(header);
      const {nonce,place_sha256} = header.provision;
      assert(!nonces.has(nonce),'reused provisioning nonce');
      nonces.add(nonce);
      if (images.has(t.place)) assert.equal(images.get(t.place),place_sha256,'Place binary changed');
      images.set(t.place,place_sha256);
    }
    assert(Array.isArray(header.rtt_ms) && header.rtt_ms.length === 50 &&
      header.rtt_ms.every(n=>Number.isFinite(n) && n>0),'invalid RTT probe');
    rtts.push(...header.rtt_ms);
    const state = trace(t,meta.config);
    let result;
    for (const line of lines) result = state.apply(JSON.parse(line));
    assert(result,'missing final convergence');
    return {t,...result};
  });
  const {workloads,cells} = summarize(meta.config,runs);
  const tcp_rtt_ms = {samples:rtts.length,...percentiles(rtts)};
  return {workloads,cells,tcp_rtt_ms};
}

export function certify(meta, raw_archives, read, verified_at = new Date().toISOString()) {
  const {workloads,cells,tcp_rtt_ms} = replay(meta,raw_archives,read);
  assert.equal(new Date(verified_at).toISOString(),verified_at);
  assert(verified_at >= meta.measured_at,'verification predates measurement');
  const env = structuredClone(meta.environment);
  env.network.tcp_rtt_ms = tcp_rtt_ms;
  return {...meta,environment:env,raw_archives,workloads,output_verified:true,validation_passed:true,
    public_reportable:meta.evidence_tier!=='local_functional',refusal_reason:null,
    verification:{verifier:'kyber/harness/verify.mjs',cells_checked:cells,invariants_checked:invariants,verified_at}};
}
export function verify(doc,read) {
  assert(doc.output_verified === true && doc.validation_passed === true && doc.refusal_reason === null,
    'unchecked or refused input');
  assert.equal(doc.public_reportable,doc.evidence_tier!=='local_functional','invalid public_reportable');
  const {workloads,raw_archives,verification,output_verified,validation_passed,public_reportable,refusal_reason,...meta} = doc;
  meta.environment = structuredClone(meta.environment);
  delete meta.environment.network.tcp_rtt_ms;
  assert(text(verification.verified_at),'missing verification time');
  const actual = certify(meta,raw_archives,read,verification.verified_at);
  assert.deepEqual(workloads,actual.workloads,'summary does not match replayed samples');
  assert.deepEqual(doc,actual,'verification or network metadata mismatch');
  return actual.verification;
}
export function refusal(error) {
  return {public_reportable:false,output_verified:false,validation_passed:false,
    refusal_reason:String(error.message || error).slice(0,1000)};
}
if (import.meta.main) {
  try {
    const file = process.argv[2] ?? resolve(root,'kyber/results.json');
    const verification = verify(JSON.parse(readFileSync(file,'utf8')));
    console.log(JSON.stringify({output_verified:true,validation_passed:true,refusal_reason:null,verification}));
  } catch (error) {
    console.error(JSON.stringify(refusal(error)));
    process.exitCode = 1;
  }
}
