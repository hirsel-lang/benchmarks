use std::hint::black_box;
use std::sync::mpsc::{sync_channel, TryRecvError, TrySendError};
use std::thread;

const SIZE: u64 = 10_000_000;
const SENDERS: u64 = 4;
const CAPACITY: usize = 1024;

struct Ticket {
    id: u64,
}
fn filtered(n: u64, hashed: bool) -> (u64, u64) {
    let mut visits = 0;
    let mut sum = 0;
    for i in 1..n + 1 {
        visits += 1;
        if if hashed {
            i * 89_478_611 % 97 < 60
        } else {
            i % 2 == 0
        } {
            sum += i * 3;
        }
    }
    (visits, sum)
}
fn array_sum(values: &[u64]) -> (u64, u64) {
    let mut visits = 0;
    let sum = values
        .iter()
        .copied()
        .inspect(|_| visits += 1)
        .filter(|x| x % 2 == 0)
        .map(|x| x * 3)
        .sum();
    (visits, sum)
}
fn find_tail(n: u64) -> (u64, u64) {
    let mut visits = 0;
    for i in 0..n {
        visits += 1;
        if i > 9_999_997 {
            return (visits, i);
        }
    }
    (visits, u64::MAX)
}
fn producer_split(n: u64, consumer: impl Fn(u64) -> u64) -> (u64, u64) {
    let mut visits = 0;
    let sum = (1..n + 1)
        .inspect(|_| visits += 1)
        .filter(|x| x % 2 == 0)
        .map(consumer)
        .sum();
    (visits, sum)
}
fn channel_pump<T: Send + 'static>(
    n: u64,
    make: impl Fn(u64) -> T,
    take: impl Fn(T) -> u64,
) -> (u64, u64, u64) {
    let (tx, rx) = sync_channel::<T>(CAPACITY);
    let mut sent = 0;
    let mut got = 0;
    let mut sum = 0;
    let mut full = 0;
    while got < n {
        for _ in 0..128 {
            if sent == n {
                break;
            }
            match tx.try_send(make(sent)) {
                Ok(()) => sent += 1,
                Err(TrySendError::Full(item)) => {
                    assert_eq!(take(item), sent);
                    full += 1;
                    break;
                }
                Err(TrySendError::Disconnected(_)) => panic!("disconnected"),
            }
        }
        for _ in 0..4 {
            match rx.try_recv() {
                Ok(item) => {
                    let id = take(item);
                    assert_eq!(id, got);
                    sum += id;
                    got += 1;
                }
                Err(TryRecvError::Empty) => assert_eq!(got, n),
                Err(TryRecvError::Disconnected) => panic!("disconnected"),
            }
        }
    }
    drop(tx);
    assert!(matches!(rx.try_recv(), Err(TryRecvError::Disconnected)));
    assert_eq!(sent, got);
    (got, sum, full)
}
fn effect_rendezvous(n: u64, receive: impl Fn(&mut u64, u64)) -> (u64, u64) {
    let mut sum = 0;
    let mut visits = 0;
    for i in 0..n {
        receive(&mut sum, i);
        visits += 1;
    }
    (visits, sum)
}
fn fan_in(n: u64) -> (u64, u64, u64) {
    let (tx, rx) = sync_channel::<u64>(CAPACITY);
    let mut jobs = Vec::new();
    for lane in 0..SENDERS {
        let t = tx.clone();
        jobs.push(thread::spawn(move || {
            let mut sent = 0;
            let mut id = lane;
            while id < n {
                t.send(id).unwrap();
                sent += 1;
                id += SENDERS;
            }
            sent
        }));
    }
    drop(tx);
    let mut got = 0;
    let mut sum = 0;
    let mut next: Vec<_> = (0..SENDERS).collect();
    while let Ok(id) = rx.recv() {
        let lane = (id % SENDERS) as usize;
        assert!(id < n && next[lane] == id);
        next[lane] += SENDERS;
        sum += id;
        got += 1;
    }
    let producers = jobs.len() as u64;
    let sent: u64 = jobs.into_iter().map(|j| j.join().unwrap()).sum();
    assert_eq!(got, sent);
    assert_eq!(sent, n);
    (got, sum, producers)
}
fn main() {
    let args: Vec<_> = std::env::args().collect();
    assert_eq!(args.len(), 3);
    let row = args[1].as_str();
    let n: u64 = args[2].parse().unwrap();
    assert!(n <= SIZE && (!row.ends_with("-literal") || n == SIZE));
    let data: Vec<_> = if row == "fms-array" {
        (1..n + 1).collect()
    } else {
        vec![]
    };
    let scan = |(v, s): (u64, u64)| (v, s, 0, 0, 0);
    let pump = |(p, s, f): (u64, u64, u64)| (p, s, p, 1, f);
    let start = std::time::Instant::now();
    let (visits, checksum, packets, producers, full) = black_box(match row {
        "fms-range-literal" => scan(filtered(SIZE, false)),
        "fms-range-opaque" => scan(filtered(n, false)),
        "fms-array" => scan(array_sum(&data)),
        "fms-hash-literal" => scan(filtered(SIZE, true)),
        "fms-hash-opaque" => scan(filtered(n, true)),
        "find-tail-literal" => scan(find_tail(SIZE)),
        "find-tail-opaque" => scan(find_tail(n)),
        "producer-split-literal" => scan(producer_split(SIZE, |i| i * 3)),
        "producer-split-opaque" => scan(producer_split(n, |i| i * 3)),
        "chan-throughput" => pump(channel_pump(n, |id| id, |x| x)),
        "chan-custody" => pump(channel_pump(n, |id| Ticket { id }, |x| x.id)),
        "effect-rendezvous" => scan(effect_rendezvous(n, |sum, x| *sum += x)),
        "chan-fan-in" => {
            let (p, s, j) = fan_in(n);
            (p, s, p, j, 0)
        }
        _ => std::process::exit(2),
    });
    let kernel_ns = start.elapsed().as_nanos();
    println!("{{\"row\":\"{row}\",\"n\":{n},\"visits\":{visits},\"checksum\":{checksum},\"packets\":{packets},\"producers\":{producers},\"full\":{full},\"kernel_ns\":{kernel_ns}}}");
}
