import test from "node:test";
import assert from "node:assert/strict";
import { buildCliArgsFromSlash, formatSlashReply, resolveConfig, runCli } from "./logic.js";

test("resolveConfig provides safe defaults", () => {
  const cfg = resolveConfig({});
  assert.equal(cfg.enabled, true);
  assert.equal(cfg.dashboardUrl, "http://127.0.0.1:18792");
});

test("defaults avoid hardcoded private group IDs and local paths, and runCli requires paths", async () => {
  const cfg = resolveConfig({});
  assert.equal(/^oc_[0-9a-f]{10,}$/i.test(cfg.groupChatId), false);
  assert.equal(/^[A-Za-z]:\\/.test(cfg.scriptPath), false);
  assert.equal(/^[A-Za-z]:\\/.test(cfg.configPath), false);
  await assert.rejects(
    () => runCli({ pythonPath: "python", scriptPath: "", configPath: "" }, ["fleet", "status"]),
    /Missing scriptPath or configPath/,
  );
});

test("buildCliArgsFromSlash maps /print subcommands with actor identity", () => {
  const r1 = buildCliArgsFromSlash("", "ou_keeper_1");
  assert.deepEqual(r1, { mode: "fleet", cliArgs: ["fleet", "status"] });

  const r2 = buildCliArgsFromSlash('set-filament P1S PETG-HF "Bambu PETG HF"', "ou_mech_1");
  assert.equal(r2.mode, "set-filament");
  assert.deepEqual(r2.cliArgs, [
    "printer", "set-filament", "P1S", "--material", "PETG-HF", "--actor-feishu-id", "ou_mech_1", "--subtype", "Bambu PETG HF",
  ]);

  const r3 = buildCliArgsFromSlash("swap H2S 已清理", "ou_keeper_1");
  assert.equal(r3.mode, "swap");
  assert.ok(r3.cliArgs.includes("CLEAR"));
  assert.ok(r3.cliArgs.includes("ou_keeper_1"));
});

test("formatSlashReply formats fleet summary cleanly", () => {
  const out = formatSlashReply(
    "fleet",
    {
      printers: [{ printer_id: "P1S", state: "IDLE", plate_status: "CLEAR", active_material: "ABS", telemetry: { progress_pct: 0 } }],
      queued_jobs_count: 2,
      active_jobs_count: 0,
      open_work_orders_count: 1,
      low_spools_count: 0,
    },
    resolveConfig({}),
  );
  assert.ok(out.includes("P1S"));
  assert.ok(out.includes("ABS"));
});

test("buildCliArgsFromSlash rejects unknown command", () => {
  assert.throws(() => buildCliArgsFromSlash("bogus-cmd", "ou_1"));
});
