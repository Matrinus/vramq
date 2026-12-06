"""Command line entry point for vramq."""

import argparse
import sys

from vramq import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vramq")
    parser.add_argument("--version", action="version", version=f"vramq {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = sys.argv[1:] if argv is None else argv
    if not args:
        parser.print_usage(sys.stdout)
        return 2
    parser.parse_args(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
