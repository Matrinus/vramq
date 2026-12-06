# Zadania v0.1

Kolejka dla agenta kodującego. Po **każdym** zadaniu: `git add -A && git commit -m "feat(<obszar>): ..." && git push`
oraz wpis w `PROGRESS.md` (zadanie, pliki, komenda pomiaru, liczby, hash commita).

Bramka po każdym zadaniu: `make check` (ruff + pyright + pytest).

## Z1 — Szkielet projektu

**Zakres:**

- `pyproject.toml` (hatchling): `name = "vramq"`, `version = "0.1.0"`, `requires-python = ">=3.11"`,
  `dependencies = []`, extra `gpu = ["nvidia-ml-py>=12"]`, extra `dev = ["pytest", "pytest-cov",
  "ruff", "pyright"]`, console script `vramq = "vramq.cli:main"`.
- `src/vramq/__init__.py` z `__version__ = "0.1.0"` i **bez importu NVML** (import pakietu nie może
  ciągnąć `pynvml`).
- `src/vramq/cli.py`: argparse z jedną flagą `--version` i niczym więcej.
  `vramq --version` → `vramq 0.1.0`, exit 0. Brak argumentów → usage na stdout, exit 2.
  Nieznana flaga → usage na stderr, exit 2.
- `Makefile` bez zmian (już jest, `PY ?= python3`).
- `.github/workflows/ci.yml`: matryca `ubuntu-latest` + `macos-latest` × Python 3.11 i 3.13,
  `pip install -e ".[dev]"`, potem `make check PY=python`. Bez GPU i bez `nvidia-ml-py`.
- `conftest.py` w `tests/` ustawia `sys.path` na `src` tylko jeśli pakiet nie jest zainstalowany —
  nie duplikuj instalacji.

**Testy — `tests/test_cli.py`, `tests/test_package.py`:**

| # | przypadek | oczekiwanie |
|---|---|---|
| 1 | `vramq --version` | exit 0, stdout `vramq 0.1.0\n` |
| 2 | `vramq` bez argumentów | exit 2, usage |
| 3 | `vramq --nope` | exit 2, usage na stderr |
| 4 | `import vramq` | `pynvml` **nie** w `sys.modules` |
| 5 | `pyproject.version == vramq.__version__` | wersje równe (test czyta `pyproject.toml`) |

**Konfiguracja narzędzi:** `[tool.ruff]` line-length 100, `target-version = "py311"`;
`[tool.ruff.lint]` select `["E", "F", "I", "UP", "B"]`; `[tool.pyright]` `typeCheckingMode =
"basic"`, `include = ["src", "tests"]`, `pythonVersion = "3.11"`; `[tool.pytest.ini_options]`
`testpaths = ["tests"]`.

**Czego NIE robić w Z1:** żadnego `state.py`, `gpu.py`, `admission.py`, `runner.py`, żadnych komend
poza `--version`, żadnych zależności runtime, żadnego `requirements.txt`, żadnego tagowania ani
publikacji, żadnych zmian w `docs/design.md` i README poza linią `Status`.

**Akceptacja:** świeży venv → `pip install -e ".[dev]"` → `vramq --version`; `make check` zielone;
`vramq` bez argumentów daje exit 2; `python -c "import vramq"` nie importuje `pynvml`; CI to dwa
systemy × dwie wersje Pythona.

## Z2 — state.py — stan i blokady

**Pliki w `VRAMQ_HOME` (domyślnie `~/.cache/vramq`):**

| plik | rola |
|---|---|
| `state.json` | jeden dokument JSON, zapis atomowy, `sort_keys=True` |
| `state.lock` | `flock` LOCK_EX na czas read-modify-write |
| `run/<id>.lock` | plik trzymany przez żywy proces (`flock` LOCK_EX trzymany przez cały czas życia) |
| `state.json.corrupt-<YYYYmmddTHHMMSS>` | kopia uszkodzonego pliku, nigdy nie kasowana |

**Format `state.json` (wersja 1):**

```json
{
  "version": 1,
  "next_seq": 3,
  "updated_at": "2026-12-06T15:22:33Z",
  "reservations": {
    "<id>": {"id": "...", "pid": 12345, "vram_mb": 9216, "exclusive": false,
             "priority": 0, "seq": 1, "command": ["python", "train.py"],
             "started_at": "2026-12-06T15:22:33Z"}
  },
  "waiters": {
    "<id>": {"id": "...", "pid": 12345, "vram_mb": 9216, "exclusive": false,
             "priority": 0, "seq": 2, "command": ["ollama", "serve"],
             "since": "2026-12-06T15:22:40Z"}
  }
}
```

- `id` = `YYYYmmddTHHMMSS-<6 hex>`, unikalne w obrębie dokumentu.
- `seq` rośnie monotonicznie (`next_seq`), kolejność oczekiwania = `seq`, nigdy `started_at`.
- Brak pól spoza schematu: nieznane klucze w dokumencie są zachowywane przy zapisie (nie gubimy
  danych przyszłych wersji), ale walidacja wymaga obecności `version`.

**API (`src/vramq/state.py`):**

```python
class StateStore:
    def __init__(self, home: Path | None = None) -> None          # VRAMQ_HOME, mkdir 0700
    def read(self) -> State                                        # flock, walidacja, prune
    def mutate(self, fn: Callable[[State], None]) -> State         # flock, read+fn+prune+zapis
    def add_reservation(self, *, pid: int, vram_mb: int, exclusive: bool,
                        priority: int, command: list[str]) -> Reservation
    def remove_reservation(self, rid: str) -> None
    def add_waiter(...) -> Waiter
    def remove_waiter(self, wid: str) -> None
    def hold(self, rid: str) -> ContextManager[None]              # trzyma run/<id>.lock
```

- `flock` z timeoutem `VRAMQ_LOCK_TIMEOUT` (domyślnie 5 s, `float`) → `StateLockTimeout`.
- Zapis: `state.json.tmp` w tym samym katalogu → `fsync` → `os.replace` → `fsync` katalogu.
  Po wyjątku w `fn` **nic** nie jest zapisywane i nie zostaje plik `.tmp`.
- Uszkodzony JSON → kopia do `state.json.corrupt-<ts>`, jeden wpis do logu (moduł `logging`,
  bez `print`), stan odbudowany pusty, żadnego wyjątku.
- `version` > 1 → `StateVersionError`, plik **nietknięty**.
- Prune przy każdym `read`/`mutate`: wpis znika, jeśli jego `run/<id>.lock` da się zablokować
  (nikt go nie trzyma) — to sygnał z jądra, PID służy tylko do wyświetlania.
- Pliki: `state.json` 0600, katalog 0700.

**Testy — `tests/test_state.py` (wszystkie na `tmp_path`):**

| # | przypadek | oczekiwanie |
|---|---|---|
| 1 | pusty katalog | `version == 1`, puste `reservations`/`waiters`, katalog 0700 |
| 2 | `add_reservation` ×2 | `seq` 1 i 2, `next_seq == 3`, brak `.tmp` |
| 3 | 20 równoległych `add_waiter` (multiprocessing, `spawn`) | 20 wpisów, 20 różnych `seq`, brak wyjątków |
| 4 | uszkodzony JSON | powstaje `state.json.corrupt-*`, stan pusty, brak wyjątku, wpis w logu |
| 5 | rezerwacja z nieżyjącym PID-em i wolnym lockiem | prune usuwa |
| 6 | rezerwacja z lockiem trzymanym przez inny proces | prune **nie** usuwa |
| 7 | `hold()` w innym procesie, potem `kill -9` | następny `read` prune'uje |
| 8 | `fn` rzuca wyjątek w `mutate` | stan bez zmian, brak `.tmp` |
| 9 | `version: 2` | `StateVersionError`, bajty pliku bez zmian |
| 10 | lock trzymany dłużej niż `VRAMQ_LOCK_TIMEOUT=0.1` | `StateLockTimeout` |
| 11 | dwa `mutate` pod rząd | plik bajtowo identyczny (sort_keys) |
| 12 | nieznany klucz w dokumencie | zachowany po zapisie |

**Czego NIE robić w Z2:** żadnej logiki admisji (Z4), żadnego NVML (Z3), żadnych komend CLI
poza tym co już jest, żadnych wątków w kodzie produkcyjnym, żadnych nowych zależności
(`fcntl`, `multiprocessing` w testach — stdlib).

**Akceptacja:** 12 wierszy zielonych; `make check`; brak osieroconych plików `.tmp` w `tmp_path`
po testach; `kill -9` na trzymającym `hold()` procesie prowadzi do prune'a przy następnym `read`.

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
