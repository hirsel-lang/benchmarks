import assert from 'node:assert/strict';
import { channel } from 'node:diagnostics_channel';
import { pathToFileURL } from 'node:url';
import { join } from 'node:path';
import { seeds, seedReceipt } from './seed.mjs';

export async function connect(endpoint, t, sdk, fail, record) {
  const load = path => import(pathToFileURL(join(sdk,t.place,path)));
  const { Client } = await load('client/live.js');
  const { MemoryStorage } = await load('client/memory.js');
  const { bind, identity, kind, stub, want } = await load('main/entries.js');
  assert.equal(identity.n_place,134217728n,'wrong SDK Place allowance');
  const clients = [], subscriptions = new Map(), sockets = [];
  let payload = 0, closed = false, stopObserving, restore;
  const network = channel('net.client.socket');
  const track = ({socket}) => sockets.push(socket);
  async function close() {
    closed = true;
    network.unsubscribe(track);
    stopObserving?.();
    for (const {sub} of subscriptions.values()) sub.unsubscribe();
    await Promise.all(clients.map(c=>c.close()));
  }
  async function open(observer = false) {
    let opened = false;
    const client = await Client.open({
      url:endpoint.url.href, identity, kinds:kind, stubs:stub, wants:want, storage:new MemoryStorage(),
      credential:async () => new TextEncoder().encode(endpoint.token),
      socket:(url,protocols) => {
        if (opened) fail(new Error('unexpected WebSocket reconnect'));
        opened = true;
        const socket = new WebSocket(url,protocols);
        if (observer) socket.addEventListener('message', ({data}) => {
          payload += typeof data === 'string' ? Buffer.byteLength(data) : data.byteLength ?? data.size;
        });
        socket.addEventListener('close', e=>{ if (!closed) fail(new Error('socket closed '+e.code)); });
        socket.addEventListener('error', ()=>{ if (!closed) fail(new Error('socket error')); });
        return socket;
      },
    });
    clients.push(client);
    await client.whenReady();
    client.observeState(state=>{
      if (!closed && state !== 'Ready') fail(new Error('lost ready state: '+state));
    });
    // Each generated change callback scans the whole batch. Dispatch once for
    // all handles and record resets separately from ordinary changes.
    if (observer) stopObserving = client.observe(unit=>{
      if (closed) return;
      try {
        if (unit.tag === 'Gap') {
          assert(!unit.scopeChanged && unit.after != null,'observer scope changed or missing version');
          const keys = unit.handles.map(handle=>subscriptions.get(handle).key);
          record({type:'gap',after:String(unit.after),keys});
          // The SDK has already invalidated these instances. Reinstall them
          // in the same bounded batches as initial registration. Sending all
          // 1,000 together can overflow Runner's publisher inbox.
          if (t.queries>64) restore();
          return;
        }
        if (unit.tag === 'Ended') throw new Error('subscription ended: '+JSON.stringify(unit.reason,(_,v)=>typeof v === 'bigint'?String(v):v));
        if (unit.tag !== 'Batch') return;
        for (const {handle,change} of unit.content) {
          const watch = subscriptions.get(handle);
          assert(watch,'unknown subscription handle '+handle);
          // An unversioned restored SDK cache value is not a server delivery.
          if (!watch.sub.current()) {
            assert.equal(unit.version,undefined,'noncurrent server publication');
            continue;
          }
          watch.update(change.replaced);
        }
      } catch (error) { fail(error); }
    });
    return bind(client);
  }
  try {
    const writers = [];
    for (let i=0; i<t.writers; i++) writers.push((await open()).call.modules.main.entries);
    async function call(writer,name,input) {
      if (name === 'update_unwatched') input = {...input,val:BigInt(input.val)};
      const result = await writers[writer][name](input);
      if (result.tag !== 'Returned' || result.value.tag !== 'Ok')
        throw new Error(name+' refused: '+(result.value?.value?.tag ?? result.value?.tag ?? result.tag));
      const value = result.value.value;
      return typeof value === 'bigint' ? Number(value) : value;
    }
    for (const [entry,input] of seeds(t)) {
      const value = await call(0,entry,input);
      assert.equal(value,input.count ?? input.rows.length,'wrong seed receipt');
      record({type:'seed',receipt:seedReceipt(entry,input,value)});
    }
    if (t.op) network.subscribe(track);
    const entries = t.queries ? (await open(true)).subscribeDecoded.modules.main.entries : null;
    async function subscribe(emit) {
      function watch(key) {
        const [name,input] = t.place === 'leaderboard' ? ['top_scores',{league:7,limit:t.size ?? 10}]
          : t.workload === 'contention' ? ['owner_items',{owner:key}] : ['room_messages',{room:key}];
        const initial = Promise.withResolvers();
        const sub = entries[name](input);
        function update(complete) {
          const acc = sub.value();
          assert.equal(acc.tag,'Ready','subscription '+name+' '+key+' is not ready');
          const at = performance.now();
          const rows = name === 'owner_items' ? acc.value.map(({id,val})=>({id,val:Number(val)})) : acc.value;
          emit({type:'snapshot',key,rows,at,complete});
          initial.resolve();
        }
        assert(!subscriptions.has(sub.id),'duplicate subscription handle');
        subscriptions.set(sub.id,{key,sub,update,cancel:initial.resolve});
        return initial.promise;
      }
      let generation = 0;
      async function register(epoch) {
        for (let start=0; start<t.queries; start+=64) {
          if (epoch !== generation || closed) return;
          await Promise.all(Array.from({length:Math.min(t.queries-start,64)},(_,i)=>watch(start+i)));
        }
      }
      restore = () => {
        for (const {sub,cancel} of subscriptions.values()) {
          sub.unsubscribe();
          cancel();
        }
        subscriptions.clear();
        register(++generation).catch(fail);
      };
      await register(generation);
    }
    return {call,subscribe,close,bytes:()=>({sockets:sockets.length,tcp:sockets[0]?.bytesRead,ws:payload})};
  } catch (error) {
    await close();
    throw error;
  }
}
