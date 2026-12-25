"""Use HTTPS for apt in both stages of the pinned upstream worker build."""
import pathlib
import sys

dockerfile = pathlib.Path(sys.argv[1])
baseline = pathlib.Path(sys.argv[2])
text = dockerfile.read_text()
inject = pathlib.Path(__file__).with_name("apt-https.Dockerfile").read_text()
for stage in ("fetch", "linux"):
    anchor = f"FROM ${{UBUNTU}} AS {stage}\n"
    if text.count(anchor) != 1:
        raise SystemExit("Pinned upstream Dockerfile stages changed; update worker/build.sh")
    text = text.replace(anchor, anchor + inject)
dockerfile.write_text(text)

baseline_text = baseline.read_text()
fallback_old = "URIs: http://gb.archive.ubuntu.com/ubuntu"
if baseline_text.count(fallback_old) != 1:
    raise SystemExit("Pinned upstream guest/baseline.sh fallback changed; update worker/build.sh")
baseline.write_text(baseline_text.replace(fallback_old, "URIs: https://gb.archive.ubuntu.com/ubuntu"))
