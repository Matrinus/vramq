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
vramq doctor                                  # driver, permissions, stale locks, MIG
```

## How admission works

```
budget    = total_vram * (1 - reserve_pct)      # reserve_pct defaults to 5
external  = VRAM used by processes vramq did not start
reserved  = sum of live reservations
admit  <=> no exclusive holder
           and budget - external - reserved >= requested
```

Waiting jobs are ordered by priority, then arrival. Nothing is ever killed:
`vramq` only decides **when** a job may start. If a job dies, its reservation is
released in a `finally` block; if the whole process is `kill -9`-ed, the next
`status` prunes the orphan (dead PID + free lock file).

State lives in `~/.cache/vramq` (override with `VRAMQ_HOME`) as a single JSON file
written atomically under an `flock`. No daemon, no open port, no root.

## What it does not do

- It does not free VRAM or preempt running jobs. Freeing memory is the job of the
  process that allocated it.
- No multi-node scheduling, no containers orchestration, no MIG partitioning (v0.1).
- Linux + NVIDIA for real admission; macOS works with `--provider fake` for testing.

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
