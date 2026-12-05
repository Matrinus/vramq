# Zadania v0.1

Kolejka dla agenta kodującego. Po **każdym** zadaniu: `git add -A && git commit -m "feat(<obszar>): ..." && git push`
oraz wpis w `PROGRESS.md` (zadanie, pliki, komenda pomiaru, liczby, hash commita).

Bramka po każdym zadaniu: `make check` (ruff + pyright + pytest).

## Z1 — Szkielet projektu

**Zakres:** pyproject (extra [gpu] z nvidia-ml-py), src/vramq/__init__.py, cli.py z --version, Makefile, CI (Ubuntu+macOS, bez GPU), ruff/pyright. Dev extras: pytest, pytest-cov, ruff, pyright. Console script: vramq.

**Akceptacja:** `pip install -e .` + `vramq --version`; `make check` zielone; CI macOS nie importuje NVML.

## Z2 — state.py — stan i blokady

**Zakres:** flock na state.lock, atomowy zapis (tmp + os.replace), prune osieroconych rezerwacji (martwy PID + wolny run/<id>.lock), backup przy uszkodzonym JSON, migracja version.

**Akceptacja:** 20 równoległych mutacji nie gubi wpisów; uszkodzony JSON → backup + odbudowa; kill -9 → prune przy status.

## Z3 — gpu.py — trzy providery

**Zakres:** NvmlProvider (nvmlDeviceGetComputeRunningProcesses_v3, fallback v2/v1), SmiProvider (parse nvidia-smi), FakeProvider (VRAMQ_FAKE_GPU). Protokół: total_mb, free_mb, external_mb, name.

**Akceptacja:** FakeProvider deterministyczny; SmiProvider parsuje 3 próbki realnego outputu; brak GPU → czytelny błąd, exit 3.

## Z4 — admission.py

**Zakres:** Czysta funkcja decide(state, snapshot, request) -> Decision(admit|wait, reason, holder). Priorytety, exclusive, request=0, reserve_pct.

**Akceptacja:** 12 przypadków tabelarycznych; 100% coverage; zero importów I/O w module.

## Z5 — runner.py + race test

**Zakres:** subprocess, przekazywanie SIGINT/SIGTERM do grupy, log do pliku, propagacja exit code, timeout kolejki (exit 4), finally zwalnia rezerwację.

**Akceptacja:** test_race: 20 × `--vram 12G` na fake 16G → max_concurrent == 1; exit code dziecka 7 → 7; timeout 2 s → exit 4; brak leftover stanu.

## Z6 — cli.py — run/status/queue/cancel/doctor

**Zakres:** argparse, --json, --watch, --dry-run, NO_COLOR, kody 0/2/3/4/5/6, doctor (NVML, uprawnienia, MIG, stan katalogu).

**Akceptacja:** Wszystkie komendy z README działają; status --json zgodny ze schematem; --dry-run nie zmienia stanu.

## Z7 — README + design + demo

**Zakres:** README: historia awarii, install, 3 komendy, tabela co robi/czego nie, ASCII admisji, integracje (Ollama, ComfyUI, systemd, CI), troubleshooting.

**Akceptacja:** Każda komenda z README działa; demo.sh na FakeProviderze przechodzi; README nie obiecuje zabijania procesów.

## Z8 — Docker + Homebrew + release

**Zakres:** Dockerfile (bez GPU, tylko fake provider — dokumentowane), formula Homebrew, workflow release, tag v0.1.0.

**Akceptacja:** Obraz buduje się i `docker run --rm vramq status --provider fake` działa; formula przechodzi `brew audit`.
