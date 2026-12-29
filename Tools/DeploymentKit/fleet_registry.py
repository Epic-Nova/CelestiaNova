"""Compatibility imports for the co-located Deployment Kit registry."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] /
                       "Extensions/Services/Infrastructure/NovaFleetRegistryService/Content/Runtime"))
from fleet_model import Registry, patch
