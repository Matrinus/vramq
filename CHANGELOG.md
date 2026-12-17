# Changelog

All notable changes to this project are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-16

Multi-GPU: every command works on one card, selected with `--device N`.

### Added

- `--device N` (default 0; a negative value exits 2) on `run`, `status`,
  `queue`, `cancel` and `doctor`. An index outside the provider's device
  count exits 3 with `device {N} not found ({count} devices)`.
- Providers read each card by index: `fake` accepts `;`-separated
  `VRAMQ_FAKE_GPU` (`"16000,16000;8000,6000"`), `nvml` resolves handles by
  index, `smi` queries `nvidia-smi -i`; every provider has `device_count()`.
- State schema 2: reservations and waiters carry `device`. A v1 file
  migrates automatically on the next write with no data loss; a file newer
  than this version is refused.
- Admission, queue order and `cancel` filter by device, so one state file
  holds a queue per card. `status` and `queue` show only the selected
  card's entries, `doctor` reports `device: N of C`, and `status`/`queue`
  `--json` carry a top-level `device`.

## [0.1.0] - 2026-12-07

First release: a queue with a VRAM budget for one GPU.

### Added

- `run`: start a command only when the declared VRAM fits, wait in the queue
  otherwise, and mirror the child's exit code. Options `--vram`, `--exclusive`,
  `--priority`, `--timeout`, `--poll-interval`, `--grace`, `--margin` and
  `--dry-run`. Sizes accept `K`/`M`/`G` suffixes.
- `status`: the card, the balance, every reservation and every waiter, as text
  or with `--json`.
- `queue`: waiters in admission order, with their position and waiting time.
- `cancel ID|PID`: drop a waiter, or signal and drop a reservation that `vramq`
  started itself. Never signals a foreign process.
- `doctor`: state directory, state version, corrupt backups and every provider,
  as text or with `--json`; exit 1 on real problems.
- Admission: a pure function over declared VRAM, measured free VRAM and live
  reservations, with a fixed margin (512 MB by default); `available = free -
  pending` never subtracts the same memory twice. 100% line coverage.
- State: one `state.json` per `VRAMQ_HOME`, atomic write under an `flock`,
  a lock file per entry, lazy pruning of dead entries, and backups of unreadable
  files as `state.json.corrupt-*`.
- Providers: `fake` (`VRAMQ_FAKE_GPU`), `nvml` (optional extra `[gpu]`) and
  `smi` (`nvidia-smi` fallback), chosen automatically in that order. A named
  provider that does not work is an error, not a silent fallback.
- `--provider {auto,fake,nvml,smi}` on `run`, `status`, `queue` and `doctor`.
- Docker: a CPU-only image (Python 3.12 slim, no NVML) for demos and for one
  state file on a volume.
- Packaging: `vramq` console script, a Homebrew formula skeleton and a release
  workflow that builds the sdist and wheel, checks them and creates the GitHub
  Release. Publishing to PyPI is not enabled in this release.
