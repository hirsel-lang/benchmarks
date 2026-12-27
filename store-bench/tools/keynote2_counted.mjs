// Run a fixed transfer cohort through the same generated bindings and packed SDK as keynote 2.
import assert from 'node:assert/strict';
import {createHash, randomBytes} from 'node:crypto';
import {createInterface} from 'node:readline';
import {pathToFileURL} from 'node:url';
import {resolve} from 'node:path';

const calls = 4096;
const initial = 1_000_000_000n;
const accounts = calls * 2;
const [bindings, sdk, inflightText] = process.argv.slice(2);
const inflight = Number(inflightText);
assert.ok(Number.isSafeInteger(inflight) && inflight > 0);
const path = name => pathToFileURL(resolve(bindings, name)).href;
const {Client} = await import(pathToFileURL(resolve(sdk, 'client.js')).href);
const {MemoryStorage} = await import(pathToFileURL(resolve(sdk, 'memory.js')).href);
const {bind, identity, kind, want} = await import(path('entries.js'));
const {Frame} = await import(path('frame.js'));

async function open() {
  const credential = randomBytes(16);
  const client = await Client.open({
    url: 'ws://127.0.0.1:4110/hirsel',
    frame: Frame,
    wants: want,
    kinds: kind,
    identity,
    credential: async () => credential,
    storage: new MemoryStorage(),
  });
  await client.whenReady();
  return {client, api: bind(client).call.main};
}

function returned(result) {
  assert.equal(result.tag, 'Returned');
  assert.equal(result.value.tag, 'Ok');
  return result.value.value;
}

const input = createInterface({input: process.stdin})[Symbol.asyncIterator]();
const {client, api} = await open();
try {
  assert.equal(returned(await api.seed({start: 0, count: accounts, balance: initial})), accounts);
  console.log('ready');
  assert.equal((await input.next()).value, 'start');
  let next = 0;
  await Promise.all(Array.from({length: inflight}, async () => {
    while (next < calls) {
      const from = 2 * next++;
      returned(await api.transfer({from_id: from, to_id: from + 1, amount: 1n}));
    }
  }));
  console.log('settled');
  assert.equal((await input.next()).value, 'verify');
  const digest = createHash('sha256');
  for (let id = 0; id < accounts; id++) {
    const balance = returned(await api.get_account(id));
    const expected = initial + (id % 2 ? 1n : -1n);
    assert.equal(balance.tag, 'Some');
    assert.equal(balance.value, expected, `account ${id}`);
    digest.update(`${id}=${balance.value}\n`);
  }
  assert.deepEqual(returned(await api.verify(initial)), {
    count: BigInt(accounts), changed: BigInt(accounts), min: initial - 1n, sum: initial * BigInt(accounts),
  });
  console.log(JSON.stringify({acks: calls, balances_sha256: digest.digest('hex')}));
} finally {
  await client.close();
  await input.return();
}
