// Rivet adapter: one RivetKit actor per key, driven through the RivetKit client's
// connection (`handle.connect()`), as rivet.dev/actors/docs/clients/javascript shows.
// The rivetkit package resolves from actor-churn/apps/rivet.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";

const require = createRequire(new URL("../apps/rivet/package.json", import.meta.url));
const { createClient } = await import(pathToFileURL(require.resolve("rivetkit/client")).href);
const { version } = JSON.parse(readFileSync(
  new URL("../apps/rivet/node_modules/rivetkit/package.json", import.meta.url), "utf8"));

export default {
  protocol: `rivetkit/${version} BARE actor connection over WebSocket`,

  async init({ target }) {
    return createClient(target);
  },

  async open(client, key) {
    const conn = client.churn.getOrCreate([key]).connect();
    await conn.ready;
    return conn;
  },

  async write(conn, row, value) {
    await conn.putRow(row, value);
  },

  read(conn, row) {
    return conn.getRow(row);
  },

  async retire(conn) {
    try {
      await conn.retire();
    } finally {
      await conn.dispose();
    }
  },
};
