#!/usr/bin/env python3
"""Compatibility entry point. New installations use NovaPackageService."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] /
                       "Extensions/Services/Infrastructure/NovaPackageService/Content/Runtime"))
from release_api import Handler, State, MAX_UPLOAD, main

if __name__ == "__main__":
    raise SystemExit(main())
