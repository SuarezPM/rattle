#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Coverage-guided fuzzing of stack/tls, with rustc and the libFuzzer that comes with clang (on Debian or Ubuntu:
# apt install clang libclang-rt-dev). No crate is used.
#   sh fuzz/run.sh handshake|quic|connected [seconds]
set -eu
target=${1:?name a target: handshake, quic or connected}
seconds=${2:-60}
here=$(cd "$(dirname "$0")" && pwd)
# A program is built here and run from here, so no other user may write to it: not a fixed name in /tmp.
umask 077
out=${FUZZ_OUT:-${XDG_CACHE_HOME:-${HOME:?set HOME or FUZZ_OUT}/.cache}/rattle-fuzz-tls}/$target
mkdir -p "$out/corpus" "$out/seeds"
coverage="-Cembed-bitcode=no -Cpasses=sancov-module -Cllvm-args=-sanitizer-coverage-level=4 -Cllvm-args=-sanitizer-coverage-inline-8bit-counters
    -Cllvm-args=-sanitizer-coverage-pc-table -Cllvm-args=-sanitizer-coverage-trace-compares"
# shellcheck disable=SC2086
rustc --edition 2024 --crate-type rlib --crate-name foreign -C opt-level=2 "$here/../../foreign/src/lib.rs" -o "$out/libforeign.rlib"
# shellcheck disable=SC2086
rustc --edition 2024 --crate-type rlib --crate-name crypto -C opt-level=2 -C debug-assertions -C overflow-checks \
    $coverage -L "$out" --extern foreign="$out/libforeign.rlib" "$here/../../crypto/src/lib.rs" -o "$out/libcrypto.rlib"
# shellcheck disable=SC2086
rustc --edition 2024 --crate-type rlib --crate-name tls -C opt-level=2 -C debug-assertions -C overflow-checks \
    $coverage -L "$out" --extern crypto="$out/libcrypto.rlib" "$here/../../tls/src/lib.rs" -o "$out/libtls.rlib"
# shellcheck disable=SC2086
rustc --edition 2024 -C opt-level=2 -C debug-assertions -C overflow-checks $coverage -L "$out" --extern tls="$out/libtls.rlib" --extern crypto="$out/libcrypto.rlib" \
    -C linker=clang -C link-arg=-fsanitize=fuzzer "$here/$target.rs" -o "$out/fuzz"
if [ "$target" = connected ]; then
    # Who is tested and how its bytes come. Then an action, a length and bytes, again and again.
    # To our server: data both ways, a KeyUpdate that asks for an answer, data and a close_notify.
    printf '\002\007\000\004ours\000\000\006theirs\003\000\002\030\001\000\000\004more\002\000\002\001\000' > "$out/seeds/server"
    # As many KeyUpdates in a row as may come, twice.
    printf '\004\003\000\002\030\001\003\000\002\030\000\000\000\001x\003\000\002\030\000\003\000\002\030\001' > "$out/seeds/updates"
    # Two records in one call that are more than the read queue takes.
    { printf '\002\000\004\114%01100d' 1; printf '\000\004\114%01100d' 2; } > "$out/seeds/queue"
    # A close_notify in the clear after a KeyUpdate, and a record with one byte too many.
    printf '\004\003\000\002\030\000\006\000\007\025\003\003\000\002\001\000' > "$out/seeds/clear"
    printf '\000\000\100\001%016385d' 1 > "$out/seeds/long"
    # To our client: a ticket, a KeyUpdate, data after our close, and a user_canceled.
    printf '\003\003\000\003\004\001\002\003\000\002\030\000\010\000\000\000\000\004late\002\000\002\001\132' > "$out/seeds/client"
fi
exec "$out/fuzz" -max_total_time="$seconds" -max_len=20000 -timeout=10 -artifact_prefix="$out/" "$out/corpus" "$out/seeds"
