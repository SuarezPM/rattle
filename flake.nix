{
  description = "Rattle compiler and development environment";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    rust-overlay = {
      url = "github:oxalica/rust-overlay";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      rust-overlay,
      ...
    }:
    let
      # This package uses the fork's x86-64 Linux bootstrap.
      system = "x86_64-linux";
      pkgs = import nixpkgs {
        inherit system;
        overlays = [ rust-overlay.overlays.default ];
      };
      inherit (pkgs) lib;
      rust = (pkgs.rust-bin.fromRustupToolchainFile ./antt/rust-toolchain.toml).override {
        targets = [ "x86_64-unknown-linux-musl" ];
      };
      rustDev = rust.override {
        extensions = [
          "clippy"
          "rustfmt"
          "rust-src"
          "rust-analyzer"
        ];
      };
      # The bootstrap's rustc wrapper invokes this linker by name.
      rustLinkerPath = "${rust}/lib/rustlib/x86_64-unknown-linux-gnu/bin";
      cargoDeps = pkgs.rustPlatform.importCargoLock {
        lockFile = ./antt/Cargo.lock;
      };
      # Bazel's launcher enforces the workspace's exact version.
      bazelVersion = lib.trim (builtins.readFile ./rattle/.bazelversion);
      bazel = (pkgs.bazel_9.override { version = bazelVersion; }).overrideAttrs (_: {
        src = pkgs.fetchzip {
          url = "https://github.com/bazelbuild/bazel/releases/download/${bazelVersion}/bazel-${bazelVersion}-dist.zip";
          # One hash for each version that rattle/.bazelversion names. This prints a new one:
          # nix store prefetch-file --unpack https://github.com/bazelbuild/bazel/releases/download/VERSION/bazel-VERSION-dist.zip
          hash =
            {
              "9.3.1" = "sha256-3+QcyQDRn7yG3Ug2uSHTMX3CKn1HgIK2EZf4mmNvGzo=";
            }
            .${bazelVersion}
              or (throw "flake.nix has no hash for Bazel ${bazelVersion}, which rattle/.bazelversion names");
          stripRoot = false;
        };
      });
      buildTools = with pkgs; [
        rust
        bash
        coreutils
        diffutils
        findutils
        gawk
        gnugrep
        gnused
      ];
      # Renew it when rattle-from-release can no longer build main. This prints the hash of another one:
      # nix store prefetch-file https://github.com/rattle-foundation/rattle/releases/download/vVERSION/rattle-x86_64-linux.tar.xz
      releaseVersion = "0.1.0";
      releaseArchive = pkgs.fetchurl {
        url = "https://github.com/rattle-foundation/rattle/releases/download/v${releaseVersion}/rattle-x86_64-linux.tar.xz";
        hash =
          {
            "0.1.0" = "sha256-DA2I65RjrphcG2yK0c7HD9e4suQIcNwJ0zZbrnKDCXk=";
          }
          .${releaseVersion}
            or (throw "flake.nix has no bootstrap archive hash for Rattle ${releaseVersion}");
      };
      releaseCompiler =
        pkgs.runCommand "rattle-bootstrap-${releaseVersion}"
          {
            nativeBuildInputs = [
              pkgs.gnutar
              pkgs.xz
            ];
            meta = {
              description = "Pinned release compiler trusted by rattle-from-release";
              license = lib.licenses.asl20;
              platforms = [ system ];
              mainProgram = "rattle";
              sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
            };
          }
          ''
            tar -xJf ${releaseArchive} rattle-x86_64-linux/{rattle,licenses}
            install -Dm755 rattle-x86_64-linux/rattle "$out/bin/rattle"
            mkdir -p "$out/share/doc/rattle-bootstrap"
            cp -r rattle-x86_64-linux/licenses "$out/share/doc/rattle-bootstrap/notices"
            "$out/bin/rattle" --version
          '';
      source = lib.fileset.toSource {
        root = ./.;
        # Keep the sibling layout and symlinks, excluding local build artifacts.
        fileset = lib.fileset.intersection (lib.fileset.gitTracked ./.) (
          lib.fileset.unions [
            ./antt
            ./rattle
            ./x86-model
            ./LICENSE
            ./NOTICE
          ]
        );
      };
      makeNotices =
        name: noticeSource:
        pkgs.runCommand name { nativeBuildInputs = [ pkgs.findutils ]; } ''
          set -o pipefail
          copy_notices() (
            cd "$1"
            destination=$2
            shift 2
            mkdir -p "$destination"
            find "$@" . -regextype posix-extended -type f \
              -regex '.*/((UN)?LICEN[CS]E|NOTICE|COPY|AUTHORS)[^/]*' \
              -print0 | while IFS= read -r -d "" file; do
                install -Dm644 "$file" "$destination/$file"
              done
          )
          copy_notices ${noticeSource} "$out"
          copy_notices ${cargoDeps} "$out/crates" -L
          rustLibrary=${rustDev}/lib/rustlib/src/rust/library
          copy_notices "$rustLibrary/vendor" "$out/toolchain/vendor" -L
          copy_notices "$rustLibrary/compiler-builtins" "$out/toolchain/compiler-builtins" -L
          cp -rL ${rust}/share/doc/rust/{COPYRIGHT-library.html,licenses} "$out/toolchain/"
          cat > "$out/README" <<'EOF'
          Notices for Rattle and its statically linked dependencies. Repository licenses and notices retain their original paths. Cargo dependency licenses are in crates/. Rust standard library and runtime licenses are in toolchain/.
          EOF
        '';
      notices = makeNotices "rattle-notices" source;
      anttSource = lib.fileset.toSource {
        root = ./.;
        fileset = lib.fileset.intersection (lib.fileset.gitTracked ./.) (
          lib.fileset.unions [
            ./antt
            ./rattle/bootstrap.sh
            ./rattle/bootstrap/steps.sh
            ./rattle/bootstrap/for-musl.sh
            ./rattle/bootstrap/image/for-antt
            ./rattle/bootstrap/image/allocator.rs
            ./rattle/bootstrap/image/memory.rs
            # memory.rs is a symlink; keep its target and license too.
            ./rattle/third_party/llvm-libc/bootstrap/image/memory.rs
            ./rattle/third_party/llvm-libc/LICENSE.TXT
            ./rattle/bazel/rust.bzl
            ./LICENSE
            ./NOTICE
          ]
        );
      };
      anttNotices = makeNotices "rattle-antt-notices" anttSource;
      cargoSetup = ''
        export CARGO_HOME="$TMPDIR/cargo-home"
        mkdir -p "$CARGO_HOME"
        cat > "$CARGO_HOME/config.toml" <<EOF
        [source.crates-io]
        replace-with = "nix-vendor"
        [source.nix-vendor]
        directory = "${cargoDeps}"
        [build]
        jobs = $NIX_BUILD_CORES
        [net]
        offline = true
        EOF
        export PATH="${rustLinkerPath}:$PATH"
        # nproc also controls concurrency in the self-hosting stages.
        export OMP_NUM_THREADS="$NIX_BUILD_CORES"
      '';
      makeAntt =
        {
          fast ? false,
        }:
        pkgs.stdenv.mkDerivation {
          pname = "rattle-antt-bootstrap${lib.optionalString fast "-fast"}";
          version = "0-unstable";
          src = anttSource;
          nativeBuildInputs = buildTools;
          strictDeps = true;
          dontConfigure = true;
          dontStrip = true;
          dontPatchELF = true;
          postPatch = ''
            patchShebangs rattle
          '';
          buildPhase = ''
            runHook preBuild
            ${cargoSetup}
            (
              cd rattle
              source bootstrap/steps.sh
              build_antt antt ${lib.optionalString fast "--config profile.release.lto=false --config profile.release.codegen-units=16"}
            )
            runHook postBuild
          '';
          installPhase = ''
            runHook preInstall
            install -Dm755 rattle/build/cargo/release/antt "$out/bin/antt"
            mkdir -p "$out/share/doc/rattle-antt-bootstrap"
            cp -r ${anttNotices} "$out/share/doc/rattle-antt-bootstrap/notices"
            runHook postInstall
          '';
          doInstallCheck = true;
          installCheckPhase = ''
            runHook preInstallCheck
            "$out/bin/antt" --help
            runHook postInstallCheck
          '';
          meta = {
            description = "AnTT built with Rattle's bootstrap allocator and Rust flags";
            license = lib.licenses.asl20;
            platforms = [ system ];
            mainProgram = "antt";
          };
        };
      anttBootstrap = makeAntt { };
      anttBootstrapFast = makeAntt { fast = true; };
      rattle = pkgs.stdenv.mkDerivation {
        pname = "rattle";
        version = "0-unstable";
        RATTLE_VERSION = "0-unstable";
        # The source snapshot has no .git directory for the bootstrap to query.
        RATTLE_COMMIT = self.rev or self.dirtyRev or "unknown";
        RATTLE_BOOTSTRAP_ANTT = "${anttBootstrap}/bin/antt";
        src = source;

        nativeBuildInputs = buildTools;
        strictDeps = true;
        dontConfigure = true;
        # The compiler is a self-contained executable produced by its own linker.
        dontStrip = true;
        dontPatchELF = true;

        postPatch = ''
          patchShebangs rattle
        '';

        buildPhase = ''
          runHook preBuild
          ${cargoSetup}
          (cd rattle && ./bootstrap.sh ''${RATTLE_BOOTSTRAP_COMPILER:+"$RATTLE_BOOTSTRAP_COMPILER"})
          runHook postBuild
        '';

        installPhase = ''
          runHook preInstall
          install -Dm755 rattle/build/rattle "$out/bin/rattle"
          # Keep the release guard beside the installed compiler too.
          install -Dm644 rattle/build/rattle.given-antt "$out/bin/rattle.given-antt"
          install -Dm644 LICENSE "$out/share/doc/rattle/LICENSE"
          install -Dm644 NOTICE "$out/share/doc/rattle/NOTICE"
          cp -r ${notices} "$out/share/doc/rattle/notices"
          runHook postInstall
        '';

        doInstallCheck = true;
        installCheckPhase = ''
          runHook preInstallCheck
          "$out/bin/rattle" --help
          runHook postInstallCheck
        '';

        meta = {
          description = "Self-hosted Rattle compiler, bootstrapped through AnTT";
          license = lib.licenses.asl20;
          platforms = [ system ];
          mainProgram = "rattle";
        };
        passthru = { inherit notices; };
      };
    in
    {
      packages.${system} = {
        inherit rattle;
        antt-bootstrap = anttBootstrap;
        default = rattle;
        # Explicit opt-in for machines with enough RAM or dynamically managed memory.
        rattle-parallel = rattle.overrideAttrs (_: {
          preBuild = ''
            export JOBS="$NIX_BUILD_CORES"
          '';
        });
        # This explicitly trusts the release compiler; the default still starts from AnTT.
        rattle-from-release = rattle.overrideAttrs (old: {
          pname = "rattle-from-release";
          RATTLE_BOOTSTRAP_COMPILER = "${releaseCompiler}/bin/rattle";
          RATTLE_BOOTSTRAP_ANTT = "${anttBootstrapFast}/bin/antt";
          passthru = old.passthru // {
            bootstrapCompiler = releaseCompiler;
          };
          meta = old.meta // {
            description = "Rattle compiler bootstrapped from a pinned, trusted release";
          };
        });
      };

      devShells.${system}.default = pkgs.mkShell {
        packages =
          (lib.remove rust buildTools)
          ++ (with pkgs; [
            rustDev
            bazel
            gcc
            gnumake
            pkg-config
            python3
            git
            ripgrep
            gdb
            strace
            time
            shellcheck
            nixfmt
          ]);
        shellHook = ''
          export PATH="${rustDev}/lib/rustlib/x86_64-unknown-linux-gnu/bin:$PATH"
        '';
      };

      formatter.${system} = pkgs.nixfmt-tree;
    };
}
