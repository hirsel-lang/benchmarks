import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { gunzipSync } from 'node:zlib';
import { spawnSync } from 'node:child_process';
import { archive, certify, environment, identity, pack, root, verify } from './verify.mjs';
import { config, trials, phases } from './plan.mjs';
import { seeds, seedReceipt } from './seed.mjs';
import { leaderboard } from './workloads/leaderboard.mjs';
import { fixture } from './oracle-rooms.mjs';
import { expectedBoard, writeForVersion, verifyBoard, createConcurrentVerifier } from './oracle-leaderboard.mjs';
import { freshFrames, highestMeeting } from './stats.mjs';

// Independent synthetic server. Keep one scheduled write, then simulate a long
// event-loop stall. Even the skipped slots must appear in the evidence.
function events(t,c,observerFirst) {
  const log = [];
  let at=1, seq=0, step=0;
  const event = (type,data={}) => log.push({type,at,...data});
  for (const [entry,input] of seeds(t)) event('seed',{receipt:seedReceipt(entry,input)});
  const snapshot = (key,rows) => event('snapshot',{key,rows});
  const board = () => expectedBoard(seq).map(r=>({...r,name:'player-'+r.id}));
  const wire = () => Array.from({length:t.size},(_,i)=>{
    const id = (t.op==='demote'?seq:0)+1+i;
    return {id,name:'player-'+(t.op==='rename' && !i ? seq+1 : id),score:5001-id};
  });
  const data = t.place==='rooms' && t.workload!=='contention' ? fixture(1000) : null;
  const room = key=>data.rooms[key].map(({id,body,author})=>({id,body,name:data.authors[author].name}));
  const vals = new Uint32Array(10001);
  const items = key=>Array.from({length:10},(_,i)=>({id:key+1+1000*i,val:vals[key+1+1000*i]}));
  for (let key=0; key<t.queries; ++key)
    snapshot(key,t.op ? wire() : t.rates ? board() : data ? room(key) : items(key));
  for (const [index,p] of phases(t,c).entries()) {
    const start = at+=200;
    event('begin',{index,...(p.kind==='wire'?{bytes:{sockets:1,tcp:100,ws:50}}:{})});
    if (t.workload === 'contention' && t.queries && p.kind === 'concurrent' && observerFirst) {
      const keys=Array.from({length:t.queries},(_,i)=>i);
      event('gap',{after:'42',keys});
      for (const key of keys) event('snapshot',{key,rows:items(key),complete:true});
    }
    for (let i=0; i<(p.count ?? t.writers); ++i) {
      if (p.rate && i) {
        at = start+p.ms+10;
        event('skip',{reason:'late'});
        continue;
      }
      at+=p.pause ?? 0;
      ++seq;
      let entry,input,writer=0;
      if (t.rates) {
        entry='set_score'; input=writeForVersion(seq); writer=input.id%t.writers;
      } else if (t.op) {
        entry=t.op==='rename'?'rename_player':'set_score';
        input=t.op==='rename'?{id:1,name:'player-'+(seq+1)}:{id:seq,score:0};
      } else if (t.workload==='rooms') {
        entry='rename_author';
        input=seq===1?{id:10000,name:'unseen'}:{id:step*7919%10000,name:'renamed-'+step++};
        data.authors[input.id].name=input.name;
      } else if (t.workload==='contention') {
        writer=i%t.writers;
        entry='bump_watched_item';
        input={id:seq,owner:(seq-1)%1000};
        ++vals[seq];
      } else {
        entry='update_unwatched';
        const val=i+({warmup:1,isolated:1001,scheduled:10000})[p.kind];
        input={id:val%1000+1,val};
      }
      event('send',{seq,writer,entry,input});
      at+=.1;
      const ack = () => event('ack',{seq,value:entry==='bump_watched_item'?1:input.id});
      if (!observerFirst) ack();
      at+=.1;
      if (t.rates) snapshot(0,board());
      if (t.op) snapshot(0,wire());
      if (entry==='rename_author')
        for (const m of data.messages.slice(3*input.id,3*input.id+3)) snapshot(m.room,room(m.room));
      if (entry==='bump_watched_item' && t.queries) snapshot(input.owner,items(input.owner));
      if (observerFirst) {
        at+=.1;
        ack();
      }
      if (t.op || t.workload==='rooms') at+=20;
    }
    at = Math.max(at,start+(p.ms??0));
    event('drain');
    at+=250;
    event('end',p.kind==='wire'?{bytes:{sockets:1,tcp:450,ws:333}}:{});
  }
  at+=250;
  event('finish');
  return log;
}

function synthetic(tier,observerFirst=false) {
  const managed = tier==='self_hosted_paired';
  const local = tier === 'local_functional', c = config(tier);
  c.include_serial = local;
  const host={hostname:'test-client',kernel:'test',cpus:1,cpu_model:'synthetic',memory_bytes:1};
  if (managed) Object.assign(host,{hostname:'bazelbox-02',machine_sha256:'c'.repeat(64)});
  const server = managed ? {...host,hostname:'bazelbox-04',machine_sha256:'a'.repeat(64)} : {...host,hostname:'test-server'};
  const meta={...identity,evidence_tier:tier,config:c,measured_at:new Date().toISOString(),run_id:randomUUID(),
    harness:{repo:'synthetic',commit:'1'.repeat(40),dirty:local},
    subject:{name:'hirsel',version:'synthetic',hirsel_commit:'2'.repeat(40),hirsel_bin_sha256:'3'.repeat(64),
      release:{tag:'test',source_commit:'2'.repeat(40)},sdk_runtime:'hirsel-ts-sdk',node_version:process.version},
    environment:environment(c,host,local?host:server)};
  const files=new Map(), read=path=>files.get(path);
  const archives=[...trials(c)].map((t,i)=>{
    const storage_id = managed ? t.place+'/store-'+String(i).padStart(6,'0') : 'generation-'+i;
    const provision = managed ? {nonce:randomUUID(),place_sha256:'b'.repeat(64),load1:18.5,client_load1:7.25,
      store:{directory:storage_id,device:'1',inode:String(i+1),empty_before_install:true,
        manifest:'MANIFEST.a',journal:'j-2',o_dsync:true}} : undefined;
    const bytes=pack({meta,trial:t,storage_id,provision,fresh_storage:true,rtt_ms:Array(50).fill(.1)},events(t,c,observerFirst));
    const ref=archive(meta,t,i,bytes);
    files.set(ref.path,bytes);
    return ref;
  });
  const doc=certify(meta,archives,read);
  const checked=verify(JSON.parse(JSON.stringify(doc)),read);
  console.log('PASS synthetic',tier,archives.length,'trials',checked.cells_checked,'cells');
  return {doc,files,read,meta};
}

function manifest({doc,files}) {
  const built = spawnSync('make',['-f','tools/Makefile','build'],{cwd:root});
  assert.equal(built.status,0,built.stderr.toString());
  const tmp = mkdtempSync(join(root,'target/kyber-'));
  try {
    for (const [path,bytes] of files) {
      mkdirSync(dirname(join(tmp,path)),{recursive:true});
      writeFileSync(join(tmp,path),bytes);
    }
    const judge = join(root,'target/judge');
    const result = spawnSync(judge,['kyber'],{cwd:tmp,input:JSON.stringify(doc)});
    const verdict = JSON.parse(result.stdout);
    assert.equal(result.status,doc.public_reportable ? 0 : 1,JSON.stringify(verdict.refusals));
    assert.equal(verdict.rows.length,doc.public_reportable ? 7 : 0);
    if (!doc.public_reportable) assert.match(JSON.stringify(verdict.refusals),/local_functional/);
    const path = 'kyber/results.json';
    mkdirSync(join(tmp,'kyber'),{recursive:true});
    writeFileSync(join(tmp,path),JSON.stringify(doc));
    const {tag,source_commit} = doc.subject.release;
    const report = spawnSync(judge,['manifest',tag,source_commit,doc.harness.commit,doc.measured_at],
      {cwd:tmp,input:path+'\0'});
    assert.equal(report.status,0,report.stderr.toString());
    assert.deepEqual(JSON.parse(report.stdout).rows.map(r=>r.case).sort(),verdict.rows.map(r=>r.case).sort());
    console.log('PASS',doc.evidence_tier,'native report and manifest');
  } finally { rmSync(tmp,{recursive:true,force:true}); }
}

const local=synthetic('local_functional',true);
const {doc,files,meta,read}=local;
const watched=doc.workloads.contention.arms['hirsel-1000']['64'];
assert.equal(watched.observer_gaps,1);
assert.equal(watched.unchanged_refills,1000);
assert.equal(watched.deliveries,64);
console.log('PASS unchanged Complete after reset earns no delivery credit');
for (const d of [doc.workloads.leaderboard.isolated.reply_to_board_ms,
  doc.workloads.rooms.reply_to_last_room_ms]) {
  const values = [d.min,d.p50,d.p95,d.p99,d.max];
  assert(values.every(Number.isFinite) && d.p50 < 0);
  assert.deepEqual(values,values.toSorted((a,b)=>a-b));
}
console.log('PASS signed reply_to_board_ms and reply_to_last_room_ms before reply');
function reject(label,change,reader=read) {
  const copy=structuredClone(doc);
  change(copy);
  assert.throws(()=>verify(copy,reader));
  console.log('PASS refused',label);
}
reject('malformed',d=>delete d.workloads);
reject('unchecked',d=>d.output_verified=false);
reject('failed validation',d=>d.validation_passed=false);
reject('missing invariants',d=>d.verification.invariants_checked.pop());
reject('changed RTT',d=>d.environment.network.tcp_rtt_ms.samples++);
reject('wrong commit',d=>d.upstream_commit='0'.repeat(40));
reject('wrong subject release',d=>d.subject.release.source_commit='0'.repeat(40));
reject('cross-machine',d=>d.environment.server_host={...d.environment.client_host,hostname:'elsewhere'});
reject('public local',d=>d.public_reportable=true);
reject('missing archive',d=>d.raw_archives.pop());
reject('missing metadata',d=>delete d.environment.clock);
reject('unordered signed quantiles',d=>d.workloads.rooms.reply_to_last_room_ms.p95=-100);
reject('nonfinite signed delta',d=>d.workloads.leaderboard.isolated.reply_to_board_ms.p50=Infinity);
reject('changed summary',d=>d.workloads.rooms.writes++);
reject('corrupt bytes',()=>{},()=>Buffer.from('bad gzip'));
function corrupt(label,index,change) {
  const ref=doc.raw_archives[index];
  const [header,...log]=gunzipSync(files.get(ref.path)).toString().trim().split('\n').map(l=>JSON.parse(l));
  change(header,log);
  const bytes=pack(header,log);
  reject(label,d=>d.raw_archives[index]=archive(meta,header.trial,index,bytes),p=>p===ref.path?bytes:read(p));
}
corrupt('negative elapsed send_to_result',0,(_,log)=>{
  const send=log.findIndex(e=>e.type==='send');
  assert.equal(log[send+1].type,'snapshot');
  log[send+1].at=log[send].at-1;
});
corrupt('negative elapsed write duration',1,(_,log)=>{
  const send=log.find(e=>e.type==='send');
  log.find(e=>e.type==='ack').at=send.at-1;
});
corrupt('missing seed batch',0,(_,log)=>log.shift());
corrupt('wrong rank 10',0,(_,log)=>log.filter(e=>e.type==='snapshot')[3].rows[9].id=501);
corrupt('cross-run raw header',0,h=>h.meta.harness.commit='4'.repeat(40));
corrupt('missing ack',0,(_,log)=>log.splice(log.findIndex(e=>e.type==='ack'),1));
corrupt('missing final result',0,(_,log)=>log.splice(log.findLastIndex(e=>e.type==='snapshot'),1));
corrupt('reused store',1,h=>h.storage_id='generation-0');
corrupt('quiet room delivery',1,(_,log)=>log.splice(log.findIndex(e=>e.type==='begin'),0,log.find(e=>e.type==='snapshot')));
corrupt('modified initial room',1,(_,log)=>log.find(e=>e.type==='snapshot').rows[0].name='wrong');
corrupt('missing slot',0,(_,log)=>log.splice(log.findIndex(e=>e.type==='skip'),1));
corrupt('new observer socket',5,(_,log)=>log.findLast(e=>e.type==='end').bytes.sockets++);
corrupt('missing payload bytes',5,(_,log)=>delete log.findLast(e=>e.type==='end').bytes.ws);
corrupt('spurious unwatched delivery',10,(_,log)=>log.splice(-1,0,
  {...log.find(e=>e.type==='snapshot'),at:log.at(-1).at}));
corrupt('repeated owner snapshot',18,(_,log)=>{
  const i=log.findLastIndex(e=>e.type==='snapshot');
  log.splice(i+1,0,log[i]);
});
corrupt('incomplete gap recovery',18,(_,log)=>{
  const i=log.findLastIndex(e=>e.type==='drain');
  log.splice(i,0,{type:'gap',at:log[i].at,keys:Array.from({length:1000},(_,i)=>i),after:'43'});
});
corrupt('delta instead of Complete after gap',18,(_,log)=>{
  const i=log.findLastIndex(e=>e.type==='snapshot');
  log.splice(i,0,{type:'gap',at:log[i].at,keys:Array.from({length:1000},(_,i)=>i),after:'43'});
});
corrupt('invalid owner value',18,(_,log)=>log.findLast(e=>e.type==='snapshot').rows[0].val++);
assert.equal(verifyBoard(expectedBoard(3)),3);
const concurrent=createConcurrentVerifier();
assert.equal(concurrent.verify(expectedBoard(0),0).settled,0);
const reordered=[writeForVersion(2),...expectedBoard(0).slice(0,9)];
assert.equal(concurrent.verify(reordered,2,0,false).v,2);
assert.equal(concurrent.verify([...reordered.slice(0,9),{id:42,score:-11}],2,0,false),null);
assert.equal(concurrent.verify(expectedBoard(3),3,3,true).settled,3);
assert.equal(freshFrames([{seen:0},{seen:1},{seen:17},{seen:1000},{seen:null}],0,1),2);
assert.equal(highestMeeting({60:{delivered_pct:98},120:{delivered_pct:80}},95),'60/s');
// A three-write burst with only its final board must earn just one credit.
const burst = leaderboard({writers:8});
const rowsAt = v=>expectedBoard(v).map(r=>({...r,name:'player-'+r.id}));
burst.observe(0,rowsAt(0),0);
const samples=[1,2,3].map(sent=>({sent,seen:null}));
for (const s of samples) burst.send(s);
burst.observe(0,rowsAt(3),4);
for (const s of samples) { s.ack=5; burst.ack(); }
burst.drain();
assert.deepEqual(samples.map(s=>s.seen),[null,null,4]);
console.log('PASS concurrent oracle, one credit per arrival, frames, ceilings');
if (process.argv.includes('--manifest')) {
  const managed = synthetic('self_hosted_paired');
  const ref = managed.doc.raw_archives[0];
  const [header,...log] = gunzipSync(managed.read(ref.path)).toString().trim().split('\n').map(l=>JSON.parse(l));
  for (const change of [h=>delete h.provision,h=>h.provision.store.o_dsync=false,
    h=>h.provision.store.empty_before_install=false,h=>h.provision.load1=-1,h=>delete h.provision.load1,
    h=>delete h.provision.client_load1,
    h=>h.provision.store.directory='reused',h=>h.provision.place_sha256='e'.repeat(64)]) {
    const edited = structuredClone(header);
    change(edited);
    const data = pack(edited,log), copy = structuredClone(managed.doc);
    copy.raw_archives[0] = archive(managed.meta,header.trial,0,data);
    assert.throws(()=>verify(copy,p=>p===ref.path ? data : managed.read(p)));
  }
  console.log('PASS refused missing or incorrect paired provision, load and image proofs');
  manifest(local);
  manifest(managed);
  manifest(synthetic('hosted',true));
}
