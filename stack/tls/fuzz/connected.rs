// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

//! What a connection reads after the handshake. The first byte chooses who is tested (our server or our client) and
//! how the bytes come: cut, or several records together. Then come (action, two-byte length, bytes).
//! This program is the other end. It seals the bytes with the right keys, so that they are read and not refused for
//! their tag, and `Model` says what must come of them.

#![no_main]

use std::sync::Arc;
use tls::client::{CertError, CertVerifier, ClientConfig, ClientConnection, Presented, ServerName};
use tls::client_hello::ClientHello;
use tls::connection::{Failed, Limits, Random, RandomError, ServerConfig, ServerConnection, SignError, Signer, Status};
use tls::extension::{self, Extension, KeyShareEntry, types};
use tls::handshake::write_message;
use tls::reader::Writer;
use tls::recordlayer::{Event, RecordLayer};
use tls::schedule::{EarlySecret, TrafficSecret, Transcript};
use tls::server::{self, CertificateEntryOut, ServerHello, ServerHelloOut, ServerKeyShare};
use tls::{Alert, AlertDescription as A, client};

const X25519: u16 = 29;
const CHACHA: u16 = 0x1303;
const ECDSA: u16 = 0x0403;
const SECRET: [u8; 32] = [0x42; 32];

// Low, so that short inputs pass them. Each input is at most 20,000 bytes, so the write queue never fills.
const MAX_MESSAGE: usize = 600;
const IN_A_ROW: usize = 2;

fn limits() -> Limits {
    Limits {
        max_message: MAX_MESSAGE,
        read_queue: 1000,
        max_ignored: IN_A_ROW,
        max_key_updates: IN_A_ROW,
        ..Limits::default()
    }
}

// Deterministic for the comparison. No signature is made or checked here.
struct Fixed;

impl Random for Fixed {
    fn fill(&mut self, buf: &mut [u8]) -> Result<(), RandomError> {
        buf.fill(7);
        Ok(())
    }
}

impl Signer for Fixed {
    fn algorithm(&self) -> u16 {
        ECDSA
    }

    fn sign(&self, _: &[u8]) -> Result<Vec<u8>, SignError> {
        Ok(vec![1])
    }
}

impl CertVerifier for Fixed {
    fn schemes(&self) -> &[u16] {
        &[ECDSA]
    }

    fn verify(&self, _: &Presented<'_>) -> Result<(), CertError> {
        Ok(())
    }
}

enum Tested {
    Server(ServerConnection),
    Client(ClientConnection),
}

macro_rules! either {
    ($tested:expr, $c:ident => $call:expr) => {
        match $tested {
            Tested::Server($c) => $call,
            Tested::Client($c) => $call,
        }
    };
}

impl Tested {
    fn state(&self) -> State {
        match self {
            Tested::Server(c) => match c.status() {
                Status::Handshaking => panic!("still in the handshake"),
                Status::Connected { .. } => State::Open,
                Status::Closing => State::Closing,
                Status::Failed(failed) => State::Failed(failed),
            },
            Tested::Client(c) => match c.status() {
                client::Status::Handshaking => panic!("still in the handshake"),
                client::Status::Connected { .. } => State::Open,
                client::Status::Closing => State::Closing,
                client::Status::Failed(failed) => State::Failed(failed),
            },
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum State {
    Open,
    Closing,
    Failed(Failed),
}

/// The other end: reads with the record layer of the crate and seals by hand.
struct Peer {
    layer: RecordLayer,
    reads: TrafficSecret,
    writes: TrafficSecret,
    sequence: u64,
    seen: Seen,
}

/// What came out of the tested end.
#[derive(Debug, Default, PartialEq)]
struct Seen {
    /// The application data that it read.
    data: Vec<u8>,
    /// What it sent: data, the number of its `KeyUpdate` messages, and alerts.
    sent: Vec<u8>,
    updates: usize,
    alerts: Vec<Alert>,
}

impl Peer {
    /// Any bytes as `TLSInnerPlaintext`: content, type and padding.
    fn seal(&mut self, inner: &[u8]) -> Vec<u8> {
        let (mut key, mut nonce) = ([0; 32], [0; 12]);
        crypto::hkdf::expand_label(&self.writes.bytes(), b"key", &[], &mut key).unwrap();
        crypto::hkdf::expand_label(&self.writes.bytes(), b"iv", &[], &mut nonce).unwrap();
        for (n, s) in nonce[4..].iter_mut().zip(self.sequence.to_be_bytes()) {
            *n ^= s;
        }
        self.sequence += 1;
        let mut record = vec![23, 3, 3];
        record.extend(u16::try_from(inner.len() + 16).unwrap().to_be_bytes());
        let sealed = crypto::aead::seal(&key, &nonce, &record, inner).unwrap();
        record.extend(sealed);
        record
    }

    fn rekey(&mut self) {
        self.writes = self.writes.next();
        self.sequence = 0;
    }

    /// Takes what the tested end has to say. All of it must be records that open, of a kind that it may send.
    fn listen(&mut self, tested: &mut Tested) {
        let bytes = either!(tested, c => c.output());
        let mut rest = &bytes[..];
        while !rest.is_empty() {
            rest = &rest[self.layer.push(rest)..];
            while let Some(event) = self.layer.next().unwrap() {
                match event {
                    Event::Data(data) => self.seen.sent.extend(data),
                    Event::Alert(alert) => self.seen.alerts.push(alert),
                    Event::Message(message) => {
                        assert_eq!(message.as_bytes(), [24, 0, 0, 1, 0]);
                        self.seen.updates += 1;
                        self.reads = self.reads.next();
                        self.layer.set_read_keys(&self.reads).unwrap();
                    }
                    other => panic!("{other:?}"),
                }
            }
        }
    }

    /// Gives `bytes` as `way` says, and reads the data in pieces of the same size.
    fn give(&mut self, tested: &mut Tested, bytes: &[u8], way: Way) -> Result<(), Failed> {
        let cut = if let Way::Cut(size) = way { size } else { usize::MAX };
        for piece in bytes.chunks(cut) {
            let mut rest = piece;
            while !rest.is_empty() {
                let taken = either!(tested, c => c.receive(rest));
                loop {
                    let data = either!(tested, c => c.read(cut));
                    if data.is_empty() {
                        break;
                    }
                    self.seen.data.extend(data);
                }
                self.listen(tested);
                let taken = taken?;
                assert!(taken > 0, "nothing was taken with an empty queue");
                rest = &rest[taken..];
            }
        }
        Ok(())
    }
}

/// The messages in the bytes of a record layer's output, without the change_cipher_spec records.
fn messages(layer: &mut RecordLayer, bytes: &[u8]) -> Vec<Vec<u8>> {
    let (mut rest, mut all) = (bytes, Vec::new());
    while !rest.is_empty() {
        rest = &rest[layer.push(rest)..];
        while let Some(event) = layer.next().unwrap() {
            match event {
                Event::Message(message) => all.push(message.as_bytes().to_vec()),
                Event::Ignored => {}
                other => panic!("{other:?}"),
            }
        }
    }
    all
}

fn with_our_server() -> (Tested, Peer) {
    let config = ServerConfig { chain: vec![vec![1]], alpn: vec![], signer: Box::new(Fixed), limits: limits() };
    let mut tested = ServerConnection::new(Arc::new(config), Box::new(Fixed));
    let share = KeyShareEntry { group: X25519, key_exchange: &crypto::x25519::public_key(&SECRET) };
    let mut w = Writer::new();
    w.u16(0x0303);
    w.bytes(&[9; 32]);
    w.bytes(&[0, 0, 2, 0x13, 3, 1, 0]);
    let extensions = [
        Extension { kind: types::SUPPORTED_VERSIONS, data: &[2, 3, 4] },
        Extension { kind: types::SUPPORTED_GROUPS, data: &[0, 2, 0, 29] },
        Extension { kind: types::SIGNATURE_ALGORITHMS, data: &[0, 2, 4, 3] },
        Extension { kind: types::KEY_SHARE, data: &extension::write_key_share_client(&[share]).unwrap() },
    ];
    extension::write_extensions(&mut w, &extensions).unwrap();
    let hello = write_message(1, &w.finish()).unwrap();

    let mut layer = RecordLayer::new(1 << 16);
    let mut transcript = Transcript::new();
    transcript.add(&hello).unwrap();
    layer.write_handshake(&hello).unwrap();
    tested.receive(&layer.take_output()).unwrap();
    // The ServerHello is the first record. The rest opens with the keys that it gives.
    let flight = tested.output();
    let (first, rest) = flight.split_at(5 + usize::from(u16::from_be_bytes([flight[3], flight[4]])));
    let hello = messages(&mut layer, first).remove(0);
    transcript.add(&hello).unwrap();
    let Some(ServerKeyShare::Entry(share)) = ServerHello::parse_message(&hello).unwrap().key_share else {
        panic!("no share in the ServerHello");
    };
    let shared = crypto::x25519::shared_secret(&SECRET, share.key_exchange.try_into().unwrap()).unwrap();
    let secret = EarlySecret::without_psk().into_handshake(&shared);
    let (ours, theirs) = (secret.client_traffic(&transcript.hash()), secret.server_traffic(&transcript.hash()));
    layer.set_read_keys(&theirs).unwrap();
    for message in messages(&mut layer, rest) {
        transcript.add(&message).unwrap();
    }
    let finished = server::write_finished(&ours.finished_key().verify_data(&transcript.hash())).unwrap();
    layer.set_write_keys(&ours);
    layer.write_handshake(&finished).unwrap();
    tested.receive(&layer.take_output()).unwrap();
    let main = secret.into_main();
    let (writes, reads) = (main.client_traffic(&transcript.hash()), main.server_traffic(&transcript.hash()));
    layer.set_read_keys(&reads).unwrap();
    (Tested::Server(tested), Peer { layer, reads, writes, sequence: 0, seen: Seen::default() })
}

fn with_our_client() -> (Tested, Peer) {
    let mut config = ClientConfig::new(ServerName::parse("a.test").unwrap(), Box::new(Fixed));
    config.limits = limits();
    // The second hello has the one share that the server asks for, and no slower one.
    config.ask_for_retry = true;
    let mut tested = ClientConnection::new(Arc::new(config), Box::new(Fixed)).unwrap();
    let mut layer = RecordLayer::new(1 << 16);
    layer.set_ccs_window(true);

    let first = messages(&mut layer, &tested.output()).remove(0);
    let echo = ClientHello::parse_message(&first).unwrap().legacy_session_id.to_vec();
    let mut transcript = Transcript::after_retry_of(&first).unwrap();
    let retry = server::write_hello_retry_request(&echo, CHACHA, Some(X25519), None).unwrap();
    transcript.add(&retry).unwrap();
    layer.write_handshake(&retry).unwrap();
    tested.receive(&layer.take_output()).unwrap();
    let second = messages(&mut layer, &tested.output()).remove(0);
    transcript.add(&second).unwrap();
    let share = ClientHello::parse_message(&second).unwrap().key_shares.unwrap().find(X25519).unwrap();
    let shared = crypto::x25519::shared_secret(&SECRET, share.key_exchange.try_into().unwrap()).unwrap();

    let hello = server::write_server_hello(&ServerHelloOut {
        random: &[9; 32],
        legacy_session_id_echo: &echo,
        cipher_suite: CHACHA,
        key_share: Some(KeyShareEntry { group: X25519, key_exchange: &crypto::x25519::public_key(&SECRET) }),
        pre_shared_key: None,
    })
    .unwrap();
    transcript.add(&hello).unwrap();
    layer.write_handshake(&hello).unwrap();
    let secret = EarlySecret::without_psk().into_handshake(&shared);
    let (theirs, ours) = (secret.client_traffic(&transcript.hash()), secret.server_traffic(&transcript.hash()));
    layer.set_write_keys(&ours);
    layer.set_read_keys(&theirs).unwrap();
    for message in [
        server::write_encrypted_extensions(&[]).unwrap(),
        server::write_certificate(&[], &[CertificateEntryOut { cert_data: &[1], extensions: &[] }]).unwrap(),
        server::write_certificate_verify(ECDSA, &[1]).unwrap(),
    ] {
        transcript.add(&message).unwrap();
        layer.write_handshake(&message).unwrap();
    }
    let finished = server::write_finished(&ours.finished_key().verify_data(&transcript.hash())).unwrap();
    transcript.add(&finished).unwrap();
    layer.write_handshake(&finished).unwrap();
    tested.receive(&layer.take_output()).unwrap();
    assert_eq!(messages(&mut layer, &tested.output()).len(), 1);
    let main = secret.into_main();
    let (reads, writes) = (main.client_traffic(&transcript.hash()), main.server_traffic(&transcript.hash()));
    layer.set_ccs_window(false);
    layer.set_read_keys(&reads).unwrap();
    (Tested::Client(tested), Peer { layer, reads, writes, sequence: 0, seen: Seen::default() })
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum End {
    /// The peer's `close_notify` came.
    Closed,
    /// The alert, and whether it was the peer's.
    Failed(A, bool),
}

/// What RFC 9846 and the tables of `connection.rs` and `client.rs` say of the same records, written apart from them.
#[derive(Default)]
struct Model {
    is_client: bool,
    part: Vec<u8>,
    ignored: usize,
    updates_in_row: usize,
    we_closed: bool,
    end: Option<End>,
    seen: Seen,
}

impl Model {
    fn fail(&mut self, description: A) {
        self.end = Some(End::Failed(description, false));
        self.seen.alerts.push(Alert::fatal(description));
    }

    fn ignore(&mut self) {
        self.ignored += 1;
        if self.ignored > IN_A_ROW {
            self.fail(A::UnexpectedMessage);
        }
    }

    /// One record. True if the peer has to write with its next keys from here on.
    fn record(&mut self, inner: &[u8], damaged: bool) -> bool {
        if self.end.is_some() {
            return false;
        }
        if inner.len() + 16 > (1 << 14) + 256 {
            self.fail(A::RecordOverflow);
            return false;
        }
        if damaged {
            self.fail(A::BadRecordMac);
            return false;
        }
        if inner.len() > (1 << 14) + 1 {
            self.fail(A::RecordOverflow);
            return false;
        }
        let Some(at) = inner.iter().rposition(|b| *b != 0) else {
            self.fail(A::UnexpectedMessage);
            return false;
        };
        let content = &inner[..at];
        match (inner[at], content) {
            (22, [_, ..]) => return self.handshake(content),
            (21 | 23, _) if !self.part.is_empty() => self.fail(A::UnexpectedMessage),
            (23, []) => self.ignore(),
            (23, _) => {
                (self.ignored, self.updates_in_row) = (0, 0);
                self.seen.data.extend_from_slice(content);
            }
            (21, [_, 0]) => self.end = Some(End::Closed),
            (21, [_, 90]) => self.ignore(),
            (21, [_, code]) => self.end = Some(End::Failed(A::from_u8(*code), true)),
            (21, [_, ..]) => self.fail(A::DecodeError),
            _ => self.fail(A::UnexpectedMessage),
        }
        false
    }

    fn handshake(&mut self, content: &[u8]) -> bool {
        self.part.extend_from_slice(content);
        while let [kind, a, b, c, ..] = self.part[..] {
            let n = u32::from_be_bytes([0, a, b, c]) as usize;
            if n > MAX_MESSAGE {
                self.fail(A::DecodeError);
                return false;
            }
            if self.part.len() < 4 + n {
                return false;
            }
            let body: Vec<u8> = self.part.drain(..4 + n).skip(4).collect();
            self.ignored = 0;
            match (kind, &body[..]) {
                // Our client drops a ticket unread, so what is in it is not judged here either.
                (4, _) if self.is_client => continue,
                (24, [0 | 1]) => {
                    self.updates_in_row += 1;
                    if self.updates_in_row > IN_A_ROW || !self.part.is_empty() {
                        self.fail(A::UnexpectedMessage);
                        return false;
                    }
                    if body[0] == 1 && !self.we_closed {
                        self.seen.updates += 1;
                    }
                    return true;
                }
                (24, [_]) => self.fail(A::IllegalParameter),
                (24, _) => self.fail(A::DecodeError),
                _ => self.fail(A::UnexpectedMessage),
            }
            return false;
        }
        false
    }
}

fn deliver(tested: &mut Tested, peer: &mut Peer, waiting: &mut Vec<u8>, way: Way, failed: &mut Option<Failed>) {
    if let Err(error) = peer.give(tested, waiting, way) {
        assert_eq!(*failed.get_or_insert(error), error);
    }
    waiting.clear();
}

/// How the tested end gets its bytes.
#[derive(Clone, Copy, PartialEq)]
enum Way {
    /// One call for each record.
    Whole,
    /// Each record in pieces of this size.
    Cut(usize),
    /// Records that follow each other in one call, as they can come from a socket.
    Together,
}

/// Runs the input. The model says all until bytes come that are no record of ours, and then what they must not change.
fn exercise(is_client: bool, mut input: &[u8], way: Way) -> (Seen, State) {
    let (mut tested, mut peer) = if is_client { with_our_client() } else { with_our_server() };
    assert_eq!(tested.state(), State::Open);
    let mut model = Some(Model { is_client, ..Model::default() });
    let mut before = None;
    let mut failed = None;
    let mut waiting = Vec::new();
    while let [action, hi, lo, rest @ ..] = input {
        let n = usize::from(u16::from_be_bytes([*hi, *lo])).min(rest.len());
        let (bytes, after) = rest.split_at(n);
        input = after;
        let (kind, padding) = (action % 9, usize::from(action / 9));
        let mut inner = bytes.to_vec();
        if let (3, [message_type, body @ ..]) = (kind, bytes) {
            inner = write_message(*message_type, body).unwrap();
        }
        if let 0..=3 = kind {
            inner.push([23, 22, 21, 22][usize::from(kind)]);
            inner.resize(inner.len() + padding, 0);
        }
        // Before the tested end does something itself, it reads what has been sent.
        if kind > 6 {
            deliver(&mut tested, &mut peer, &mut waiting, way, &mut failed);
        }
        match kind {
            // With a type and padding: data, a handshake fragment, an alert, a whole handshake message.
            // Then the bytes as the whole inner plaintext, and the same with a wrong tag.
            0..=5 => {
                let damaged = kind == 5;
                let mut record = peer.seal(&inner);
                if damaged {
                    *record.last_mut().unwrap() ^= 1;
                }
                waiting.extend(record);
                if model.as_mut().is_some_and(|m| m.record(&inner, damaged)) {
                    peer.rekey();
                }
            }
            6 => {
                waiting.extend_from_slice(bytes);
                if !bytes.is_empty() {
                    before = before.or(model.take());
                }
            }
            7 => {
                let wrote = either!(&mut tested, c => c.write(bytes));
                peer.listen(&mut tested);
                if let Some(m) = &mut model {
                    if matches!(m.end, Some(End::Failed(..))) {
                        assert_eq!(wrote.err(), failed);
                    } else {
                        let all = if m.we_closed { 0 } else { n };
                        assert_eq!(wrote, Ok(all));
                        m.seen.sent.extend_from_slice(&bytes[..all]);
                    }
                }
            }
            _ => {
                either!(&mut tested, c => c.close());
                peer.listen(&mut tested);
                if let Some(m) = &mut model {
                    if !m.we_closed && !matches!(m.end, Some(End::Failed(..))) {
                        m.we_closed = true;
                        m.seen.alerts.push(Alert::close_notify());
                    }
                }
            }
        }
        if way != Way::Together {
            deliver(&mut tested, &mut peer, &mut waiting, way, &mut failed);
        }
    }
    deliver(&mut tested, &mut peer, &mut waiting, way, &mut failed);
    let state = tested.state();
    if let Some(mut m) = model {
        // Of the updates that come in one call, one answer is enough, and none if the same call fails.
        if way == Way::Together {
            assert!(peer.seen.updates <= m.seen.updates);
            if !matches!(state, State::Failed(_)) {
                assert_eq!(peer.seen.updates == 0, m.seen.updates == 0);
            }
            m.seen.updates = peer.seen.updates;
        }
        assert_eq!(peer.seen, m.seen);
        match (state, m.end) {
            (State::Failed(f), Some(End::Failed(description, from_peer))) => {
                assert_eq!((f.alert.description, f.from_peer), (description, from_peer));
            }
            (State::Closing, Some(End::Closed)) => {}
            (State::Closing, None) => assert!(m.we_closed),
            (State::Open, None) => assert!(!m.we_closed),
            other => panic!("{other:?}"),
        }
        assert_eq!(either!(&mut tested, c => c.end_of_input()).is_ok(), m.end == Some(End::Closed));
    }
    // Nothing authenticates bytes that are no record of ours: they end the connection or wait, and give nothing.
    if let Some(m) = before {
        assert_eq!(peer.seen.data, m.seen.data);
        assert!(peer.seen.updates <= m.seen.updates);
        assert_eq!(either!(&mut tested, c => c.end_of_input()).is_ok(), m.end == Some(End::Closed));
        if let State::Failed(f) = state {
            assert_eq!(f.from_peer, matches!(m.end, Some(End::Failed(_, true))));
        }
    }
    (peer.seen, state)
}

#[unsafe(no_mangle)]
pub extern "C" fn LLVMFuzzerTestOneInput(data: *const u8, size: usize) -> i32 {
    // SAFETY: libFuzzer gives size readable bytes at data for nonempty input.
    if size != 0 {
        let input = unsafe { std::slice::from_raw_parts(data, size) };
        let is_client = input[0] & 1 != 0;
        let way = if input[0] & 2 != 0 { Way::Together } else { Way::Cut(usize::from(input[0] >> 2) + 1) };
        let (one_by_one, state) = exercise(is_client, &input[1..], Way::Whole);
        let (mut other, other_state) = exercise(is_client, &input[1..], way);
        if way == Way::Together {
            other.updates = one_by_one.updates;
        }
        assert_eq!((one_by_one, state), (other, other_state));
    }
    0
}
