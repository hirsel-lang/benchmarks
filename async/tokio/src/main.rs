use std::env;
use std::future::Future;
use std::io::{self, Write};
use std::pin::{pin, Pin};
use std::process;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::{Duration, Instant};

use tokio::runtime::Builder;
use tokio::sync::mpsc::error::TryRecvError;
use tokio::sync::{mpsc, oneshot};
use tokio::task::{JoinHandle, JoinSet};

const USAGE: i32 = 2;
const WRITE_ERR: i32 = 74;

fn parse_u64(arg: Option<&str>) -> Option<u64> {
    let s = arg?;
    if s.is_empty() || !s.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    s.parse::<u64>().ok()
}

fn next_rand(state: u64) -> u64 {
    state
        .wrapping_mul(6364136223846793005u64)
        .wrapping_add(1442695040888963407u64)
}

fn mix(acc: u64, value: u64) -> u64 {
    acc.wrapping_mul(1315423911u64)
        .wrapping_add(value ^ (acc >> 17))
}

struct NotifyOnFirstPending<'a, F> {
    fut: Pin<&'a mut F>,
    parked: &'a AtomicUsize,
    recorded: &'a mut bool,
}

impl<F: Future> Future for NotifyOnFirstPending<'_, F> {
    type Output = F::Output;

    fn poll(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Self::Output> {
        match self.fut.as_mut().poll(cx) {
            Poll::Ready(out) => Poll::Ready(out),
            Poll::Pending => {
                if !*self.recorded {
                    *self.recorded = true;
                    self.parked.fetch_add(1, Ordering::Relaxed);
                }
                Poll::Pending
            }
        }
    }
}

fn build_current_thread() -> tokio::runtime::Runtime {
    Builder::new_current_thread()
        .build()
        .expect("failed to build current_thread Tokio runtime")
}

fn build_current_thread_paused_time() -> tokio::runtime::Runtime {
    Builder::new_current_thread()
        .enable_time()
        .start_paused(true)
        .build()
        .expect("failed to build paused-time current_thread Tokio runtime")
}

fn build_multi_thread() -> tokio::runtime::Runtime {
    Builder::new_multi_thread()
        .build()
        .expect("failed to build multi_thread Tokio runtime")
}

// --- 1. Chained local spawn ---

async fn chain_local(depth: u64, acc: u64) -> u64 {
    if depth <= 1 {
        return acc + 1;
    }
    chain_local_spawn(depth - 1, acc + depth).await.unwrap()
}

fn chain_local_spawn(depth: u64, acc: u64) -> JoinHandle<u64> {
    tokio::spawn(async move {
        if depth <= 1 {
            acc + 1
        } else {
            chain_local_spawn(depth - 1, acc + depth).await.unwrap()
        }
    })
}

struct ChainOut {
    ops: u64,
    checksum: u64,
    total_ns: u64,
}

fn run_chained_local(depth: u64, rounds: u64) -> ChainOut {
    assert!(depth >= 1 && rounds >= 1);
    let want_round = depth * (depth + 1) / 2;
    let rt = build_current_thread();
    rt.block_on(async move {
        let mut checksum = 0u64;
        let start = Instant::now();
        for _ in 0..rounds {
            let got = chain_local(depth, 0).await;
            if got != want_round {
                panic!("chained spawn sum mismatch: got {got}, want {want_round}");
            }
            checksum = checksum.wrapping_add(got);
        }
        let total_ns = start.elapsed().as_nanos() as u64;
        ChainOut {
            ops: depth * rounds,
            checksum,
            total_ns,
        }
    })
}

// --- 2. Fan-in backpressure + optional mid-flight cancellation ---

struct AccountedToken {
    id: u64,
    delivered: bool,
    dropped: mpsc::Sender<u64>,
}

impl AccountedToken {
    fn new(id: u64, dropped: mpsc::Sender<u64>) -> Self {
        Self {
            id,
            delivered: false,
            dropped,
        }
    }

    fn consume(mut self) -> u64 {
        let id = self.id;
        self.delivered = true;
        id
    }
}

impl Drop for AccountedToken {
    fn drop(&mut self) {
        if !self.delivered {
            self.dropped
                .try_send(self.id)
                .expect("fanin drop log full or closed");
        }
    }
}

struct FaninOut {
    ops: u64,
    delivered: u64,
    cancelled: u64,
    checksum: u64,
    total_ns: u64,
}

fn run_fanin(cancel_mode: bool, producers: u64, msgs: u64, cap: u64, rounds: u64) -> FaninOut {
    assert!(producers >= 2 && producers % 2 == 0 && msgs >= 1 && cap >= 1 && rounds >= 1);
    let producers_usize = usize::try_from(producers).expect("producers fits usize");
    let cap_usize = usize::try_from(cap).expect("cap fits usize");
    let rt = build_current_thread();
    rt.block_on(async move {
        let mut total_delivered = 0u64;
        let mut total_cancelled = 0u64;
        let mut checksum = 0u64;
        let start = Instant::now();
        for _ in 0..rounds {
            if !cancel_mode {
                let (tx, mut rx) = mpsc::channel::<u64>(cap_usize);
                let mut workers = Vec::with_capacity(producers_usize);
                for p in 0..producers {
                    let ptx = tx.clone();
                    workers.push(tokio::spawn(async move {
                        let base = p * 1_000_000u64;
                        for seq in 0..msgs {
                            ptx.send(base + seq).await.unwrap();
                        }
                    }));
                }
                drop(tx);

                let mut next_seq = vec![0u64; producers_usize];
                let mut got = 0u64;
                let mut round_sum = 0u64;
                while let Some(v) = rx.recv().await {
                    let p = v / 1_000_000u64;
                    let seq = v % 1_000_000u64;
                    if p >= producers || seq != next_seq[p as usize] {
                        panic!("fanin clean sequence violation");
                    }
                    next_seq[p as usize] = seq + 1;
                    got += 1;
                    round_sum = round_sum.wrapping_add(v);
                }
                while let Some(w) = workers.pop() {
                    w.await.unwrap();
                }
                let want_msgs = producers * msgs;
                let want_sum = msgs * 1_000_000u64 * (producers * (producers - 1) / 2)
                    + producers * (msgs * (msgs - 1) / 2);
                if got != want_msgs || round_sum != want_sum {
                    panic!("fanin clean accounting mismatch");
                }
                total_delivered += got;
                checksum = checksum.wrapping_add(round_sum);
            } else {
                let (tx, mut rx) = mpsc::channel::<AccountedToken>(cap_usize);
                let (drop_tx, mut drop_rx) = mpsc::channel::<u64>(producers_usize * 2 + 8);
                let parked = Arc::new(AtomicUsize::new(0));
                let mut workers = Vec::with_capacity(producers_usize);
                for p in 0..producers {
                    let ptx = tx.clone();
                    let dtx = drop_tx.clone();
                    let parked_ref = Arc::clone(&parked);
                    workers.push(tokio::spawn(async move {
                        let base = p * 1_000_000u64;
                        let mut recorded_park = false;
                        for seq in 0..msgs {
                            let tok = AccountedToken::new(base + seq + 1, dtx.clone());
                            let res = if !recorded_park {
                                let fut = pin!(ptx.send(tok));
                                NotifyOnFirstPending {
                                    fut,
                                    parked: &parked_ref,
                                    recorded: &mut recorded_park,
                                }
                                .await
                            } else {
                                ptx.send(tok).await
                            };
                            if res.is_err() {
                                break;
                            }
                        }
                        if !recorded_park {
                            parked_ref.fetch_add(1, Ordering::Relaxed);
                        }
                    }));
                }
                drop(tx);

                while parked.load(Ordering::Relaxed) < producers_usize {
                    tokio::task::yield_now().await;
                }
                assert_eq!(rx.len(), cap_usize);

                let mut survivors = Vec::with_capacity(producers_usize / 2);
                let mut p_idx = producers;
                let mut cancelled_now = 0u64;
                while let Some(w) = workers.pop() {
                    p_idx -= 1;
                    if p_idx % 2 == 1 {
                        w.abort();
                        match w.await {
                            Err(err) if err.is_cancelled() => cancelled_now += 1,
                            _ => panic!("fanin blocked producer survived cancel"),
                        }
                    } else {
                        survivors.push(w);
                    }
                }
                assert_eq!(cancelled_now, producers / 2);

                let mut last_seq = vec![0u64; producers_usize];
                let mut even_delivered = 0u64;
                let mut round_even_sum = 0u64;
                while let Some(tok) = rx.recv().await {
                    let id = tok.consume();
                    let p = (id - 1) / 1_000_000u64;
                    let seq = (id - 1) % 1_000_000u64 + 1;
                    if p >= producers || seq != last_seq[p as usize] + 1 {
                        panic!("fanin cancel sequence violation");
                    }
                    last_seq[p as usize] = seq;
                    if p % 2 == 0 {
                        even_delivered += 1;
                        round_even_sum = round_even_sum.wrapping_add(id);
                    }
                }
                while let Some(s) = survivors.pop() {
                    s.await.unwrap();
                }
                drop(drop_tx);

                let want_even = (producers / 2) * msgs;
                if even_delivered != want_even {
                    panic!("fanin cancel lost survivor messages");
                }
                let mut dropped_now = 0u64;
                loop {
                    match drop_rx.try_recv() {
                        Ok(did) => {
                            let p = (did - 1) / 1_000_000u64;
                            let seq = (did - 1) % 1_000_000u64 + 1;
                            if p >= producers || p % 2 != 1 || seq != last_seq[p as usize] + 1 {
                                panic!("fanin cancel dropped token mismatch");
                            }
                            dropped_now += 1;
                        }
                        Err(TryRecvError::Disconnected) => break,
                        Err(TryRecvError::Empty) => panic!("fanin drop log stayed open"),
                    }
                }
                if dropped_now == 0 || dropped_now > producers / 2 {
                    panic!("fanin cancel dropped token count out of range");
                }
                total_delivered += even_delivered;
                total_cancelled += cancelled_now;
                checksum = checksum.wrapping_add(round_even_sum);
            }
        }
        let total_ns = start.elapsed().as_nanos() as u64;
        FaninOut {
            ops: total_delivered + total_cancelled,
            delivered: total_delivered,
            cancelled: total_cancelled,
            checksum,
            total_ns,
        }
    })
}

// --- 3. Virtual-clock timer ties & mid-tie cancellation ---

struct TimerWitness {
    log: mpsc::Sender<u64>,
    id: u64,
}

impl Drop for TimerWitness {
    fn drop(&mut self) {
        self.log
            .try_send(self.id)
            .expect("timer witness log full or closed");
    }
}

struct TimerOut {
    ops: u64,
    woken: u64,
    cancelled: u64,
    checksum: u64,
    total_ns: u64,
}

fn run_timer_ties(waiters: u64, buckets: u64, cancel_mod: u64, rounds: u64) -> TimerOut {
    assert!(waiters >= 2 && buckets >= 1 && cancel_mod >= 2 && rounds >= 1);
    let waiters_usize = usize::try_from(waiters).expect("waiters fits usize");
    let rt = build_current_thread_paused_time();
    rt.block_on(async move {
        let mut total_woken = 0u64;
        let mut total_cancelled = 0u64;
        let mut checksum = 0u64;
        let start = Instant::now();
        for round in 0..rounds {
            let base = tokio::time::Instant::now();
            let (log_tx, mut log_rx) = mpsc::channel::<u64>(waiters_usize + 8);
            let parked = Arc::new(AtomicUsize::new(0));
            let mut handles = Vec::with_capacity(waiters_usize);
            let mut want_woken_sum = 0u64;
            let mut want_cancelled = 0u64;
            let mut want_woken = 0u64;
            let mut rng = 20261225u64 + round * 997u64;
            for i in 0..waiters {
                rng = next_rand(rng);
                let bucket = rng % buckets + 1;
                let deadline = base + Duration::from_millis(bucket);
                let cancel_me = i % cancel_mod == 0;
                let wlog = log_tx.clone();
                let parked_ref = Arc::clone(&parked);
                let h = tokio::spawn(async move {
                    let _w = TimerWitness { log: wlog, id: i };
                    let mut recorded_park = false;
                    let sleep = pin!(tokio::time::sleep_until(deadline));
                    NotifyOnFirstPending {
                        fut: sleep,
                        parked: &parked_ref,
                        recorded: &mut recorded_park,
                    }
                    .await;
                    if !recorded_park {
                        parked_ref.fetch_add(1, Ordering::Relaxed);
                    }
                    i + 1
                });
                if cancel_me {
                    want_cancelled += 1;
                } else {
                    want_woken += 1;
                    want_woken_sum += i + 1;
                }
                handles.push((cancel_me, h));
            }
            drop(log_tx);

            while parked.load(Ordering::Relaxed) < waiters_usize {
                tokio::task::yield_now().await;
            }
            assert_eq!(tokio::time::Instant::now(), base);

            let mut kept = Vec::with_capacity(want_woken as usize);
            let mut cancelled_now = 0u64;
            while let Some((cancel_me, h)) = handles.pop() {
                if cancel_me {
                    h.abort();
                    match h.await {
                        Err(err) if err.is_cancelled() => cancelled_now += 1,
                        _ => panic!("timer tie cancel missed"),
                    }
                } else {
                    kept.push(h);
                }
            }
            if cancelled_now != want_cancelled {
                panic!("timer tie cancelled count mismatch");
            }
            assert_eq!(tokio::time::Instant::now(), base);

            let mut woken_now = 0u64;
            let mut woken_sum = 0u64;
            while let Some(h) = kept.pop() {
                woken_sum += h.await.unwrap();
                woken_now += 1;
            }
            if woken_now != want_woken || woken_sum != want_woken_sum {
                panic!("timer tie woken accounting mismatch");
            }

            let mut witness_n = 0u64;
            loop {
                match log_rx.try_recv() {
                    Ok(_) => witness_n += 1,
                    Err(TryRecvError::Disconnected) => break,
                    Err(TryRecvError::Empty) => panic!("timer tie witness channel stayed open"),
                }
            }
            if witness_n != waiters {
                panic!("timer tie leaked witness");
            }

            total_woken += woken_now;
            total_cancelled += cancelled_now;
            checksum = checksum.wrapping_add(woken_sum);
        }
        let total_ns = start.elapsed().as_nanos() as u64;
        TimerOut {
            ops: waiters * rounds,
            woken: total_woken,
            cancelled: total_cancelled,
            checksum,
            total_ns,
        }
    })
}

// --- 4. Binary fork-join task tree ---

async fn fork_node(depth: u64, node_id: u64) -> (u64, u64) {
    if depth <= 1 {
        return (1, node_id);
    }
    let left = fork_spawn(depth - 1, node_id * 2);
    let right = fork_spawn(depth - 1, node_id * 2 + 1);
    let (lc, ls) = left.await.unwrap();
    let (rc, rs) = right.await.unwrap();
    (1 + lc + rc, node_id + ls + rs)
}

fn fork_spawn(depth: u64, node_id: u64) -> JoinHandle<(u64, u64)> {
    tokio::spawn(async move {
        if depth <= 1 {
            return (1, node_id);
        }
        let left = fork_spawn(depth - 1, node_id * 2);
        let right = fork_spawn(depth - 1, node_id * 2 + 1);
        let (lc, ls) = left.await.unwrap();
        let (rc, rs) = right.await.unwrap();
        (1 + lc + rc, node_id + ls + rs)
    })
}

struct TreeOut {
    nodes_per_round: u64,
    ops: u64,
    checksum: u64,
    total_ns: u64,
}

fn run_fork_join(depth: u64, rounds: u64) -> TreeOut {
    assert!(depth >= 1 && depth <= 14 && rounds >= 1);
    let nodes_per_round = (1u64 << depth) - 1;
    let want_sum = nodes_per_round * (nodes_per_round + 1) / 2;
    let rt = build_current_thread();
    rt.block_on(async move {
        let mut checksum = 0u64;
        let start = Instant::now();
        for _ in 0..rounds {
            let (nodes, sum) = fork_node(depth, 1).await;
            if nodes != nodes_per_round || sum != want_sum {
                panic!("fork-join tree count or sum mismatch");
            }
            checksum = checksum.wrapping_add(sum);
        }
        let total_ns = start.elapsed().as_nanos() as u64;
        TreeOut {
            nodes_per_round,
            ops: nodes_per_round * rounds,
            checksum,
            total_ns,
        }
    })
}

// --- 5. Mixed token rings + concurrent CPU work ---

async fn ring_relay(back: oneshot::Sender<mpsc::Sender<u64>>, next: mpsc::Sender<u64>) {
    let (tx, mut rx) = mpsc::channel::<u64>(2);
    back.send(tx).expect("ring handshake receiver dropped");
    while let Some(tok) = rx.recv().await {
        if tok == 0 {
            let _ = next.send(0).await;
            return;
        }
        next.send(tok + 1).await.unwrap();
    }
}

fn cpu_compute(seed: u64, work: u64) -> u64 {
    let mut acc = seed + 1;
    for i in 0..work {
        acc = acc
            .wrapping_mul(1103515245u64)
            .wrapping_add(i + 12345u64);
    }
    acc
}

async fn run_one_ring(ring_id: u64, ring_size: u64, hops: u64, cpu_work: u64) -> (u64, u64) {
    let (head_tx, mut head_rx) = mpsc::channel::<u64>(2);
    let mut prev_tx = head_tx.clone();
    let mut links = Vec::with_capacity(ring_size as usize);
    for _ in 0..ring_size {
        let (back_tx, back_rx) = oneshot::channel::<mpsc::Sender<u64>>();
        let h = tokio::spawn(ring_relay(back_tx, prev_tx));
        let node_tx = back_rx.await.unwrap();
        links.push(h);
        prev_tx = node_tx;
    }
    let cpu = tokio::spawn(async move { cpu_compute(ring_id, cpu_work) });
    let mut tok = 1u64;
    for _ in 0..hops {
        prev_tx.send(tok).await.unwrap();
        tok = head_rx.recv().await.unwrap();
    }
    prev_tx.send(0).await.unwrap();
    if head_rx.recv().await.unwrap() != 0 {
        panic!("ring shutdown sentinel corrupted");
    }
    drop(prev_tx);
    drop(head_tx);
    while let Some(l) = links.pop() {
        l.await.unwrap();
    }
    let cpu_val = cpu.await.unwrap();
    let want_tok = 1 + hops * ring_size;
    if tok != want_tok {
        panic!("ring hop count mismatch");
    }
    (tok - 1, cpu_val)
}

struct RingOut {
    ops: u64,
    cpu_checksum: u64,
    checksum: u64,
    total_ns: u64,
}

fn run_mixed_ring(rings: u64, ring_size: u64, hops: u64, cpu_work: u64, rounds: u64) -> RingOut {
    assert!(rings >= 1 && ring_size >= 2 && hops >= 1 && rounds >= 1);
    let want_cpu_round = {
        let mut expected = 0u64;
        for r in 0..rings {
            expected ^= cpu_compute(r, cpu_work);
        }
        expected
    };
    let rt = build_multi_thread();
    rt.block_on(async move {
        let mut total_ops = 0u64;
        let mut total_cpu = 0u64;
        let mut checksum = 0u64;
        let start = Instant::now();
        for _ in 0..rounds {
            let mut set = JoinSet::new();
            for r in 0..rings {
                set.spawn(run_one_ring(r, ring_size, hops, cpu_work));
            }
            let mut round_ops = 0u64;
            let mut round_cpu = 0u64;
            for _ in 0..rings {
                let (ops_r, cpu_r) = set
                    .join_next()
                    .await
                    .expect("missing mixed ring completion")
                    .expect("mixed ring worker failed");
                round_ops += ops_r;
                round_cpu ^= cpu_r;
            }
            if round_ops != rings * ring_size * hops || round_cpu != want_cpu_round {
                panic!("mixed ring accounting or cpu checksum mismatch");
            }
            total_ops += round_ops;
            total_cpu = total_cpu.wrapping_add(round_cpu);
            checksum = mix(checksum, round_ops ^ round_cpu);
        }
        let total_ns = start.elapsed().as_nanos() as u64;
        RingOut {
            ops: total_ops,
            cpu_checksum: total_cpu,
            checksum,
            total_ns,
        }
    })
}

fn unsupported(reason: &str) -> ! {
    let _ = writeln!(io::stderr(), "unsupported: {reason}");
    process::exit(USAGE);
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let mode = match args.first().map(String::as_str) {
        Some(m) => m,
        None => process::exit(USAGE),
    };

    let line = match mode {
        "chained" => {
            let Some(kind) = args.get(1).map(String::as_str) else {
                process::exit(USAGE);
            };
            let (Some(depth), Some(rounds)) = (
                parse_u64(args.get(2).map(String::as_str)),
                parse_u64(args.get(3).map(String::as_str)),
            ) else {
                process::exit(USAGE);
            };
            match kind {
                "local" => {
                    let r = run_chained_local(depth, rounds);
                    format!(
                        "{{\"mode\":\"chained\",\"kind\":\"local\",\"depth\":{depth},\"rounds\":{rounds},\"ops\":{},\"checksum\":{},\"total_ns\":{}}}",
                        r.ops, r.checksum, r.total_ns
                    )
                }
                "unit" => unsupported(
                    "chained unit measures Hirsel isolated-unit spawn (task.spawn_unit), which has no Tokio equivalent",
                ),
                _ => process::exit(USAGE),
            }
        }
        "fanin" => {
            let Some(variant) = args.get(1).map(String::as_str) else {
                process::exit(USAGE);
            };
            let (Some(producers), Some(msgs), Some(cap), Some(rounds)) = (
                parse_u64(args.get(2).map(String::as_str)),
                parse_u64(args.get(3).map(String::as_str)),
                parse_u64(args.get(4).map(String::as_str)),
                parse_u64(args.get(5).map(String::as_str)),
            ) else {
                process::exit(USAGE);
            };
            let cancel_mode = match variant {
                "clean" => false,
                "cancel" => true,
                _ => process::exit(USAGE),
            };
            let r = run_fanin(cancel_mode, producers, msgs, cap, rounds);
            format!(
                "{{\"mode\":\"fanin\",\"variant\":\"{variant}\",\"producers\":{producers},\"msgs\":{msgs},\"cap\":{cap},\"rounds\":{rounds},\"ops\":{},\"delivered\":{},\"cancelled\":{},\"checksum\":{},\"total_ns\":{}}}",
                r.ops, r.delivered, r.cancelled, r.checksum, r.total_ns
            )
        }
        "timer-ties" => {
            let (Some(waiters), Some(buckets), Some(cancel_mod), Some(rounds)) = (
                parse_u64(args.get(1).map(String::as_str)),
                parse_u64(args.get(2).map(String::as_str)),
                parse_u64(args.get(3).map(String::as_str)),
                parse_u64(args.get(4).map(String::as_str)),
            ) else {
                process::exit(USAGE);
            };
            let r = run_timer_ties(waiters, buckets, cancel_mod, rounds);
            format!(
                "{{\"mode\":\"timer-ties\",\"waiters\":{waiters},\"buckets\":{buckets},\"rounds\":{rounds},\"ops\":{},\"woken\":{},\"cancelled\":{},\"checksum\":{},\"total_ns\":{}}}",
                r.ops, r.woken, r.cancelled, r.checksum, r.total_ns
            )
        }
        "fork-join" => {
            let (Some(depth), Some(rounds)) = (
                parse_u64(args.get(1).map(String::as_str)),
                parse_u64(args.get(2).map(String::as_str)),
            ) else {
                process::exit(USAGE);
            };
            let r = run_fork_join(depth, rounds);
            format!(
                "{{\"mode\":\"fork-join\",\"depth\":{depth},\"rounds\":{rounds},\"nodes_per_round\":{},\"ops\":{},\"checksum\":{},\"total_ns\":{}}}",
                r.nodes_per_round, r.ops, r.checksum, r.total_ns
            )
        }
        "mixed-ring" => {
            let (Some(rings), Some(ring_size), Some(hops), Some(cpu_work), Some(rounds)) = (
                parse_u64(args.get(1).map(String::as_str)),
                parse_u64(args.get(2).map(String::as_str)),
                parse_u64(args.get(3).map(String::as_str)),
                parse_u64(args.get(4).map(String::as_str)),
                parse_u64(args.get(5).map(String::as_str)),
            ) else {
                process::exit(USAGE);
            };
            let r = run_mixed_ring(rings, ring_size, hops, cpu_work, rounds);
            format!(
                "{{\"mode\":\"mixed-ring\",\"rings\":{rings},\"ring_size\":{ring_size},\"hops\":{hops},\"rounds\":{rounds},\"ops\":{},\"cpu_checksum\":{},\"checksum\":{},\"total_ns\":{}}}",
                r.ops, r.cpu_checksum, r.checksum, r.total_ns
            )
        }
        "slot-churn" => unsupported(
            "slot-churn requires non-aborting JoinSet::remove(id) -> JoinHandle, JoinHandle reinsertion, and ABA generational slot rejection, which tokio::task::JoinSet does not provide",
        ),
        "smoke" | "heavy" => unsupported(
            "composite smoke/heavy modes invoke unsupported chained unit and slot-churn kernels; run the comparable single-kernel modes individually",
        ),
        _ => process::exit(USAGE),
    };

    if writeln!(io::stdout().lock(), "{line}").is_err() {
        process::exit(WRITE_ERR);
    }
}
