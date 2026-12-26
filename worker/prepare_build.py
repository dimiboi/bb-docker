"""Prepare the pinned upstream worker build for HTTPS apt and Claude's Docker relay."""
import json
import pathlib
import sys

dockerfile = pathlib.Path(sys.argv[1])
template = pathlib.Path(sys.argv[2])
baseline = template / "guest/baseline.sh"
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

# Claude 2.1.341 ignores tlsTerminate.excludeDomains. Seed new homes with
# a compatible release using BB Box's normal fetch and checksum verification.
# Remove this override once the pinned BB Box seeds a Claude version that
# honors the exclusion and the disposable VM Claude Docker mTLS check passes
# with the upstream seed.
version = "2.1.353"
checksums = {
    "x86_64": "6c8bbf41f69362e84ab62bfc261cd6d191de8c8c004fe4c4a93774e4c08df399",
    "arm64": "c0a351036fc325af165946ea617f801764388bfa24adf211f778fcbcefb5b75c",
}
pins = template / "pins.json"
manifest = json.loads(pins.read_text())
claude = [tool for tool in manifest["tools"] if tool["name"] == "claude-code"]
if sorted(tool["arch"] for tool in claude) != sorted(checksums):
    raise SystemExit("BB Box Claude architectures changed; review the seed version")
for tool in claude:
    if tool["version"] != "2.1.341" or "/2.1.341/" not in tool["url"]:
        raise SystemExit("BB Box Claude version changed; review the seed version")
    tool.update(version=version, sha256=checksums[tool["arch"]],
                url=tool["url"].replace("/2.1.341/", f"/{version}/"),
                source=f"Anthropic signed manifest.json for {version}")
pins.write_text(json.dumps(manifest, indent=2) + "\n")
