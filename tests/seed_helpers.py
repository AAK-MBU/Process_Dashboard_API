"""Indlæsning af demo-seedet i test."""

import importlib.util
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "seed_v2_demo", Path(__file__).resolve().parent.parent / "scripts" / "seed_v2_demo.py"
)
seed_v2_demo = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(seed_v2_demo)
