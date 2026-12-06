#!/usr/bin/env bash
# Rebuilds the fixture with the Rust builder and records the Python engine's
# responses on it as golden files. Run from anywhere; needs the Python venv.
set -euo pipefail
repo="$(cd "$(dirname "$0")/../../../../.." && pwd)"
fixture="$(mktemp -d)"
trap 'rm -rf "$fixture"' EXIT
export PATH="$HOME/.cargo/bin:$PATH"
PARITY_FIXTURE_DIR="$fixture" cargo test -q --manifest-path "$repo/rust/Cargo.toml" -p factory-engine --test parity -- --ignored write_fixture >/dev/null
requests="$(PARITY_PRINT_REQUESTS=1 cargo test -q --manifest-path "$repo/rust/Cargo.toml" -p factory-engine --test parity -- --ignored print_requests --nocapture 2>/dev/null | grep '^\[')"
cd "$repo" && .venv/bin/python -I -c 'import runpy, sys; sys.path.insert(0, "."); sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name="__main__")' \
  rust/bins/factory-engine/tests/parity/golden.py "$fixture" rust/bins/factory-engine/tests/golden "$requests"
