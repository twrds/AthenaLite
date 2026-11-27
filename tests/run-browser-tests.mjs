/** Run every tests/*.test.mjs in its own Node process. Exit 1 if any fails. */

import { spawnSync } from "node:child_process";
import { readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const files = readdirSync(here).filter((f) => f.endsWith(".test.mjs")).sort();
let failed = 0;
for (const file of files) {
  console.log(file);
  const result = spawnSync(process.execPath, [join(here, file)], { stdio: "inherit" });
  if (result.status !== 0) failed += 1;
}
console.log(failed ? `${failed} file(s) failed` : `all ${files.length} files passed`);
process.exit(failed ? 1 : 0);
