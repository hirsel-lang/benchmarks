import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { appendFileSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { checkReport, pairedDriver, preflight } from './paired.mjs';
import * as os from 'node:os';
import { configs, trials } from './plan.mjs';
import { archive, certify, digest, environment, identity, pack, refusal, root } from './verify.mjs';
import { measure } from './measure.mjs';
import { probe } from './stats.mjs';
import { hirsel, useKit, localTarget, prepare, remoteTarget, tokenFor } from './targets.mjs';

process.chdir(join(root,'kyber'));
const git = (...args) => execFileSync('git',args,{encoding:'utf8'}).trim();
const dirty = () => Boolean(git('status','--porcelain','--untracked-files=all','--','.'));
const read = file=>JSON.parse(readFileSync(file,'utf8'));
const run_id = randomUUID();
const raw = 'results/raw/'+run_id;
const raw_archives = [];
let meta = {...identity,run_id,measured_at:new Date().toISOString()};
let started = false;
function save(doc) {
  started = true;
  const temp = 'results.json.'+run_id+'.tmp';
  writeFileSync(temp,JSON.stringify(doc,null,2)+'\n');
  renameSync(temp,'results.json');
}

async function run() {
  const string = {type:'string'}, boolean = {type:'boolean'};
  const {values:options} = parseArgs({options:{config:string,serial:boolean,
    client:string,'client-ssh':string,server:string,'server-ssh':string,
    kit:string,bin:string,'store-root':string,'dry-run':boolean}});
  const file = options.config;
  assert(file,'missing --config');
  const c = read(file);
  assert.equal(resolve(file),resolve('config/'+configs[c.evidence_tier]+'.json'),'tier/config mismatch');
  const managed = c.evidence_tier==='self_hosted_paired';
  assert(managed || Object.keys(options).every(k=>['config','serial'].includes(k)),'paired options require self-hosted-paired');
  if (managed) {
    assert(!(options.kit && options.bin),'choose --kit or --bin');
    useKit(options.kit ? join(options.kit,'hirsel') : options.bin || hirsel);
  }
  if (options.serial) c.include_serial = true;
  const local = c.evidence_tier === 'local_functional', plan = [...trials(c)];
  const client = {hostname:os.hostname(), cpu_model:os.cpus()[0].model, cpus:os.cpus().length,
    memory_bytes:os.totalmem(),kernel:os.type()+' '+os.release()+' '+os.arch()};
  const harness = {repo:'hirsel-benchmarks',commit:git('rev-parse','HEAD'),
    dirty:dirty()};
  if (!local && !managed) {
    assert(!harness.dirty,'public run requires a clean benchmark tree');
    assert(client.hostname.split('.')[0] !== 'turbo2-sam','shared host is functional only');
    assert(process.env.HIRSEL_FRESH_STORE && process.env.HIRSEL_RELEASE_TAG,'missing provisioning hook or release tag');
  }
  const bin = realpathSync(hirsel), build = read(join(dirname(bin),'hirsel-build.json'));
  assert.equal(digest(readFileSync(bin)),build.hirsel_sha256,'kit checksum mismatch');
  if (managed) {
    assert.match(build.commit,/^[a-f0-9]{40}$/);
    assert.equal(build.version,build.embedded_version,'sealed kit version mismatch');
  }
  const subject = {name:'hirsel',version:build.version,hirsel_commit:build.commit,hirsel_bin_sha256:build.hirsel_sha256,
    sdk_runtime:'hirsel-ts-sdk',node_version:process.version,
    release:{tag:process.env.HIRSEL_RELEASE_TAG || 'v'+build.version,source_commit:build.commit}};
  meta = {...meta,harness,subject,config:c,evidence_tier:c.evidence_tier};
  const info = managed && preflight(options,c,subject,plan);
  if (options['dry-run']) {
    console.log(JSON.stringify({...info,dry_run:true,harness,trials_started:0},null,2));
    return;
  }
  if (managed) assert(!harness.dirty,'public run requires a clean benchmark tree');
  save({...meta,...refusal('run incomplete')});
  mkdirSync(raw,{recursive:true});
  mkdirSync('out',{recursive:true});
  function progress(message) {
    console.error(message);
    if (managed) appendFileSync(join(raw,'driver.log'),new Date().toISOString()+' '+message+'\n');
  }
  const work = mkdtempSync(resolve('out','run-'));
  let driver;
  const storage = new Set();
  try {
    for (const place of ['leaderboard','rooms']) {
      progress('Generating SDK for '+place);
      prepare(place,work,local || managed);
    }
    if (managed) driver = pairedDriver(info,work,raw);
    function saveTrial(t,i,data) {
      const ref = archive(meta,t,i,data);
      writeFileSync(resolve(root,ref.path),data,{flag:'wx'});
      raw_archives.push(ref);
    }
    for (const [i,t] of plan.entries()) {
      progress('Trial '+(i+1)+'/'+plan.length+' '+JSON.stringify(t));
      if (driver) {
        const {data,failure} = await driver.trial(t,meta,tokenFor(join(work,t.place)));
        saveTrial(t,i,data);
        if (failure) throw new Error(failure);
        continue;
      }
      const endpoint = local ? await localTarget(join(work,t.place),client) :
        remoteTarget(t,c,client,subject);
      const events = [];
      try {
        const env = environment(c,client,endpoint.server);
        meta.environment ??= env;
        assert.deepEqual(env,meta.environment,'server host changed during run');
        const {storage_id} = endpoint;
        assert(typeof storage_id === 'string' && storage_id.trim() && !storage.has(storage_id),'missing/reused storage');
        storage.add(storage_id);
        const header = {meta,trial:t,storage_id,fresh_storage:true,provision:endpoint.provision,rtt_ms:await probe(endpoint.url)};
        try { await measure(t,c,endpoint,join(work,'sdk'),events); }
        finally {
          saveTrial(t,i,pack(header,events));
        }
      } finally { await endpoint.close(); }
    }
    await driver?.close();
    assert.equal(git('rev-parse','HEAD'),harness.commit,'harness changed during measurement');
    if (!local) assert(!dirty(),'dirty public harness');
    const result = certify(meta,raw_archives);
    if (managed) {
      checkReport(result);
      progress(JSON.stringify(result.verification));
    }
    save(result);
  } finally {
    try { await driver?.close(); }
    finally { rmSync(work,{recursive:true,force:true}); }
  }
}

try {
  await run();
} catch (error) {
  const failed = refusal(error);
  if (started) save({...meta,raw_archives,...failed});
  console.error(JSON.stringify(failed));
  process.exitCode = 1;
}
