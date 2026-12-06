import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const frontend = fileURLToPath(new URL("../", import.meta.url));
const fixture = mkdtempSync(join(tmpdir(), "rss-fsd-"));
const source = join(fixture, "src");
const cases = [
  ["Shared to Pages", "shared/api/boundary-probe.ts", "@/pages/offers", "fsd/forbidden-imports"],
  ["Pages to App", "pages/offers/boundary-probe.ts", "../../app/shell", "fsd/forbidden-imports"],
  ["Pages to sibling slice", "pages/boundary-probe/ui/boundary-probe.ts", "@/pages/offers", "fsd/forbidden-imports"],
  ["App to private Pages module", "app/boundary-probe.ts", "../pages/offers/ui/offer-detail", "fsd/no-public-api-sidestep"],
  ["Pages to private Shared/API module", "pages/offers/boundary-probe.ts", "@/shared/api/client", "fsd/no-public-api-sidestep"],
  ["App to Pages public API", "app/boundary-probe.ts", "@/pages/offers", null],
  ["Pages to Shared/API public API", "pages/offers/boundary-probe.ts", "@/shared/api", null],
  ["Relative import within slice", "pages/offers/ui/boundary-probe.ts", "../api/loaders", null],
];

function runSteiger() {
  const result = spawnSync(process.execPath, [
    join(frontend, "node_modules/steiger/dist/cli.mjs"),
    "--config", join(frontend, "steiger.config.ts"), "--reporter", "json", source,
  ], { cwd: frontend, encoding: "utf8" });
  if (result.error) throw result.error;
  assert.equal(result.signal, null);
  return { status: result.status, report: result.stdout, errors: result.stderr };
}

try {
  cpSync(join(frontend, "src"), source, { recursive: true });
  cpSync(join(frontend, "tsconfig.json"), join(fixture, "tsconfig.json"));
  const sibling = join(source, "pages/boundary-probe");
  mkdirSync(join(sibling, "ui"), { recursive: true });
  writeFileSync(join(sibling, "ui/probe.ts"), "export const probe = true;\n");
  writeFileSync(join(sibling, "index.ts"), 'export { probe } from "./ui/probe";\n');
  const clean = runSteiger();
  assert.equal(clean.status, 0, clean.report + clean.errors);
  for (const [label, name, dependency, rule] of cases) {
    const file = join(source, name);
    mkdirSync(dirname(file), { recursive: true });
    writeFileSync(file, `import "${dependency}";\n`, { flag: "wx" });
    try {
      const result = runSteiger();
      assert.equal(result.status, rule ? 1 : 0, label + "\n" + result.report + result.errors);
      if (rule) {
        const diagnostics = JSON.parse(result.report);
        assert.deepEqual(diagnostics.map(({ ruleName, location }) => [ruleName, location.path]),
          [[rule, file]], result.report);
      }
      console.log(`${label}: OK`);
    } finally {
      rmSync(file);
    }
  }
} finally {
  rmSync(fixture, { recursive: true, force: true });
}
