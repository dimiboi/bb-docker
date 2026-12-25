# Appended to the deployment module in the temporary migration checkout only.
_vm_converge = converge


def converge(src, tag, image_id, worker, box_id, machine_id, **kwargs):
    current = _vm_converge(src, tag, image_id, worker, box_id, machine_id, **kwargs)
    if kwargs.get("migrating") and current[0] != worker:
        raise RuntimeError("VM interruption after migration replacement")
    return current
