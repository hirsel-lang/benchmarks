// Hirsel adapter: one class child Place per actor, reached through the Hub's `POST /actor`
// (places.ensure, then places.expose) and driven by the TypeScript SDK that the pinned release
// generates (`hirsel sdk ts`), over its Runner WebSocket subprotocol.
//
// HIRSEL_SDK names the generated `sdk/` directory (with `client/` and `main/`). HIRSEL_EDGE is
// the host's public listener, as `address:port`. It speaks plain HTTP: the host runs as it would
// behind a proxy that terminates TLS, and each request keeps the actor's public name in `Host`.
import { connect } from "node:net";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const sdk = process.env.HIRSEL_SDK;
if (!sdk) throw new Error("HIRSEL_SDK must name the generated sdk/ directory");
const edge = process.env.HIRSEL_EDGE;
if (!edge) throw new Error("HIRSEL_EDGE must name the host's public listener");
const load = (p) => import(pathToFileURL(join(sdk, p)).href);
const { Client } = await load("client/live.js");
const { MemoryStorage } = await load("client/memory.js");
const { subprotocol } = await load("client/protocol/frame.js");
const { bind, identity, kind, stub, want } = await load("main/entries.js");

const ORIGIN = "https://hub.churn.test";

// Keep the published Hub and actor names in Host while dialing their loopback listeners.
// Node ignores Host overrides, and a port in the URL would be sent in Host.
await fetch("data:,");
const Agent = globalThis[Symbol.for("undici.globalDispatcher.1")].constructor;
function listener(host, port) {
  return new Agent({
    connect(_target, done) {
      const socket = connect({ host, port: Number(port), noDelay: true });
      socket.once("error", done).once("connect", () => {
        socket.off("error", done);
        done(null, socket);
      });
    },
  });
}
const dispatcher = listener(...edge.split(":"));

// Settles when the host has admitted the connection, or with the reason that it did not.
const admitted = (client) => new Promise((resolve, reject) => {
  let stop = () => {};
  const see = (state, code) => {
    if (state === "Connecting") return;
    stop();
    if (state === "Ready") resolve(); else reject(new Error(`connection ${state} (close ${code})`));
  };
  stop = client.observeState(see);
  see(client.state);
});

export default {
  protocol: subprotocol,

  async init({ target, recordSocket, recordAdmission }) {
    const { hostname, port } = new URL(target);
    return { hub: listener(hostname, port || 80), recordSocket, recordAdmission, nextSocket: 0 };
  },

  async open(target, key) {
    const { hub, recordSocket } = target;
    const r = await fetch("http://hub.churn.test/actor", {
      dispatcher: hub,
      method: "POST", headers: { "x-actor-key": key },
    });
    if (!r.ok) throw new Error(`ensure ${r.status} ${await r.text()}`);
    const { url, credential } = await r.json();
    if (!credential) throw new Error("Hub omitted the actor credential");
    target.recordAdmission?.(key);
    const token = new TextEncoder().encode(credential);
    const client = await Client.open({
      url, wants: want, kinds: kind, identity, stubs: stub,
      credential: async () => token,
      storage: new MemoryStorage(),
      socket: (url, protocols) => {
        const id = target.nextSocket++;
        const socket = new WebSocket(url, { protocols, headers: { origin: ORIGIN }, dispatcher });
        if (recordSocket) {
          socket.addEventListener("open", () => recordSocket(key, id, "open", socket.protocol));
          socket.addEventListener("error", (event) => recordSocket(key, id, "error", event.message));
          socket.addEventListener("close", (event) => recordSocket(key, id, "close", [event.code, event.reason]));
        }
        return socket;
      },
    });
    try {
      await admitted(client);
    } catch (error) {
      await client.close();
      throw error;
    }
    return { client, api: bind(client) };
  },

  async write({ api }, row, value) {
    const outcome = await api.call.modules.main.entries.put_row([row, value]);
    if (outcome.tag !== "Returned") throw new Error(`put_row ${outcome.tag}`);
  },

  async read({ api }, row) {
    return await new Promise((resolve, reject) => {
      let sub;
      let done = false;
      const finish = (fn, arg) => {
        if (done) return;
        done = true;
        sub?.unsubscribe();
        fn(arg);
      };
      const check = () => {
        const acc = sub.value();
        if (acc.tag === "Ready") {
          const v = acc.value;
          finish(resolve, v.tag === "Some" ? v.value : null);
        } else if (acc.tag === "Ended") {
          finish(reject, new Error("get_row subscription ended"));
        }
      };
      sub = api.subscribeDecoded.modules.main.entries.get_row(
        row,
        check,
        (reason) => finish(reject, new Error(`get_row ended: ${JSON.stringify(reason)}`)),
      );
      check();
    });
  },

  async retire({ client }) {
    await client.close();
  },
};
