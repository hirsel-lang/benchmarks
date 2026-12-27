//! store-bench Tier 1a reference model: redb's `benchmark()` op list replayed on a
//! `BTreeMap<Vec<u8>, Vec<u8>>` with the same `fastrand` stream (seed 3).
//!
//! It is the per-phase oracle. After every phase that changes state it prints one JSON line
//! with the entry count and the FP1 digest (METHOD.md). Its `final` line must equal the `final`
//! line of every engine; the per-phase lines localise a Hirsel mismatch to one phase.
//! `--scale N` divides the workload constants exactly as the Store Makefile does for a scaled
//! smoke build of redb-bench; scale 1 is redb's workload.

use sha2::{Digest, Sha256};
use std::collections::BTreeMap;

const KEY_SIZE: usize = 24;
const VALUE_SIZE: usize = 150;
const RNG_SEED: u64 = 3;

struct Consts {
    bulk: usize,
    sorted: usize,
    individual: usize,
    nosync: usize,
    batch_writes: usize,
    batch_size: usize,
    pop_removals: usize,
    reads: usize,
    scans: usize,
}

fn consts(scale: usize) -> Consts {
    // Same divisions as target/judge redb-scale (max(1, x / scale)).
    let d = |x: usize| std::cmp::max(1, x / scale);
    Consts {
        bulk: d(5_000_000),
        sorted: d(1_000_000),
        individual: d(1_000),
        nosync: d(50_000),
        batch_writes: d(100),
        batch_size: 1000,
        pop_removals: d(500_000),
        reads: d(1_000_000),
        scans: d(500_000),
    }
}

fn random_pair(rng: &mut fastrand::Rng) -> ([u8; KEY_SIZE], Vec<u8>) {
    let mut key = [0u8; KEY_SIZE];
    rng.fill(&mut key);
    let mut value = vec![0u8; VALUE_SIZE];
    rng.fill(&mut value);
    (key, value)
}

fn fp1(map: &BTreeMap<Vec<u8>, Vec<u8>>) -> String {
    let mut h = Sha256::new();
    for (k, v) in map {
        h.update((k.len() as u32).to_le_bytes());
        h.update(k);
        h.update((v.len() as u32).to_le_bytes());
        h.update(v);
    }
    h.finalize().iter().map(|b| format!("{b:02x}")).collect()
}

/// What one reader must hand back: the rows and an ordered fold of each value's first word.
fn seen<'a>(values: impl Iterator<Item = &'a Vec<u8>>) -> String {
    let (mut rows, mut fold) = (0u64, 0u64);
    for v in values {
        let word = u64::from_le_bytes(v[..8].try_into().unwrap());
        rows += 1;
        fold = fold.wrapping_mul(0x9e37_79b9_7f4a_7c15).wrapping_add(word);
    }
    format!("\"{rows} rows, fold {fold:016x}\"")
}

fn emit_reads(phase: &str, readers: Vec<String>) {
    println!(
        "{{\"engine\":\"model\",\"phase\":\"{phase}\",\"kind\":\"reads\",\"reads\":[{}]}}",
        readers.join(",")
    );
}

/// The read phases: three passes of point reads and of 10-row scans, then every element read
/// once by 4, 8, 16 and 32 threads, each over its own part of the stream.
fn emit_read_phases(map: &BTreeMap<Vec<u8>, Vec<u8>>, c: &Consts, elements: usize) {
    let stream: Vec<Vec<u8>> = {
        let mut r = fastrand::Rng::with_seed(RNG_SEED);
        (0..elements.max(c.reads).max(c.scans))
            .map(|_| random_pair(&mut r).0.to_vec())
            .collect()
    };
    let gets = |keys: &[Vec<u8>]| seen(keys.iter().map(|k| &map[k]));
    emit_reads("random reads", vec![gets(&stream[..c.reads]); 3]);
    let scans = seen(
        stream[..c.scans]
            .iter()
            .flat_map(|k| map.range(k.clone()..).take(10).map(|(_, v)| v)),
    );
    emit_reads("random range reads", vec![scans; 3]);
    for threads in [4, 8, 16, 32] {
        let each = elements / threads;
        emit_reads(
            &format!("random reads ({threads} threads)"),
            (0..threads).map(|i| gets(&stream[i * each..][..each])).collect(),
        );
    }
}

fn emit(phase: &str, map: &BTreeMap<Vec<u8>, Vec<u8>>, affected: u64) {
    println!(
        "{{\"engine\":\"model\",\"phase\":\"{phase}\",\"count\":{},\"affected\":{affected},\"fp1_sha256\":\"{}\"}}",
        map.len(),
        fp1(map)
    );
}

fn main() {
    let mut scale = 1usize;
    let mut it = std::env::args().skip(1);
    while let Some(a) = it.next() {
        match a.as_str() {
            "--scale" => scale = it.next().unwrap().parse().unwrap(),
            other => panic!("unknown argument {other}"),
        }
    }
    let c = consts(scale);
    let mut map: BTreeMap<Vec<u8>, Vec<u8>> = BTreeMap::new();
    let mut rng = fastrand::Rng::with_seed(RNG_SEED);
    let mut put = |map: &mut BTreeMap<Vec<u8>, Vec<u8>>, rng: &mut fastrand::Rng| {
        let (k, v) = random_pair(rng);
        map.insert(k.to_vec(), v);
    };

    for _ in 0..c.bulk {
        put(&mut map, &mut rng);
    }
    emit("bulk load", &map, c.bulk as u64);
    for _ in 0..c.individual {
        put(&mut map, &mut rng);
    }
    emit("individual writes", &map, c.individual as u64);
    for _ in 0..c.batch_writes * c.batch_size {
        put(&mut map, &mut rng);
    }
    emit("small batch writes", &map, (c.batch_writes * c.batch_size) as u64);
    for _ in 0..c.nosync {
        put(&mut map, &mut rng);
    }
    emit("nosync writes", &map, c.nosync as u64);

    let elements = c.bulk + c.individual + c.batch_size * c.batch_writes + c.nosync;
    assert_eq!(map.len(), elements, "a key collided");
    emit_read_phases(&map, &c, elements);

    // removals: the first elements/2 keys of a fresh stream
    let deletes = elements / 2;
    {
        let mut r = fastrand::Rng::with_seed(RNG_SEED);
        for _ in 0..deletes {
            let (k, _) = random_pair(&mut r);
            map.remove(&k[..]);
        }
    }
    emit("removals", &map, deletes as u64);

    // retain: keep entries at even positions in key order
    let mut counter = 0u64;
    let before = map.len();
    map.retain(|_, _| {
        let keep = counter % 2 == 0;
        counter += 1;
        keep
    });
    let removed = (before - map.len()) as u64;
    emit("retain", &map, removed);
    for _ in 0..removed {
        put(&mut map, &mut rng);
    }
    emit("retain repopulate", &map, removed);

    // extract_if over [0x55;24, 0xAA;24): remove odd positions within the range
    let lo = vec![0x55u8; KEY_SIZE];
    let hi = vec![0xAAu8; KEY_SIZE];
    let in_range: Vec<Vec<u8>> = map.range(lo..hi).map(|(k, _)| k.clone()).collect();
    let mut extracted = 0u64;
    for (i, k) in in_range.iter().enumerate() {
        if i % 2 == 1 {
            map.remove(k);
            extracted += 1;
        }
    }
    emit("extract_if", &map, extracted);
    for _ in 0..extracted {
        put(&mut map, &mut rng);
    }
    emit("extract_if repopulate", &map, extracted);

    // pop: alternate pop_first / pop_last
    for i in 0..c.pop_removals {
        if i % 2 == 0 {
            map.pop_first().unwrap();
        } else {
            map.pop_last().unwrap();
        }
    }
    emit("pop", &map, c.pop_removals as u64);
    for _ in 0..c.pop_removals {
        put(&mut map, &mut rng);
    }
    emit("pop repopulate", &map, c.pop_removals as u64);

    // sorted inserts: keys [0xFF;24] ++ be(i), values continue the stream
    for i in 0..c.sorted as u64 {
        let mut key = [0xFFu8; KEY_SIZE + 8];
        key[KEY_SIZE..].copy_from_slice(&i.to_be_bytes());
        let mut value = vec![0u8; VALUE_SIZE];
        rng.fill(&mut value);
        map.insert(key.to_vec(), value);
    }
    emit("sorted inserts", &map, c.sorted as u64);
    emit("final", &map, 0);
}
