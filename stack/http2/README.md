# http2

HTTP/2 for the Rattle back end, so far HPACK header compression (RFC 7541) the binary frames, stream states with flow control, and one server connection driven from bytes to events (RFC 9113). Tracking: [#35](https://github.com/rattle-foundation/rattle/issues/35).

All code here is pure (no sockets, no clocks, no threads, no `unsafe`, standard library only) so it can be verified in AnTT when moved from `.rs` to `.rt`.

## Current scope: HPACK

| Module | What it does |
|---|---|
| `hpack::integer` | Prefix-coded integers for 1–8 bit prefixes (RFC 7541 section 5.1) |
| `hpack::huffman` | Canonical Huffman encoder and strict decoder for all 256 byte values + EOS rejection (RFC 7541 section 5.2 and Appendix B) |
| `hpack::table` | The 61-entry static table (Appendix A) and FIFO dynamic table with size accounting (`name.len() + value.len() + 32`), eviction, and max-size updates |
| `hpack::block` | Whole header blocks: an `Encoder` and a `Decoder`, each keeping its dynamic table in step with the peer's. Table size updates lead the next block (the lowest size first); never-indexed fields stay out of every table; the decoder refuses bad indexes, cut strings, misplaced or too-large size updates and lists over their size limit |

### Example

```rust
let header = http2::hpack::Header::new(b":method", b"GET");
let mut block = Vec::new();
http2::hpack::Encoder::new(true).encode(&[header.clone()], &mut block);
let mut decoder = http2::hpack::Decoder::new(4096, 4096);
assert_eq!(decoder.decode(&block).unwrap(), vec![header]);
```

## Current scope: frames

| Module | What it does |
|---|---|
| `frame` | Reads and writes all ten frame types (RFC 9113 section 6). `decode` waits for a whole frame, refuses one longer than the advertised SETTINGS_MAX_FRAME_SIZE before its payload arrives, strips padding and ignores the reserved bit. Each wrong stream, wrong size, bad padding, zero window increment and out-of-range setting comes back as a connection or stream error with its RFC 9113 error code. Unknown types are kept so the caller can ignore them |

## Proof of the frames

A program that Rattle builds ends at a panic, and a server with it ([why](../server/README.md)). So the first code that
reads a client's bytes must not have one. `frame::decode` and `frame::encode` are proved, in
[`frame/src/frame.rt`](frame/src/frame.rt). Start with [`frame/specs/Lib.antt`](frame/specs/Lib.antt), beside RFC 9113,
sections 4.1 and 6: `bytes` says which octets a frame is, `IsWellFormed` which rules it has to meet, and `read` what a
reader makes of any octets, each error included.

- **`decode(input, most)`** ends without a panic or an overflow for every `input` and every limit, and its result is
  `read input most`.
- **`encode(frame, out)`** ends without a panic too. It appends `bytes frame` to `out` and changes nothing else.
- **What is written is read.** [`reads_what_is_written`](frame/proofs/RoundTrip.antt): for a frame that meets the rules,
  with a payload within the limit and below 2^24 octets, `read` gives that frame for its `bytes`, whatever follows them,
  and takes just those.
- **What is accepted meets the rules.** [`accepted`](frame/proofs/Accepted.antt): if `read` gives a frame, it is well
  formed, and the octets that it takes are at least 9 and no more than there are.

What the proof doesn't say:

- **Nothing about the rest of `http2`**, which also reads what a client sent: `hpack`, `stream` and `conn` are tested, and
  may panic.
- **That `read` is what RFC 9113 says** can only be read, and that includes which error each bad frame gets.
- **Padding.** `encode` writes none, so `reads_what_is_written` is about frames without it. What `decode` makes of a
  padded frame is in `read`.
- **Memory.** `decode` copies the payload. A program that runs out of memory or stack stops, with or without a proof.
- **The proof is about the `.rt` file.** rustc builds `src/frame.rs`, whose text the test
  `frame::proved::text_is_that_of_frame_rt` keeps the same but for the contracts. Change both together.

`cd stack/http2 && bazel build //frame` checks the proof.

## Current scope: streams

| Module | What it does |
|---|---|
| `stream` | The server side of one connection's streams (RFC 9113 sections 5.1 and 6.9). Client streams must be odd and rising; opening one closes the idle ones below it; streams past SETTINGS_MAX_CONCURRENT_STREAMS are refused. DATA and HEADERS on idle, half-closed or closed streams get the error section 5.1 names. Both receive windows (stream and connection) are enforced, `release` returns the WINDOW_UPDATE frames that give room back, and the send windows follow WINDOW_UPDATE and SETTINGS_INITIAL_WINDOW_SIZE, below zero if need be, never above 2^31-1 |

## Current scope: one connection

| Module | What it does |
|---|---|
| `conn` | One server connection, bytes in and bytes out. Checks the client preface and that SETTINGS comes first, answers SETTINGS and PING, joins HEADERS with their CONTINUATIONs (nothing may interleave, and a block that never ends is cut off), decodes them even for a refused stream so the HPACK tables stay in step, gives padding back at once, and turns each error into RST_STREAM or GOAWAY. A stream error on a stream that was never opened ends the connection, and what comes late on one of the latest 128 streams that the server reset is dropped: HEADERS are decoded and then ignored, DATA gives its room back to the connection, and neither gets a second RST_STREAM. A stream leaves that list once its END_STREAM has come. With more resets than 128 still on their way, the oldest is forgotten, and a late HEADERS on it ends the connection. Responses are split to the client's frame size and sent within its windows; END_STREAM waits for the last byte. A stream that is reset makes room for the next one, so once a `recv` holds more than 1 MiB of headers (`MAX_RESET_HEADERS`) it leaves out the requests that are reset in the same call |

The `server` crate runs `conn` on its sockets, with prior knowledge on the port of HTTP/1.1 ([server](../server/README.md#http2)). [`https`](../https/README.md) serves HTTP/2 over TLS: when ALPN chooses `h2`, `server` runs `conn` on the TLS stream ([server](../server/README.md#http2-over-tls)).

## Tests

```sh
stack/test.sh http2
```

They check RFC 7541 Appendix C.1 integer vectors, the C.3, C.4 and C.5 header blocks byte for byte, a 50-block round trip with the tables kept equal, and overflow handling, all 256 byte values through Huffman encode/decode, invalid Huffman padding and explicit EOS rejection, and static/dynamic table indexing and eviction rules. For frames: every type round-trips byte for byte, a cut frame waits, and each refusal named above returns its error code. For streams: requests walk the states, identifier, concurrency and closed-stream rules, both receive windows, released bytes, send capacity and a shrinking initial window. For a connection: a GET from preface to response, bad prefaces, CONTINUATION rules, PING/SETTINGS/RST/GOAWAY handling, a refused stream that keeps the tables in step, broken header blocks, request-body windows and padding, and responses cut to the client's frame size and windows.

## Conformance (`h2spec`)

Tested with [`h2spec` v2.6.0](https://github.com/summerwind/h2spec/releases/tag/v2.6.0) (`70ac2294010887f48b18e2d64f5cccd48421fad1`, MIT license) using [`stack/server/examples/h2spec_server.rs`](../server/examples/h2spec_server.rs) and [`stack/server/h2spec.py`](../server/h2spec.py). `h2spec.py` is not part of `stack/test.sh` and exits `77` when `h2spec` is not found:

```sh
python3 -B stack/server/h2spec.py
python3 -B stack/server/h2spec.py --h2spec /path/to/h2spec --no-strict
```

Results on Windows (`h2spec_windows_amd64.zip` v2.6.0, `rustc --edition 2024 -D warnings`), with `GET /` returning `"hello"` (5 bytes) and `POST /` echoing the request body:

| Mode | Flags | Result |
|---|---|---|
| Dedicated HTTP/2 (`Transport::speaks_http2() == true`) | default | `146` passed, `0` skipped, `0` failed |
| Dedicated HTTP/2 (`Transport::speaks_http2() == true`) | `-S` (strict) | `147` passed, `0` skipped, `0` failed |
| Shared cleartext port (`server::serve`) | default | `145` passed, `0` skipped, `1` failed (`3.5 #2`) |
| Shared cleartext port (`server::serve`) | `-S` (strict) | `146` passed, `0` skipped, `1` failed (`3.5 #2`) |

Notes:

- **`http2/3.5 #2` (invalid connection preface) on `server::serve`:** `server::serve` sniffs the first 24 bytes so one cleartext port can serve both HTTP/2 prior knowledge and HTTP/1.1 ([server](../server/README.md#http2)). On `INVALID CONNECTION PREFACE\r\n\r\n`, it falls through to HTTP/1.1, which answers `HTTP/1.1 400 Bad Request` and closes. `h2spec` tries to read that reply as an HTTP/2 frame and reports `Error: unexpected EOF`. Dedicated HTTP/2 (`--h2-only`) sends `GOAWAY` `PROTOCOL_ERROR` and passes.
- **`http2/6.9.2 #2` (negative initial window):** skipped if `GET /` returns 2 bytes (`"ok"`) because the whole body fits inside the 3-byte window `h2spec` opens. Returning `"hello"` (5 bytes) runs the case and passes.
- **RFC 7540 vs RFC 9113 (priorities):** `h2spec` targets RFC 7540. Its priority tests (`3.3`, `5.3.1`, `6.3`) passed: `frame` validates priority framing (length 5, non-zero stream ID), and `conn` ignores priority scheduling, which RFC 9113 deprecated.
- No `h2spec` case crashed, panicked, or hung the server.

## Fuzzing

```sh
sh fuzz/run.sh frame 1200   # or block, encode, primitives; from this folder
```

Four libFuzzer targets, built with rustc and linked with the libFuzzer of clang (no crate). Each checks more than the absence of a panic:

| Target | Reads | Checks | Run |
|---|---|---|---|
| `frame` | any bytes as frames | the same frames and error when the bytes come in pieces; each frame written and read again is the same | 20 minutes, 13.6 million runs, nothing found |
| `block` | any bytes as header blocks, one after another | the dynamic table stays within its limits and the list within its size limit; each list written and read again is the same | 20 minutes, 15.9 million runs, nothing found |
| `encode` | header lists and table size changes | each block reads back as its list, with equal tables on both sides; blocks joined read as the lists joined | 20 minutes, 6.5 million runs, nothing found |
| `primitives` | any bytes as Huffman strings and integers | what is coded comes back; the Huffman reader takes only the coding its writer makes | 20 minutes, 65.3 million runs, nothing found |

They ran on Linux arm64, in a container with 2 CPUs of a virtual machine on an Apple M1 Pro, two at a time (rustc 1.101.0, clang 14.0.6).

rustc 1.100.1 crashes with the coverage flags of `run.sh`; `RUSTUP_TOOLCHAIN=1.90.0` works.
