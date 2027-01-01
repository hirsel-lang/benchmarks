#![forbid(unsafe_code)]

use std::collections::HashMap;
use std::process::ExitCode;

const MOD: u64 = 1_000_000_007;
const WORDS: [&str; 8] = [
    "the", "quick", "brown", "fox", "jumps", "over", "lazy", "dog",
];

fn ack(m: u64, n: u64) -> u64 {
    match (m, n) {
        (0, _) => n + 1,
        (_, 0) => ack(m - 1, 1),
        _ => ack(m - 1, ack(m, n - 1)),
    }
}

fn fib(n: u64) -> u64 {
    if n < 2 {
        n
    } else {
        fib(n - 1) + fib(n - 2)
    }
}

fn tak(x: u64, y: u64, z: u64) -> u64 {
    if x > y {
        tak(tak(x - 1, y, z), tak(y - 1, z, x), tak(z - 1, x, y))
    } else {
        z
    }
}

fn hanoi(n: u64, moves: u64) -> u64 {
    if n == 0 {
        moves
    } else {
        hanoi(n - 1, hanoi(n - 1, moves) + 1)
    }
}

fn pascal(n: u64, k: u64) -> u64 {
    if k == 0 || k == n {
        1
    } else {
        pascal(n - 1, k - 1) + pascal(n - 1, k)
    }
}

fn coins(amount: i64, kind: u64) -> u64 {
    if amount == 0 {
        return 1;
    }
    if amount < 0 || kind == 0 {
        return 0;
    }
    let value = match kind {
        1 => 1,
        2 => 5,
        3 => 10,
        4 => 25,
        _ => 50,
    };
    coins(amount - value, kind) + coins(amount, kind - 1)
}

fn even(n: u64) -> bool {
    n == 0 || odd(n - 1)
}

fn odd(n: u64) -> bool {
    n != 0 && even(n - 1)
}

fn gcd(a: u64, b: u64) -> u64 {
    if b == 0 {
        a
    } else {
        gcd(b, a % b)
    }
}

fn has_factor(n: u64, d: u64) -> bool {
    d * d <= n && (n % d == 0 || has_factor(n, d + 1))
}

fn collatz(n: u64) -> u64 {
    match n {
        1 => 0,
        _ if n % 2 == 0 => 1 + collatz(n / 2),
        _ => 1 + collatz(3 * n + 1),
    }
}

fn digitsum(n: u64) -> u64 {
    if n < 10 {
        n
    } else {
        n % 10 + digitsum(n / 10)
    }
}

fn isqrt(n: u64) -> u64 {
    if n < 2 {
        return n;
    }
    let mut x = n;
    loop {
        let y = (x + n / x) / 2;
        if y >= x {
            return x;
        }
        x = y;
    }
}

fn powmod(base: u64, exponent: u64, acc: u64) -> u64 {
    if exponent == 0 {
        acc
    } else {
        powmod(base, exponent - 1, acc * base % MOD)
    }
}

fn nestedloop() -> u64 {
    let mut acc = 0;
    for i in 1..=250 {
        for j in 1..=250 {
            for k in 1..=250 {
                acc = (acc + i * j * k) % MOD;
            }
        }
    }
    acc
}

fn hash_at(seed: u64, index: u64) -> u64 {
    let step = |x: u64| x * 16_807 % 2_147_483_647;
    step(step(seed + index))
}

fn wordfreq() -> u64 {
    let mut counts = HashMap::<&str, u64>::new();
    for i in 0..200_000 {
        let word = WORDS[hash_at(1, i) as usize % WORDS.len()];
        *counts.entry(word).or_default() += 1;
    }
    WORDS
        .iter()
        .enumerate()
        .map(|(i, word)| (i as u64 + 1) * counts[word])
        .sum()
}

fn textstats() -> u64 {
    let mut answer = 0;
    for i in 0..200_000 {
        let word = WORDS[hash_at(1, i) as usize % WORDS.len()];
        answer += word.len() as u64;
        if word.contains('o') {
            answer += 7;
        }
        if word.starts_with('t') {
            answer += 3;
        }
    }
    answer
}

fn listops() -> u64 {
    let mut answer = 0;
    for t in 0..8 {
        let values: Vec<_> = (0..4000).map(|i| hash_at(1 + t * 131, i) % 1000).collect();
        let (mut sum, mut below) = (0, 0);
        for &x in &values {
            sum += x;
            below += u64::from(x < 500);
        }
        answer = (answer + sum + below) % MOD;
    }
    answer
}

enum Expr {
    Literal(u64),
    Plus(Box<Expr>, Box<Expr>),
    Times(Box<Expr>, Box<Expr>),
}

impl Expr {
    fn build(seed: u64, index: u64, depth: u64) -> Box<Self> {
        let hash = hash_at(seed, index);
        if depth == 0 {
            return Box::new(Self::Literal(hash % 1000));
        }
        let left = Self::build(seed, 2 * index + 1, depth - 1);
        let right = Self::build(seed, 2 * index + 2, depth - 1);
        Box::new(if hash % 2 == 0 {
            Self::Plus(left, right)
        } else {
            Self::Times(left, right)
        })
    }

    fn evaluate(&self) -> u64 {
        match self {
            Self::Literal(v) => *v,
            Self::Plus(a, b) => (a.evaluate() + b.evaluate()) % MOD,
            Self::Times(a, b) => (a.evaluate() * b.evaluate()) % MOD,
        }
    }
}

struct Tree {
    left: Option<Box<Tree>>,
    right: Option<Box<Tree>>,
}

impl Tree {
    fn build(depth: u64) -> Box<Self> {
        let mut node = Box::new(Self {
            left: None,
            right: None,
        });
        if depth > 0 {
            node.left = Some(Self::build(depth - 1));
            node.right = Some(Self::build(depth - 1));
        }
        node
    }

    fn check(&self) -> u64 {
        match (&self.left, &self.right) {
            (Some(a), Some(b)) => 1 + a.check() + b.check(),
            _ => 1,
        }
    }
}

fn run(name: &str) -> Option<u64> {
    Some(match name {
        "ackermann" => ack(3, 10),
        "binarytrees" => (0..1200).map(|_| Tree::build(13).check()).sum(),
        "coins" => coins(600, 5),
        "collatz" => (1..=100_000).map(collatz).sum(),
        "coprime" => {
            let mut count = 0;
            for i in (1..=2000).rev() {
                for j in (1..=2000).rev() {
                    count += u64::from(gcd(i, j) == 1);
                }
            }
            count
        }
        "digitsum" => (1..=2_000_000).map(digitsum).sum(),
        "exprtree" => (0..10).fold(0, |acc, t| {
            (acc + Expr::build(1 + t * 7, 1, 14).evaluate()) % MOD
        }),
        "factorial" => (1..=10_000_000).fold(1, |acc, i| acc * i % MOD),
        "fib" => fib(35),
        "gcdsum" => (1..2_000_000).map(|i| gcd(i, 1_234_567)).sum(),
        "hanoi" => hanoi(25, 0),
        "isqrt" => (1..=1_000_000).map(isqrt).sum(),
        "josephus" => (2..=10_000_000).fold(0, |acc, i| (acc + 7) % i),
        "listops" => listops(),
        "mutual" => (1..130_000).map(|i| u64::from(even(i % 1000))).sum(),
        "nestedloop" => nestedloop(),
        "pascal" => pascal(27, 13),
        "powmod" => (1..1_000_000).fold(0, |acc, i| (acc + powmod(i, 20, 1)) % MOD),
        "primes" => (2..200_000).map(|n| u64::from(!has_factor(n, 2))).sum(),
        "tak" => tak(32, 16, 8),
        "textstats" => textstats(),
        "wordfreq" => wordfreq(),
        "wordfreq-fold" => (0..200_000).map(|i| hash_at(1, i) % 8 + 1).sum(),
        _ => return None,
    })
}

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    if args.len() != 1 {
        return ExitCode::from(2);
    }
    let Some(answer) = args.next().and_then(|s| s.to_str().and_then(run)) else {
        return ExitCode::from(2);
    };
    println!("{answer}");
    ExitCode::SUCCESS
}
