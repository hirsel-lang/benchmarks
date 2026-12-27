// Adapted from kybersql/bench/rooms/workload.mjs at 57afb854. See LICENSE-kyber.
import assert from "node:assert/strict";
export function fixture(count) {
  const rooms = Array.from({ length: count }, () => []);
  const authors = Array.from({ length: count * 10 + 1 }, (_, id) => ({ id, name: "author-" + id }));
  const messages = [];
  for (let author = 0; author < count * 10; author++) {
    for (let i = 0; i < 3; i++) {
      const room = (author + i * (count >= 1000 ? 317 : 3)) % count;
      const message = { id: messages.length, author, room, body: String(messages.length).padStart(64, "x") };
      messages.push(message);
      rooms[room].push(message);
    }
  }
  return { rooms, authors, messages };
}

export function roomOracle() {
  const { rooms, authors, messages } = fixture(1000);
  const current = new Map();
  const waiting = new Set();
  const expected = room => rooms[room].map(({ id, author, body }) =>
    ({ id, name: authors[author].name, body }));
  return {
    rename({ id, name }) {
      assert.equal(waiting.size, 0);
      authors[id].name = name;
      for (const msg of messages.slice(3 * id, 3 * id + 3)) waiting.add(msg.room);
      assert.equal(waiting.size, id === 10000 ? 0 : 3);
    },
    observe(room, rows) {
      if (current.has(room)) assert(waiting.delete(room), 'extra or unaffected room snapshot ' + room);
      assert.deepEqual(rows, expected(room), 'wrong room ' + room);
      current.set(room, rows);
    },
    get ready() { return current.size === rooms.length && waiting.size === 0; },
    finish() {
      assert(this.ready, 'missing room snapshots');
      for (let room = 0; room < rooms.length; ++room) assert.deepEqual(current.get(room), expected(room));
    },
  };
}
