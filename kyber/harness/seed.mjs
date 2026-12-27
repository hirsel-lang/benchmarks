import { createHash } from 'node:crypto';
import { fixture } from './oracle-rooms.mjs';
import { scores } from './workloads/leaderboard.mjs';
import { players } from './workloads/wire.mjs';

export function* seeds(t) {
  function* batches(entry,rows) {
    for (let i=0; i<rows.length; i+=250) yield [entry,{rows:rows.slice(i,i+250)}];
  }
  if (t.place === 'leaderboard') yield* batches('seed_scores',t.op ? players() : scores());
  else if (t.workload === 'contention') {
    for (let start_id=1; start_id<=10000; start_id+=1000)
      yield ['seed_watched_items',{start_id,count:1000,owners:1000}];
  } else {
    const {authors,messages} = fixture(1000);
    yield* batches('seed_authors',authors);
    yield* batches('seed_messages',messages);
    if (t.workload === 'unwatched_overhead') yield ['seed_unwatched',{count:1000}];
  }
}
export function seedReceipt(entry,input,value = input.count ?? input.rows.length) {
  return {entry,value,input_sha256:createHash('sha256').update(JSON.stringify(input)).digest('hex')};
}
