import { setTimeout as sleep, setImmediate as tick } from 'node:timers/promises';
import { trace } from './trace.mjs';
import { connect } from './client.mjs';

async function pause(ms) {
  const end = performance.now()+ms;
  do { await sleep(Math.ceil(end-performance.now())); } while (performance.now()<end);
}

export async function measure(t,c,endpoint,sdk,events) {
  const state = trace(t,c);
  let failed, client, seq = 0, wake;
  const failure = Promise.withResolvers();
  failure.promise.catch(()=>{});
  function fail(error) {
    failed ??= error;
    failure.reject(error);
    wake?.();
  }
  async function timed(task, label, timeout=30000) {
    const timer = setTimeout(()=>fail(new Error('timeout: '+label)),timeout);
    try { return await Promise.race([task(),failure.promise]); }
    finally { clearTimeout(timer); }
  }
  function record(event) {
    if (failed) throw failed;
    event.at ??= performance.now();
    events.push(event);
    state.apply(event,true);
    wake?.();
    return event;
  }
  async function waitForResult() {
    while (!state.ready) {
      if (failed) throw failed;
      await new Promise(resolve=>{wake=resolve;});
      wake = undefined;
    }
  }
  async function send(writer,at) {
    const e = record({type:'send',seq:++seq,writer,at});
    const value = await client.call(e.writer,e.entry,e.input);
    record({type:'ack',seq:e.seq,value});
  }
  async function paced(p,start) {
    const tasks = new Set();
    for (let slot=0; slot<p.count; ++slot) {
      const due = start+slot*1000/p.rate;
      while (performance.now() < due) {
        const left = due-performance.now();
        if (left > 1.2) await sleep(Math.max(1,Math.floor(left-1)));
        else await tick();
      }
      if (failed) throw failed;
      const at = performance.now();
      if (state.pending >= (t.maxPending ?? 64)) record({type:'skip',reason:'backpressure',at});
      else if (at >= due+Math.max(1,1000/p.rate)) record({type:'skip',reason:'late',at});
      else {
        const task = send(0,at).catch(fail).finally(()=>tasks.delete(task));
        tasks.add(task);
      }
    }
    await Promise.all(tasks);
  }
  async function phase(p,index) {
    if (p.rate) await pause(t.rates ? 200 : 100);
    const bytes = () => p.kind === 'wire' ? client.bytes() : undefined;
    const start = record({type:'begin',index,bytes:bytes()}).at;
    if (p.rate) await paced(p,start);
    else if (t.workload === 'contention') {
      await Promise.all(Array.from({length:t.writers},async (_,writer)=>{
        for (let n=0;;n++) {
          const at = performance.now();
          if (p.count ? n===10 : at>=start+p.ms) break;
          await send(writer,at);
        }
      }));
    } else {
      for (let i=0;;++i) {
        if (p.count && i>=p.count) break;
        if (p.pause) await pause(p.pause);
        const at = performance.now();
        if (p.ms && at>=start+p.ms) break;
        await send(0,at);
        await waitForResult();
        if (t.op || (t.workload==='rooms' && p.kind!=='unseen')) await pause(20);
      }
    }
    record({type:'drain'});
    if (t.workload==='contention' && t.queries) await pause(p.kind==='warmup' ? 150 : 250);
    do {
      await waitForResult();
      const left = state.quietUntil-performance.now();
      if (left<=0) break;
      await sleep(Math.ceil(left));
    } while (true);
    record({type:'end',bytes:bytes()});
  }
  try {
    client = await timed(()=>connect(endpoint,t,sdk,fail,record),'connect and seed',180000);
    await timed(()=>client.subscribe(record),'initial subscriptions',100000);
    if (t.workload === 'unwatched_overhead' && t.queries) await sleep(100);
    for (const [index,p] of state.plan.entries())
      await timed(()=>phase(p,index),p.kind,30000+(p.ms ?? 0)+(p.count ?? 0)*(p.pause ?? 0));
    await timed(()=>pause(t.rates ? 200 : 250),'settle');
    record({type:'finish'});
  } finally { await client?.close(); }
}
