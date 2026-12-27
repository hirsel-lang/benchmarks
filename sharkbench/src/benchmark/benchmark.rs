use crate::utils::docker_runner::{run_docker_compose, AttachedContainer, StartMode};
use crate::utils::http_load_tester::HttpLoadResult;
use crate::utils::percentile;
use crate::utils::version_migrator::VersionMigrator;
use std::thread;
use std::time::Duration;

// Pause after every warmup and measured run to let the container cool down
const COOLDOWN: Duration = Duration::from_secs(10);

pub struct BenchmarkResult {
    /// Docker image build time in milliseconds (excluding base image downloads)
    pub build_time: i64,
    pub time_median: i64,
    pub memory_median: Option<i64>,
    pub memory_p99: Option<i64>,
    pub http: HttpLoadResult,
}

pub fn run_benchmark<F>(
    dir: &str,
    compose_file: &str,
    stats_reader: &mut crate::utils::docker_stats::DockerStatsReader,
    version_migrations: &[VersionMigrator],
    warmup_rounds: usize,
    rounds: usize,
    start_mode: StartMode,
    on_iteration: F,
) -> BenchmarkResult
where
    F: Fn(Option<&mut AttachedContainer>) -> Result<HttpLoadResult, Box<dyn std::error::Error>>,
{
    for version_migrator in version_migrations {
        version_migrator.migrate();
    }

    let mut execution_times: Vec<i64> = Vec::new();
    let mut memory = Vec::new();
    let mut http = HttpLoadResult::default();
    let build_time = run_docker_compose(dir, start_mode, Some(compose_file), true, |container| {
        let mut container = container;
        for round in 0..warmup_rounds + rounds {
            stats_reader.start();
            let start = std::time::Instant::now();
            let result = on_iteration(container.as_deref_mut());
            let elapsed = start.elapsed().as_millis() as i64;
            stats_reader.stop();
            let result = result.unwrap_or_else(|e| panic!("round {} refused: {e}", round + 1));
            let samples = stats_reader.take_samples();
            let warmup = round < warmup_rounds;
            println!(
                "round {} warmup={warmup} elapsed={elapsed}ms responses={} memory_samples={}",
                round + 1,
                result.latency_us.len(),
                samples.len()
            );
            if !warmup {
                execution_times.push(elapsed);
                memory.extend(samples);
                http.rps.extend(result.rps);
                http.latency_us.extend(result.latency_us);
            }
            thread::sleep(COOLDOWN);
        }
    });
    execution_times.sort_unstable();
    memory.sort_unstable();
    http.latency_us.sort_unstable();
    http.rps.sort_unstable();
    BenchmarkResult {
        build_time: build_time.unwrap().as_millis() as i64,
        time_median: percentile::p50(&execution_times),
        memory_median: (!memory.is_empty()).then(|| percentile::p50(&memory)),
        memory_p99: (!memory.is_empty()).then(|| percentile::p99(&memory)),
        http,
    }
}
