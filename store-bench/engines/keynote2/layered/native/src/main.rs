#[allow(dead_code, unused_imports)]
mod codec;
#[allow(dead_code)]
mod codec_embed;

use codec::{CallCredit, Entry, Frame, Outcome, Recovery, StreamId, Want, WindowWant};
use futures_util::{SinkExt, StreamExt};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{cell::Cell, fs, io, path::Path, time::Duration};
use tokio::{
    net::TcpStream,
    time::{Instant, sleep_until, timeout_at},
};
use tokio_tungstenite::{
    MaybeTlsStream, WebSocketStream,
    tungstenite::{Message, client::IntoClientRequest},
};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
type Socket = WebSocketStream<MaybeTlsStream<TcpStream>>;
const TRANSFER_ITEM_BYTES: u64 = 36 + 16;
const CALL_FRAME_HEADER: u64 = 12;
const TIMEOUT: Duration = Duration::from_secs(15);

struct Run {
    pairs: Vec<(u32, u32)>,
    depth: usize,
    workers: usize,
    rate: u32,
}

// Logarithmic buckets with the same 11-bit sub-bucket precision as three-digit HDR.
#[derive(Default)]
struct Latency {
    buckets: std::collections::BTreeMap<u64, u64>,
    count: u64,
    max: u64,
}

impl Latency {
    fn record(&mut self, elapsed: Duration) {
        let us = elapsed.as_micros().max(1) as u64;
        let shift = (u64::BITS - us.leading_zeros()).saturating_sub(11);
        let upper = ((us >> shift) + 1) << shift;
        *self.buckets.entry(upper - 1).or_default() += 1;
        self.count += 1;
        self.max = self.max.max(us);
    }

    fn merge(&mut self, other: Self) {
        for (bucket, count) in other.buckets {
            *self.buckets.entry(bucket).or_default() += count;
        }
        self.count += other.count;
        self.max = self.max.max(other.max);
    }

    fn quantile(&self, q: f64) -> Option<u64> {
        let rank = (self.count as f64 * q).ceil() as u64;
        let mut cumulative = 0;
        self.buckets.iter().find_map(|(bucket, count)| {
            cumulative += count;
            (cumulative >= rank).then_some((*bucket).min(self.max))
        })
    }
}

#[derive(Default)]
struct Window {
    latency: Latency,
    launched: u64,
    drained: u64,
    peak_per_worker: usize,
}

#[derive(Default)]
struct Flight {
    current: Cell<usize>,
    peak: Cell<usize>,
}

struct Lane {
    stream: StreamId,
    next: u64,
    sent: Option<Instant>,
}

struct Connection {
    socket: Socket,
    lanes: Vec<Lane>,
    epoch: u64,
    grant: CallCredit,
    spent_calls: u64,
    spent_bytes: u64,
    frame_max: u32,
    version: u64,
}

async fn receive(socket: &mut Socket) -> Result<Frame> {
    while let Some(message) = socket.next().await {
        match message? {
            Message::Binary(bytes) => {
                return Frame::decode(&bytes)
                    .map_err(|e| format!("invalid Place frame: {e}").into());
            }
            Message::Ping(_) => socket.flush().await?,
            Message::Pong(_) => (),
            other => return Err(format!("unexpected WebSocket message: {other:?}").into()),
        }
    }
    Err("Place closed with replies outstanding".into())
}

impl Connection {
    async fn open(
        url: &str,
        wants: &[Want],
        identity: &Value,
        depth: usize,
        total: Duration,
    ) -> Result<Self> {
        let mut request = url.into_client_request()?;
        request
            .headers_mut()
            .insert("Sec-WebSocket-Protocol", "hirsel.5".parse()?);
        let (mut socket, response) = tokio_tungstenite::connect_async(request).await?;
        if response
            .headers()
            .get("Sec-WebSocket-Protocol")
            .and_then(|v| v.to_str().ok())
            != Some("hirsel.5")
        {
            return Err("peer did not negotiate hirsel.5".into());
        }
        if let MaybeTlsStream::Plain(tcp) = socket.get_ref() {
            tcp.set_nodelay(true)?;
        }
        let credential = rand::random::<[u8; 16]>().to_vec();
        socket
            .send(Message::Binary(
                Frame::Hello(
                    Some(credential.clone()),
                    wants.to_vec(),
                    WindowWant {
                        calls: u32::try_from(depth)?,
                        byte_count: depth as u64 * TRANSFER_ITEM_BYTES,
                        head_bytes: TRANSFER_ITEM_BYTES as u32,
                    },
                )
                .encode()
                .into(),
            ))
            .await?;
        let Frame::Welcome {
            caller,
            epoch,
            grant,
            budget: _,
            frame_max,
            digest,
            target,
            n_place,
            now_ms,
            retention_ms,
        } = receive(&mut socket).await?
        else {
            return Err("expected Welcome".into());
        };
        let mut binding = Sha256::new();
        binding.update(b"hirsel.example.credential.v1");
        binding.update(credential);
        if caller.issuer != 2
            || caller.subject != binding.finalize()[..16]
            || digest != bytes(&identity["digest"])?
            || identity["target"].as_str() != Some(&target)
            || n_place != number(&identity["n_place"])?
            || u128::from(retention_ms / 2) <= (total + TIMEOUT).as_millis()
        {
            return Err(
                "Welcome disagrees with the keyed caller, measured executable or run duration"
                    .into(),
            );
        }
        for _ in wants {
            if !matches!(receive(&mut socket).await?, Frame::Placed(Entry::Ready(_))) {
                return Err("the generated wants did not resolve to Ready".into());
            }
        }
        let width = depth;
        let lanes = (0..width)
            .map(|_| Lane {
                stream: StreamId {
                    t: now_ms,
                    n: rand::random(),
                },
                next: 0,
                sent: None,
            })
            .collect();
        Ok(Self {
            socket,
            lanes,
            epoch,
            grant,
            frame_max,
            spent_calls: 0,
            spent_bytes: 0,
            version: 0,
        })
    }

    async fn window(
        &mut self,
        run: &Run,
        worker: usize,
        start: Instant,
        end: Instant,
        flight: &Flight,
    ) -> Result<Window> {
        let mut window = Window::default();
        let mut pair = worker * (run.pairs.len() / run.workers).max(1);
        let mut owed = 0;
        let due = |sent: u64| {
            let index = u128::from(sent) * run.workers as u128 + worker as u128;
            start + Duration::from_nanos((index * 1_000_000_000 / u128::from(run.rate)) as u64)
        };
        loop {
            let now = Instant::now();
            let scheduled = if run.rate > 0 {
                due(window.launched)
            } else {
                now
            };
            let can_send = self.spent_calls < self.grant.calls
                && TRANSFER_ITEM_BYTES <= self.grant.byte_count - self.spent_bytes;
            if can_send
                && now < end
                && scheduled <= now
                && let Some(lane) = self.lanes.iter_mut().find(|lane| lane.sent.is_none())
            {
                let (from, to) = run.pairs[pair % run.pairs.len()];
                pair += 1;
                let frame = transfer(lane, from, to);
                if frame.len() != (TRANSFER_ITEM_BYTES + CALL_FRAME_HEADER) as usize
                    || frame.len() > self.frame_max as usize
                {
                    return Err("transfer exceeds Welcome frame size".into());
                }
                self.spent_calls += 1;
                self.spent_bytes += TRANSFER_ITEM_BYTES;
                lane.sent = Some(scheduled);
                owed += 1;
                window.launched += 1;
                window.peak_per_worker = window.peak_per_worker.max(owed);
                flight.current.set(flight.current.get() + 1);
                flight.peak.set(flight.peak.get().max(flight.current.get()));
                timeout_at(
                    end + TIMEOUT,
                    self.socket.send(Message::Binary(frame.into())),
                )
                .await??;
                continue;
            }
            if owed == 0 {
                if now >= end || scheduled >= end {
                    break;
                }
                if can_send {
                    sleep_until(scheduled).await;
                    continue;
                }
            }

            let wake = if can_send
                && run.rate > 0
                && owed < self.lanes.len()
                && now < scheduled
                && scheduled < end
            {
                scheduled
            } else {
                end + TIMEOUT
            };
            let frame = match timeout_at(wake, receive(&mut self.socket)).await {
                Ok(result) => result?,
                Err(_) if wake < end => continue,
                Err(_) if owed == 0 => break,
                Err(_) => return Err("draining recorded calls timed out".into()),
            };
            match frame {
                Frame::Credit(epoch, grant) => {
                    if epoch == self.epoch
                        && grant.calls >= self.grant.calls
                        && grant.byte_count >= self.grant.byte_count
                    {
                        self.grant = grant;
                    }
                    continue;
                }
                Frame::WindowRefused(epoch, head, max) if epoch == self.epoch => {
                    return Err(format!("WindowRefused({head}, {max})").into());
                }
                _ => {}
            }
            let arrived = Instant::now();
            let Frame::Batch {
                version,
                complete,
                groups,
                outcomes,
                local,
            } = frame
            else {
                return Err("expected reply-only Batch".into());
            };
            if version < self.version
                || !complete.is_empty()
                || !groups.is_empty()
                || !local.is_empty()
            {
                return Err("invalid reply-only Batch".into());
            }
            self.version = version;
            for done in outcomes {
                let lane = self
                    .lanes
                    .iter_mut()
                    .find(|lane| lane.stream == done.stream && lane.next == done.p)
                    .ok_or("unexpected recorded-call identity")?;
                let sent = lane.sent.take().ok_or("duplicate outcome")?;
                if !matches!(done.outcome, Outcome::Returned(ref bytes) if bytes == &[0, 0, 0, 0]) {
                    return Err(format!("transfer did not return Ok: {:?}", done.outcome).into());
                }
                lane.next += 1;
                owed -= 1;
                flight.current.set(flight.current.get() - 1);
                if arrived <= end {
                    window.latency.record(arrived - sent);
                } else {
                    window.drained += 1;
                }
            }
        }
        Ok(window)
    }
}

fn transfer(lane: &Lane, from: u32, to: u32) -> Vec<u8> {
    let mut args = codec::Writer::with_capacity(16);
    args.put_u32(from);
    args.put_u32(to);
    args.put_u64(1);
    Frame::single_call(lane.stream, lane.next, 0, 30_000, args.out).encode()
}

fn number(value: &Value) -> Result<u64> {
    Ok(value.as_str().ok_or("missing numeric string")?.parse()?)
}

fn bytes(value: &Value) -> Result<Vec<u8>> {
    value
        .as_array()
        .ok_or("missing byte array")?
        .iter()
        .map(|v| Ok(v.as_u64().ok_or("expected byte")?.try_into()?))
        .collect()
}

fn cpu_seconds() -> Result<f64> {
    let mut raw = std::mem::MaybeUninit::<libc::rusage>::uninit();
    // getrusage initializes the complete result on success.
    let r = unsafe {
        if libc::getrusage(libc::RUSAGE_SELF, raw.as_mut_ptr()) != 0 {
            return Err(io::Error::last_os_error().into());
        }
        raw.assume_init()
    };
    let seconds = |t: libc::timeval| t.tv_sec as f64 + t.tv_usec as f64 / 1e6;
    Ok(seconds(r.ru_utime) + seconds(r.ru_stime))
}

fn place_seconds(pid: u32) -> Result<f64> {
    let stat = fs::read_to_string(format!("/proc/{pid}/stat"))?;
    let (_, fields) = stat.rsplit_once(") ").ok_or("invalid /proc stat")?;
    let fields: Vec<_> = fields.split_whitespace().collect();
    let ticks = fields[11].parse::<u64>()? + fields[12].parse::<u64>()?;
    let hz = unsafe { libc::sysconf(libc::_SC_CLK_TCK) };
    if hz <= 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(ticks as f64 / hz as f64)
}

async fn run_window(
    connections: &mut [Connection],
    run: &Run,
    duration: Duration,
) -> Result<(Window, usize)> {
    let flight = Flight::default();
    let start = Instant::now();
    let end = start + duration;
    let mut work = futures_util::stream::FuturesUnordered::new();
    for (worker, socket) in connections.iter_mut().enumerate() {
        work.push(socket.window(run, worker, start, end, &flight));
    }
    let mut result = Window::default();
    while let Some(row) = work.next().await {
        let row = row?;
        result.latency.merge(row.latency);
        result.launched += row.launched;
        result.drained += row.drained;
        result.peak_per_worker = result.peak_per_worker.max(row.peak_per_worker);
    }
    sleep_until(end).await;
    Ok((result, flight.peak.get()))
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    let [_, config, bindings, pairs] = args.as_slice() else {
        return Err("usage: keynote2-native CONFIG.json BINDINGS.json PAIRS.bin".into());
    };
    let cfg: Value = serde_json::from_slice(&fs::read(config)?)?;
    let bindings: Value = serde_json::from_slice(&fs::read(bindings)?)?;
    let wants = bindings["wants"]
        .as_array()
        .ok_or("missing wants")?
        .iter()
        .map(|w| {
            Ok(Want {
                identity: bytes(&w["identity"])?,
                args_fp: number(&w["args_fp"])?,
                result_fp: number(&w["result_fp"])?,
                recovery: match w["recovery"].as_str() {
                    Some("recovered") => Some(Recovery::Recovered),
                    Some("unrecovered") => Some(Recovery::Unrecovered),
                    _ if w["recovery"].is_null() => None,
                    _ => return Err("invalid recovery policy".into()),
                },
            })
        })
        .collect::<Result<Vec<_>>>()?;
    let args_example = transfer(
        &Lane {
            stream: StreamId { t: 0, n: 0 },
            next: 0,
            sent: None,
        },
        2,
        257,
    );
    let Frame::Call(calls, local) = Frame::decode(&args_example).map_err(|e| e.to_string())? else {
        return Err("expected encoded transfer Call".into());
    };
    if !local.is_empty()
        || calls.len() != 1
        || calls[0].arg != bytes(&bindings["transfer_args"])?
        || bytes(&bindings["transfer_ok"])? != [0; 4]
    {
        return Err("Place's generated transfer codec changed".into());
    }
    let raw = fs::read(Path::new(pairs))?;
    let (chunks, remainder) = raw.as_chunks::<8>();
    if chunks.is_empty() || !remainder.is_empty() {
        return Err("malformed transfer pairs".into());
    }
    let run = Run {
        pairs: chunks
            .iter()
            .map(|b| {
                (
                    u32::from_le_bytes(b[..4].try_into().unwrap()),
                    u32::from_le_bytes(b[4..].try_into().unwrap()),
                )
            })
            .collect(),
        depth: cfg["depth"].as_u64().ok_or("missing depth")? as usize,
        workers: cfg["workers"].as_u64().ok_or("missing workers")? as usize,
        rate: cfg["rate"].as_u64().ok_or("missing rate")?.try_into()?,
    };
    let warmup = Duration::from_secs_f64(cfg["warmup"].as_f64().ok_or("missing warmup")?);
    let duration = Duration::from_secs_f64(cfg["seconds"].as_f64().ok_or("missing seconds")?);
    let pid = cfg["place_pid"]
        .as_u64()
        .ok_or("missing Place pid")?
        .try_into()?;
    let url = cfg["url"].as_str().ok_or("missing url")?;
    let mut pending = futures_util::stream::FuturesUnordered::new();
    for _ in 0..run.workers {
        pending.push(timeout_at(
            Instant::now() + TIMEOUT,
            Connection::open(
                url,
                &wants,
                &bindings["identity"],
                run.depth,
                warmup + duration,
            ),
        ));
    }
    let mut connections = Vec::with_capacity(run.workers);
    while let Some(connection) = pending.next().await {
        connections.push(connection??);
    }
    if !warmup.is_zero() {
        run_window(&mut connections, &run, warmup).await?;
    }
    let place_before = place_seconds(pid)?;
    let cpu_before = cpu_seconds()?;
    let (window, peak) = run_window(&mut connections, &run, duration).await?;
    let cpu = cpu_seconds()? - cpu_before;
    let place = place_seconds(pid)? - place_before;
    let n = window.latency.count;
    if n == 0 {
        return Err("no calls completed in the window".into());
    }
    let scheduled = if run.rate > 0 {
        (duration.as_nanos() * u128::from(run.rate)).div_ceil(1_000_000_000) as u64
    } else {
        window.launched
    };
    println!(
        "{}",
        json!({
            "samples": n, "tps": n as f64 / duration.as_secs_f64(),
            "latency_us": {"p50": window.latency.quantile(0.50), "p90": window.latency.quantile(0.90),
                "p99": window.latency.quantile(0.99), "p999": window.latency.quantile(0.999), "max": window.latency.max},
            "cpu_seconds": {"native": cpu, "place": place},
            "calls_in_flight": {"peak": peak, "peak_per_worker": window.peak_per_worker,
                "configured_per_worker": run.depth, "unit": "wire calls"},
            "launched": window.launched, "drained_after_window": window.drained,
            "scheduled": scheduled, "unsent": scheduled.saturating_sub(window.launched),
        })
    );
    Ok(())
}
