import assert from 'node:assert/strict';
import { once } from 'node:events';
import { readFileSync, rmSync } from 'node:fs';
import { createConnection, createServer, isIPv4 } from 'node:net';
import * as os from 'node:os';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { directoryTarget } from './targets.mjs';
import { measure } from './measure.mjs';
import { probe } from './stats.mjs';
import { checkProvision, digest, durability, pack } from './verify.mjs';

export async function relay(url,host,client) {
  const sockets = new Set();
  const server = createServer(socket=>{
    if (socket.remoteAddress !== client) return socket.destroy();
    const upstream = createConnection({host:url.hostname, port:url.port});
    for (const stream of [socket,upstream]) {
      sockets.add(stream);
      stream.setNoDelay();
      stream.on('error',()=>stream.destroy());
      stream.on('close',()=>{
        sockets.delete(stream);
        socket.destroy();
        upstream.destroy();
      });
    }
    socket.pipe(upstream).pipe(socket);
  });
  server.listen(0,host);
  await once(server,'listening');
  return {
    url:'ws://'+host+':'+server.address().port+'/hirsel',
    async close() {
      const closed = once(server,'close');
      server.close();
      for (const s of sockets) s.destroy();
      await closed;
    },
  };
}

export function privateAddress(ip) {
  if (!isIPv4(ip)) return false;
  const [a,b] = ip.split('.').map(Number);
  return a===10 || a===192 && b===168 || a===172 && b>=16 && b<32 || a===100 && b>=64 && b<128;
}

async function worker() {
  const [role,started,peer] = process.argv.slice(2);
  const ip = process.env.SSH_CONNECTION.split(' ')[2];
  assert(privateAddress(ip),'need a private IPv4 address');
  const pins = JSON.parse(readFileSync('pins.json'));
  for (const place of ['leaderboard','rooms']) {
    if (role==='server') {
      assert.equal(digest(readFileSync(place+'/place')),pins.places[place],'wrong Place image');
      assert.equal(digest(readFileSync(place+'/issuer/public.jwks')),pins.issuers[place],'wrong issuer');
    } else {
      await import(resolve('sdk',place,'main/entries.js'));
      await import(resolve('sdk',place,'client/live.js'));
    }
  }
  const host = {hostname:os.hostname(),cpu_model:os.cpus()[0].model,cpus:os.availableParallelism(),
    memory_bytes:os.totalmem(),kernel:os.type()+' '+os.release()+' '+os.arch(),
    machine_sha256:digest(readFileSync('/etc/machine-id'))};
  const send = data=>console.log(JSON.stringify(data));
  if (started==='--check') return send({role,host,ip,pins});
  assert(privateAddress(peer) && ip!==peer,'need separate private IPv4 peers');
  const elapsed = ()=>os.uptime()-Number(started);
  send({started:role,host});
  const input = createInterface({input:process.stdin})[Symbol.asyncIterator]();
  for (;;) {
    const next = await input.next();
    if (next.done) return;
    const request = JSON.parse(next.value);
    const {nonce,place} = request;
    if (role==='client') {
      const {header,token} = request;
      const url = new URL(request.url);
      assert.equal(url.hostname,peer);
      assert.deepEqual(header.meta.environment.client_host,host);
      header.provision.client_load1 = os.loadavg()[0];
      checkProvision(header);
      header.rtt_ms = await probe(url);
      const events = [];
      let failure;
      try { await measure(header.trial,header.meta.config,{url,token},resolve('sdk'),events); }
      catch (error) { failure = String(error.message || error); }
      const data = pack(header,events);
      send({nonce:header.provision.nonce,elapsed:elapsed(),failure,sha256:digest(data),raw:data.toString('base64')});
      continue;
    }
    assert(['leaderboard','rooms'].includes(place));
    const endpoint = await directoryTarget(resolve(place));
    let route;
    try {
      route = await relay(endpoint.url,ip,peer);
      send({nonce,place,durability,url:route.url,load1:os.loadavg()[0],
        fresh_storage:true,storage_id:endpoint.storage_id,store:endpoint.store});
      const done = await input.next();
      assert.equal(done.value,nonce,'driver disconnected during trial');
    } finally {
      try { await route?.close(); }
      finally { await endpoint.close(); }
      rmSync(endpoint.cwd,{recursive:true});
    }
    send({closed:nonce,elapsed:elapsed()});
  }
}

if (import.meta.main) await worker();
