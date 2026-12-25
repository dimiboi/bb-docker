"""Run the committed Python zip application over SSH, reserving stdin for the release."""
import base64
from pathlib import Path
import runpy
import sys
import tempfile


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "deploy.pyz"
        app.write_bytes(base64.b64decode(sys.argv.pop(1), validate=True))
        runpy.run_path(str(app), run_name="__main__")
