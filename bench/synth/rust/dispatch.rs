use super::{Instant, Run};
#[derive(Clone, Copy)]
enum Op {
    Add,
    Subtract,
    Multiply,
    Xor,
    Shift,
    Swap,
    Store,
    Wide,
    Select,
}
use Op::*;

struct State {
    a: u64,
    b: u64,
    cells: Vec<u64>,
}
impl State {
    fn step(&mut self, op: Op, x: u64) -> u64 {
        match op {
            Add => {
                self.a = self.a.wrapping_add(x);
                0
            }
            Subtract => {
                self.b = self.b.wrapping_sub(x);
                1
            }
            Multiply => {
                self.a = self.a.wrapping_mul(x | 1);
                2
            }
            Xor => {
                self.a ^= self.b;
                3
            }
            Shift => {
                self.b = self.b.rotate_right(7);
                4
            }
            Swap => {
                std::mem::swap(&mut self.a, &mut self.b);
                5
            }
            Store => {
                self.cells[x as usize % 64] = self.a;
                6
            }
            Wide => {
                let product = self.a as u128 * 1_000_000_007;
                self.a = (product / 1_000_000_009) as u64 ^ (product % 1_000_000_009) as u64;
                7
            }
            Select => {
                self.a ^= self.cells[(self.b ^ x) as usize % 64];
                8
            }
        }
    }
}

pub fn run(name: &str, r: &mut Run) -> usize {
    let extra = match name {
        "control" => Add,
        "wide-arith" => Wide,
        "select" => Select,
        _ => panic!("unknown operation"),
    };
    let kinds = [Add, Subtract, Multiply, Xor, Shift, Swap, Store, extra];
    let ops: Vec<_> = (0..4096u64)
        .map(|i| {
            let x = (i + 1).wrapping_mul(11400714819323198485);
            (kinds[((i + (x >> 61)) % 8) as usize], x)
        })
        .collect();
    let mut s = State {
        a: 17,
        b: 73,
        cells: (0..64).map(|i| i * 31 + 1).collect(),
    };
    let start = Instant::now();
    for &(op, x) in &ops {
        let tick = r.tails.then(Instant::now);
        let tag = s.step(op, x);
        r.word(tag);
        r.word(s.a ^ s.b);
        if let Some(t) = tick {
            r.raw.push(t.elapsed().as_nanos());
        }
    }
    r.ns = start.elapsed().as_nanos();
    4096
}
