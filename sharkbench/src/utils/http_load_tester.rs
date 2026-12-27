use crate::utils::serialization::SerializedValue;
use rand::seq::SliceRandom;
use reqwest::{Client, StatusCode};
use std::collections::HashMap;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::Barrier;

#[derive(Default, Debug)]
pub struct HttpLoadResult {
    pub rps: Vec<u64>,
    pub latency_us: Vec<u64>,
    pub failures: usize,
    pub timeouts: usize,
}

impl HttpLoadResult {
    fn record(&mut self, completed: Duration, latency: Duration, outcome: Result<(), bool>) {
        match outcome {
            Ok(()) => {
                self.latency_us.push(latency.as_micros() as u64);
                // Requests started in the window drain afterwards. Only credit
                // throughput in the second in which the reply actually arrived.
                if let Some(bucket) = self.rps.get_mut(completed.as_secs() as usize) {
                    *bucket += 1;
                }
            }
            Err(timeout) => {
                self.failures += 1;
                self.timeouts += usize::from(timeout);
            }
        }
    }

    fn qualify(&self) -> Result<(), String> {
        let successes = self.latency_us.len();
        if self.failures > 0 || !self.rps.iter().any(|&count| count > 0) {
            return Err(format!("{} attempts, {successes} valid responses, {} failures including {} timeouts, {} in-window successes",
                successes + self.failures, self.failures, self.timeouts, self.rps.iter().sum::<u64>()));
        }
        Ok(())
    }
}

#[derive(Clone)]
pub struct PreparedHttpRequest {
    pub url: String,
    pub expected_response: HashMap<String, SerializedValue>,
}

pub struct PendingValidationResponse<'a> {
    pub body: String,
    pub expected_body: &'a HashMap<String, SerializedValue>,
}

type RequestValidatorFn = fn(&PendingValidationResponse) -> Result<(), String>;

async fn fetch(client: &Client, url: &str) -> reqwest::Result<(StatusCode, String)> {
    let response = client.get(url).send().await?;
    Ok((response.status(), response.text().await?))
}

pub fn run_http_load_test(
    concurrency: usize,
    duration: Duration,
    requests: &[PreparedHttpRequest],
    validate: RequestValidatorFn,
    verbose: bool,
) -> Result<HttpLoadResult, String> {
    assert!(
        concurrency > 0
            && !requests.is_empty()
            && duration.as_secs() > 0
            && duration.subsec_nanos() == 0
    );
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        let mut handles = Vec::new();
        let barrier = Arc::new(Barrier::new(concurrency));
        let epoch = Arc::new(std::sync::OnceLock::new());
        let seconds = duration.as_secs() as usize;
        for _ in 0..concurrency {
            let mut work = requests.to_vec();
            work.shuffle(&mut rand::rng());
            let barrier = barrier.clone();
            let epoch = epoch.clone();
            handles.push(tokio::spawn(async move {
                let mut stats = HttpLoadResult {
                    rps: vec![0; seconds],
                    ..Default::default()
                };
                let client = Client::builder()
                    .timeout(Duration::from_secs(15))
                    .build()
                    .unwrap();
                barrier.wait().await;
                let start = *epoch.get_or_init(Instant::now);
                for request in work.iter().cycle() {
                    let sent = Instant::now();
                    if sent.duration_since(start) >= duration {
                        break;
                    }
                    let response = fetch(&client, &request.url).await;
                    let received = Instant::now();
                    let outcome = match response {
                        Ok((StatusCode::OK, body)) => validate(&PendingValidationResponse {
                            body,
                            expected_body: &request.expected_response,
                        })
                        .map_err(|why| (false, why)),
                        Ok((status, _)) => Err((false, status.to_string())),
                        Err(e) => Err((e.is_timeout(), e.to_string())),
                    };
                    stats.record(
                        received - start,
                        received - sent,
                        outcome.map_err(|(timeout, reason)| {
                            if verbose {
                                eprintln!("{}: {reason}", request.url);
                            }
                            timeout
                        }),
                    );
                }
                stats
            }));
        }
        let mut total = HttpLoadResult {
            rps: vec![0; seconds],
            ..Default::default()
        };
        for handle in handles {
            let part = handle.await.unwrap();
            total.failures += part.failures;
            total.timeouts += part.timeouts;
            total.latency_us.extend(part.latency_us);
            for (bucket, count) in total.rps.iter_mut().zip(part.rps) {
                *bucket += count;
            }
        }
        total.qualify()?;
        Ok(total)
    })
}

#[test]
fn stalls_leave_empty_buckets_and_timeout_refuses_all_attempts() {
    let mut stats = HttpLoadResult {
        rps: vec![0; 3],
        ..Default::default()
    };
    for (ms, outcome) in [
        (2100, Ok(())),
        (2200, Err(false)),
        (3200, Ok(())),
        (15000, Err(true)),
    ] {
        stats.record(
            Duration::from_millis(ms),
            Duration::from_millis(ms),
            outcome,
        );
    }
    assert_eq!(stats.rps, [0, 0, 1]);
    assert_eq!(stats.latency_us, [2100000, 3200000]);
    assert!(stats
        .qualify()
        .unwrap_err()
        .contains("4 attempts, 2 valid responses, 2 failures including 1 timeouts"));
}
