//! Rust side of the substrate comparison bench. Identical workloads to
//! bench/*.goose — same op counts, same data shapes, CSV output.
//! Run: cargo run --release --bin bench

use std::collections::BTreeMap;
use std::hash::{BuildHasher, Hasher};
use std::time::Instant;

struct Lcg(u64);
impl Lcg {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        self.0 >> 11
    }
}

fn word(i: u64, len: usize) -> Vec<u8> {
    // pseudo-words of `len` lowercase letters, deterministic per i
    let mut g = Lcg(i.wrapping_mul(env_u64("WORD_SEED_MUL", 2654435761)));
    (0..len).map(|_| b'a' + (g.next() % 26) as u8).collect()
}

fn bench_ac() {
    let mut pats: Vec<Vec<u8>> = Vec::new();
    for i in 0..500u64 { pats.push(word(i, 4 + (i % 12) as usize)); }
    let t0 = Instant::now();
    let ac = aho_corasick::AhoCorasick::builder()
        .match_kind(aho_corasick::MatchKind::Standard)
        .build(&pats)
        .unwrap();
    let build_ns = t0.elapsed().as_nanos() as u64;

    // 1 MiB haystack of the pattern words + filler
    let mut hay: Vec<u8> = Vec::with_capacity(1 << 20);
    let mut g = Lcg(env_u64("AC_HAY_SEED", 7));
    while hay.len() < (1 << 20) {
        if g.next() % 4 == 0 { hay.extend_from_slice(&pats[(g.next() % 500) as usize]); }
        else { hay.push(b'x'); }
    }
    let t0 = Instant::now();
    let mut hits = 0u64;
    for _ in 0..10 { hits += ac.find_overlapping_iter(&hay).collect::<Vec<_>>().len() as u64; }
    let scan_ns = t0.elapsed().as_nanos() as u64;
    println!("ac_build_ns,{}", build_ns);
    println!("ac_scan_ns,{}", scan_ns);
    println!("ac_hits,{}", hits);
}

fn bench_hash() {
    let n = 1_000_000u64;
    let mut keys: Vec<Vec<u8>> = Vec::with_capacity(n as usize);
    for i in 0..n { keys.push(word(i, 8 + (i % 24) as usize)); }

    let rs = ahash::RandomState::with_seeds(0, 0, 0, 0);
    let t0 = Instant::now();
    let mut sink = 0u64;
    for k in &keys {
        let mut h = rs.build_hasher();
        h.write(k);
        sink ^= h.finish();
    }
    let ah_ns = t0.elapsed().as_nanos() as u64;

    let t0 = Instant::now();
    let mut sink2 = 0u64;
    for k in &keys {
        let mut h = rustc_hash::FxHasher::default();
        h.write(k);
        sink2 ^= h.finish();
    }
    let fx_ns = t0.elapsed().as_nanos() as u64;
    println!("ahash_ns,{}\nfxhash_ns,{}", ah_ns, fx_ns);
    println!("hash_sink,{}:{}", sink, sink2);
}

fn bench_btree() {
    let n = 200_000u64;
    let mut m = BTreeMap::new();
    let mut g = Lcg(env_u64("BT_SEED", 0x9e3779b97f4a7c15));
    let t0 = Instant::now();
    for _ in 0..n { m.insert(g.next() % (n * 4), g.next()); }
    let ins_ns = t0.elapsed().as_nanos() as u64;

    let t0 = Instant::now();
    let mut hit = 0u64;
    for _ in 0..n { if m.get(&(g.next() % (n * 4))).is_some() { hit += 1; } }
    let get_ns = t0.elapsed().as_nanos() as u64;

    let t0 = Instant::now();
    let mut rm = 0u64;
    for _ in 0..env_u64("RM_ITERS", n / 2) { if m.remove(&(g.next() % (n * 4))).is_some() { rm += 1; } }
    let rm_ns = t0.elapsed().as_nanos() as u64;

    let t0 = Instant::now();
    let mut sum = 0u64;
    for (k, v) in m.range(..) { sum = sum.wrapping_add(*k ^ *v); }
    let it_ns = t0.elapsed().as_nanos() as u64;
    println!("bt_insert_ns,{}\nbt_get_ns,{}\nbt_remove_ns,{}\nbt_iter_ns,{}", ins_ns, get_ns, rm_ns, it_ns);
    println!("bt_sink,{}:{}:{}", hit, rm, sum);
}

fn env_u64(k: &str, d: u64) -> u64 { std::env::var(k).ok().map(|v| v.parse().unwrap()).unwrap_or(d) }

fn main() {
    bench_ac();
    bench_hash();
    bench_btree();
}
