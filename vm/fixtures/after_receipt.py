"""Wrap the original migration module in the disposable test release."""
from functools import wraps
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

spec = spec_from_file_location("vm_original_migrate", Path(__file__).with_suffix(".original.py"))
original = module_from_spec(spec)
spec.loader.exec_module(original)


def __getattr__(name):
    return getattr(original, name)


@wraps(original.prepare)
def prepare(root, worker, box_id, image_id, machine_id):
    first = not (root / "migrations" / box_id / "receipt.json").exists()
    original.prepare(root, worker, box_id, image_id, machine_id)
    if first:
        raise RuntimeError("VM interruption after migration receipt")
