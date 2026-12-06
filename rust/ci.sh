#!/usr/bin/env bash
# Deterministic quality gates for the Rust workspace. Every gate must pass;
# no model judges anything here. Any CI runs exactly this script.
#   bash rust/ci.sh
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.cargo/bin:$PATH"
JOBS="${CI_JOBS:-4}" # the demo host has little free RAM

step() { printf '\n== %s\n' "$*"; }

step "format"
cargo fmt --all --check

step "lint (warnings are errors)"
cargo clippy -j "$JOBS" --all-targets --locked -- -D warnings

step "tests"
cargo test -j "$JOBS" --locked

step "dependency audit (RustSec)"
if command -v cargo-audit >/dev/null; then
  cargo audit --deny warnings
else
  echo "cargo-audit is missing: cargo install cargo-audit --locked" >&2
  exit 1
fi

step "all gates passed"
