import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { setTimeout as sleep } from 'node:timers/promises';
import { constants, realpathSync, statSync, mkdtempSync, readdirSync, readlinkSync, readFileSync, copyFileSync, mkdirSync, existsSync } from 'node:fs';
import { basename, join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { initIssuer } from './init-issuer.mjs';
import { checkPair, durability } from './verify.mjs';

export let hirsel = process.env.HIRSEL_BIN || 'hirsel';
let runner;
export function useKit(bin) {
  hirsel = realpathSync(bin);
  runner = 'run-consumer-bounded.sh';
}
function sizing(dir) {
  const settings = readFileSync(join(dir,'hirsel.hdata'),'utf8');
  return /n_place:\s*Some\(/.test(settings) ? [] : ['--set','place.n_place=134217728'];
}
const execute = (args,cwd) => execFileSync(runner || hirsel,runner ? ['--',hirsel,...args] : args,{cwd,encoding:'utf8'}).trim();

export function prepare(place, work, native) {
  const dir = join(work,place);
  mkdirSync(dir);
  for (const file of ['main.hirsel','auth.hirsel','tests.hirsel','hirsel.hdata','hirsel.lock']) {
    const source = join('places',place,file);
    if (file !== 'hirsel.lock' || existsSync(source)) copyFileSync(source,join(dir,file));
  }
  if (native) initIssuer(dir);
  else mkdirSync(join(dir,'issuer'));
  // Generate bindings from the Place alone. Passing the app composition to
  // sdk ts makes this kit try to decode the launcher bundle as a Describe.
  const sdk = join(work,'sdk',place);
  mkdirSync(sdk,{recursive:true});
  execute(['sdk','ts','.','--offline',...sizing(dir),'--backend','cranelift','-o',join(sdk,'main')],dir);
  assert(existsSync(join(sdk,'main','entries.js')) && existsSync(join(sdk,'client','live.js')),
    'missing generated Place bindings');
  if (native) execute(['build','.','--offline',...sizing(dir),'--backend','cranelift','-o',join(dir,'place')],dir);
}

// Resolve only the listener and journal owned by this trial's native Place.
export function localAddress(pid,cwd) {
  const dir = '/proc/'+pid;
  const sockets = new Set();
  for (const fd of readdirSync(dir+'/fd')) {
    try { sockets.add(readlinkSync(dir+'/fd/'+fd)); }
    catch (error) { if (error.code !== 'ENOENT') throw error; }
  }
  const listeners = readFileSync(dir+'/net/tcp','utf8').trim().split('\n')
    .map(line=>line.trim().split(/\s+/))
    .filter(row=>row[3]==='0A' && row[1].startsWith('0100007F:') && sockets.has('socket:['+row[9]+']'));
  if (!listeners.length) return;
  assert.equal(listeners.length,1,'expected one direct Place loopback listener');
  // During recovery, old journal segments are opened for reading. Only the
  // active writer after listen establishes this trial's durability contract.
  for (const fd of readdirSync(dir+'/fd')) {
    try {
      const file = readlinkSync(dir+'/fd/'+fd);
      if (!file.startsWith(cwd+'/') || !/^j-\d+$/.test(basename(file))) continue;
      const match = readFileSync(dir+'/fdinfo/'+fd,'utf8').match(/^flags:\s+([0-7]+)$/m);
      assert(match,'missing journal descriptor flags');
      const flags = parseInt(match[1],8);
      if (!(flags & (constants.O_WRONLY | constants.O_RDWR))) continue;
      if (readlinkSync(dir+'/fd/'+fd) !== file) continue;
      assert(flags & constants.O_DSYNC,'journal lacks O_DSYNC');
      return {address:'127.0.0.1:'+parseInt(listeners[0][1].split(':')[1],16),journal:basename(file)};
    } catch (error) { if (error.code !== 'ENOENT') throw error; }
  }
}

export const tokenFor = dir=>execute(['dev','token','.','--lifetime','3600'],dir);

export async function localTarget(dir,client) {
  const token = tokenFor(dir);
  return {...await directoryTarget(dir),token,server:client};
}

export function newStore(dir) {
  const cwd = mkdtempSync(join(dir,'store-'));
  const storage_id = basename(dir)+'/'+basename(cwd);
  assert.deepEqual(readdirSync(cwd),[],'nonempty Store before install');
  const {dev,ino} = statSync(cwd,{bigint:true});
  mkdirSync(join(cwd,'issuer'));
  copyFileSync(join(dir,'issuer/public.jwks'),join(cwd,'issuer/public.jwks'));
  return {cwd,storage_id,dev,ino};
}

export async function directoryTarget(dir) {
  const bin = join(dir,'place');
  const {cwd,storage_id,dev,ino} = newStore(dir);
  execFileSync(bin,['--kyber-directory','--hirsel-install'],{cwd,timeout:600000,stdio:['ignore','ignore','inherit']});
  assert(existsSync(join(cwd,'MANIFEST.a')),'missing installed Directory Store');
  const place = spawn(bin,['--kyber-directory'],{cwd,stdio:['ignore','ignore','inherit']});
  let error;
  place.once('error',e=>{error=e;});
  const exit = new Promise(resolve=>place.once('close',resolve));
  async function close() {
    if (place.pid && place.exitCode === null && !place.signalCode) {
      const comm = execFileSync('ps',['-o','comm=','-p',String(place.pid)],{encoding:'utf8'}).trim();
      assert.equal(comm,'place');
      assert.equal(readlinkSync('/proc/'+place.pid+'/exe'),bin);
      place.kill('SIGTERM');
    }
    const code = await exit;
    if (error) throw error;
    assert.equal(code,0,'native Place exited unsuccessfully');
  }
  try {
    const end = performance.now()+600000;
    while (performance.now()<end) {
      if (error) throw error;
      assert(place.exitCode === null && !place.signalCode,'Place exited before serving');
      const ready = localAddress(place.pid,cwd);
      if (ready) {
        console.error('Fresh Directory',storage_id,'journal',ready.journal,'O_DSYNC');
        return {url:new URL('ws://'+ready.address+'/hirsel'),storage_id,close,cwd,
          store:{directory:storage_id,device:String(dev),inode:String(ino),empty_before_install:true,
            manifest:'MANIFEST.a',journal:ready.journal,o_dsync:true}};
      }
      await sleep(20);
    }
    throw new Error('native Place startup timeout');
  } catch (e) {
    await close();
    throw e;
  }
}

export function remoteTarget(t,c,client,subject) {
  const prefix = 'HIRSEL_'+t.place.toUpperCase();
  const url = new URL(process.env[prefix+'_URL']);
  const token = process.env[prefix+'_TOKEN'] || process.env.HIRSEL_TOKEN;
  assert(token && !url.username && !url.password && !url.search && !url.hash,'invalid target or credential');
  assert.equal(url.protocol,c.transport+':','transport mismatch');
  assert(!/^(localhost|127\.|0\.0\.0\.0|\[::1\])/.test(url.hostname),'remote endpoint is loopback');
  const hook = process.env.HIRSEL_FRESH_STORE;
  assert(hook,'HIRSEL_FRESH_STORE is required for every remote trial');
  const nonce = randomUUID();
  const response = JSON.parse(execFileSync(hook,[t.place,nonce,url.href],{encoding:'utf8',timeout:600000}));
  assert.equal(response.nonce,nonce,'stale storage attestation');
  assert.equal(response.fresh_storage,true);
  assert.equal(response.hirsel_commit,subject.hirsel_commit);
  assert.equal(response.hirsel_bin_sha256,subject.hirsel_bin_sha256);
  assert.deepEqual(response.durability,durability);
  checkPair(c,client,response.server_host);
  return {url,token,storage_id:response.storage_id,server:response.server_host,close:async()=>{}};
}
