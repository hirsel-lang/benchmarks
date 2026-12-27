// workerd churn actor: one SQLite-backed Durable Object per key, reached by one WebSocket per
// actor. Written from the workerd.capnp schema shipped in npm workerd and the public Durable
// Objects documentation (WebSocket hibernation API, `ctx.storage.sql`).
import { DurableObject } from "cloudflare:workers";

export class Actor extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    ctx.blockConcurrencyWhile(async () => {
      ctx.storage.sql.exec(
        "CREATE TABLE IF NOT EXISTS rows (id INTEGER PRIMARY KEY, value TEXT NOT NULL)",
      );
    });
  }

  async fetch(request) {
    if (request.headers.get("Upgrade") !== "websocket") {
      return new Response("expected a WebSocket upgrade", { status: 426 });
    }
    const [client, server] = Object.values(new WebSocketPair());
    this.ctx.acceptWebSocket(server);
    return new Response(null, { status: 101, webSocket: client });
  }

  // One message per write: {"k": n, "row": id, "value": text}. The reply {"k": n} is sent
  // after the upsert; the output gate holds it until the write is durable.
  async webSocketMessage(ws, message) {
    const { k, row, value, read } = JSON.parse(message);
    if (read) {
      const result = this.ctx.storage.sql.exec("SELECT value FROM rows WHERE id = ?", row);
      ws.send(JSON.stringify({ k, value: result.toArray()[0]?.value ?? null }));
      return;
    }
    this.ctx.storage.sql.exec(
      "INSERT INTO rows (id, value) VALUES (?, ?) " +
        "ON CONFLICT(id) DO UPDATE SET value = excluded.value",
      row,
      value,
    );
    ws.send(JSON.stringify({ k }));
  }

  async webSocketClose(ws, code) {
    ws.close(code, "closed");
  }
}

export default {
  async fetch(request, env) {
    const m = new URL(request.url).pathname.match(/^\/actor\/([^/]+)$/);
    if (!m) return new Response("not found", { status: 404 });
    return env.ACTOR.get(env.ACTOR.idFromName(decodeURIComponent(m[1]))).fetch(request);
  },
};
