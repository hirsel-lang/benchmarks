use super::{Instant, Run};
type Key = [u64; 4];

#[derive(Clone, PartialEq)]
pub struct Table {
    cap: usize,
    pub epoch: u64,
    pub used: usize,
    slots: Vec<(u64, usize)>,
    keys: Vec<Key>,
}
fn key(id: u64) -> Key {
    [id, 0, 0, 0]
}
impl Table {
    pub fn new(cap: usize) -> Self {
        Self {
            cap,
            epoch: 1,
            used: 0,
            slots: vec![(0, 0); 4 * cap],
            keys: vec![key(0); 2 * cap],
        }
    }
    fn probe(&self, k: Key, stamp: u64) -> (bool, usize) {
        let size = self.cap * 2;
        let base = stamp as usize % 2 * size;
        let id = k[0];
        let home = if id < 4 * self.cap as u64 {
            id
        } else {
            (id ^ (id >> 32)).wrapping_mul(11400714819323198485) >> 32
        };
        let mut i = home as usize % size;
        while self.slots[base + i].0 == stamp {
            if self.keys[self.slots[base + i].1] == k {
                return (true, base + i);
            }
            i = (i + 1) % size;
        }
        (false, base + i)
    }
    fn visit(&mut self, k: Key, insert: bool) -> u64 {
        let (hit, mut at) = self.probe(k, self.epoch);
        if hit {
            return 1;
        }
        if self.epoch > 1 && self.probe(k, self.epoch - 1).0 {
            return 2;
        }
        if !insert {
            return 3;
        }
        if self.used == self.cap {
            self.epoch += 1;
            self.used = 0;
            at = self.probe(k, self.epoch).1;
        }
        let ix = self.epoch as usize % 2 * self.cap + self.used;
        self.keys[ix] = k;
        self.slots[at] = (self.epoch, ix);
        self.used += 1;
        0
    }
    pub fn check(&mut self, id: u64) -> u64 {
        self.visit(key(id), true)
    }
}
pub fn run(name: &str, r: &mut Run) -> usize {
    let (size, kind) = name.split_once('/').unwrap();
    let cap: usize = size.parse().unwrap();
    assert!(matches!(cap, 4096 | 65536));
    let mut t = Table::new(cap);
    let paired = matches!(kind, "rotation" | "collision" | "suffix" | "sparse");
    assert!(paired || matches!(kind, "first" | "current" | "previous" | "miss"));
    let n = if kind == "rotation" {
        4 * cap + 2
    } else if paired {
        2 * cap
    } else {
        cap
    };
    let keys: Vec<_> = (0..n)
        .map(|i| {
            let j = if paired { i / 2 } else { i } as u64;
            match kind {
                "collision" => key(17 + j - j % 2 + j % 2 * 2 * cap as u64),
                "suffix" => [17 + j - j % 2, j, j + 1, j + 2],
                "sparse" => key((17 + j) * 4294967311),
                _ => key(17 + j),
            }
        })
        .collect();
    if matches!(kind, "current" | "previous" | "miss") {
        for j in 0..cap {
            assert_eq!(t.check(17 + j as u64), 0);
        }
        if kind != "current" {
            assert_eq!(t.check(17 + cap as u64), 0);
        }
    }
    let miss = kind == "miss";
    let start = Instant::now();
    for (i, &input) in keys.iter().enumerate() {
        let tick = r.tails.then(Instant::now);
        let k = if miss {
            key((18 + cap + i) as u64)
        } else {
            input
        };
        let outcome = t.visit(k, !miss);
        r.word(outcome);
        r.word(t.epoch);
        if r.check {
            let expected = match kind {
                "previous" => 2,
                "miss" => 3,
                "current" => 1,
                _ if paired => (i % 2) as u64,
                _ => 0,
            };
            assert_eq!(outcome, expected);
            assert_eq!(
                t.epoch,
                if miss || kind == "previous" {
                    2
                } else if paired {
                    1 + (i / 2 / cap) as u64
                } else {
                    1
                }
            );
            r.trace.extend(k[0].to_le_bytes());
            r.trace.extend(k[3].to_le_bytes());
        }
        if let Some(t) = tick {
            r.raw.push(t.elapsed().as_nanos());
        }
    }
    r.ns = start.elapsed().as_nanos();
    if kind == "rotation" {
        assert_eq!(t.visit(key(17), false), 3);
        assert_eq!(t.visit(key(17 + cap as u64), false), 2);
    }
    n
}
