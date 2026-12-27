//! keynote2 transfers on the official SpacetimeDB Rust SDK against the attested upstream module.
//!
//!   keynote2-spacetimedb seed|run|verify|dump [--url ws://127.0.0.1:3300] [--confirmed true|false] ...
//!
//! One connection per client, Compression::None, confirmed reads unless `--confirmed false`.
//! Every connection runs `run_async` on one shared Tokio runtime of `--io-threads` workers.
//! A transfer is acknowledged when its `transfer_then` callback reports the reducer committed.

mod module_bindings;

use keynote2_ops::{self as ops, Args, Finished, Plan, Session, fail, json_string};
use module_bindings::*;
use sha2::{Digest, Sha256};
use spacetimedb_sdk::{Compression, DbContext, Table};
use std::path::Path;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::{Duration, Instant};
use tokio::runtime::Handle;

const DATABASE: &str = "test-1";
const WAIT: Duration = Duration::from_secs(120);

fn connect(io: &Handle, url: &str, confirmed: bool) -> Result<Arc<DbConnection>, String> {
    let _inside = io.enter();
    let (ok, connected) = channel();
    let refused = ok.clone();
    let conn = DbConnection::builder()
        .with_uri(url)
        .with_database_name(DATABASE)
        .with_compression(Compression::None)
        .with_confirmed_reads(confirmed)
        .on_connect(move |_, _, _| drop(ok.send(Ok(()))))
        .on_connect_error(move |_, e| drop(refused.send(Err(format!("connect {e:?}")))))
        .build()
        .map_err(|e| format!("build {e:?}"))?;
    let conn = Arc::new(conn);
    let pump = conn.clone();
    io.spawn(async move { pump.run_async().await });
    connected.recv_timeout(WAIT).map_err(|e| format!("connect {e}"))??;
    Ok(conn)
}

fn class(result: Result<Result<(), String>, spacetimedb_sdk::__codegen::InternalError>) -> Result<(), String> {
    match result {
        Ok(Ok(())) => Ok(()),
        Ok(Err(message)) => Err(format!("reducer {message}")),
        Err(e) => Err(format!("internal {e:?}")),
    }
}

struct Client {
    conn: Arc<DbConnection>,
    finished: Sender<Finished>,
    inbox: Receiver<Finished>,
}

impl Session for Client {
    fn start(&mut self, tag: u64, from: u32, to: u32) -> Result<(), String> {
        let finished = self.finished.clone();
        self.conn
            .reducers
            .transfer_then(from, to, 1, move |_, result| drop(finished.send((tag, class(result)))))
            .map_err(|e| format!("send {e:?}"))
    }

    fn poll(&mut self, until: Instant, done: &mut Vec<Finished>) {
        if let Ok(first) = self.inbox.recv_timeout(until.saturating_duration_since(Instant::now())) {
            done.push(first);
            done.extend(self.inbox.try_iter());
        }
    }
}

/// Every account row once the subscription to the table is applied, in id order.
fn balances(io: &Handle, url: &str, confirmed: bool) -> Vec<Accounts> {
    let conn = connect(io, url, confirmed).unwrap_or_else(|e| fail(&e));
    let (applied, wait) = channel();
    let failed = applied.clone();
    conn.subscription_builder()
        .on_applied(move |_| drop(applied.send(Ok(()))))
        .on_error(move |_, e| drop(failed.send(Err(format!("subscribe {e:?}")))))
        .subscribe(["SELECT * FROM accounts"]);
    wait.recv_timeout(WAIT).unwrap_or_else(|e| fail(&format!("subscribe {e}"))).unwrap_or_else(|e| fail(&e));
    let mut rows: Vec<Accounts> = conn.db.accounts().iter().collect();
    rows.sort_by_key(|row| row.id);
    drop(conn.disconnect());
    rows
}

fn totals(io: &Handle, url: &str, confirmed: bool, initial: i64) -> String {
    let rows = balances(io, url, confirmed);
    let mut digest = Sha256::new();
    for row in &rows {
        digest.update(row.id.to_le_bytes());
        digest.update((row.balance as u64).to_le_bytes());
    }
    let hex: String = digest.finalize().iter().map(|b| format!("{b:02x}")).collect();
    let sum: i128 = rows.iter().map(|row| row.balance as i128).sum();
    let min = rows.iter().map(|row| row.balance).min().unwrap_or(0);
    let changed = rows.iter().filter(|row| row.balance != initial).count();
    format!(
        "{{\"totals\": {{\"count\": \"{}\", \"sum\": \"{sum}\", \"min\": \"{min}\", \"changed\": \"{changed}\", \
         \"checksum\": \"{hex}\"}}}}",
        rows.len()
    )
}

fn seed(io: &Handle, url: &str, confirmed: bool, accounts: u32, initial: i64) {
    let conn = connect(io, url, confirmed).unwrap_or_else(|e| fail(&e));
    let (finished, wait) = channel();
    conn.reducers
        .seed_then(accounts, initial, move |_, result| drop(finished.send(class(result))))
        .unwrap_or_else(|e| fail(&format!("seed {e:?}")));
    wait.recv_timeout(WAIT).unwrap_or_else(|e| fail(&format!("seed {e}"))).unwrap_or_else(|e| fail(&e));
    drop(conn.disconnect());
}

fn dump(io: &Handle, url: &str, confirmed: bool, accounts: u32, out: &Path) {
    let rows = balances(io, url, confirmed);
    if rows.len() != accounts as usize || rows.iter().enumerate().any(|(i, row)| row.id as usize != i) {
        fail(&format!("{} rows are not accounts 0..{accounts}", rows.len()));
    }
    let bytes: Vec<u8> = rows.iter().flat_map(|row| (row.balance as u64).to_le_bytes()).collect();
    write(out, &bytes);
}

fn run(io: &Handle, url: &str, confirmed: bool, initial: i64, args: &Args) {
    let plan = Plan::from(args);
    let pairs = ops::Pairs::uniform(plan.accounts, args.number("pairs", 10_000_000));
    let mut outcome = ops::run(&plan, &pairs, |_| {
        let (finished, inbox) = channel();
        Ok(Client { conn: connect(io, url, confirmed)?, finished, inbox })
    });
    let verify = if plan.gate.is_none() { totals(io, url, confirmed, initial) } else { "null".into() };
    let out = format!(
        "{{\"connector\": \"spacetimedb\", \"driver\": \"rust-sdk\", \"sdk\": \"spacetimedb-sdk 2.16.3\", \
         \"label\": {}, \"accounts\": {}, \"initial_balance\": \"{initial}\", \"stdb_compression\": \"none\", \
         \"requested_confirmed_reads\": {confirmed}, \"io_threads\": {}, \"pipelined\": {}, \"max_inflight_per_worker\": {}, \
         \"result\": {}, \"verify\": {verify}}}\n",
        json_string(if confirmed { "spacetimedb:confirmed" } else { "spacetimedb:unconfirmed" }),
        plan.accounts,
        args.number::<usize>("io-threads", 4),
        plan.depth > 1,
        plan.depth,
        outcome.result_json(&plan),
    );
    outcome.write_deltas(&plan);
    write(&plan.out, out.as_bytes());
}

fn write(path: &Path, bytes: &[u8]) {
    std::fs::write(path, bytes).unwrap_or_else(|e| fail(&format!("{}: {e}", path.display())));
}

fn main() {
    let args = Args::parse();
    let url = args.text("url", "ws://127.0.0.1:3300");
    let confirmed = match args.text("confirmed", "true").as_str() {
        "true" => true,
        "false" => false,
        _ => fail("--confirmed true|false"),
    };
    let accounts: u32 = args.number("accounts", 100_000);
    let initial: i64 = args.number("initial", 1_000_000_000);
    let io_threads: usize = args.number("io-threads", 4);
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .worker_threads(io_threads)
        .build()
        .unwrap_or_else(|e| fail(&format!("runtime {e}")));
    let io = runtime.handle();
    match args.text("phase", "").as_str() {
        "seed" => {
            seed(io, &url, confirmed, accounts, initial);
            println!("{{\"seeded\": {}}}", totals(io, &url, confirmed, initial));
        }
        "verify" => println!("{{\"verified\": {}}}", totals(io, &url, confirmed, initial)),
        "dump" => dump(io, &url, confirmed, accounts, &args.path("out").unwrap_or_else(|| fail("--out"))),
        "run" => run(io, &url, confirmed, initial, &args),
        _ => fail("phase seed|run|verify|dump"),
    }
}
