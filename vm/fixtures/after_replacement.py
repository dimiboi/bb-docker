"""Wrap the original BB Box module in the disposable test release."""
from functools import wraps
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

spec = spec_from_file_location("vm_original_box", Path(__file__).with_suffix(".original.py"))
original = module_from_spec(spec)
spec.loader.exec_module(original)


def __getattr__(name):
    return getattr(original, name)


@wraps(original.converge)
def converge(src, tag, image_id, worker, box_id, machine_id, **kwargs):
    current = original.converge(src, tag, image_id, worker, box_id, machine_id, **kwargs)
    if kwargs.get("migrating") and current[0] != worker:
        raise RuntimeError("VM interruption after migration replacement")
    return current
