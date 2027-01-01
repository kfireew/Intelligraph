#!/usr/bin/env python3
"""Run intelligraph without installing it: `python /path/to/run.py serve|init|find|...`."""
import os
import sys

if sys.version_info < (3, 8):
    sys.exit("intelligraph needs Python 3.8 or newer; this is Python %d.%d" % sys.version_info[:2])

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from intelligraph.cli import main  # noqa: E402

raise SystemExit(main())
