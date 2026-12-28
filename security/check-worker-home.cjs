const fs = require("node:fs");
const path = require("node:path").posix;

const home = "/home/box";
const box = process.argv[2];
const volumeName = `bbbox-${box}-home`;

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
      mount.Name !== volumeName || mount.RW !== true) return false;

  // Inspect the structured options as the mount summary omits volume subpaths.
  const configured = (layout.configured ?? []).filter(mount => overlapsHome(mount.Target));
  if (configured.length === 0) return !layout.inherited?.length;
  if (configured.length !== 1) return false;
  const [spec] = configured;
  const subpath = spec.VolumeOptions?.Subpath ?? "";
  return mountPath(spec.Target) === home && spec.Type === "volume" &&
    spec.Source === volumeName && !spec.ReadOnly &&
    subpath.split("/").every(part => part === "" || part === ".");
}

function ownsHome(layout, volume) {
  const install = layout.labels?.["bbbox.install"];
  return layout.labels?.["bbbox.box"] === box && typeof install === "string" && install !== "" &&
    volume.name === volumeName && volume.labels?.["bbbox.box"] === box &&
    volume.labels?.["bbbox.install"] === install && volume.labels?.["bbbox.home"] === "true";
}

const refusal = "Cannot verify the BB Box home mount and ownership, skipping box recovery";
try {
  const [layout, volume] = JSON.parse(fs.readFileSync(0, "utf8"));
  if (volume.type === "tmpfs") {
    console.error("BB Box home uses tmpfs. Preserve its files separately before recovery.");
    process.exitCode = 1;
  } else if (!hasHomeRoot(layout) || !ownsHome(layout, volume)) {
    console.error(refusal);
    process.exitCode = 1;
  }
} catch {
  console.error(refusal);
  process.exitCode = 1;
}
