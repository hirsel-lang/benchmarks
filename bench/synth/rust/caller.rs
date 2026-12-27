use super::{
    framing,
    scale::{self, Plan},
    seen::Table,
    Instant, Run,
};
#[derive(Clone, Copy, PartialEq)]
enum Stage {
    Fused,
    Runtime,
    Tagged,
    Standalone,
    Parse,
    Loop,
    Lookup,
    Math,
    Select,
}
use Stage::*;
enum Request {
    Entry(u64),
    Ignore,
}

fn read(b: &[u8], ids: &mut Vec<u64>) -> bool {
    framing::parse(b, |item| {
        ids.push(u64::from_le_bytes(item[..8].try_into().unwrap()))
    })
}
struct Shape {
    stage: Stage,
    n: usize,
}
impl Shape {
    fn values(&self, id: u64, p: &Plan, r: &mut Run) {
        if self.stage != Select {
            r.word(scale::ceil(id));
            r.word(scale::linear(id));
            if r.check {
                r.math += 2;
            }
        }
        if self.stage != Math {
            let packed = if self.stage == Runtime {
                p.pack(self.n, id as usize)
            } else if self.n == 1 {
                p.pack(1, id as usize)
            } else {
                p.pack(8, id as usize)
            };
            r.word(packed);
            if self.n == 1 {
                r.output.push(packed as u8);
            } else {
                r.output.extend(packed.to_le_bytes());
            }
            if r.check {
                for i in 0..self.n {
                    assert_ne!((packed >> (8 * i)) as u8, 0);
                    r.selected += 1;
                }
            }
        }
    }
    fn entry(&self, t: &mut Table, id: u64, pass: u64, p: &Plan, r: &mut Run) {
        let outcome = t.check(id);
        r.word(id);
        r.word(outcome);
        r.word(t.epoch);
        if r.check {
            assert_eq!((outcome, t.epoch), (pass, 1));
        }
        if outcome != 0 {
            if r.check {
                r.duplicates += 1;
            }
            return;
        }
        if self.stage != Lookup {
            self.values(id, p, r);
        }
    }
    fn dispatch(&self, t: &mut Table, q: Request, pass: u64, p: &Plan, r: &mut Run) {
        match q {
            Request::Entry(id) => self.entry(t, id, pass, p, r),
            Request::Ignore => (),
        }
    }
    fn apply(&self, t: &mut Table, ids: &[u64], plans: &[Plan], r: &mut Run) {
        for &id in ids {
            if r.check {
                r.accepted += 1;
            }
            let p = &plans[id as usize % 256];
            match self.stage {
                Parse | Loop => r.word(id),
                Math | Select => self.values(id, p, r),
                _ => {
                    for pass in 0..2 {
                        if self.stage == Tagged {
                            let q = if id == 0 {
                                Request::Ignore
                            } else {
                                Request::Entry(id)
                            };
                            self.dispatch(t, q, pass, p, r);
                        } else {
                            self.entry(t, id, pass, p, r);
                        }
                    }
                }
            }
        }
    }
}
pub fn run(name: &str, r: &mut Run) -> usize {
    let (a, rest) = name.split_once('/').unwrap();
    let (b, label) = rest.split_once('/').unwrap();
    let count = a.parse().unwrap();
    let n = b.parse().unwrap();
    assert!(matches!(count, 1 | 16) && matches!(n, 1 | 8));
    let stage = match label {
        "fused" => Fused,
        "runtime" => Runtime,
        "tagged" => Tagged,
        "standalone" => Standalone,
        "parse" => Parse,
        "loop" => Loop,
        "table" => Lookup,
        "math" => Math,
        "select" => Select,
        _ => panic!("unknown caller stage"),
    };
    let shape = Shape { stage, n };
    let mut t = Table::new(4096);
    let mut buffers = Vec::with_capacity(256);
    let mut plans = Vec::with_capacity(256);
    let mut prepared = Vec::with_capacity(256);
    let mut scratch = Vec::with_capacity(count);
    for i in 0..256 {
        buffers.push(framing::batch(i, count, i % 16 == 15));
        plans.push(Plan::new(i));
        let mut ids = Vec::with_capacity(count);
        if matches!(stage, Loop | Math | Select | Lookup) && !read(&buffers[i], &mut ids) {
            ids.clear();
        }
        prepared.push(ids);
    }
    let start = Instant::now();
    if stage == Standalone {
        for (b, ids) in buffers.iter().zip(&mut prepared) {
            let tick = r.tails.then(Instant::now);
            if !read(b, ids) {
                ids.clear();
            }
            if let Some(t) = tick {
                r.raw.push(t.elapsed().as_nanos());
            }
        }
    }
    for i in 0..256 {
        let tick = r.tails.then(Instant::now);
        let short = i % 16 == 15;
        let before = (r.check && short).then(|| t.clone());
        if matches!(stage, Standalone | Loop | Math | Select | Lookup) {
            if prepared[i].is_empty() {
                r.word(3);
            } else {
                shape.apply(&mut t, &prepared[i], &plans, r);
            }
        } else {
            scratch.clear();
            let ok = read(&buffers[i], &mut scratch);
            if r.check {
                assert_ne!(ok, short);
            }
            if ok {
                shape.apply(&mut t, &scratch, &plans, r);
            } else {
                r.word(3);
            }
        }
        if let Some(old) = before {
            assert!(old == t);
        }
        if let Some(t) = tick {
            r.raw.push(t.elapsed().as_nanos());
        }
    }
    r.ns = start.elapsed().as_nanos();
    if r.check {
        let total = 240 * count;
        let full = matches!(stage, Fused | Runtime | Tagged | Standalone);
        assert_eq!(r.accepted, total);
        assert_eq!(
            r.duplicates,
            if full || stage == Lookup { total } else { 0 }
        );
        assert_eq!(r.math, if full || stage == Math { 2 * total } else { 0 });
        assert_eq!(
            r.selected,
            if full || stage == Select {
                n * total
            } else {
                0
            }
        );
        assert_eq!(
            (r.output.len(), t.used, t.epoch),
            (r.selected, r.duplicates, 1)
        );
    }
    256
}
