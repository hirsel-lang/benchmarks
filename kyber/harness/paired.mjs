import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { appendFileSync, closeSync, createReadStream, openSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { basename, dirname, join } from 'node:path';
import { createInterface } from 'node:readline';
import { pipeline } from 'node:stream/promises';
import { gunzipSync } from 'node:zlib';
import { privateAddress } from './paired-worker.mjs';
import { checkPair, checkProvision, digest, durability, environment, identity, root } from './verify.mjs';

export function checkReport(doc,...pair) {
  if (pair.length) {
    // At preflight only the kit and the two planned hosts are known.
    const fixture = JSON.parse(readFileSync(join(root,'tools/fixtures/kyber-results.json')));
    fixture.subject = doc.subject;
    const env = fixture.environment;
    [env.client_host.hostname,env.server_host.hostname,env.topology] = pair;
    doc = fixture;
  }
  execFileSync('make',['-f','tools/Makefile','build'],{cwd:root});
  execFileSync(join(root,'target/judge'),['kyber'],{cwd:root,input:JSON.stringify(doc)});
}

export function preflight(options,c,subject,plan) {
  assert.equal(c.evidence_tier,'self_hosted_paired');
  const base = options['store-root'] ?? '/workspace/tmp';
  assert(/^\/[\w./-]+$/.test(base) && !base.split('/').includes('..'),'invalid absolute --store-root');
  function box(role) {
    const name = options[role], ssh = options[role+'-ssh'];
    assert(['bb02','bb04'].includes(name),'--'+role+' bb02 or bb04 required');
    const hostname = 'bazelbox-'+name.slice(2);
    assert(ssh && /^(?:[\w][\w.-]*@)?[\w.-]+$/.test(ssh) &&
      [name,hostname].includes(ssh.split('@').at(-1).split('.')[0]),'--'+role+'-ssh mismatch');
    return {role,name,hostname,ssh};
  }
  const client = box('client'), server = box('server');
  assert.notEqual(client.name,server.name,'client and server must be separate');
  checkReport({subject},client.hostname,server.hostname,c.topology);
  return {...identity,client,server,base,subject,topology:c.topology,evidence_tier:c.evidence_tier,
    trials:plan.length,workloads:Object.fromEntries(Object.entries(Object.groupBy(plan,t=>t.workload)).map(([k,v])=>[k,v.length])),
    directory:base+'/kyber.XXXXXXXX/<place>/store-XXXXXX',reporting_refusals:[]};
}

const sshArgs = ['-4','-T','-oBatchMode=yes','-oConnectTimeout=15','-oServerAliveInterval=15'];

export function bundle(work,subject) {
  const files = [];
  const pins = {hirsel_commit:subject.hirsel_commit,hirsel_bin_sha256:subject.hirsel_bin_sha256,places:{},issuers:{}};
  for (const place of ['leaderboard','rooms']) {
    const binary = place+'/place', jwks = place+'/issuer/public.jwks';
    files.push(binary,jwks);
    pins.places[place] = digest(readFileSync(join(work,binary)));
    pins.issuers[place] = digest(readFileSync(join(work,jwks)));
  }
  writeFileSync(join(work,'pins.json'),JSON.stringify(pins));
  const cwd = join(root,'kyber');
  const modules = execFileSync('git',['ls-files','harness/*.mjs','harness/LICENSE-kyber'],{cwd,encoding:'utf8'})
    .trim().split('\n').filter(file=>!file.startsWith('harness/test-'));
  assert.equal(basename(process.execPath),'node');
  function tar(role,assets) {
    const archive = join(work,role+'.tar');
    execFileSync('tar',['-cf',archive,...modules,'-C',work,'pins.json',...assets,'-C',dirname(process.execPath),'node'],{cwd});
    return {archive,size:statSync(archive).size,sha:execFileSync('sha256sum',[archive],{encoding:'utf8'}).split(' ')[0]};
  }
  return {pins,client:tar('client',['sdk']),server:tar('server',files)};
}

async function connect(box,base,b,log) {
  const script = readFileSync(new URL('../scripts/paired-window.sh',import.meta.url),'utf8');
  const quote = value=>"'"+String(value).replaceAll("'","'\\''")+"'";
  const command = ['bash','-c',script,'paired-window',box.hostname,base,b.size,b.sha,box.role].map(quote).join(' ');
  const fd = openSync(log,'a',0o600);
  const ssh = spawn('ssh',[...sshArgs,box.ssh,command],{stdio:['pipe','pipe',fd]});
  closeSync(fd);
  let error;
  ssh.on('error',e=>{error=e;});
  ssh.stdin.on('error',e=>{error=e;});
  const exit = new Promise(resolve=>ssh.once('close',resolve));
  const lines = createInterface({input:ssh.stdout})[Symbol.asyncIterator]();
  async function receive() {
    const {value,done} = await lines.next();
    if (error) throw error;
    assert(!done,box.role+' disconnected, see '+log);
    const {raw,...record} = JSON.parse(value);
    appendFileSync(log,JSON.stringify(record)+'\n');
    return {...record,raw};
  }
  async function close() {
    ssh.stdin.end();
    const code = await exit;
    if (error) throw error;
    assert.equal(code,0,box.role+' window failed, see '+log);
  }
  async function request(data) {
    ssh.stdin.write((typeof data==='string' ? data : JSON.stringify(data))+'\n');
    return receive();
  }
  try {
    await pipeline(createReadStream(b.archive),ssh.stdin,{end:false});
    const {role,host,ip,pins} = await receive();
    assert.equal(role,box.role);
    assert.equal(host.hostname.split('.')[0],box.hostname,'wrong host');
    assert(privateAddress(ip),'need private IPv4');
    return {close,request,host,ip,pins,async start(peer) {
      const ready = await request('start '+peer.ip);
      assert.equal(ready.started,role);
      assert.deepEqual(ready.host,host);
    }};
  } catch (e) {
    await close().catch(failure=>{e.cause = failure;});
    throw e;
  }
}

export async function openWindow(info,b,raw) {
  const sessions = [];
  async function close() {
    const results = await Promise.allSettled(sessions.map(s=>s.close()));
    const failures = results.filter(r=>r.status==='rejected').map(r=>r.reason);
    if (failures.length) throw new AggregateError(failures,failures.map(e=>e.message).join(', '));
  }
  try {
    for (const role of ['client','server']) {
      const s = await connect(info[role],info.base,b[role],join(raw,role+'.log'));
      sessions.push(s);
      assert.deepEqual(s.pins,b.pins);
    }
    const [client,server] = sessions;
    checkPair(info,client.host,server.host);
    assert.notEqual(client.ip,server.ip);
    await Promise.all([client.start(server),server.start(client)]);
    return {close,client,server};
  } catch (e) {
    try { await close(); }
    catch (failure) { throw new AggregateError([e,failure],e.message+' / '+failure.message); }
    throw e;
  }
}

export function pairedDriver(info,work,raw) {
  const b = bundle(work,info.subject);
  const storage = new Set();
  let session;
  async function close() {
    const current = session;
    session = undefined;
    await current?.close();
  }
  return {close,async trial(t,meta,token) {
    const nonce = randomUUID(), place = t.place;
    session ??= await openWindow(info,b,raw);
    const {client,server} = session;
    const env = environment(meta.config,client.host,server.host);
    meta.environment ??= env;
    assert.deepEqual(env,meta.environment,'pair changed during run');
    const r = await server.request({nonce,place});
    assert.equal(r.nonce,nonce,'stale storage attestation');
    assert.equal(r.place,place);
    assert.equal(r.fresh_storage,true);
    assert(!storage.has(r.storage_id),'reused storage');
    storage.add(r.storage_id);
    assert.deepEqual(r.durability,durability);
    const url = new URL(r.url);
    assert(url.protocol==='ws:' && url.hostname===server.ip && url.pathname==='/hirsel' && url.port && !url.search && !url.hash &&
      !url.username && !url.password,'invalid paired endpoint');
    const provision = {nonce,store:r.store,load1:r.load1,place_sha256:b.pins.places[place]};
    const header = {meta,trial:t,storage_id:r.storage_id,fresh_storage:true,provision};
    const reply = await client.request({header,url,token});
    assert.equal(reply.nonce,nonce);
    const data = Buffer.from(reply.raw,'base64');
    assert.equal(digest(data),reply.sha256);
    const contents = gunzipSync(data);
    const received = JSON.parse(contents.subarray(0,contents.indexOf(10)));
    delete received.rtt_ms;
    provision.client_load1 = received.provision.client_load1;
    checkProvision(header);
    assert.deepEqual(received,header,'wrong client archive');
    const done = await server.request(nonce);
    assert.equal(done.closed,nonce,'missing Store teardown');
    const elapsed = Math.max(done.elapsed,reply.elapsed);
    assert(Number.isFinite(elapsed) && elapsed>=0 && elapsed<1170);
    if (elapsed>=900) await close();
    return {data,failure:reply.failure};
  }};
}
