"""Return only the synthetic upload deliberately moved in the disposable guest."""
from pathlib import Path
import json

if Path("/etc/bb-docker-test").read_text().strip() != "bb-docker-test-v1":
    raise SystemExit("Disposable guest required")
pending = json.loads(Path(".pending.json").read_bytes())
directory = Path("data/.bb/attachments").resolve()
upload = directory.joinpath(*pending["comparison"]["upload"]["path"]).resolve()
source = Path(".fixture-upload")
if directory not in upload.parents or upload.exists() or source.read_bytes() != b"fixture-upload":
    raise SystemExit("Unexpected fixture")
source.rename(upload)
