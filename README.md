# vramq

**Serialise GPU jobs by VRAM budget on a single card.** No daemon, no root, no OOM.

> **Status: v0.1 in development.** The CLI contract below is the specification
> being implemented (see [`docs/zadania.md`](docs/zadania.md)).

## Why

One 16 GB card, three processes: Ollama holding a 13 GB model, ComfyUI loading
another one, a training run starting in between. Two of them load weights at the
same time and you get an out-of-memory error — or, on some drivers, an NVRM hang
and a frozen desktop. `CUDA_VISIBLE_DEVICES` is manual, `flock` knows nothing
about VRAM, and Slurm or Kubernetes are a sledgehammer for a workstation.

`vramq` is a **queue with a VRAM budget**: you declare how much memory a job
needs, and it starts only when the card can actually hold it.

## What it does

```bash
vramq run --vram 13G -- ollama serve          # holds the reservation while it runs
vramq run --vram 9G  -- python train.py       # waits until 9 GB is really free
vramq run --exclusive -- nvidia-smi           # whole card, nothing else admitted
vramq status                                  # who holds what, who is waiting
vramq queue                                   # pending jobs, priorities, timeouts
vramq doctor                                  # state directory, state version, providers
```

Output is plain text: `vramq` writes no colors and no ANSI codes, so `NO_COLOR`
has nothing to disable. `status`, `queue` and `doctor` also accept `--json`.

Sizes accept `K`/`M`/`G` suffixes (`13G`, `512M`, `1536K`), case-insensitive,
rounded down to whole MB; a bare number means MB.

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

When per-process usage cannot be read, `pending = committed` (cautious).
Waiting jobs are ordered by priority, then arrival; only the head of the queue
is considered, so a small job cannot jump a large one and starve it.

Nothing is ever killed by `vramq`: it only decides **when** a job may start. If
a job dies, its reservation is released in a `finally` block. If `vramq` itself
is `kill -9`-ed, the supervised child inherits the reservation lock, so the
reservation stays as long as the child is holding VRAM; the next `status`
prunes it once that lock is free.

State lives in `~/.cache/vramq` (override with `VRAMQ_HOME`) as a single JSON file
written atomically under an `flock`. No daemon, no open port, no root.

## What it does not do

- It does not free VRAM or preempt running jobs. Freeing memory is the job of the
  process that allocated it.
- No multi-node scheduling, no containers orchestration, no MIG partitioning (v0.1).
- `doctor` does not inspect driver permissions or MIG; it checks the state
  directory, the state version and which GPU providers answer.
- Linux + NVIDIA for real admission; macOS works with `VRAMQ_FAKE_GPU` for testing.

## Roadmap

- **v0.1** — reservations, queue, priorities, exclusive mode, doctor, fake provider.
- **v0.2** — `vramq ollama serve` (reserve by model size), grace period, TUI watch.
- **v0.3** — per-user limits, Prometheus metrics, "card free" webhook.
- **v0.4** — multiple cards, proportional sharing.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). The admission logic is a pure function
with a table-driven test suite — a good place to start.

## License

MIT.
