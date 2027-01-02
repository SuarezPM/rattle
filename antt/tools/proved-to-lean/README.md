# The second kernel's rules, translated to Lean again

The kernel in [`kernels/proved`](../../kernels/proved) was proved sound upstream at commit `3237c1496b`, over a Lean translation of its Rust code. Neither the translation, the proof nor the scripts were published, and the tools had patches ([`docs/kernel/proved.md`](../../docs/kernel/proved.md)). [#1606](https://github.com/rattle-foundation/rattle/issues/1606) asks whether the released tools can make that translation.

**They can, without a patch.** `translate.sh` takes the crate `kernels/proved/kernel` from a checkout to Lean, builds all of it, and checks a first property. That is 25,377 lines of Lean for the functions, with no `sorry`. On 12 threads it took 1 min 44 s, Mathlib not counted.

## To run it

On x86-64 Linux, with `rustup`, `elan` and Python 3:

| What | Version |
|---|---|
| [Aeneas](https://github.com/AeneasVerif/aeneas/releases/tag/nightly-2027.01.01-f06cd91) | `aeneas-linux-x86_64.tar.gz` of `nightly-2027.01.01-f06cd91`, SHA-256 `3aa07e259b604224f6e87e723ccd7c60dbcec855a4bba4b7bc5a14c9b6dafcc1` |
| Charon | 0.1.343 (`bea3fcc27f62`), in that archive |
| rustc | `nightly-2026-11-25`, as the archive's `rust-toolchain` says |
| Lean and Mathlib | `v4.38.0-rc2`, as the archive's Lean library says |

```
rustup toolchain install nightly-2026-11-25 -c rustc-dev,llvm-tools,rust-src
antt/tools/proved-to-lean/translate.sh AENEAS WORK
```

`AENEAS` is the unpacked archive, and `WORK` a folder for the rest. The first run gets Mathlib, and needs some 8 GB. Aeneas makes a release each day, so keep the archive: another one may need other mends.

## What it took

1. **`advice/` stays out** (`--opaque antt_proved_kernel::advice`). With it, Aeneas stops: its closures are in functions that call themselves, and it uses `dyn` and iterators. The upstream proof also knows nothing of these functions but that each depends on its arguments alone.
2. **Loops become functions that call themselves** (`-loops-to-rec`). Without that, Lean refuses at least 13 loops that stand in groups of functions that call one another, and what depends on them.
3. **Three mends** of how names and one type are written, in [`mend.py`](mend.py).

What the translation assumes: 160 functions and 5 types are axioms, with no model. They are `advice/`, the store of trees, `antt-proved-wide`, and four functions of Rust's library. A proof about a function that uses one of them has to say first what it does.

## The first property

[`Level.lean`](Level.lean) proves `add_param_spec` about `add_param` in [`level.rs`](../../kernels/proved/kernel/src/level.rs), which joins `p + k` to a level in the making. If `p < usize::MAX` and `k < u64::MAX`, then it doesn't fail, the constant becomes the larger of the two, parameter `p` gets the larger offset, and every other parameter stays. It rests on Lean's own axioms alone: `propext`, `Classical.choice` and `Quot.sound`.

## What this isn't

- **It isn't the consistency proof.** That is a long way from here, and its models of the store and of Rust's library would come first.
- **It isn't known to be the same translation** as upstream's. That one isn't published, so nobody can compare them.
- **The crate `store` isn't translated.** Aeneas ends there with `Unimplemented`, at a trait of `core::str::pattern`. I didn't look further, since upstream describes the store's raw pointers by hand. `wide` can be translated by the same steps, with `num-bigint` as axioms; the script doesn't do it.
- **Charon, Aeneas, its models of Rust's library and `mend.py` are trusted.** So are the two options above.
- **CI doesn't run it,** since it needs 8 GB and tools that nothing else here uses. Run it after a change of `kernels/proved/kernel`.
