import { cliCommand, defineCli } from "@get-bb/plugin-sdk";

export default function setup(bb) {
  bb.cli.register(defineCli({
    name: "vm-optional",
    summary: "Read the optional VM plugin marker.",
    commands: {
      check: cliCommand({
        summary: "Return the synthetic marker.",
        run() {
          return { exitCode: 0, stdout: "optional-plugin-marker\n" };
        },
      }),
    },
  }));
}
