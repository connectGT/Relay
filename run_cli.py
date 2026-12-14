"""Convenience entry point to run the terminal CLI."""

import sys

from assistant.cli import run_cli


if __name__ == "__main__":
    sys.exit(run_cli())
