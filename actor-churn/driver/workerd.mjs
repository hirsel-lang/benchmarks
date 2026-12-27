// workerd adapter: one WebSocket per actor to the Worker, which forwards it to the actor's
// Durable Object (apps/workerd/worker.js). A write is acknowledged by the object's {"k"} reply.
let next = 0;

function request({ ws, waiting }, message) {
  const k = next++;
  return new Promise((resolve, reject) => {
    ws.send(JSON.stringify({ k, ...message }));
    waiting.set(k, { resolve, reject });
  });
}

export default {
  protocol: "WebSocket (RFC 6455), JSON text frames {k,row,value} -> {k}",

  async init({ target }) {
    const base = new URL(target);
    base.protocol = base.protocol === "https:" ? "wss:" : "ws:";
    return { base };
  },

  async open({ base }, key) {
    const ws = new WebSocket(new URL(`/actor/${encodeURIComponent(key)}`, base));
    const waiting = new Map();
    ws.addEventListener("message", (e) => {
      const { k, value } = JSON.parse(e.data);
      waiting.get(k)?.resolve(value);
      waiting.delete(k);
    });
    ws.addEventListener("close", () => {
      for (const w of waiting.values()) w.reject(new Error("socket closed"));
      waiting.clear();
    });
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", () => reject(new Error("socket error")), { once: true });
    });
    return { ws, waiting };
  },

  write(session, row, value) {
    return request(session, { row, value });
  },

  read(session, row) {
    return request(session, { row, read: true });
  },

  async retire({ ws }) {
    ws.close(1000, "retired");
  },
};
