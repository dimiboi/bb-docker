// Read the served bundle with the controller's own local CLI authentication.
const { createHash } = require("node:crypto");
const { readFileSync } = require("node:fs");

async function main() {
  const path = process.argv[2];
  if (!/^\/api\/v1\/plugin-app-assets\/[0-9a-f]{16}\/app\.js$/.test(path)) {
    throw new Error("Unexpected frontend asset path");
  }
  const token = readFileSync("/home/node/.bb/local-access-token", "utf8").trim();
  const response = await fetch(`http://127.0.0.1:38886${path}`, {
    headers: { authorization: `Bearer bbl_${token}` },
    redirect: "error",
  });
  if (!response.ok || !response.headers.get("content-type")?.includes("javascript")) {
    throw new Error("Frontend asset request failed");
  }
  process.stdout.write(createHash("sha256").update(Buffer.from(await response.arrayBuffer())).digest("hex"));
}

main().catch(() => {
  process.stderr.write("Could not verify the authenticated BB Box frontend asset\n");
  process.exitCode = 1;
});
