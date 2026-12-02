"""Allows `python -m wled_director`."""
import sys

from .app import run

sys.exit(run())
