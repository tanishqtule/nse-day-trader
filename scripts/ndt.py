#!/usr/bin/env python3
"""Entry point: python scripts/ndt.py <command>. Run with --help for the list of commands."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ndt.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
