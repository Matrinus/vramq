# Design notes

## Decisions

**No daemon.** A background service is a second thing to install, supervise and
debug — and it becomes a single point of failure for starting jobs. Instead every
`vramq run` cooperates through a lock file (`flock`) and one JSON state file.
The kernel releases the lock when a process dies, which is exactly the semantics
we need for "this reservation is alive".

**Declared VRAM, measured free VRAM.** A job cannot be inspected for its future
memory use reliably, so the user declares it (`--vram 9G`). What *can* be measured
is how much the card currently has free (NVML). Admission = declared budget vs
measured reality. Both halves are needed: measurement alone cannot reserve future
memory, declaration alone ignores other processes.

**Never kill anything.** Killing a training run to make room is a decision with
data loss attached. `vramq` only delays starts.

**Pure admission function.** `decide(state, snapshot, request)` takes plain data
and returns a decision, so the entire logic is tested without a GPU. Every bug in
this area is reproducible in a unit test.

**State is a file, not a database.** One JSON document, atomic rename, one lock.
Worst case (corrupted file) we keep a backup and rebuild — we never silently drop
a reservation without logging it.

## Rejected alternatives

- *Killing processes to free VRAM* — we never kill a process, ours or someone
  else's, to make room. A training run that dies mid-epoch is a data loss, and
  the decision belongs to the process that allocated the memory. `vramq` delays
  a start instead; `cancel` signals only an entry it started itself.
- *CUDA MPS / MIG partitioning* — MIG needs admin setup and changes the execution
  model; orthogonal to queueing, planned later. v0.1 detects a MIG-enabled card
  but does not partition it, and no admission decision depends on MIG geometry.
- *`nvidia-smi` polling only* — parsing text is brittle and slow; NVML is the API.
  `nvidia-smi` stays as a fallback for old drivers.
- *A socket-based scheduler daemon* — solves multi-machine coordination we do not
  have, at the cost of a service to run.
- *Detecting VRAM per job after start* — by then the OOM already happened.
- *A `reserve_pct` knob* — a percentage hides the number the user actually
  knows (megabytes) and makes the balance depend on the card size. Declared
  megabytes plus a fixed margin is the whole configuration.

## Known limits

- A process that allocates more than it declared can still OOM; declare honestly.
- External (non-vramq) processes are treated as a floor: they can start at any
  moment, so `--exclusive` waits for zero external usage before admitting.
- MIG instances are detected but not partitioned in v0.1.


## Reservation locks are inherited by the child

`vramq run` passes the reservation's lock descriptor to the child process, so the entry stays
accountable while the VRAM is actually in use — even when the runner itself is killed with
`SIGKILL` (the OOM killer does exactly that). Pruning is lazy, so the next `vramq` command
re-checks the lock, not the PID.
