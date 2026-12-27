# workerd churn subject. `workerd serve config.capnp --directory-path do=DIR
# --socket-addr http=HOST:PORT` stores every Durable Object's SQLite database under DIR.
using Workerd = import "/workerd/workerd.capnp";

const config :Workerd.Config = (
  services = [
    (name = "main", worker = .churn),
    (name = "do", disk = (writable = true)),
  ],
  sockets = [(name = "http", address = "127.0.0.1:8787", http = (), service = "main")],
);

const churn :Workerd.Worker = (
  modules = [(name = "worker.js", esModule = embed "worker.js")],
  compatibilityDate = "2026-11-01",
  durableObjectNamespaces = [
    (className = "Actor", uniqueKey = "actor-churn-actor", enableSql = true),
  ],
  durableObjectStorage = (localDisk = "do"),
  bindings = [(name = "ACTOR", durableObjectNamespace = "Actor")],
);
