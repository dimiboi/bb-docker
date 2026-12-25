"""Configure the reduced VM worker, including the legacy home fixture."""
import json
import sys

cfg = json.load(sys.stdin)
fields = cfg["backends"][0]["fields"]
fields["linux-image"] = "bb-test/worker:1"
fields["home-volume"] = sys.argv[1] == "true"
# Leave room for the worker if the example reserve exceeds the guest capacity.
with open("/proc/meminfo") as info:
    memory_mib = int(info.readline().split()[1]) // 1024
preset_memory = cfg["kinds"]["linux"]["presets"]["small"]["memoryMiB"]
if memory_mib < fields["reserve-memory-mib"] + preset_memory:
    fields["reserve-memory-mib"] = min(1024, max(0, memory_mib - preset_memory))
json.dump(cfg, sys.stdout)
