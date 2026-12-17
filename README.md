# vramq

**Serialise GPU jobs by VRAM budget — one queue per card.** No daemon, no root, no OOM.

One 16 GB card, three processes: Ollama holding a 13 GB model, ComfyUI loading
another one, a training run starting in between. Two of them load weights at the
same time and you get an out-of-memory error. `vramq` is a **queue with a VRAM
budget**: you declare how much memory a job needs, and it starts only when the
card can actually hold it.

## What it does

```bash
vramq run --vram 13G -- ollama serve          # holds the reservation while it runs
vramq status                                  # who holds what, who is waiting
vramq queue                                   # waiting jobs in admission order
```

`run` starts the command after `--` only when the request fits, and mirrors the
command's exit code. `status` prints the card, the balance and every entry.
`queue` prints the waiters in the order they will be considered.

Two more commands exist: `cancel ID|PID` (drop a waiter, or signal a reservation
that `vramq` started) and `doctor` (state directory, state version, providers).

Sizes accept `K`/`M`/`G` suffixes (`13G`, `512M`, `1536K`), case-insensitive,
rounded down to whole MB; a bare number means MB. Output is plain text with no
colors and no ANSI codes. `status`, `queue` and `doctor` also accept `--json`.

`run`, `status`, `queue` and `doctor` take `--provider {auto,fake,nvml,smi}`.
The default `auto` tries `fake` (only when `VRAMQ_FAKE_GPU` is set), then `nvml`,
then `smi`. A provider you name yourself is used or fails: if it cannot answer,
the command exits 3 with that provider's reason instead of falling back.

`run`, `status`, `queue`, `cancel` and `doctor` take `--device N` (default 0)
and work on that one card; an index outside the provider's device count is
exit 3.

## Install

`vramq` 0.1.0 is on PyPI:

```bash
python -m pip install vramq            # or: pipx install vramq
python -m pip install "vramq[gpu]"     # adds NVML
```

The `[gpu]` extra installs `nvidia-ml-py`, which gives `vramq` the NVML API on a
Linux NVIDIA host. Without it, `vramq` falls back to parsing `nvidia-smi`, and
that fallback is also what a very old driver gets.

The lines above install 0.1.0. 0.2.0 (multi-GPU) will appear on PyPI after its
release; until then, install it from the git URL.

A Homebrew tap comes later; the formula skeleton is in `packaging/homebrew/vramq.rb`
and no tap exists yet.

## Docker

The image is CPU-only: it has no NVML and no `nvidia-smi`, so it does not see
the GPU. Inside the container only the `fake` provider can answer. Use the image
to try the CLI and to keep one state file on a volume:

```bash
docker build -t vramq .
docker run --rm -e VRAMQ_FAKE_GPU=16000,16000 -v vramq-state:/state vramq status
docker run --rm -e VRAMQ_FAKE_GPU=16000,16000 -v vramq-state:/state vramq run --vram 9G -- sleep 1
```

The state lives in `/state`, which is a volume, so several containers see the
same queue. This is a demonstration of the queue and of the shared state: the
container cannot measure a card it cannot see, so it cannot queue work on a real
GPU.

## Multiple GPUs

`vramq` sees every card and keeps one state file with a queue per card. With
the `fake` provider, cards are separated by `;`, each part in the old
`TOTAL,FREE` format:

```bash
export VRAMQ_FAKE_GPU="16000,16000;8000,6000"
vramq status --device 1
vramq run --device 1 --vram 6G -- python train.py
```

Every command takes `--device N` (default 0); an index outside the provider's
device count is exit 3.

## How admission works

`free_mb` already excludes what our own live jobs have allocated, so the same
memory is never subtracted twice:

```
our_used  = (total - free) - external      # VRAM held by our own live jobs
committed = sum of live reservations
pending   = max(0, committed - our_used)   # promises not backed by an allocation yet
available = free - pending
budget    = available - margin             # margin defaults to 512 MB
admit  <=> no exclusive holder
           and no equal-or-higher priority job queued ahead
           and requested <= budget
```

When per-process usage cannot be read, `pending = committed` (cautious). A
request bigger than `total - margin` can never fit and is rejected immediately
instead of waiting. Waiting jobs are ordered by priority, then arrival; only the
head of the queue is considered, so a small job cannot jump a large one and
starve it.

Nothing is ever killed by `vramq`: it only decides **when** a job may start. If
a job dies, its reservation is released in a `finally` block. If `vramq` itself
is `kill -9`-ed, the supervised child inherits the reservation lock, so the
reservation stays as long as the child is holding VRAM; the next `status` prunes
it once that lock is free.

State lives in `~/.cache/vramq` (override with `VRAMQ_HOME`) as a single JSON
file written atomically under an `flock`. No daemon, no open port, no root.

## What it does not do

| It does not | Why |
| --- | --- |
| Kill or pause someone else's process | Freeing memory is the job of the process that allocated it. `cancel` only signals a process that `vramq` started itself, from its own reservation entry. |
| Measure VRAM per process (as a number you get) | NVML gives per-process bytes only when it can account for them; `vramq` uses them for the balance, not for a report. |
| Support MIG partitioning | MIG instances are detected but not partitioned in v0.1. |
| Reserve VRAM | It reserves a place in the **queue**, never bytes on the card. A process that allocates more than it declared can still OOM. |

## Integrations

Ollama — declare the model size and let the queue wait for the room:

```bash
vramq run --vram 13G -- ollama serve
```

ComfyUI — take the whole card, so nothing else is admitted while it renders:

```bash
vramq run --vram 13G --exclusive -- python main.py
```

systemd — the unit blocks in `ExecStart` until the job is admitted:

```ini
[Unit]
Description=Ollama behind vramq
After=network-online.target

[Service]
Type=simple
ExecStart=vramq run --vram 13G -- ollama serve
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

GitHub Actions — check the runner's card before a GPU step:

```bash
vramq status --json
```

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success: the command ran and exited 0, or the read-only command finished. |
| 1 | `doctor` found a real problem (no provider, or an unusable state directory). |
| 2 | Usage error: unknown command or flag, a bad size, or a missing command after `--`. |
| 3 | `run` (or `run --dry-run`) could not measure the VRAM: no provider, or free memory unknown. `status` stays exit 0 and reports `gpu: null`. |
| 4 | `--timeout` expired while the job was still waiting. |
| 5 | `cancel` found no reservation or waiter for that id or PID. |
| 6 | The request can never fit on this card (`--dry-run` reports `reject`). |
| 7 | The state file could not be locked or read, or is newer than this version. |
| 127 | The command after `--` could not be started (not found). |

## Troubleshooting

**`no GPU provider available: ...`** — all three providers failed, and the
message lists each reason. Run `vramq doctor` to see the same list sorted out.
On a machine without an NVIDIA card this is expected; set `VRAMQ_FAKE_GPU` for
a test.

**`VRAM is unknown`** — a provider answered but did not report total or free
memory, so no admission decision is possible and `run` exits 3. Check the
driver first.

**Driver or library?** `nvml (No module named 'pynvml')` is a missing Python
package: install with the `[gpu]` extra. `nvml: ...` with a driver error means
the library is there but the driver does not answer; `vramq` then falls back to
`nvidia-smi`. If both fail, the driver is the problem, not `vramq`.

**`state.json.corrupt-*` files** — the state file was unreadable, so `vramq`
kept the old bytes under that name, logged a warning and started from an empty
state. `doctor` lists every such backup. Nothing else is deleted; inspect the
backup, then remove it by hand.

**A job waits forever.** Someone holds a reservation: `vramq status` shows the
entry, `vramq queue` shows the order. The entry stays while its lock file
`~/.cache/vramq/run/<id>.lock` is held, which is exactly as long as the process
using the VRAM is alive. If the process runs longer than its declaration
suggests, cancel it with `vramq cancel <id>`, or pick another `--priority`.

## Status

**Status: v0.2.0**

0.1.0 is on PyPI. 0.2.0 adds multi-GPU support — `--device N` on every command,
per-card queues and balances, NVML/SMI reading each card by index, and a state
file (schema 2) that migrates automatically from v1 — and will be released
later; no tag or publish has happened yet. The release workflow publishes to
PyPI through OIDC when a `v0.2.0` tag is pushed.

## License

MIT.
