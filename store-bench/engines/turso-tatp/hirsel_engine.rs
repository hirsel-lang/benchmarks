use crate::{
    Config, Outcome, PopulateConfig, Run, Sample, TableCounts, adapter,
    workload::{Generator, Kind},
};
use std::{
    env,
    fs::{self, File},
    io::{BufWriter, Write},
    path::{Path, PathBuf},
    process::Command,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

pub fn populate(config: &PopulateConfig) -> TableCounts {
    let [subscriber, access_info, special_facility, call_forwarding] =
        adapter::populate(Path::new(&config.db_path), config.subscribers, config.seed);
    TableCounts {
        subscriber,
        access_info,
        special_facility,
        call_forwarding,
    }
}

fn write_stream(config: &Config, path: &Path, per_client: u64) {
    let mut streams = (0..config.connections)
        .map(|i| {
            Generator::new(
                config.seed + i as u64,
                config.mix,
                config.subscribers,
                config.uniform,
            )
        })
        .collect::<Vec<_>>();
    let mut buffer = BufWriter::new(File::create(path).unwrap());
    for _ in 0..per_client {
        for stream in &mut streams {
            for word in adapter::encode(stream.next_txn()) {
                buffer.write_all(&word.to_le_bytes()).unwrap();
            }
        }
    }
    buffer.flush().unwrap();
}

pub fn run(config: &Config) -> Run {
    let root = PathBuf::from(
        env::var_os("HIRSEL_TATP_ROOT")
            .expect("set HIRSEL_TATP_ROOT to the compiled driver's OLTP grant"),
    );
    let binary = env::var_os("HIRSEL_TATP_DRIVER")
        .expect("set HIRSEL_TATP_DRIVER to the compiled OLTP driver");
    let resident = env::var("HIRSEL_TATP_RESIDENT").unwrap_or_else(|_| (12u64 << 30).to_string());
    let tick = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let name = format!("tatp-upstream-{}-{tick}", std::process::id());
    let dir = root.join(&name);
    fs::create_dir(&dir).unwrap();
    fs::copy(&config.db_path, dir.join("load.bin")).unwrap();
    File::create(dir.join("open.sched")).unwrap();

    // Bound the trace allocation. The driver asserts if a client consumes its full prefix
    // before the benchmark window ends.
    let duration = config.stop_at();
    let per_client = (duration.as_secs() * 100_000).div_ceil(config.connections as u64);
    write_stream(config, &dir.join("ops.bin"), per_client);
    let result = Command::new(binary)
        .args([
            name,
            resident,
            "2".into(),
            config.connections.to_string(),
            (per_client * config.connections as u64).to_string(),
            duration.as_nanos().to_string(),
        ])
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "Hirsel adapter exited {}: {}",
        result.status,
        String::from_utf8_lossy(&result.stderr)
    );

    let warmup = config.warmup.as_nanos() as u64;
    let kinds = [
        Kind::GetSubscriberData,
        Kind::GetNewDestination,
        Kind::GetAccessData,
        Kind::UpdateSubscriberData,
        Kind::UpdateLocation,
        Kind::InsertCallForwarding,
        Kind::DeleteCallForwarding,
    ];
    let mut wall = 0;
    let per_connection = (0..config.connections)
        .map(|i| {
            let lat = fs::read(dir.join(format!("closed-{i}.lat"))).unwrap();
            let receipt = fs::read(dir.join(format!("closed-{i}.receipt"))).unwrap();
            assert_eq!(lat.len() % 32, 0);
            assert_eq!(receipt.len(), lat.len() / 32 * 48);
            lat.chunks_exact(32)
                .zip(receipt.chunks_exact(48))
                .map(|(times, values)| {
                    let word = |bytes: &[u8], at| {
                        u64::from_le_bytes(bytes[at..at + 8].try_into().unwrap())
                    };
                    let started_ns = word(times, 0);
                    let end = word(times, 16);
                    wall = wall.max(end);
                    Sample {
                        started_ns,
                        warmup: started_ns < warmup,
                        kind: kinds[word(times, 24) as usize],
                        outcome: match (word(values, 16), word(values, 24)) {
                            (0, _) => Outcome::Rejected,
                            (_, 0) => Outcome::NotFound,
                            _ => Outcome::Found,
                        },
                        restarts: word(values, 40) as u32,
                        total_ns: end - started_ns,
                    }
                })
                .collect()
        })
        .collect();
    println!("{}", String::from_utf8_lossy(&result.stdout));
    fs::remove_dir_all(dir).unwrap();
    Run {
        subscribers: config.subscribers,
        per_connection,
        checkpoints: Vec::new(),
        elapsed: Duration::from_nanos(wall),
    }
}
