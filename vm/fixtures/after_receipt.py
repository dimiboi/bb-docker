# Appended to the deployment module in the temporary migration checkout only.
_vm_prepare = prepare


def prepare(root, worker, box_id, *args, **kwargs):
    first = not (root / "migrations" / box_id / "receipt.json").exists()
    _vm_prepare(root, worker, box_id, *args, **kwargs)
    if first:
        raise RuntimeError("VM interruption after migration receipt")
