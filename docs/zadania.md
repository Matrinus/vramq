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

**Model danych (`src/vramq/gpu.py`):**

```python
@dataclass(frozen=True)
class Gpu:
    name: str
    total_mb: int
    free_mb: int
    external_mb: int  # VRAM zajęty przez procesy, których nie znamy
    external_known: bool  # False, gdy nie da się odczytać per-proces


class ProviderUnavailable(RuntimeError): ...  # z listą prób w treści


class GpuConfigError(RuntimeError): ...  # złe VRAMQ_FAKE_GPU
```

**Providery (wszystkie mają `name: str` i `read() -> Gpu`):**

| provider | źródło | `external_mb` |
|---|---|---|
| `fake` | `VRAMQ_FAKE_GPU="TOTAL,FREE[,EXTERNAL]"` (opcjonalnie `NAME` jako czwarte pole) | z trzeciego pola, domyślnie 0, `external_known=True` |
| `nvml` | `pynvml` (extra `[gpu]`), urządzenie 0 | suma `usedGpuMemory` z `nvmlDeviceGetComputeRunningProcesses_v3`, fallback `_v2`, potem bez sufiksu, **pomijając własny PID**; brak funkcji → `external_known=False`, `external_mb=0` |
| `smi` | `nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv,noheader,nounits` + `--query-compute-apps=pid,used_memory`, `LC_ALL=C`, timeout 5 s, `shell=False` | suma `used_memory` aplikacji o PID ≠ własny; błąd drugiego wywołania → `external_known=False` |

- Wybór: `auto` = `fake` (jeśli `VRAMQ_FAKE_GPU` ustawione) → `nvml` → `smi`; nic nie działa →
  `ProviderUnavailable` z treścią `no GPU provider available: fake (VRAMQ_FAKE_GPU not set);
  nvml (No module named 'pynvml'); smi (nvidia-smi not found)`.
- Jawny provider, który nie działa → `ProviderUnavailable` (bez cichego spadania na inny).
- Import `vramq.gpu` nie importuje `pynvml` ani nie uruchamia `nvidia-smi`.
- Więcej niż jedno GPU w `nvidia-smi` → `ProviderUnavailable("smi: multi-GPU is not supported yet")` —
  lepiej odmówić niż zsumować i skłamać.
- `pynvml` zwraca nazwę jako `bytes` albo `str` → zawsze `str`.

**Fixture'y (dokładnie te treści, `tests/fixtures/smi/`):**

`single.txt`:
```
NVIDIA GeForce RTX 5060 Ti, 16311, 15980
```
`single_apps.txt`:
```
41234, 2400
41235, 512
```
`multi.txt`:
```
NVIDIA GeForce RTX 4090, 24564, 24000
NVIDIA GeForce RTX 3060, 12288, 12000
```
`apps_crash.txt` — nie istnieje; test symuluje niezerowy exit.

**Testy — `tests/test_gpu.py`:**

| # | przypadek | oczekiwanie |
|---|---|---|
| 1 | fake `12000,8000` | total 12000, free 8000, external 0, `external_known=True` |
| 2 | fake `12000,8000,3000,Test GPU` | external 3000, name `Test GPU` |
| 3 | fake `abc` | `GpuConfigError` z nazwą zmiennej |
| 4 | smi `single.txt` + `single_apps.txt` | total 16311, free 15980, external 2400+512 |
| 5 | smi `multi.txt` | `ProviderUnavailable`, treść o multi-GPU |
| 6 | smi: binarki brak (`FileNotFoundError`) | `ProviderUnavailable` |
| 7 | smi: exit 1 ze stderr `ERR!` | `ProviderUnavailable` z fragmentem stderr |
| 8 | smi: drugie wywołanie pada | `external_known=False`, `external_mb=0`, reszta poprawna |
| 9 | nvml: wstrzyknięty moduł atrapy, 2 procesy (jeden nasz PID) | external = suma obcego, własny pominięty |
| 10 | nvml: atrapa bez `_v3` i `_v2` | działa przez wersję bez sufiksu |
| 11 | nvml: atrapa bez żadnej funkcji procesów | `external_known=False` |
| 12 | `auto` bez niczego | `ProviderUnavailable`, treść wymienia wszystkie trzy próby |
| 13 | `auto` z `VRAMQ_FAKE_GPU` i atrapą nvml | wygrywa fake |
| 14 | import `vramq.gpu` | `pynvml` nie w `sys.modules`, żadne `subprocess.run` nie wołane |

Atrapy NVML wstrzykiwane przez parametr konstruktora (`module=`), nie przez `sys.modules`
— testy nie mogą zależeć od kolejności.

**Czego NIE robić w Z3:** żadnej admisji (Z4), żadnego CLI, żadnego czytania `state.json`,
żadnego cache'owania snapshotów, żadnych nowych zależności runtime.

**Akceptacja:** 14 wierszy zielonych; `make check`; `python -c "import vramq.gpu"` nie ładuje
`pynvml`; na Macu bez GPU `vramq` nie może się wywalić na imporcie.

## Z4 — admission.py — czysta decyzja

Moduł **bez I/O**: żadnego `open`, `subprocess`, `time`, `os.environ`. Wejście i wyjście to zwykłe
dane, dzięki czemu każdy błąd jest odtwarzalny w teście bez karty.

**Typy:**

```python
@dataclass(frozen=True)
class Request:
    vram_mb: int
    exclusive: bool = False
    priority: int = 0

@dataclass(frozen=True)
class Decision:
    verdict: Literal["run", "wait", "reject"]
    reason: str            # jedno zdanie po angielsku, bez nazw zmiennych
    available_mb: int | None
    ahead: int             # ile wpisów w kolejce musi wejść przed nami
    budget_mb: int | None  # available_mb - margin

class AdmissionError(RuntimeError): ...

def evaluate(request, state, gpu, *, margin_mb: int = 512) -> Decision
def queue_order(state) -> list[str]            # id waiterów
def next_to_admit(state, gpu, *, margin_mb: int = 512) -> str | None
```

**Bilans VRAM (najważniejsza część):** `free_mb` z GPU **już** zawiera pamięć zajętą przez nasze
procesy, więc nie wolno drugi raz odejmować rezerwacji, których procesy faktycznie zaalokowały.

```
our_used_mb  = max(0, (total_mb - free_mb) - external_mb)      # gdy external_known
committed_mb = suma vram_mb żywych rezerwacji
pending_mb   = max(0, committed_mb - our_used_mb)              # obietnice bez pokrycia
available_mb = free_mb - pending_mb
budget_mb    = available_mb - margin_mb
```

- `external_known = False` → nie wiemy, ile jest nasze → `pending_mb = committed_mb` (ostrożnie).
- `gpu.free_mb`/`total_mb` to `None` (provider `none`) → `verdict="wait"`, `reason="VRAM is unknown"`,
  `available_mb=None`, `budget_mb=None`. **Nigdy nie wpuszczamy pracy w ciemno.**

**Werdykt:**

| warunek | verdict | reason (przykład) |
|---|---|---|
| `request.vram_mb > total_mb - margin_mb` | `reject` | `needs 20000 MB but the GPU has 16311 MB` |
| `request.vram_mb <= budget_mb` i brak konfliktu exclusive | `run` | `fits with 1200 MB to spare` |
| live exclusive w stanie | `wait` | `an exclusive job holds the GPU` |
| `request.exclusive` i jakakolwiek inna rezerwacja | `wait` | `exclusive job needs an empty GPU` |
| brakuje miejsca | `wait` | `needs 9216 MB, 4096 MB available` |

- `margin_mb < 0` lub `request.vram_mb <= 0` → `AdmissionError`.
- `evaluate` nie modyfikuje `state` (test porównuje głęboką kopię przed/po).

**Kolejność (bez zagłodzenia):** `queue_order` sortuje waiterów po `(-priority, seq)`.
`next_to_admit` patrzy **tylko na głowę** kolejki: jeśli głowa nie mieści się w budżecie, zwraca
`None`, nawet gdy kolejny wpis by się zmieścił. Bez tego niska priorytetowo praca nigdy by nie
weszła na zajętej karcie.

**Testy — `tests/test_admission.py`:**

| # | przypadek | oczekiwanie |
|---|---|---|
| 1 | pusta karta 16311 MB, prosi 8000 | `run`, `budget_mb == 16311 - 512` |
| 2 | nasza rezerwacja już zaalokowana (total 16000, free 4000, committed 12000) | `available_mb == 4000` — bez podwójnego odejmowania |
| 3 | rezerwacja zarejestrowana, jeszcze nie zaalokowana (free 16000, committed 12000) | `available_mb == 4000` |
| 4 | `external_known=False`, committed 12000, free 4000 | `available_mb == 0` (ostrożnie) |
| 5 | prosi 20000 przy total 16311 | `reject`, reason podaje obie liczby |
| 6 | prosi 16000 przy total 16311 z marginem 512 | `reject` (16000 > 16311-512) |
| 7 | live exclusive, inni czekają | `wait`, reason o exclusive |
| 8 | prośba exclusive przy jednej żywej rezerwacji | `wait` |
| 9 | prośba exclusive na pustej karcie | `run` |
| 10 | `margin_mb=0`, prosi dokładnie `free` | `run` |
| 11 | `margin_mb=-1` | `AdmissionError` |
| 12 | `vram_mb=0` | `AdmissionError` |
| 13 | `gpu` z `free_mb=None` | `wait`, `reason="VRAM is unknown"` |
| 14 | `queue_order`: priorytety 5,1,5 i seq 1,2,0 | `[5/seq0, 5/seq1, 1/seq2]` |
| 15 | głowa kolejki nie mieści się, drugi wpis by się zmieścił | `next_to_admit` → `None` |
| 16 | stan pusty | `next_to_admit` → `None` |
| 17 | `evaluate` na żywym stanie | `state` bez zmian (głębokie porównanie) |

Coverage modułu: 100% linii (`pytest --cov=vramq.admission --cov-fail-under=100` w bramce).

**Czego NIE robić w Z4:** żadnego I/O, żadnego `time`, żadnego `state.py` ani `gpu.py` w importach
(tylko `typing`/`dataclasses`), żadnego CLI, żadnych decyzji „ile czekać" (to Z5).

**Akceptacja:** 17 wierszy zielonych; 100% coverage `vramq.admission`; `make check`;
`grep -E "^(import|from)" src/vramq/admission.py` pokazuje wyłącznie stdlib bez I/O.

## Z5 — runner.py + test wyścigu

**Komenda:** `vramq run [OPCJE] -- CMD [ARGS...]`

| opcja | domyślnie | uwagi |
|---|---|---|
| `--vram MB` | wymagane | `> 0`, inaczej exit 2 |
| `--exclusive` | off | |
| `--priority N` | 0 | większe = ważniejsze |
| `--timeout S` | 0 | 0 = czekaj bez końca; przekroczenie → exit 4 |
| `--poll-interval S` | 2.0 | minimum 0.1 |
| `--grace S` | 10.0 | ile czekamy po sygnale, zanim SIGKILL |
| `--margin MB` | 512 | przekazywane do `admission.evaluate` |

**Kody wyjścia:** `2` błąd użycia, `3` VRAM niemierzalny (`provider none`), `4` timeout kolejki,
`6` praca nigdy się nie zmieści (reject), `7` błąd stanu (`StateLockTimeout`, `StateVersionError`),
`127` nie da się uruchomić komendy. Inaczej → kod dziecka, bez zmian.

**Krytyczna kolejność (tu żyje test wyścigu):** decyzja admisji i zapis rezerwacji muszą być
**jedną transakcją** pod lockiem stanu. Snapshot GPU robimy przed, ale `evaluate` + `add_reservation`
wykonują się wewnątrz `store.mutate(...)`. Inaczej dwa procesy widzą wolne 9 GB, oba się zapisują
i karta się przekracza. Zabronione: `evaluate(...)` poza lockiem, a potem osobne `add_reservation`.

**Przebieg (`src/vramq/runner.py`):**

1. `snapshot = provider.read()` → `free_mb is None` → exit 3 z komunikatem o providerze.
2. Pętla: w `mutate`: `evaluate(...)` → `run` → dodaj rezerwację i zwróć jej `id`; `wait`/`reject`
   → nic nie zapisuj.
3. `reject` → exit 6 z reason z decyzji (praca nie zmieści się nawet na pustej karcie).
4. `run` → `with store.hold(rid)`: uruchom dziecko (`start_new_session=True`, stdio odziedziczone),
   czekaj; w `finally` usuń rezerwację (także gdy dziecko padło).
5. `wait` → zarejestruj waitera (`pid=os.getpid()`), `with store.hold(wid)`:
   `time.sleep(poll_interval)` i wracaj do kroku 2. Waiter usuwany w `finally`.
6. Sygnały: `SIGINT`/`SIGTERM` → przekaż do grupy dziecka (`os.killpg(p.pid, sig)`), czekaj `--grace`,
   potem `SIGKILL`; sam wyjdź kodem dziecka (jeśli dziecko zginęło od sygnału → `128 + signum`).
7. `FileNotFoundError` przy starcie → exit 127, żadnej rezerwacji nie zostawiamy.

**Testy — `tests/test_runner.py`** (fake GPU przez `VRAMQ_FAKE_GPU`, `--poll-interval 0.1`,
dzieci to `tests/fixtures/busy.py` — `python busy.py <sekundy> <kod>`):

| # | przypadek | oczekiwanie |
|---|---|---|
| 1 | praca się mieści, dziecko kończy kodem 7 | `vramq run` → 7, stan pusty po wyjściu |
| 2 | brak miejsca, `--timeout 1` | exit 4, waiter usunięty, dziecko nie ruszyło |
| 3 | `--vram` > total | exit 6, żadnego procesu dziecka |
| 4 | dwa procesy po 6000 MB na fake 8000 MB | drugi startuje po wyjściu pierwszego, oba kończą 0 |
| 5 | `SIGINT` do vramq w trakcie pracy | dziecko dostaje sygnał i kończy, stan pusty |
| 6 | `--exclusive` przy zajętej karcie | czeka, startuje po zwolnieniu |
| 7 | `VRAMQ_FAKE_GPU` nieustawione, brak GPU | exit 3, komunikat wymienia providery |
| 8 | `--vram 0` | exit 2 (argparse), żadnego stanu |
| 9 | komenda nie istnieje | exit 127, stan pusty |
| 10 | w trakcie pracy `state.json` ma rezerwację z PID-em vramq | jeden wpis, `vram_mb` zgodne z `--vram` |

**Test wyścigu — `tests/test_race.py`:** 20 procesów `vramq run --vram 9000 --poll-interval 0.1 --
python busy.py 0.3` na fake 16000 MB (mieści się dokładnie jeden). Każde dziecko dopisuje
`+<time.time()>` na start i `-<time.time()>` na koniec do wspólnego pliku. Asercje:
`max_concurrent == 1`, wszystkie 20 skończyły z kodem 0, po wszystkim `reservations == {}` i
`waiters == {}`, `next_seq == 21`. Timeout testu 120 s.

**Czego NIE robić w Z5:** żadnych komend `status`/`queue`/`cancel` (Z6), żadnego `--json`,
żadnego logowania do plików, żadnej zmiany `admission.py` i `state.py` (jeśli czegoś brakuje —
dopisz minimalny helper i powiedz o tym w raporcie, ale nie zmieniaj semantyki prune/locków).

**Akceptacja:** 10 wierszy + test wyścigu zielone trzy razy pod rząd; `make check`;
brak osieroconych rezerwacji po każdym teście; test wyścigu mierzy `max_concurrent`, nie „chyba działa".

## Z6 — cli.py — `status`, `queue`, `cancel`, `doctor`, `--dry-run`, rozmiary z sufiksem

**Najpierw prawda w README.** README obiecuje rzeczy, których kod nie robi. W Z6 napraw dokument,
nie kod, tam gdzie to kod ma rację:

1. `vramq run --vram 13G` — README używa sufiksów, a CLI przyjmuje tylko liczbę MB. Dodaj
   `parse_size`: `13G` → 13312 MB, `512M` → 512 MB, `1536K` → 1 MB (zaokrąglenie w dół), gołe `9000`
   → 9000 MB, śmieci → exit 2. Suffix tylko `K`/`M`/`G`, wielkość liter dowolna.
2. Sekcja „How admission works" w README ma wzór, którego nie ma w kodzie (`reserve_pct`,
   `budget - external - reserved`). Zamień na rzeczywisty: `available = free - pending`, gdzie
   `pending = max(0, committed - our_used)`, `our_used = (total - free) - external`. Zdanie
   „nothing is ever killed" zostaje, ale zdanie o `kill -9` trzeba poprawić: rezerwacja **zostaje**
   tak długo, jak dziecko trzyma lock (dziedziczony deskryptor), i znika dopiero po jego śmierci.
3. `vramq doctor` w README obiecuje MIG i uprawnienia — jeśli nie umiesz ich sprawdzić, usuń obietnicę
   z README zamiast pisać atrapę.

**Komendy:**

| komenda | co robi |
|---|---|
| `vramq status [--json]` | provider, total/free/external, rezerwacje, waiterzy, `available_mb`; `read()` prune'uje przed wyświetleniem |
| `vramq queue [--json]` | waiterzy w kolejności `admission.queue_order` z pozycją i czasem oczekiwania |
| `vramq cancel <id\|pid> [--force]` | usuwa waitera albo kończy rezerwację: SIGTERM, po `--grace` SIGKILL, potem wpis znika |
| `vramq doctor [--json]` | stan katalogu, wersja pliku, uprawnienia, pliki `state.json.corrupt-*`, dostępność providerów |
| `vramq run --dry-run` | decyzja bez zapisu stanu i bez uruchamiania dziecka |

- `--json` dla `status`/`queue`/`doctor`: jeden dokument, `json.dumps(..., sort_keys=True)`,
  zero kolorów i zero ANSI w całym CLI (więc `NO_COLOR` nie ma czego wyłączać — napisz to w README).
- `cancel` odmawia, gdy `pid <= 1`, gdy PID nie występuje w stanie, i gdy proces nie należy do
  użytkownika (`os.kill` → `PermissionError`). Kody: `0` anulowano, `5` nie ma takiego wpisu,
  `2` złe użycie.
- `doctor` kody: `0` wszystko OK, `1` są problemy (niezapisywalny katalog, nieznana wersja stanu,
  brak providera). Pliki `corrupt-*` to **ostrzeżenie**, nie błąd (exit 0), ale muszą być wypisane.
- `status --json` schemat: `provider`, `gpu{total_mb,free_mb,external_mb,external_known}`,
  `available_mb`, `reservations[]`, `waiters[]`, `counts{reservations,waiters}`.
  Element rezerwacji: `id, pid, vram_mb, exclusive, priority, seq, age_s, command` (`command` jako lista).

**Testy — `tests/test_cli_commands.py`:**

| # | przypadek | oczekiwanie |
|---|---|---|
| 1 | `parse_size`: `13G`, `512M`, `1536K`, `9000`, `1.5G` | 13312, 512, 1, 9000, exit 2 |
| 2 | `status` na pustym stanie | tekst z „no reservations”, exit 0 |
| 3 | `status --json` z 1 rezerwacją i 1 waiterem | klucze schematu, `counts` poprawne, `age_s >= 0` |
| 4 | `queue` z 3 waiterami o priorytetach 1,5,5 | kolejność jak `queue_order`, pozycje 1..3 |
| 5 | `cancel <id waitera>` | exit 0, waiter znika |
| 6 | `cancel <id rezerwacji>` na żywym procesie | proces dostaje SIGTERM i kończy, wpis znika |
| 7 | `cancel` na PID, którego nie ma w stanie | exit 5, komunikat |
| 8 | `cancel 0` | exit 2 |
| 9 | `doctor` z fałszywym GPU w env | exit 0, wypisany provider |
| 10 | `doctor` bez żadnego providera | exit 1, wypisane trzy próby |
| 11 | `doctor` z plikiem `state.json.corrupt-*` | exit 0, ostrzeżenie o pliku |
| 12 | `run --dry-run --vram 9000` (mieści się) | exit 0, stan pusty, wypisany werdykt |
| 13 | `run --dry-run --vram 99999` | exit 6, stan pusty |
| 14 | README: każdy blok `vramq ...` z sekcji „What it does" | wykonywalny z `--dry-run` lub `--help` (test skanuje README i sprawdza, że komenda istnieje) |

**Czego NIE robić w Z6:** nie zmieniaj `admission.py`, `state.py`, `runner.py` poza dodaniem
`--dry-run` w runnerze; żadnych nowych zależności; żadnych kolorów.

**Akceptacja:** 14 wierszy zielonych; `make check`; README nie zawiera już nieprawdziwego wzoru ani
`13G` bez implementacji; `vramq doctor` na tej maszynie (macOS, bez GPU) kończy się sensownym
komunikatem, nie tracebackiem.

## Z7 — README, design i `demo.sh`

Cel: dokument, w którym **każde zdanie jest prawdziwe dla tego commita**, plus demo, które da się
uruchomić bez GPU i bez czekania.

**README — wymagane sekcje (w tej kolejności):**

1. *What it does* — trzy komendy (`run`, `status`, `queue`), nic więcej niż CLI potrafi.
2. *Install* — **prawda o dzisiejszym stanie**: nie ma jeszcze wydania na PyPI, więc
   `python -m pip install "vramq @ git+https://github.com/Matrinus/vramq"` i
   `... [gpu]` dające NVML. Zdanie „PyPI release tracked in Z8" jest OK; `pipx install vramq`
   jest zabronione, dopóki pakietu tam nie ma.
3. *How admission works* — ASCII (`budget`, `pending`, `available`) zgodne z `admission.py`
   i z tym, co już jest w README po Z6. Żadnego `reserve_pct`.
4. *What it does not do* — tabela: nie zabija cudzych procesów, nie liczy VRAM per proces,
   nie obsługuje MIG, nie rezerwuje miejsca w VRAM (tylko kolejkuje), brak wielu GPU.
5. *Integrations* — Ollama (`vramq run --vram 13G -- ollama serve`), ComfyUI (przez `--vram`
   i `--exclusive`), systemd (`Type=simple`, `ExecStart=vramq run ...`), GitHub Actions
   (krok `vramq status --json`).
6. *Exit codes* — tabela 0/2/3/4/5/6/7/127, każdy z jednym zdaniem i zgodny z kodem.
7. *Troubleshooting* — `no GPU provider available`, `VRAM is unknown`, sterownik vs biblioteka
   NVML, `state.json.corrupt-*`, „job waits forever" (kto trzyma rezerwację).
8. *Status* — `**Status: v0.1.0 (pre-release)**` + zdanie o tym, co jest zrobione (Z1–Z6).

**`demo.sh` (w katalogu głównym, `bash demo.sh`):** używa `VRAMQ_FAKE_GPU` w tymczasowym
`VRAMQ_HOME`, przechodzi 5 kroków i kończy `all 5 steps behaved as expected`, exit 0:

1. `status` na pustym stanie,
2. `run --vram 9G --dry-run` → `run`,
3. `run --vram 99999 --dry-run` → exit 6,
4. dwie prace równolegle (12G i 8G na 16G) → druga czeka, obie kończą 0,
5. `status` po wszystkim → pusto.

- Bez `sleep` dłuższych niż 1 s, bez `nvidia-smi`, bez sieci, deterministyczne (żadnych czasów
  w outputcie poza `busy.py`).
- `make demo` uruchamia `bash demo.sh`.

**Testy — `tests/test_readme.py`:**

| # | przypadek | oczekiwanie |
|---|---|---|
| 1 | każda komenda `vramq ...` z README | `--help` zna subkomendę (parsowanie tekstu README) |
| 2 | `**Status: v0.1.0**` vs `vramq.__version__` | równe |
| 3 | przykłady z sufiksem (`13G`, `9G`) | przechodzą `--dry-run` (exit 0/6, nie 2) |
| 4 | tabela kodów w README | zbiór kodów == stałe w `cli.py`/`runner.py` |
| 5 | README twierdzi, że nie zabija procesów | zdanie obecne i `cancel` dotyczy tylko własnych wpisów |
| 6 | `demo.sh` uruchomiony dwa razy | exit 0, identyczny output, pusty stan po |
| 7 | `demo.sh` w `VRAMQ_HOME` w tmp | nie dotyka `~/.cache/vramq` (sprawdź mtime/katalog) |
| 8 | README nie zawiera `pipx install vramq` ani `reserve_pct` | brak |
| 9 | `docs/design.md` ma sekcję o odrzuconych alternatywach | wspomina MIG i „nie zabijamy procesów" |
| 10 | `make demo` | exit 0 |

**Czego NIE robić w Z7:** żadnych zmian w `src/` poza tym, co wymusi nieprawdziwe zdanie w README
(jeśli coś trzeba zmienić — napisz w raporcie, co i dlaczego); żadnego taga, żadnego Dockerfile
(Z8); nie dodawaj zrzutów ekranu ani obrazków.

**Akceptacja:** 10 wierszy zielonych; `bash demo.sh` exit 0 i to samo wyjście przy drugim
uruchomieniu; README nie zawiera ani jednej komendy, która kończy się błędem użycia.

## Z8 — Docker + Homebrew + release

**Zakres:** Dockerfile (bez GPU, tylko fake provider — dokumentowane), formula Homebrew, workflow release, tag v0.1.0.

**Akceptacja:** Obraz buduje się i `docker run --rm vramq status --provider fake` działa; formula przechodzi `brew audit`.

## Z9 — multi-GPU: `--device N`, stan v2, kolejka per karta (0.2.0)

**Cel v0.2:** `vramq` obsługuje więcej niż jedną kartę: każda komenda przyjmuje `--device N` (domyślnie 0),
rezerwacje i waitery niosą numer karty, a kolejka i bilans liczą się per karta. Bez taga i publikacji.

### gpu.py

- `Gpu` dostaje ostatnie pole `index: int = 0` (stare wywołania pozycyjne zostają ważne).
- Każdy provider: `__init__(..., index: int = 0)` oraz `device_count() -> int`; `read() -> Gpu` zwraca snapshot
  **swojego** indeksu (`Gpu.index == index`).
- **Fake:** `VRAMQ_FAKE_GPU="16000,16000;8000,6000"` — `;` rozdziela karty, każda część w starym formacie
  `TOTAL,FREE[,EXTERNAL[,NAME]]`. Stary string bez `;` = jedna karta. Pusta część (np. `"...;"`) → `GpuConfigError`.
  `device_count()` = liczba części (bez walidacji wartości — walidacja przy `read`). `read()` z indeksem
  `>= count` → `ProviderUnavailable(f"device {index} not found ({count} devices)")`.
- **NVML:** `device_count()` = `nvmlDeviceGetCount()` (brak atrybutu → 1); `read()` bierze
  `nvmlDeviceGetHandleByIndex(index)`; reszta jak teraz (per-procesy, sentinel).
- **SMI:** `device_count()` przez `--query-gpu=index --format=csv,noheader,nounits` (liczba wierszy);
  `read()` woła obie dotychczasowe kwerendy z `-i str(index)` przed `--query-...`. Na `multi.txt` (2 karty):
  count 2, `read(index=1)` → RTX 3060 12288/12000; `single.txt` → count 1. Timeout/LC_ALL/komunikaty bez zmian.

### state.py — schemat v2 z migracją

- `CURRENT_VERSION = 2`; `Reservation` i `Waiter` dostają `device: int`. `add_reservation(..., device: int = 0)`,
  `add_waiter(..., device: int = 0)` (reszta sygnatur bez zmian, domyślne 0).
- Odczyt pliku `version: 1`: wpisy bez `device` traktuj jak `device: 0` (w pamięci); przy najbliższym `mutate`
  plik zapisuje się jako `version: 2` z `device` w każdym wpisie. **Żadnych danych nie gubić.** `version > 2` →
  `StateVersionError` jak dotąd. `_validate`: w v2 `device` musi być `int >= 0` (inaczej to samo co dotychczas dla
  złego kształtu — nie wyjątek w głąb).
- Reszta (lock, prune, hold, atomic write) bez zmian.

### admission.py

- `evaluate(request, state, gpu, *, margin_mb=..., device: int = 0)` i `next_to_admit(state, gpu, *, margin_mb=..., device: int = 0)`:
  liczą tylko wpisy z `entry.get("device", 0) == device`. `queue_order(state, *, device: int = 0)` filtruje waitery po karcie.
  Stare wywołania bez `device` → 0 (wszystkie istniejące testy mają wpisy bez `device` → liczone jak 0).

### runner.py + cli.py

- Globalna opcja `--device N` (int, `>= 0`, domyślnie 0; ujemna → exit 2) dla `run`, `status`, `queue`, `cancel`, `doctor`.
- Po rozwiązaniu providera: sprawdź `device_count()`; indeks spoza zakresu → stderr `device {N} not found ({count} devices)`,
  **exit 3**. `run` zapisuje `device` w rezerwacji i waiterze, woła `evaluate`/`next_to_admit` z `device`.
- `status`/`queue` pokazują tylko wpisy wybranej karty (nagłówek `status` zawiera linię `device: {N} of {count}`);
  `--json` tych komend dostaje pole `"device": N`, entries bez zmian kształtu (bez nowego pola w entries — device
  jest w top-level). `doctor` wypisuje `device: {N} of {count}`. `cancel ID` szuka wpisu tylko na wybranej karcie;
  wpis istnieje na innej → exit 5 `not found` (jak nieznane ID).

### README, CHANGELOG, wersja

- Wersja `0.2.0`: `pyproject.toml`, `src/vramq/__init__.py`, `CHANGELOG.md` (`## [0.2.0] - 2026-12-16`, Added),
  `README.md` `**Status: v0.2.0**`. `tests/test_release.py`/`tests/test_readme.py`: popraw tylko asercje na
  starą wersję/status (nie zmieniaj logiki testów).
- README sekcja *Status*: usuń nieprawdziwe zdania („Nothing is published yet", „Z1–Z7 are done") — napisz prawdę:
  0.1.0 jest na PyPI, 0.2.0 to multi-GPU i będzie wydane później; krótko co robi 0.2.0.
- README: w *What it does* zdanie o `--device N`; **usuń** wiersz „Handle more than one GPU" z tabeli *What it
  does not do* (albo zamień na prawdę o tym, że NVML/SMI widzą wiele kart, a `--device` wybiera jedną na komendę);
  nowa krótka sekcja `## Multiple GPUs` z przykładami `VRAMQ_FAKE_GPU="16000,16000;8000,6000"`,
  `vramq status --device 1`, `vramq run --device 1 --vram 6G -- ...`.
- README *Install*: nadal „0.1.0 is on PyPI"; dopisz, że 0.2.0 pojawi się po wydaniu (nie `pipx install`-owych kłamstw).

### Testy (`tests/test_multi_gpu.py`, 12 przypadków; reszta suity ma zostać zielona)

| # | przypadek | oczekiwanie |
|---|---|---|
| 1 | FakeProvider: `"16000,16000"`; `"16000,16000;8000,6000"`; `"16000,16000;8000,6000;4000,3800,200,RTX"` | count 1/2/3; `read().index` i wartości jak w spec; stary format bez `;` działa |
| 2 | FakeProvider `index=2` przy 2 kartach | `ProviderUnavailable` z `device 2 not found (2 devices)` |
| 3 | FakeProvider `"16000,16000;"` | `GpuConfigError` |
| 4 | NvmlProvider z falszywym modułem (2 urządzenia, różne total/free) | count 2; `read()` z index 0 i 1 daje właściwe karty i `index`; moduł bez `nvmlDeviceGetCount` → count 1 |
| 5 | SmiProvider na `multi.txt` i `single.txt` | count 2 / 1; `index=1` → 12288/12000, `index=0` → 24564/24000; wywołania zawierają `-i` |
| 6 | StateStore: plik v1 z rezerwacją i waiterem bez `device` → read → mutate | read: wpisy mają device 0 (w pamięci); po mutate plik ma `"version": 2`, oba wpisy z `"device": 0`, dane i `next_seq` bez zmian |
| 7 | StateStore: `version: 3`; `add_reservation(device=1)` i odczyt | `StateVersionError`; rezerwacja z `device: 1` zapisana i wczytana |
| 8 | admission: rezerwacja na device 1 nie blokuje `evaluate(..., device=0)`; waiter device 1 nie jest `ahead` dla device 0; `next_to_admit(device=1)` widzi tylko swoją kartę | wyniki wg spec |
| 9 | CLI `run --device 1 --vram 7000 --dry-run -- true` i `--vram 7500` na fake 2 kartach (device 1: 8000 total) | 7000 → `run` (7488 dostępne); 7500 → `reject` (exit 6) |
| 10 | CLI `status --json --device 1` po utworzeniu rezerwacji na device 1 (przez CLI w tle lub bezpośrednio stanem) | top-level `"device": 1`; widać tylko wpisy karty 1 |
| 11 | CLI `status --device 5` na fake z 2 kartami | exit 3, stderr `device 5 not found (2 devices)`, stdout puste |
| 12 | CLI `cancel <id z device 1> --device 0` | exit 5 |

**Czego NIE robić:** nie ruszaj `demo.sh` (chyba że README tego wymaga — wtedy zaktualizuj `docs/demo.txt`/testy
README), nie zmieniaj `version` w stanach na inne niż 1→2, nie dodawaj zależności, nie twórz taga, nie publikuj.
`make check` (coverage 100% bez wyjątków) musi być zielone.

**Akceptacja:** `make check` zielone (104 + 12 nowych), `bash demo.sh` exit 0 i identyczny, commit + push, wpis w `PROGRESS.md`.
