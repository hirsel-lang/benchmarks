#![allow(dead_code)]

mod adapter;
mod workload;

use std::{
    env,
    fs::File,
    io::{BufWriter, Write},
    path::Path,
};
use workload::{Generator, Mix};

fn main() {
    let args = env::args().skip(1).collect::<Vec<_>>();
    assert_eq!(args.len(), 4, "WORKDIR SUBSCRIBERS OPERATIONS SEED");
    let root = Path::new(&args[0]);
    let count: u64 = args[1].parse().unwrap();
    let ops: u64 = args[2].parse().unwrap();
    let seed: u64 = args[3].parse().unwrap();
    adapter::populate(&root.join("load.bin"), count, seed);
    let mut stream = Generator::new(seed, Mix::Standard, count, false);
    let mut writer = BufWriter::new(File::create(root.join("ops.bin")).unwrap());
    for _ in 0..ops {
        for word in adapter::encode(stream.next_txn()) {
            writer.write_all(&word.to_le_bytes()).unwrap();
        }
    }
    writer.flush().unwrap();
}
