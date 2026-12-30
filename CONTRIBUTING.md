# Contributing

Thanks for taking an interest in `ssmbox`! Bug reports, small improvements, and fixes are very welcome.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

## Running checks

```bash
# Tests & coverage
.venv/bin/python -m pytest --cov=ssmbox --cov-report=term-missing

# Linting & type checks
.venv/bin/ruff check .
.venv/bin/mypy ssmbox --ignore-missing-imports

# macOS menu-bar app (macOS 13+ with Xcode Command Line Tools)
./macos/build.sh
./macos/Tests/run_tests.sh
shellcheck macos/build.sh macos/package_dmg.sh macos/install_launch_agent.sh macos/Tests/run_tests.sh macos/Tests/capture_screenshots.sh
```

## Key design invariants

- **`stdout` is data, `stderr` is diagnostics:** Keep `--output json`, `run`, and `param get` producing clean, pipeable data on `stdout` only.
- **No string-sniffing in Swift:** `Ssmbox.app` consumes structured JSON (`-o json`) and exit codes from the CLI rather than parsing human-readable terminal text (`output.contains(` is forbidden in `macos/Sources/`).
- **Keep tests hermetic:** Never read or write the developer's real `~/.aws`, `~/.config/ssmbox`, or `~/.ssmbox` in tests (`tests/conftest.py` enforces this).
- **Private file permissions:** Any local state, cache, config, or temporary auth file written by `ssmbox` must use `0700` directories and atomic `0600` files on POSIX.
- **Fail-closed TLS:** Never suppress TLS warnings or disable certificate verification.
- **No customer, employer, or personal references:** Use strictly synthetic examples (`dev`, `staging`, `111111111111`, `i-0000000000000001`, `web-01`) across code, docs, tests, and screenshots.
