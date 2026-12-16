"""Command line entry point for vramq."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vramq import __version__, runner
from vramq.admission import queue_order
from vramq.gpu import Gpu, GpuConfigError, ProviderUnavailable, get_provider
from vramq.runner import EXIT_UNKNOWN_VRAM
from vramq.state import (
    CURRENT_VERSION,
    State,
    StateLockTimeout,
    StateStore,
    StateVersionError,
)

EXIT_OK = 0
EXIT_PROBLEMS = 1
EXIT_USAGE = 2
EXIT_NO_ENTRY = 5
EXIT_STATE = 7

_SIZE = re.compile(r"^(\d+)([KkMmGg])?$")
_SIZE_FACTORS = {"k": 1024, "m": 1024**2, "g": 1024**3}
_PROVIDER_NAMES = ("fake", "nvml", "smi")


def parse_size(text: str) -> int:
    """Parse ``13G`` / ``512M`` / ``1536K`` / bare megabytes into whole MB."""
    match = _SIZE.match(text.strip())
    if match is None:
        raise argparse.ArgumentTypeError(
            f"expected a size like 512M, 13G or plain MB, got {text!r}"
        )
    value = int(match.group(1))
    suffix = (match.group(2) or "").lower()
    if suffix:
        value = value * _SIZE_FACTORS[suffix] // (1024 * 1024)
    if value <= 0:
        raise argparse.ArgumentTypeError(f"size must be greater than 0 MB, got {text!r}")
    return value


def _poll_seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected seconds, got {text!r}") from None
    if value < 0.1:
        raise argparse.ArgumentTypeError(f"must be at least 0.1, got {value}")
    return value


def _grace_seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected seconds, got {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"must not be negative, got {value}")
    return value


def _device_index(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a device number, got {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"device must be >= 0, got {value}")
    return value


def _age_s(stamp: object) -> int:
    if not isinstance(stamp, str):
        return 0
    try:
        when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return 0
    return max(0, int((datetime.now(UTC) - when).total_seconds()))


def _available_mb(state: State, gpu: Gpu | None, device: int = 0) -> int | None:
    """Same balance admission.evaluate uses on ``device``: ``free - pending``."""
    if gpu is None:
        return None
    committed = sum(
        int(entry["vram_mb"])
        for entry in state["reservations"].values()
        if int(entry.get("device", 0)) == device
    )
    if gpu.external_known:
        our_used = max(0, (gpu.total_mb - gpu.free_mb) - gpu.external_mb)
        pending = max(0, committed - our_used)
    else:
        pending = committed
    return max(0, gpu.free_mb - pending)


def _snapshot(name: str = "auto", device: int = 0) -> tuple[str, Gpu | None, str | None]:
    try:
        provider = get_provider(name, device)
    except (ProviderUnavailable, ValueError) as exc:
        return "none", None, str(exc)
    try:
        return provider.name, provider.read(), None
    except (ProviderUnavailable, GpuConfigError) as exc:
        return provider.name, None, str(exc)


def _explicit_provider_error(name: str) -> str | None:
    """Read a provider the user named; return its failure reason, or None."""
    if name == "auto":
        return None
    try:
        get_provider(name).read()
    except (ProviderUnavailable, GpuConfigError) as exc:
        return str(exc)
    return None


def _device_count(name: str) -> int | None:
    """How many devices ``name`` sees; None when the provider cannot answer."""
    try:
        return get_provider(name).device_count()
    except (ProviderUnavailable, GpuConfigError, ValueError):
        return None


def _device_error(name: str, device: int) -> str | None:
    """Contract message for an out-of-range ``device``, else None."""
    count = _device_count(name)
    if count is not None and device >= count:
        return f"device {device} not found ({count} devices)"
    return None


def _entries(state: State, collection: str, device: int = 0) -> list[dict[str, Any]]:
    stamp_key = "started_at" if collection == "reservations" else "since"
    rows = []
    for entry in state[collection].values():
        if int(entry.get("device", 0)) != device:
            continue
        rows.append(
            {
                "id": entry["id"],
                "pid": entry["pid"],
                "vram_mb": entry["vram_mb"],
                "exclusive": bool(entry["exclusive"]),
                "priority": entry["priority"],
                "seq": entry["seq"],
                "age_s": _age_s(entry[stamp_key]),
                "command": list(entry["command"]),
            }
        )
    return sorted(rows, key=lambda row: int(row["seq"]))


def _row_text(row: dict[str, Any], age_label: str) -> str:
    flags = "  exclusive" if row["exclusive"] else ""
    command = " ".join(str(part) for part in row["command"])
    return (
        f"{row['id']}  pid {row['pid']}  {row['vram_mb']} MB  priority {row['priority']}"
        f"{flags}  seq {row['seq']}  {age_label} {row['age_s']}s  {command}"
    )


def _print_json(document: dict[str, Any]) -> None:
    print(json.dumps(document, sort_keys=True))


def status(as_json: bool = False, provider_name: str = "auto", device: int = 0) -> int:
    """Show the card and the queue; ``read()`` prunes dead entries first."""
    try:
        state = StateStore().read()
    except (StateLockTimeout, StateVersionError) as exc:
        print(f"state error: {exc}", file=sys.stderr)
        return EXIT_STATE
    explicit_error = _explicit_provider_error(provider_name)
    if explicit_error is not None:
        print(f"provider {provider_name}: {explicit_error}", file=sys.stderr)
        return EXIT_UNKNOWN_VRAM
    count = _device_count(provider_name)
    if count is not None and device >= count:
        print(f"device {device} not found ({count} devices)", file=sys.stderr)
        return EXIT_UNKNOWN_VRAM
    provider, gpu, error = _snapshot(provider_name, device)
    available = _available_mb(state, gpu, device)
    reservations = _entries(state, "reservations", device)
    waiters = _entries(state, "waiters", device)

    if as_json:
        _print_json(
            {
                "device": device,
                "provider": provider,
                "gpu": None
                if gpu is None
                else {
                    "total_mb": gpu.total_mb,
                    "free_mb": gpu.free_mb,
                    "external_mb": gpu.external_mb,
                    "external_known": gpu.external_known,
                },
                "available_mb": available,
                "reservations": reservations,
                "waiters": waiters,
                "counts": {"reservations": len(reservations), "waiters": len(waiters)},
            }
        )
        return EXIT_OK

    print(f"provider: {provider}")
    if count is not None:
        print(f"device: {device} of {count}")
    if gpu is None:
        print(f"gpu: unknown ({error})")
    else:
        print(
            f"gpu: {gpu.name}, {gpu.total_mb} MB total, {gpu.free_mb} MB free,"
            f" {gpu.external_mb} MB external"
        )
    print(f"available: {available} MB" if available is not None else "available: unknown")
    print(f"reservations: {len(reservations)}")
    if not reservations:
        print("no reservations")
    for row in reservations:
        print(f"  {_row_text(row, 'age')}")
    print(f"waiters: {len(waiters)}")
    if not waiters:
        print("no waiters")
    for row in waiters:
        print(f"  {_row_text(row, 'waiting')}")
    return EXIT_OK


def queue(as_json: bool = False, provider_name: str = "auto", device: int = 0) -> int:
    """List waiters in admission order, numbered from 1."""
    try:
        state = StateStore().read()
    except (StateLockTimeout, StateVersionError) as exc:
        print(f"state error: {exc}", file=sys.stderr)
        return EXIT_STATE
    explicit_error = _explicit_provider_error(provider_name)
    if explicit_error is not None:
        print(f"provider {provider_name}: {explicit_error}", file=sys.stderr)
        return EXIT_UNKNOWN_VRAM
    count = _device_count(provider_name)
    if count is not None and device >= count:
        print(f"device {device} not found ({count} devices)", file=sys.stderr)
        return EXIT_UNKNOWN_VRAM
    rows = []
    for position, wid in enumerate(queue_order(state, device=device), start=1):
        entry = state["waiters"][wid]
        rows.append(
            {
                "position": position,
                "id": wid,
                "pid": entry["pid"],
                "vram_mb": entry["vram_mb"],
                "exclusive": bool(entry["exclusive"]),
                "priority": entry["priority"],
                "seq": entry["seq"],
                "waiting_s": _age_s(entry["since"]),
                "command": list(entry["command"]),
            }
        )

    if as_json:
        _print_json({"waiters": rows, "device": device})
        return EXIT_OK

    if not rows:
        print("no waiters")
        return EXIT_OK
    for row in rows:
        print(f"{row['position']}. {_row_text(row, 'waiting')}")
    return EXIT_OK


def _wait_gone(store: StateStore, rid: str, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if rid not in store.read()["reservations"]:
                return True
        except (StateLockTimeout, StateVersionError):
            return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _cancel_reservation(store: StateStore, state: State, rid: str, grace: float) -> int:
    entry = state["reservations"][rid]
    pid = int(entry["pid"])
    if pid <= 1:
        print(f"refusing to cancel reservation {rid} with pid {pid}", file=sys.stderr)
        return EXIT_USAGE
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        store.remove_reservation(rid)
        print(f"cancelled reservation {rid} (process {pid} was already gone)")
        return EXIT_OK
    except PermissionError:
        print(f"cannot signal pid {pid}: permission denied", file=sys.stderr)
        return EXIT_USAGE

    if _wait_gone(store, rid, grace):
        print(f"cancelled reservation {rid}")
        return EXIT_OK
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        print(f"cannot kill pid {pid}: permission denied", file=sys.stderr)
        return EXIT_USAGE
    _wait_gone(store, rid, 5.0)
    store.remove_reservation(rid)
    print(f"cancelled reservation {rid} (killed after {grace:g}s grace)")
    return EXIT_OK


def cancel(target: str, grace: float = 10.0, device: int = 0) -> int:
    """Cancel a waiter (drop the entry) or a reservation (signal, then drop).

    Only entries recorded on ``device`` are considered; a match on another
    device is "not found".
    """
    try:
        store = StateStore()
        state = store.read()
    except (StateLockTimeout, StateVersionError) as exc:
        print(f"state error: {exc}", file=sys.stderr)
        return EXIT_STATE
    count = _device_count("auto")
    if count is not None and device >= count:
        print(f"device {device} not found ({count} devices)", file=sys.stderr)
        return EXIT_UNKNOWN_VRAM

    if target.isdigit():
        pid = int(target)
        if pid <= 1:
            print(f"refusing to cancel pid {pid}", file=sys.stderr)
            return EXIT_USAGE
        rid = next(
            (
                key
                for key, entry in state["reservations"].items()
                if int(entry["pid"]) == pid and int(entry.get("device", 0)) == device
            ),
            None,
        )
        if rid is not None:
            return _cancel_reservation(store, state, rid, grace)
        wid = next(
            (
                key
                for key, entry in state["waiters"].items()
                if int(entry["pid"]) == pid and int(entry.get("device", 0)) == device
            ),
            None,
        )
        if wid is not None:
            store.remove_waiter(wid)
            print(f"cancelled waiter {wid}")
            return EXIT_OK
        print(f"no reservation or waiter with pid {pid}", file=sys.stderr)
        return EXIT_NO_ENTRY

    reservation = state["reservations"].get(target)
    if reservation is not None and int(reservation.get("device", 0)) == device:
        return _cancel_reservation(store, state, target, grace)
    waiter = state["waiters"].get(target)
    if waiter is not None and int(waiter.get("device", 0)) == device:
        store.remove_waiter(target)
        print(f"cancelled waiter {target}")
        return EXIT_OK
    print(f"no reservation or waiter with id {target}", file=sys.stderr)
    return EXIT_NO_ENTRY


def doctor(as_json: bool = False, provider_name: str = "auto", device: int = 0) -> int:
    """Check the state directory and every provider; exit 1 on real problems."""
    problems: list[str] = []
    warnings: list[str] = []
    home = Path(os.environ.get("VRAMQ_HOME", "~/.cache/vramq")).expanduser()
    writable = True
    probe = home / f".doctor-probe-{os.getpid()}"
    try:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        writable = False
        problems.append(f"VRAMQ_HOME {home} is not writable: {exc}")

    version: int | None = None
    state_path = home / "state.json"
    if state_path.exists():
        try:
            document = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            warnings.append(
                f"{state_path.name} is unreadable ({exc}); it will be backed up on the next command"
            )
        else:
            raw_version = document.get("version") if isinstance(document, dict) else None
            if isinstance(raw_version, bool) or not isinstance(raw_version, int):
                problems.append(f"{state_path.name} has no integer version")
            elif raw_version > CURRENT_VERSION:
                problems.append(
                    f"{state_path.name} version {raw_version} is newer than supported"
                    f" version {CURRENT_VERSION}"
                )
            else:
                version = raw_version

    corrupt = sorted(path.name for path in home.glob("state.json.corrupt-*"))
    for name in corrupt:
        warnings.append(f"corrupt state backup kept: {name}")

    count = _device_count(provider_name)
    if count is not None and device >= count:
        print(f"device {device} not found ({count} devices)", file=sys.stderr)
        return EXIT_UNKNOWN_VRAM

    names = _PROVIDER_NAMES if provider_name == "auto" else (provider_name,)
    providers: dict[str, dict[str, Any]] = {}
    for name in names:
        try:
            snapshot = get_provider(name).read()
        except (ProviderUnavailable, GpuConfigError) as exc:
            providers[name] = {"ok": False, "detail": str(exc)}
        else:
            providers[name] = {
                "ok": True,
                "detail": f"{snapshot.name}, {snapshot.total_mb} MB total",
            }
    if not any(entry["ok"] for entry in providers.values()):
        problems.append("no GPU provider available")

    if as_json:
        _print_json(
            {
                "home": str(home),
                "writable": writable,
                "state_version": version,
                "corrupt_files": corrupt,
                "providers": providers,
                "warnings": warnings,
                "problems": problems,
            }
        )
        if provider_name != "auto" and not providers[provider_name]["ok"]:
            return EXIT_UNKNOWN_VRAM
        return EXIT_PROBLEMS if problems else EXIT_OK

    print(f"home: {home} ({'writable' if writable else 'not writable'})")
    print(f"state: version {version}" if version is not None else "state: no state file yet")
    if count is not None:
        print(f"device: {device} of {count}")
    for name, entry in providers.items():
        detail = entry["detail"]
        if entry["ok"]:
            print(f"provider {name}: ok ({detail})")
        else:
            print(f"provider {name}: unavailable ({detail})")
    for warning in warnings:
        print(f"warning: {warning}")
    for problem in problems:
        print(f"problem: {problem}")
    print("doctor: problems found" if problems else "doctor: ok")
    if provider_name != "auto" and not providers[provider_name]["ok"]:
        return EXIT_UNKNOWN_VRAM
    return EXIT_PROBLEMS if problems else EXIT_OK


def _add_provider(parser: argparse.ArgumentParser) -> None:
    """Same ``--provider`` after the subcommand; omitted means "use the global one"."""
    parser.add_argument(
        "--provider",
        choices=_PROVIDER_NAMES + ("auto",),
        default=argparse.SUPPRESS,
        help="GPU provider to use (default: auto)",
    )


def _add_device(parser: argparse.ArgumentParser) -> None:
    """Same ``--device`` after the subcommand; omitted means "use the global one"."""
    parser.add_argument(
        "--device",
        type=_device_index,
        default=argparse.SUPPRESS,
        help="device index to operate on (default: 0)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vramq")
    parser.add_argument("--version", action="version", version=f"vramq {__version__}")
    parser.add_argument(
        "--provider",
        choices=_PROVIDER_NAMES + ("auto",),
        default="auto",
        help="GPU provider to use (default: auto)",
    )
    parser.add_argument(
        "--device",
        type=_device_index,
        default=0,
        help="device index to operate on (default: 0)",
    )
    commands = parser.add_subparsers(dest="command")

    run_parser = commands.add_parser("run", help="run a command under the VRAM gate")
    run_parser.add_argument("--vram", type=parse_size, required=True, metavar="SIZE")
    run_parser.add_argument("--exclusive", action="store_true")
    run_parser.add_argument("--priority", type=int, default=0, metavar="N")
    run_parser.add_argument("--timeout", type=float, default=0.0, metavar="S")
    run_parser.add_argument("--poll-interval", type=_poll_seconds, default=2.0, metavar="S")
    run_parser.add_argument("--grace", type=float, default=10.0, metavar="S")
    run_parser.add_argument("--margin", type=int, default=512, metavar="MB")
    run_parser.add_argument("--dry-run", action="store_true", help="decide without writing state")
    _add_provider(run_parser)
    _add_device(run_parser)
    run_parser.add_argument("cmd", nargs=argparse.REMAINDER)

    status_parser = commands.add_parser("status", help="show the card and the queue")
    status_parser.add_argument("--json", action="store_true")
    _add_provider(status_parser)
    _add_device(status_parser)

    queue_parser = commands.add_parser("queue", help="list waiting jobs in admission order")
    queue_parser.add_argument("--json", action="store_true")
    _add_provider(queue_parser)
    _add_device(queue_parser)

    cancel_parser = commands.add_parser("cancel", help="cancel a waiter or a reservation")
    cancel_parser.add_argument("target", metavar="ID|PID")
    cancel_parser.add_argument("--grace", type=_grace_seconds, default=10.0, metavar="S")
    _add_device(cancel_parser)

    doctor_parser = commands.add_parser("doctor", help="check state and GPU providers")
    doctor_parser.add_argument("--json", action="store_true")
    _add_provider(doctor_parser)
    _add_device(doctor_parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = sys.argv[1:] if argv is None else argv
    if not args:
        parser.print_usage(sys.stdout)
        return EXIT_USAGE
    namespace = parser.parse_args(args)
    if namespace.command == "run":
        command = list(namespace.cmd)
        if command and command[0] == "--":
            command = command[1:]
        if not command and not namespace.dry_run:
            parser.error("run needs a command after --")
        return runner.run(
            command,
            vram_mb=namespace.vram,
            exclusive=namespace.exclusive,
            priority=namespace.priority,
            timeout=namespace.timeout,
            poll_interval=namespace.poll_interval,
            grace=namespace.grace,
            margin_mb=namespace.margin,
            dry_run=namespace.dry_run,
            device=namespace.device,
            provider=namespace.provider,
        )
    if namespace.command == "status":
        return status(
            as_json=namespace.json,
            provider_name=namespace.provider,
            device=namespace.device,
        )
    if namespace.command == "queue":
        return queue(
            as_json=namespace.json,
            provider_name=namespace.provider,
            device=namespace.device,
        )
    if namespace.command == "cancel":
        return cancel(namespace.target, grace=namespace.grace, device=namespace.device)
    if namespace.command == "doctor":
        return doctor(
            as_json=namespace.json,
            provider_name=namespace.provider,
            device=namespace.device,
        )
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
