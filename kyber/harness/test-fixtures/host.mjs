// Preloaded only by test-paired's local SSH double. Keep sockets loopback-only.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { registerHooks, syncBuiltinESMExports } from 'node:module';
import net from 'node:net';
import os from 'node:os';

const box = process.env.BOX;
assert(['bazelbox-02','bazelbox-04'].includes(box));
const client = box==='bazelbox-02';
process.env.SSH_CONNECTION = '10.0.0.1 4321 10.0.0.'+(client ? 2 : 4)+' 22';
os.hostname = ()=>box;
os.loadavg = ()=>[client ? 7.25 : 18.5];
const read = fs.readFileSync;
fs.readFileSync = (file,...args)=>file==='/etc/machine-id' ? box : read(file,...args);
const listen = net.Server.prototype.listen;
net.Server.prototype.listen = function() { return listen.call(this,0,'127.0.0.1'); };
net.createConnection = ()=>assert.fail('unexpected network connection');
syncBuiltinESMExports();

const fixtures = {
  'targets.mjs':`
    import { mkdtempSync } from 'node:fs';
    import { basename, join } from 'node:path';
    export function directoryTarget(dir) {
      const cwd = mkdtempSync(join(dir,'store-'));
      const storage_id = basename(dir)+'/'+basename(cwd);
      return {cwd,storage_id,close() {},store:{directory:storage_id,device:'1',inode:'2',
        empty_before_install:true,manifest:'MANIFEST.a',journal:'j-1',o_dsync:true}};
    }`,
  'stats.mjs':`
    export function probe() { return Array(50).fill(0.125); }
    export function percentiles() {}
    export function summarize() {}`,
  'measure.mjs':`
    import assert from 'node:assert/strict';
    import { existsSync } from 'node:fs';
    export function measure(t,c,endpoint,sdk,events) {
      assert(existsSync(sdk+'/'+t.place+'/main/entries.js'));
      assert(!existsSync(t.place+'/place'));
      assert.equal(endpoint.token,'fixture-token');
      events.push({from:process.env.BOX,to:endpoint.url.hostname,place:t.place});
    }`,
};
registerHooks({load(url,context,next) {
  const source = fixtures[url.split('/').at(-1)];
  return source ? {source,format:'module',shortCircuit:true} : next(url,context);
}});
