import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { once } from 'node:events';
import { closeSync, constants, mkdirSync, mkdtempSync, openSync, readFileSync, readdirSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { createConnection, createServer } from 'node:net';
import { join } from 'node:path';
import { gunzipSync } from 'node:zlib';
import { openWindow, pairedDriver } from './paired.mjs';
import { relay } from './paired-worker.mjs';
import { localAddress, newStore } from './targets.mjs';
import { checkPair, digest, root } from './verify.mjs';

const client = {hostname:'bazelbox-02',cpu_model:'test',cpus:1,memory_bytes:1,kernel:'test',machine_sha256:'c'.repeat(64)};
const server = {...client,hostname:'bazelbox-04',machine_sha256:'a'.repeat(64)};
const paired = {evidence_tier:'self_hosted_paired'};
checkPair(paired,client,server);
checkPair(paired,server,client);
for (const hostname of ['turbo2-sam','TURBO2-SAM.local','bazelbox-03','bazelbox-05']) {
  assert.throws(()=>checkPair(paired,{...client,hostname},server));
  assert.throws(()=>checkPair(paired,client,{...server,hostname}));
}
assert.throws(()=>checkPair(paired,client,{...server,machine_sha256:client.machine_sha256}));
assert.throws(()=>checkPair(paired,client,client));
console.log('PASS isolated driver and server roles');

const out = join(root,'kyber/out');
mkdirSync(out,{recursive:true});
const dir = mkdtempSync(join(out,'test-pair-'));
const path = process.env.PATH;
try {
  const place = join(dir,'leaderboard');
  mkdirSync(join(place,'issuer'),{recursive:true});
  writeFileSync(join(place,'issuer/public.jwks'),'{}');
  const first = newStore(place);
  writeFileSync(join(first.cwd,'old'),'old');
  const fresh = newStore(place);
  assert.notEqual(fresh.storage_id,first.storage_id);
  assert.notEqual(fresh.ino,first.ino);
  assert.deepEqual(readdirSync(fresh.cwd),['issuer']);
  const listener = createServer(socket=>socket.pipe(socket));
  listener.listen(0,'127.0.0.1');
  await once(listener,'listening');
  const journal = join(fresh.cwd,'j-2');
  let fd = openSync(journal,'w');
  assert.throws(()=>localAddress(process.pid,fresh.cwd),/lacks O_DSYNC/);
  closeSync(fd);
  fd = openSync(journal,constants.O_WRONLY|constants.O_DSYNC);
  const ready = localAddress(process.pid,fresh.cwd);
  assert.equal(ready.address,'127.0.0.1:'+listener.address().port);
  assert.equal(ready.journal,'j-2');
  closeSync(fd);
  const route = await relay(new URL('ws://'+ready.address+'/hirsel'),'127.0.0.1','127.0.0.1');
  const socket = createConnection({host:'127.0.0.1',port:new URL(route.url).port});
  socket.write('opaque payload');
  assert.equal(String((await once(socket,'data'))[0]),'opaque payload');
  socket.destroy();
  await route.close();
  listener.close();
  console.log('PASS fresh directories, actual journal descriptor flags, loopback TCP relay');

  // Run the real SSH command through a local shell with only private stand-ins on PATH.
  const script = (name,body)=>writeFileSync(join(dir,name),'#!/bin/bash\nset -eu\n'+body+'\n',{mode:0o700});
  for (const command of ['bash','timeout','sha256sum','head','mktemp','rm','tar','cat','git'])
    symlinkSync('/usr/bin/'+command,join(dir,command));
  script('stat','echo ext4');
  script('hostname','echo "$BOX"');
  script('ssh',[
    'cmd=${!#}',
    'export BOX=${@: -2:1}',
    'BOX=${BOX#sam@}',
    'case "$BOX" in bazelbox-02|bazelbox-04) ;; *) exit 2 ;; esac',
    '[[ $cmd == *"timeout --kill-after=5s 1170s"* ]]',
    'if [[ $FAIL == "$BOX-wrong" ]]; then BOX=turbo2-sam; fi',
    'if [[ $FAIL == transfer ]]; then export NODE_OPTIONS="--import=$HERE/host.mjs"; fi',
    'exec bash -c "$cmd"',
  ].join('\n'));
  script('systemd-run',[
    'while [[ $1 != -- ]]; do shift; done; shift',
    '[[ $1 == timeout && $2 == --kill-after=5s && $3 == 1170s ]]',
    'if [[ $FAIL == "$BOX-timeout" ]]; then shift 3; exec timeout --kill-after=5s 1s "$@"; fi',
    'exec "$@"',
  ].join('\n'));
  script('node',[
    'if [[ $BOX == bazelbox-02 ]]; then ip=10.0.0.2; peer=10.0.0.4; host=$CLIENT; else ip=10.0.0.4; peer=10.0.0.2; host=$SERVER; fi',
    'if [[ $3 == --check ]]; then',
    '  printf \'{"role":"%s","host":%s,"ip":"%s","pins":{}}\\n\' "$2" "$host" "$ip"; exit 0',
    'fi',
    '[[ $4 == "$peer" && $FAIL != "$BOX-serve" ]] || exit 1',
    'if [[ $FAIL == "$BOX-timeout" ]]; then read -r unexpected; exit 1; fi',
    'printf \'{"started":"%s","host":%s}\\n\' "$2" "$host"',
    'cat',
  ].join('\n'));
  const archive = join(dir,'bundle.tar');
  execFileSync('tar',['-cf',archive,'-C',dir,'node']);
  const data = readFileSync(archive);
  const b = {archive,size:data.length,sha:digest(data)};
  const box = (role,host)=>({role,hostname:host.hostname,ssh:'sam@'+host.hostname});
  const info = {...paired,base:dir,client:box('client',client),server:box('server',server)};
  process.env.CLIENT = JSON.stringify(client);
  process.env.SERVER = JSON.stringify(server);
  process.env.PATH = process.env.HERE = dir;
  const boxes = [client.hostname,server.hostname];
  for (const fail of ['disconnect','none',
    ...boxes.flatMap(name=>['wrong','serve','timeout'].map(stage=>name+'-'+stage))]) {
    process.env.FAIL = fail;
    async function run() {
      const session = await openWindow(info,{pins:{},client:b,server:b},dir);
      try {
        for (const role of ['client','server']) assert.equal((await session[role].request({role})).role,role);
        if (fail==='disconnect') throw new Error('simulated driver error');
      } finally { await session.close(); }
    }
    if (fail==='none') await run();
    else await assert.rejects(run);
    assert(!readdirSync(dir).some(f=>f.startsWith('kyber.')));
    console.log('PASS simulated dual window, failure =',fail);
  }
  process.env.FAIL = 'transfer';
  const work = join(dir,'fixture');
  for (const name of ['rooms','leaderboard']) {
    mkdirSync(join(work,name,'issuer'),{recursive:true});
    writeFileSync(join(work,name,'issuer/public.jwks'),'{}');
    writeFileSync(join(work,name,'place'),name);
    for (const [part,file] of [['main','entries.js'],['client','live.js']]) {
      mkdirSync(join(work,'sdk',name,part),{recursive:true});
      writeFileSync(join(work,'sdk',name,part,file),'export {};');
    }
  }
  symlinkSync(join(import.meta.dirname,'test-fixtures/host.mjs'),join(dir,'host.mjs'));
  const meta = {config:{...paired,transport:'ws',topology:'dedicated-client-server'}};
  const subject = {hirsel_commit:'1'.repeat(40),hirsel_bin_sha256:'2'.repeat(64)};
  const driver = pairedDriver({...info,subject},work,dir);
  try {
    for (const place of ['leaderboard','rooms']) {
      const trial = {place};
      const {data,failure} = await driver.trial(trial,meta,'fixture-token');
      assert.equal(failure,undefined);
      const [header,event] = gunzipSync(data).toString().trim().split('\n').map(line=>JSON.parse(line));
      assert.equal(header.meta.environment.client_host.hostname,client.hostname);
      assert.equal(header.meta.environment.server_host.hostname,server.hostname);
      assert.deepEqual(header.rtt_ms,Array(50).fill(0.125));
      assert.equal(header.provision.place_sha256,digest(place));
      assert.equal(header.provision.client_load1,7.25);
      assert.equal(header.provision.load1,18.5);
      assert.deepEqual(event,{from:client.hostname,to:'10.0.0.4',place});
    }
  } catch (error) {
    for (const role of ['client','server']) console.error(readFileSync(join(dir,role+'.log'),'utf8').slice(-1500));
    throw error;
  } finally { await driver.close(); }
  for (const role of ['client','server'])
    assert(!readFileSync(join(dir,role+'.log'),'utf8').includes('fixture-token'));
  assert(!readdirSync(dir).some(f=>f.startsWith('kyber.')));
  console.log('PASS staged both bundles, verified peer routing, returned two synthetic client archives');
} finally {
  process.env.PATH = path;
  rmSync(dir,{recursive:true,force:true});
}
