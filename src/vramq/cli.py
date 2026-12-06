"""Command line entry point for vramq."""

import argparse
import sys

from vramq import __version__, runner


def _positive_mb(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected an integer, got {text!r}") from None
    if value <= 0:
        raise argparse.ArgumentTypeError(f"must be greater than 0, got {value}")
    return value


def _poll_seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected seconds, got {text!r}") from None
    if value < 0.1:
        raise argparse.ArgumentTypeError(f"must be at least 0.1, got {value}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vramq")
    parser.add_argument("--version", action="version", version=f"vramq {__version__}")
    commands = parser.add_subparsers(dest="command")

    run_parser = commands.add_parser("run", help="run a command under the VRAM gate")
    run_parser.add_argument("--vram", type=_positive_mb, required=True, metavar="MB")
    run_parser.add_argument("--exclusive", action="store_true")
    run_parser.add_argument("--priority", type=int, default=0, metavar="N")
    run_parser.add_argument("--timeout", type=float, default=0.0, metavar="S")
    run_parser.add_argument("--poll-interval", type=_poll_seconds, default=2.0, metavar="S")
    run_parser.add_argument("--grace", type=float, default=10.0, metavar="S")
    run_parser.add_argument("--margin", type=int, default=512, metavar="MB")
    run_parser.add_argument("cmd", nargs=argparse.REMAINDER)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = sys.argv[1:] if argv is None else argv
    if not args:
        parser.print_usage(sys.stdout)
        return 2
    namespace = parser.parse_args(args)
    if namespace.command == "run":
        command = list(namespace.cmd)
        if command and command[0] == "--":
            command = command[1:]
        if not command:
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
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
