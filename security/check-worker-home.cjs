const fs = require("node:fs");
const path = require("node:path").posix;

const home = "/home/box";
const volume = process.argv[2];

function mountPath(destination) {
  if (typeof destination !== "string" || !destination.startsWith("/")) {
    throw new Error("Invalid Docker mount destination");
  }
  return path.normalize(destination).replace(/\/$/, "") || "/";
}

function overlapsHome(destination) {
  const target = mountPath(destination);
  return target === home || target === "/" ||
    home.startsWith(target + "/") || target.startsWith(home + "/");
}

function hasHomeRoot(layout) {
  if (Object.keys(layout.tmpfs ?? {}).some(overlapsHome)) return false;
  const mounts = layout.mounts.filter(mount => overlapsHome(mount.Destination));
  if (mounts.length !== 1) return false;
  const [mount] = mounts;
  if (mountPath(mount.Destination) !== home || mount.Type !== "volume" ||
      mount.Name !== volume || mount.RW !== true) return false;

  // Inspect the structured options as the mount summary omits volume subpaths.
  const configured = (layout.configured ?? []).filter(mount => overlapsHome(mount.Target));
  if (configured.length === 0) return !layout.inherited?.length;
  if (configured.length !== 1) return false;
  const [spec] = configured;
  const subpath = spec.VolumeOptions?.Subpath ?? "";
  return mountPath(spec.Target) === home && spec.Type === "volume" &&
    spec.Source === volume && !spec.ReadOnly &&
    subpath.split("/").every(part => part === "" || part === ".");
}

try {
  if (!hasHomeRoot(JSON.parse(fs.readFileSync(0, "utf8")))) process.exitCode = 1;
} catch {
  process.exitCode = 1;
}
