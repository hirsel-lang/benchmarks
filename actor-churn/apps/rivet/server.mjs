// RivetKit 3.1.2 churn actor, written from rivet.dev/actors/docs (quickstart, sqlite,
// lifecycle). One actor per key with a 16-row SQLite table; `retire` puts it to sleep.
import { actor, setup } from "rivetkit";
import { db } from "rivetkit/db";

export const churn = actor({
  db: db({
    onMigrate: async (db) => {
      await db.execute(
        "CREATE TABLE IF NOT EXISTS rows (id INTEGER PRIMARY KEY, value TEXT NOT NULL)",
      );
    },
  }),
  actions: {
    putRow: async (c, id, value) => {
      await c.db.execute(
        "INSERT INTO rows (id, value) VALUES (?, ?) " +
          "ON CONFLICT(id) DO UPDATE SET value = excluded.value",
        id,
        value,
      );
      return id;
    },
    getRow: async (c, id) => {
      const rows = await c.db.execute("SELECT value FROM rows WHERE id = ?", id);
      return rows[0]?.value ?? null;
    },
    retire: (c) => {
      c.sleep();
    },
  },
});

export const registry = setup({ use: { churn } });
registry.start();
