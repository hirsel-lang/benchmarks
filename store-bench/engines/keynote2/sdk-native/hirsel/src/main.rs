//! keynote2 over the Hirsel Rust SDK: one `frame::Driver` and one thread per client.
//!
//!   keynote2-hirsel pairs|seed|run|verify|dump|probe --arm recovered|send-once [options]
//!
//! `recovered` sends every transfer on one owned FIFO per client. `send-once` gives each
//! transfer in flight its own named slot from a per-client LIFO free list.
use hirsel_client::bindings::CallBinding;
use hirsel_client::codec::{Wire, decode};
use hirsel_client::frame::{Dial, Driver};
use hirsel_client::live::{Address, Read, Transport, WebSocket, random};
use hirsel_client::protocol::{
    Budget, Capability, CallStart, Fate, FateOutcome, Frame, HostCommand, IntentPhase,
    Open, Outcome, PullResult, Publication, QueuePlacementStatus, Recovery,
};
use keynote2_ops::{self as ops, Args, Finished, Pairs, Plan, Session, fail, json_string};
use keynote2_place::place::modules::main::entries as api;
use keynote2_place::{Entry0Args, Entry2Args};
use std::collections::{BTreeMap, HashMap};
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const DEADLINE_MS: u32 = 15_000;
const FIFO: &[u8] = b"fifo";
const PULL: Budget = Budget { bytes: 1 << 26, work: 1 << 12 };

#[derive(Clone, Copy, PartialEq)]
enum Arm {
    Recovered,
    SendOnce,
}

/// What crossed the socket, decoded from the frames themselves.
#[derive(Default)]
struct Tap {
    starts: BTreeMap<&'static str, u64>,
    ready: BTreeMap<&'static str, u64>,
    resumes: u64,
    dials: u64,
    submitted: u64,
    fates: BTreeMap<String, u64>,
    unacknowledged_failures: u64,
    acknowledged: u64,
    unknown: Vec<(u32, u32)>,
}

impl Tap {
    fn merge(&mut self, other: &Tap) {
        for (k, v) in &other.starts {
            *self.starts.entry(k).or_default() += v;
        }
        for (k, v) in &other.ready {
            *self.ready.entry(k).or_default() += v;
        }
        for (k, v) in &other.fates {
            *self.fates.entry(k.clone()).or_default() += v;
        }
        self.resumes += other.resumes;
        self.dials += other.dials;
        self.unacknowledged_failures += other.unacknowledged_failures;
        self.acknowledged += other.acknowledged;
        self.unknown.extend(&other.unknown);
        self.submitted += other.submitted;
    }

    fn json(&self) -> String {
        let map = |m: &BTreeMap<&'static str, u64>| {
            let items: Vec<String> = m.iter().map(|(k, v)| format!("\"{k}\": {v}")).collect();
            format!("{{{}}}", items.join(", "))
        };
        let fates: Vec<String> = self.fates.iter().map(|(k, v)| format!("{}: {v}", json_string(k))).collect();
        let unknown: Vec<String> = self.unknown.iter().map(|(f, t)| format!("[{f}, {t}]")).collect();
        format!(
            "{{\"starts\": {}, \"queue_ready\": {}, \"queue_resumes\": {}, \"dials\": {}, \
             \"submitted\": {}, \"fates\": {{{}}}, \
             \"failures_acknowledged\": {}, \"failures_not_retained\": {}, \"locally_unknown\": [{}]}}",
            map(&self.starts),
            map(&self.ready),
            self.resumes,
            self.dials,
            self.submitted,
            fates.join(", "),
            self.acknowledged,
            self.unacknowledged_failures,
            unknown.join(", "),
        )
    }
}

struct Tapped {
    socket: WebSocket,
    wire: Arc<Mutex<Tap>>,
}

impl Transport for Tapped {
    fn read(&mut self, limit: usize) -> Read {
        let read = self.socket.read(limit);
        if read == Read::Message
            && let Ok(Frame::QueueReady(_, _, status)) = decode::<Frame>(self.socket.message())
        {
            let name = match status {
                QueuePlacementStatus::Owned(..) => "Owned",
                QueuePlacementStatus::OwnershipLost => "OwnershipLost",
                QueuePlacementStatus::HistoryMissing => "HistoryMissing",
                QueuePlacementStatus::InvalidCursor => "InvalidCursor",
                QueuePlacementStatus::QueueFull => "QueueFull",
                QueuePlacementStatus::TooEarly(_) => "TooEarly",
                QueuePlacementStatus::QueueCapacity(..) => "QueueCapacity",
            };
            *self.wire.lock().unwrap().ready.entry(name).or_default() += 1;
        }
        read
    }

    fn message(&self) -> &[u8] {
        self.socket.message()
    }

    fn send(&mut self, payload: &[u8]) {
        match decode::<Frame>(payload) {
            Ok(Frame::Call(starts, _)) => {
                let mut wire = self.wire.lock().unwrap();
                for start in starts {
                    let name = match start {
                        CallStart::StreamStart(..) => "StreamStart",
                        CallStart::LocalStart(..) => "LocalStart",
                        CallStart::NumberedStart(..) => "NumberedStart",
                        CallStart::OnceStart(..) => "OnceStart",
                    };
                    *wire.starts.entry(name).or_default() += 1;
                }
            }
            Ok(Frame::QueueResume(_)) => self.wire.lock().unwrap().resumes += 1,
            _ => {}
        }
        self.socket.send(payload);
    }

    fn wait(&mut self, limit: Duration) {
        self.socket.wait(limit)
    }

    fn close(&mut self) {
        self.socket.close()
    }
}

fn outcome_class(outcome: &FateOutcome) -> String {
    match outcome {
        FateOutcome::Runner(Outcome::Returned(_), _) => "Returned".into(),
        FateOutcome::Runner(Outcome::Failed(fault), _) => format!("Failed {fault:?}"),
        FateOutcome::Runner(Outcome::Refused(refusal), _) => format!("Refused {refusal:?}"),
        FateOutcome::Runner(Outcome::Abandoned, _) => "Abandoned".into(),
        FateOutcome::Runner(Outcome::InDoubt, _) => "InDoubt".into(),
        FateOutcome::LocallyUnknown => "LocallyUnknown".into(),
        FateOutcome::LocalRefusal(reason) => format!("LocalRefusal {reason}"),
    }
}

fn fates(unit: &Publication) -> &[Fate] {
    match unit {
        Publication::Batch(batch) => &batch.fates,
        Publication::Gap(gap) => &gap.fates,
        Publication::Ended(end) => &end.fates,
        Publication::Room(_) | Publication::Latest(..) => &[],
    }
}

struct Client {
    driver: Driver,
    arm: Arm,
    free: Vec<Vec<u8>>,
    flight: HashMap<Vec<u8>, (u64, u32, u32, Vec<u8>)>,
    next_intent: u64,
    budget: Budget,
    reconnect_at: Option<u64>,
    started: u64,
    wire: Arc<Mutex<Tap>>,
}

impl Client {
    fn open(url: &str, arm: Arm, depth: usize, reconnect_at: Option<u64>) -> Result<Self, String> {
        let address = Address::parse(url).ok_or_else(|| format!("bad url {url}"))?;
        let wire = Arc::new(Mutex::new(Tap::default()));
        let tap = wire.clone();
        let dial: Dial = Arc::new(move |credential| {
            tap.lock().unwrap().dials += 1;
            let deadline = Instant::now() + Duration::from_secs(20);
            let socket = WebSocket::connect(&address, credential, deadline, 262_144)?;
            Ok(Box::new(Tapped { socket, wire: tap.clone() }) as Box<dyn Transport>)
        });
        let nonce = u64::from_le_bytes(random().map_err(|e| e.to_string())?);
        let token: [u8; 8] = random().map_err(|e| e.to_string())?;
        let credential = token.iter().map(|b| format!("{b:02x}")).collect::<String>();
        let mut driver = Driver::new(keynote2_place::configuration(), nonce, dial)
            .credential(Some(credential.into_bytes()))
            .reconnecting();
        driver
            .submit(HostCommand::Open(Open {
                required: vec![Capability::SessionMemory, Capability::Live],
                hard: Budget { bytes: 1 << 27, work: 1 << 12 },
                reserve: Budget { bytes: 1 << 22, work: 1 << 10 },
            }))
            .map_err(|e| format!("open refused {e:?}"))?;
        let deadline = Instant::now() + Duration::from_secs(20);
        while driver.state().awaiting_welcome() || driver.state().is_offline() {
            if driver.state().is_ended() || Instant::now() >= deadline {
                return Err(format!("no Welcome: {:?}", driver.dial_error()));
            }
            if let PullResult::Page(page) = driver.next(&PULL, Instant::now() + Duration::from_millis(50)) {
                driver.release(page.id);
            }
        }
        let free = (0..depth).rev().map(|i| format!("backend-{i}").into_bytes()).collect();
        Ok(Self {
            driver,
            arm,
            free,
            flight: HashMap::new(),
            next_intent: 0,
            budget: PULL,
            reconnect_at,
            started: 0,
            wire,
        })
    }

    fn intent(&mut self) -> Vec<u8> {
        self.next_intent += 1;
        self.next_intent.to_le_bytes().to_vec()
    }

    /// One call on the FIFO, waited for. Its Fate stays as the kernel left it.
    fn call<A: Wire, R: Wire>(&mut self, binding: &CallBinding<A, R>, args: &A) -> Result<(Vec<u8>, FateOutcome), String> {
        let id = self.intent();
        let place = self.driver.state().place().clone();
        let command = binding
            .queued(&place, id.clone(), args, DEADLINE_MS, FIFO.to_vec())
            .map_err(|e| format!("{e:?}"))?;
        self.driver.submit(command).map_err(|e| format!("refused {e:?}"))?;
        let deadline = Instant::now() + Duration::from_millis(u64::from(DEADLINE_MS) * 2);
        loop {
            match self.driver.next(&self.budget, deadline) {
                PullResult::Page(page) => {
                    let fate = fates(&page.unit).iter().find(|f| f.intent == id).cloned();
                    self.driver.release(page.id);
                    if let Some(fate) = fate {
                        return Ok((id, fate.outcome));
                    }
                }
                PullResult::NeedBudget(need) => self.budget = need,
                PullResult::Empty if Instant::now() >= deadline || self.driver.state().is_ended() => {
                    return Err("no Fate before the deadline".into());
                }
                PullResult::Empty => {}
            }
        }
    }

    fn returned<A: Wire, T: Wire, E: Wire + std::fmt::Debug>(
        &mut self,
        binding: &CallBinding<A, Result<T, E>>,
        args: &A,
    ) -> Result<T, String> {
        match self.call(binding, args)?.1 {
            FateOutcome::Runner(Outcome::Returned(bytes), _) => match binding.result.decode(&bytes) {
                Ok(Ok(value)) => Ok(value),
                Ok(Err(error)) => Err(format!("Error {error:?}")),
                Err(e) => Err(format!("result {e:?}")),
            },
            other => Err(outcome_class(&other)),
        }
    }

    fn settle(&mut self, fate: &Fate, done: &mut Vec<Finished>) {
        let Some((tag, from, to, queue)) = self.flight.remove(&fate.intent) else {
            return;
        };
        if self.arm == Arm::SendOnce {
            self.free.push(queue);
        }
        let result = match &fate.outcome {
            FateOutcome::Runner(Outcome::Returned(bytes), _) => match api::transfer.result.decode(bytes) {
                Ok(Ok(())) => Ok(()),
                Ok(Err(error)) => Err(format!("Error {error:?}")),
                Err(e) => Err(format!("result {e:?}")),
            },
            other => Err(outcome_class(other)),
        };
        let mut wire = self.wire.lock().unwrap();
        *wire.fates.entry(result.clone().err().unwrap_or_else(|| "Ok".into())).or_default() += 1;
        if fate.outcome == FateOutcome::LocallyUnknown {
            wire.unknown.push((from, to));
        }
        if result.is_err() {
            let retained = self.driver.state().pending().iter().any(|p| {
                p.intent == fate.intent && matches!(p.phase, IntentPhase::Retained(_))
            });
            if retained && self.driver.submit(HostCommand::Acknowledge(fate.intent.clone())).is_ok() {
                wire.acknowledged += 1;
            } else {
                wire.unacknowledged_failures += 1;
            }
        }
        done.push((tag, result));
    }
}

impl Session for Client {
    fn start(&mut self, tag: u64, from: u32, to: u32) -> Result<(), String> {
        let queue = match self.arm {
            Arm::Recovered => FIFO.to_vec(),
            Arm::SendOnce => self.free.pop().ok_or("no free send-once slot")?,
        };
        let id = self.intent();
        let place = self.driver.state().place();
        let args = Entry0Args { from_id: from, to_id: to, amount: 1 };
        let command = api::transfer
            .queued(place, id.clone(), &args, DEADLINE_MS, queue.clone())
            .map_err(|e| format!("{e:?}"))?;
        if let Err(refusal) = self.driver.submit(command) {
            if self.arm == Arm::SendOnce {
                self.free.push(queue);
            }
            return Err(format!("refused {refusal:?}"));
        }
        self.flight.insert(id, (tag, from, to, queue));
        self.started += 1;
        self.wire.lock().unwrap().submitted += 1;
        if self.reconnect_at == Some(self.started) {
            self.driver.submit(HostCommand::Reconnect).map_err(|e| format!("reconnect {e:?}"))?;
        }
        Ok(())
    }

    fn poll(&mut self, mut until: Instant, done: &mut Vec<Finished>) {
        loop {
            match self.driver.next(&self.budget, until) {
                PullResult::Page(page) => {
                    for fate in fates(&page.unit).to_vec() {
                        self.settle(&fate, done);
                    }
                    if let Publication::Ended(end) = &page.unit {
                        let reason = format!("Ended {:?}", end.reason);
                        *self.wire.lock().unwrap().fates.entry(format!("session {reason}")).or_default() += 1;
                        eprintln!("session {reason} close code {:?}", self.driver.state().last_close_code());
                        done.extend(self.flight.drain().map(|(_, (tag, ..))| (tag, Err(reason.clone()))));
                    }
                    self.driver.release(page.id);
                    if !done.is_empty() {
                        until = Instant::now();
                    }
                }
                PullResult::NeedBudget(need) => self.budget = need,
                PullResult::Empty => return,
            }
        }
    }
}

fn arm(args: &Args) -> Arm {
    let arm = match args.text("arm", "").as_str() {
        "recovered" => Arm::Recovered,
        "send-once" => Arm::SendOnce,
        _ => fail("--arm recovered|send-once"),
    };
    let declared = keynote2_place::configuration().entries[api::transfer.index].want.recovery.clone();
    let want = if arm == Arm::Recovered { Recovery::Recovered } else { Recovery::Unrecovered };
    if declared.as_ref() != Some(&want) {
        fail(&format!("this build's transfer declares {declared:?}, not the {want:?} arm"));
    }
    arm
}

fn totals(client: &mut Client, initial: u64) -> String {
    let totals = client
        .returned(&api::verify, &initial)
        .unwrap_or_else(|e| fail(&format!("verify: {e}")));
    let c = &totals.checksum;
    let bytes = [
        c.item0, c.item1, c.item2, c.item3, c.item4, c.item5, c.item6, c.item7, c.item8, c.item9, c.item10,
        c.item11, c.item12, c.item13, c.item14, c.item15, c.item16, c.item17, c.item18, c.item19, c.item20,
        c.item21, c.item22, c.item23, c.item24, c.item25, c.item26, c.item27, c.item28, c.item29, c.item30,
        c.item31,
    ];
    let hex: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
    format!(
        "{{\"totals\": {{\"count\": \"{}\", \"sum\": \"{}\", \"min\": \"{}\", \"changed\": \"{}\", \"checksum\": \"{hex}\"}}}}",
        totals.count, totals.sum, totals.min, totals.changed
    )
}

fn main() {
    let args = Args::parse();
    let phase = args.text("phase", "");
    let url = args.text("url", "ws://127.0.0.1:4110/hirsel");
    let accounts: u32 = args.number("accounts", 100_000);
    let initial: u64 = args.number("initial", 1_000_000_000);
    if phase == "pairs" {
        let out = args.path("out").unwrap_or_else(|| fail("--out"));
        return Pairs::uniform(accounts, args.number("pairs", 10_000_000)).write(&out);
    }
    let arm = arm(&args);
    match phase.as_str() {
        "seed" => {
            let mut client = Client::open(&url, arm, 1, None).unwrap_or_else(|e| fail(&e));
            for start in (0..accounts).step_by(10_000) {
                let count = (accounts - start).min(10_000);
                client
                    .returned(&api::seed, &Entry2Args { start, count, balance: initial })
                    .unwrap_or_else(|e| fail(&format!("seed {start}: {e}")));
            }
            let mut fresh = Client::open(&url, arm, 1, None).unwrap_or_else(|e| fail(&e));
            println!("{{\"seeded\": {}}}", totals(&mut fresh, initial));
        }
        "verify" => {
            let mut client = Client::open(&url, arm, 1, None).unwrap_or_else(|e| fail(&e));
            println!("{{\"verified\": {}}}", totals(&mut client, initial));
        }
        "dump" => dump(&url, arm, accounts, &args),
        "probe" => probe(&url, arm, initial),
        "run" => run(&url, arm, initial, &args),
        _ => fail("phase pairs|seed|run|verify|dump|probe"),
    }
}

/// Every balance by get_account, as little-endian u64 in id order.
fn dump(url: &str, arm: Arm, accounts: u32, args: &Args) {
    let out = args.path("out").unwrap_or_else(|| fail("--out"));
    let mut client = Client::open(url, arm, 1, None).unwrap_or_else(|e| fail(&e));
    let mut bytes = Vec::with_capacity(accounts as usize * 8);
    for id in 0..accounts {
        let balance = client
            .returned(&api::get_account, &id)
            .unwrap_or_else(|e| fail(&format!("get_account {id}: {e}")))
            .unwrap_or_else(|| fail(&format!("account {id} missing")));
        bytes.extend_from_slice(&balance.to_le_bytes());
    }
    write(&out, &bytes);
}

/// CLIENT-SPEC section 6 "Retained failures": a returned `Error` is a failure, Retained with its
/// arguments until `Acknowledge`. The transfer overdraws account 0, so it changes no balance.
fn probe(url: &str, arm: Arm, initial: u64) {
    let mut client = Client::open(url, arm, 1, None).unwrap_or_else(|e| fail(&e));
    let args = Entry0Args { from_id: 0, to_id: 1, amount: initial * 4 };
    let (id, outcome) = client.call(&api::transfer, &args).unwrap_or_else(|e| fail(&e));
    let typed = match &outcome {
        FateOutcome::Runner(Outcome::Returned(bytes), _) => format!("{:?}", api::transfer.result.decode(bytes)),
        other => outcome_class(other),
    };
    let phase = client
        .driver
        .state()
        .pending()
        .into_iter()
        .find(|p| p.intent == id)
        .map(|p| format!("{:?}", p.phase));
    let acknowledged = client.driver.submit(HostCommand::Acknowledge(id.clone()));
    let after = client.driver.state().pending().iter().any(|p| p.intent == id);
    let retained = matches!(&phase, Some(p) if p.starts_with("Retained"));
    println!(
        "{{\"probe\": \"returned_error_retained\", \"outcome\": {}, \"phase_before_acknowledge\": {}, \
         \"acknowledge\": {}, \"pending_after_acknowledge\": {after}, \"pass\": {}}}",
        json_string(&typed),
        phase.as_deref().map_or("null".into(), json_string),
        json_string(&format!("{acknowledged:?}")),
        retained && acknowledged.is_ok() && !after,
    );
}

fn run(url: &str, arm: Arm, initial: u64, args: &Args) {
    let plan = Plan::from(args);
    let pairs = Pairs::uniform(plan.accounts, args.number("pairs", 10_000_000));
    let reconnect_at: Option<u64> = args.optional("reconnect-at");
    let wires = Mutex::new(Vec::new());
    let mut outcome = ops::run(&plan, &pairs, |worker| {
        let fault = reconnect_at.filter(|_| worker == plan.offset);
        let client = Client::open(url, arm, plan.depth, fault)?;
        wires.lock().unwrap().push(client.wire.clone());
        Ok(client)
    });
    let mut wire = Tap::default();
    for one in wires.into_inner().unwrap() {
        wire.merge(&one.lock().unwrap());
    }
    let verify = if plan.gate.is_none() {
        Client::open(url, arm, 1, None).map(|mut c| totals(&mut c, initial)).unwrap_or_else(|e| format!("{{\"error\": {}}}", json_string(&e)))
    } else {
        "null".into()
    };
    let label = match arm {
        Arm::Recovered => "recovered-fifo",
        Arm::SendOnce => "send-once-slots",
    };
    let out = format!(
        "{{\"connector\": \"hirsel\", \"driver\": \"rust-sdk\", \"label\": \"hirsel:{label}\", \"accounts\": {}, \
         \"initial_balance\": \"{initial}\", \"pipelined\": {}, \"max_inflight_per_worker\": {}, \
         \"deadline_ms\": {DEADLINE_MS}, \"result\": {}, \"wire\": {}, \"verify\": {verify}}}\n",
        plan.accounts,
        plan.depth > 1,
        plan.depth,
        outcome.result_json(&plan),
        wire.json(),
    );
    outcome.write_deltas(&plan);
    write(&plan.out, out.as_bytes());
}

fn write(path: &Path, bytes: &[u8]) {
    std::fs::write(path, bytes).unwrap_or_else(|e| fail(&format!("{}: {e}", path.display())));
}
