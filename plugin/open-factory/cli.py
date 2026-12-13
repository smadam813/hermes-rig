"""`hermes factory ...`: argument parsing and dispatch.

Works both inside Hermes (imported as part of the plugin package) and on its own
(`import cli`) so the tests can drive it without Hermes.
"""
import argparse
import sys

NAME = "open-factory"
VERSION = "0.1.0"


def register_cli(parser: argparse.ArgumentParser) -> None:
    """setup_fn for ctx.register_cli_command: add the factory subcommands."""
    sub = parser.add_subparsers(dest="factory_command", metavar="<command>")
    sub.add_parser("version", help="Print the plugin name and version")


def dispatch(args: argparse.Namespace) -> int:
    """Run the parsed command; returns the process exit code."""
    command = getattr(args, "factory_command", None)
    if command == "version":
        print(f"{NAME} {VERSION}")
        return 0
    print("usage: hermes factory <command> (try: hermes factory --help)", file=sys.stderr)
    return 2


def handle(args: argparse.Namespace) -> None:
    """handler_fn for Hermes: turn dispatch's return value into the exit status."""
    code = dispatch(args)
    if code:
        raise SystemExit(code)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="hermes factory")
    register_cli(parser)
    return dispatch(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
