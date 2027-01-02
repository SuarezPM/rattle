# Building with Nix

The flake builds the Rattle compiler on x86-64 Linux and provides a development shell. Run these commands from the repository root with Nix flakes enabled.

```sh
nix build .
./result/bin/rattle --help
nix develop
```

The build uses the repository's pinned Rust nightly and musl target, vendors the dependencies in `antt/Cargo.lock`, and runs `rattle/bootstrap.sh` in the Nix sandbox. The bootstrap builds AnTT, builds the first Rattle compiler with AnTT, then rebuilds the compiler through stage 5 and checks that stages 4 and 5 match byte for byte. It takes hours on a cold build. Nix fetches the pinned dependencies before the sandboxed build, which runs offline. The compiler records version `0-unstable` and the flake's Git revision, including a dirty marker for an edited checkout.

The compiler is installed at `result/bin/rattle`. Its repository, Cargo dependency, and Rust runtime license notices are under `result/share/doc/rattle/`. This package contains the compiler; the source tree supplies the standard library, contracts, and examples used when developing Rattle projects.

## Starting from a release compiler

```sh
nix build .#rattle-from-release --cores 20
```

This package pins the Linux x86-64 compiler from `v0.1.0` by the SHA-256 of its release archive and passes it to `bootstrap.sh` to build stage 1. AnTT is still built for source generation, using the bootstrap's existing lighter profile for a supplied compiler. Stages 2 through 5 and the final byte-for-byte comparison remain unchanged. The release compiler and its license notices are available as `rattle-from-release.bootstrapCompiler`.

Choosing this package means trusting the downloaded release compiler as well as the source build's normal inputs; the default package continues to build stage 1 with AnTT. The pinned release must still understand the current compiler sources. If it no longer does, this package fails and needs a compatible release; it does not silently choose a different seed or switch the default bootstrap.

## Continuous integration

The optional [Nix workflow](../.github/workflows/nix.yml) evaluates the flake and builds `rattle-from-release` with `--cores 4 --max-jobs 1` on an Ubuntu x86-64 runner. Automatic pull-request and main-push runs cover the flake, bootstrap, Cargo manifests and lockfile, toolchain and Bazel pins, Rust flags, and LLVM memory input and license. Compiler-only edits are covered by the existing compiler jobs; a weekly run on main checks the current tree with Nix regardless of paths, including root `LICENSE` and `NOTICE` changes, and the workflow can also run by hand. The bootstrap still compares stages 4 and 5, and the package runs its install check; the workflow also prints the installed compiler's version and checksum. It does not build the default AnTT-first package or replace the compiler's proof and test jobs.

The job installs Ubuntu's `nix-bin` and `nix-setup-systemd` packages and enables flakes, the Nix command interface, and sandboxing in `/etc/nix/nix.conf`. It adds the runner to `nix-users` and explicitly activates that group with `sg` for flake evaluation and the build, since existing runner processes do not inherit newly added groups. No additional third-party Action or shared GitHub Nix store cache is used. Each run obtains dependencies from Nix's normal signed substitutes and builds the remaining inputs, so the job measures the release bootstrap without a restored project store cache.

The job summary records elapsed seconds and exit status for the build and smoke check. Logs sample whole-runner memory and free disk space every 30 seconds, including before and after the build; these are capacity observations, not exact per-build peaks. `ci-ok` does not depend on this workflow while its hosted-runner time and resource use are being measured.

## Reusing AnTT

Nix builds stage 0 separately as `antt-bootstrap` and passes its executable to the compiler bootstrap. Its inputs include the AnTT tree, the bootstrap scripts, the allocator crate under `rattle/bootstrap/image/for-antt` and its parent allocator and memory modules, the LLVM-derived memory implementation and license behind the memory symlink, the musl wrapper, the flags in `rattle/bazel/rust.bzl`, the pinned Rust toolchain, and the vendored Cargo dependencies. Its notices also use this smaller source set. A change confined to `rattle/compiler` therefore reuses AnTT; a change to those AnTT inputs rebuilds it.

The default package keeps AnTT's existing release profile. `rattle-from-release` uses a separate cached AnTT with the lighter profile that `bootstrap.sh` already selects when a compiler is supplied. The runtime image is still built separately with its existing release settings.

For a direct invocation outside Nix, `RATTLE_BOOTSTRAP_ANTT=PATH rattle/bootstrap.sh` explicitly trusts an executable AnTT at that path and skips only its Cargo build. Relative paths are resolved from the caller's directory. Without the variable, the script builds AnTT as before. Source generation and stages 1 through 5 still run, and stages 4 and 5 must still match before the compiler is installed.

The bootstrap leaves `build/rattle.given-antt` when AnTT is supplied, including by Nix. The Nix package preserves the trace beside `result/bin/rattle`. The release packaging script refuses this trace or a nonempty `RATTLE_BOOTSTRAP_ANTT`, just as it refuses a kept runtime image. A successful bootstrap without the variable removes the trace after installing its new compiler; a failed build preserves it. Nix packages remain usable, but this shortcut cannot silently feed the separate release packaging process.

## Parallelism

```sh
nix build . --cores 20
nix build .#rattle-parallel --cores 20 --out-link result-parallel
```

Cargo uses Nix's allocated core count. The default package keeps the bootstrap's memory-based limit for AnTT workers. The optional `rattle-parallel` package sets `JOBS` to Nix's allocated core count instead, which is useful on machines with enough RAM or dynamically assigned memory. AnTT initially budgets 4 GiB per worker and retries failed jobs with fewer workers and larger memory limits. Twenty workers can therefore need around 80 GiB. This override applies to AnTT's bootstrap workers; the fork's later stages retain their own scheduling. `--cores` does not impose a global process limit. Use `--max-jobs` to limit how many Nix derivations run at once.

## Development shell

The shell includes the pinned Rust toolchain with the musl target, Clippy, rustfmt, rust-src, rust-analyzer, the repository's exact Bazel version, GCC, Make, pkg-config, Python, Git, ripgrep, GDB, strace, time, ShellCheck, and nixfmt. It adds the Rust toolchain's linker to `PATH`, as required by the bootstrap wrapper. The compiler itself is built separately with `nix build .`; to use that compiler inside the shell, run `export PATH="$PWD/result/bin:$PATH"`.

```sh
nix develop --command python3 tools/check.py --quick
nix fmt
```

The shell supplies tools for repository development, but does not prefetch Cargo or Bazel downloads for manual builds. The Nix package's offline Cargo setup is confined to the package build. Changes to Rust or Bazel pins may also require updating the flake's toolchain or Bazel source hash. New files must be added to Git before Nix includes them in a local Git flake.

`flake.nix` and `flake.lock` live at the repository root so `nix build .` and `nix develop` work without a path fragment. The lockfile pins nixpkgs and rust-overlay independently of the repository's language toolchain pins.
