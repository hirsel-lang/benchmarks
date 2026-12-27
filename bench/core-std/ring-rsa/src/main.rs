// The ring arm of the RSA private-key rows. Usage: ring-rsa sign|serve COUNT, or
// ring-rsa oracle for the signer's differential fuzzing.
use ring::{rand::SystemRandom, rsa::KeyPair, signature};
use rustls::crypto::{ring as provider, CryptoProvider};
use rustls::pki_types::PrivateKeyDer;
use rustls::server::NoServerSessionStorage;
use rustls::{ServerConfig, ServerConnection};
use std::alloc::{GlobalAlloc, Layout, System};
use std::io::{Read, Write};
use std::net::TcpListener;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::Arc;
use std::time::Instant;

struct Counting;
static CALLS: AtomicU64 = AtomicU64::new(0);

unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        CALLS.fetch_add(1, Relaxed);
        System.alloc(layout)
    }
    unsafe fn dealloc(&self, p: *mut u8, layout: Layout) {
        System.dealloc(p, layout)
    }
    unsafe fn realloc(&self, p: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        CALLS.fetch_add(1, Relaxed);
        System.realloc(p, layout, size)
    }
}

#[global_allocator]
static ALLOCATOR: Counting = Counting;

fn say(line: &str) {
    let mut out = std::io::stdout().lock();
    writeln!(out, "{line}").unwrap();
    out.flush().unwrap();
}

fn gate() {
    let mut go = [0];
    std::io::stdin().read_exact(&mut go).unwrap();
}

fn measured(mut work: impl FnMut()) {
    say("READY");
    gate();
    let (calls, start) = (CALLS.load(Relaxed), Instant::now());
    work();
    let (ns, calls) = (start.elapsed().as_nanos(), CALLS.load(Relaxed) - calls);
    say("STOP");
    gate();
    say(&format!("DONE {ns}\nALLOC {calls}"));
}

fn sign(count: usize) {
    let key = KeyPair::from_pkcs8(&std::fs::read("key").unwrap()).unwrap();
    let input = std::fs::read("input").unwrap();
    let rng = SystemRandom::new();
    let mut sig = vec![0; key.public().modulus_len()];
    let mut once = || {
        key.sign(&signature::RSA_PKCS1_SHA256, &rng, &input, &mut sig)
            .unwrap()
    };
    once();
    measured(|| (0..count).for_each(|_| once()));
    assert_eq!(sig, std::fs::read("wire").unwrap());
    say(&format!("RESULT {count} {} 1 0", input.len() * count));
}

fn serve(count: usize) {
    let only = CryptoProvider {
        cipher_suites: vec![provider::cipher_suite::TLS13_AES_128_GCM_SHA256],
        kx_groups: vec![provider::kx_group::X25519],
        ..provider::default_provider()
    };
    let key = PrivateKeyDer::try_from(std::fs::read("key").unwrap()).unwrap();
    let mut config = ServerConfig::builder_with_provider(Arc::new(only))
        .with_protocol_versions(&[&rustls::version::TLS13])
        .unwrap()
        .with_no_client_auth()
        .with_single_cert(vec![std::fs::read("leaf").unwrap().into()], key)
        .unwrap();
    config.send_tls13_tickets = 0;
    config.session_storage = Arc::new(NoServerSessionStorage {});
    let config = Arc::new(config);
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    say(&format!("PORT {}", listener.local_addr().unwrap().port()));
    let once = || {
        let (mut socket, _) = listener.accept().unwrap();
        socket.set_nodelay(true).unwrap();
        let mut tls = ServerConnection::new(config.clone()).unwrap();
        while tls.is_handshaking() {
            tls.complete_io(&mut socket).unwrap();
        }
    };
    once();
    measured(|| (0..count).for_each(|_| once()));
    say(&format!("RESULT {count} 0 1 1"));
}

// Each request is two little-endian u32 sizes, a PKCS#8 document and a message. The reply
// is a u32 size and the RS256 signature, or zero when ring refuses the key.
fn oracle() {
    let (mut input, mut out) = (std::io::stdin().lock(), std::io::stdout().lock());
    let rng = SystemRandom::new();
    let mut head = [0; 8];
    while input.read_exact(&mut head).is_ok() {
        let size = |at: usize| u32::from_le_bytes(head[at..at + 4].try_into().unwrap()) as usize;
        let mut body = vec![0; size(0) + size(4)];
        input.read_exact(&mut body).unwrap();
        let (doc, message) = body.split_at(size(0));
        let reply = KeyPair::from_pkcs8(doc).ok().and_then(|key| {
            let mut sig = vec![0; key.public().modulus_len()];
            key.sign(&signature::RSA_PKCS1_SHA256, &rng, message, &mut sig)
                .ok()?;
            Some(sig)
        });
        let sig = reply.unwrap_or_default();
        out.write_all(&(sig.len() as u32).to_le_bytes()).unwrap();
        out.write_all(&sig).unwrap();
        out.flush().unwrap();
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args[1] == "oracle" {
        return oracle();
    }
    let count = args[2].parse().unwrap();
    match args[1].as_str() {
        "sign" => sign(count),
        "serve" => serve(count),
        other => panic!("unknown operation {other}"),
    }
}
