import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { cp, mkdir, mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { basename, isAbsolute, join } from "node:path";
import { setTimeout as pause } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { expect, test as base, type APIRequestContext } from "@playwright/test";

export const marker = "RSS-F1-SYNTHETIC";
const repo = fileURLToPath(new URL("../../", import.meta.url));
export const python = process.env.RSS_TEST_PYTHON ?? join(repo, ".venv", "bin", "python");

async function loopbackPort() {
  const probe = createServer();
  probe.listen(0, "127.0.0.1");
  await once(probe, "listening");
  const address = probe.address();
  await new Promise<void>((resolve, reject) => {
    probe.close((error) => error ? reject(error) : resolve());
  });
  if (!address || typeof address === "string") {
    throw new Error("Could not allocate a loopback port");
  }
  return address.port;
}

export async function withRss<T>(
  scenario: (origin: string, dataDir: string) => Promise<T>,
  apiOnly = false,
) {
  const testDir = await mkdtemp(join(tmpdir(), "rss-f1-"));
  const data = join(testDir, "data");
  const checkout = apiOnly ? join(testDir, "checkout") : repo;
  try {
    if (!isAbsolute(python)) {
      throw new Error("RSS_TEST_PYTHON must be an absolute path");
    }
    await mkdir(data, { mode: 0o700 });
    if (apiOnly) {
      await cp(join(repo, "rss"), join(checkout, "rss"), {
        recursive: true,
        filter: (path) => !["ui_dist", "__pycache__"].includes(basename(path)),
      });
    }
    const migration = spawnSync(python, ["-m", "rss", "migrate", "--data-dir", data], {
      cwd: checkout, encoding: "utf8", timeout: 10_000,
    });
    if (migration.error || migration.status !== 0) {
      throw migration.error ?? new Error(`Fixture migration failed: ${migration.stderr}`);
    }

    const port = await loopbackPort();
    const origin = `http://127.0.0.1:${port}`;
    const server = spawn(python, ["-m", "rss", "serve", "--data-dir", data, "--port", String(port)], {
      cwd: checkout, stdio: ["ignore", "pipe", "pipe"],
    });
    let logs = "";
    server.stdout.setEncoding("utf8").on("data", (chunk: string) => { logs += chunk; });
    server.stderr.setEncoding("utf8").on("data", (chunk: string) => { logs += chunk; });
    const closed = once(server, "close");
    try {
      const deadline = Date.now() + 10_000;
      let ready = false;
      while (!ready && Date.now() < deadline) {
        try {
          const response = await fetch(`${origin}/api/v1/health`, { signal: AbortSignal.timeout(500) });
          ready = response.ok;
          await response.body?.cancel();
        } catch {
          await pause(50);
        }
        if (server.exitCode !== null) {
          break;
        }
      }
      if (!ready) {
        throw new Error("Native synthetic RSS did not start");
      }
      return await scenario(origin, data);
    } finally {
      server.kill("SIGTERM");
      const killTimer = setTimeout(() => server.kill("SIGKILL"), 3_000);
      try {
        await closed;
      } finally {
        clearTimeout(killTimer);
      }
      expect(logs.includes(marker), "synthetic input must not appear in server logs").toBe(false);
    }
  } finally {
    await rm(testDir, { recursive: true, force: true });
  }
}

export const test = base.extend<{ origin: string }>({
  origin: async ({}, use) => {
    await withRss(use);
  },
});
export { expect };

export function evidence(reference: string) {
  return [{ source: "F1 fixture", reference }];
}

export function known<T>(value: T) {
  return { state: "known", value } as const;
}

export const unknown = { state: "unknown" } as const;
export const exactPrice = "000011.123456789012345678900";

export function observation(offerId: string, amount = exactPrice) {
  return {
    subject: { kind: "offer", id: offerId },
    event_key: "f1-1100",
    report: {
      observed_at: known("2026-01-03T11:00:00+03:00"),
      raw_evidence: evidence(marker),
      variant_properties: {
        manufacturer: known("FICT"),
        mpn: known("M01"),
        length_mm: known("31.00"),
      },
      context: {
        retail_kind: known("retail"),
        availability: known("available"),
        scope: { location_scope: known({ kind: "exact", key: "K" }) },
      },
      price_facts: {
        currency: known("RUB"),
        ordinary: {
          amount: known(amount),
          basis: known("whole_acquisition"),
          evidence: evidence("F1 ordinary quote"),
        },
        mandatory_delivery: unknown,
      },
    },
  };
}

export async function seedOffer(request: APIRequestContext, origin: string, seller = "F1 seller") {
  const source = `${seller} source`;
  const item = await request.post(`${origin}/api/v1/external/items`, {
    data: {
      source,
      key_scope: "f1 fixture items",
      external_key: "f1 item",
      identity_evidence: evidence("F1 item identity"),
    },
  });
  expect(item.status()).toBe(201);
  const external_item_id: string = (await item.json()).data.external_item_id;
  const offer = await request.post(`${origin}/api/v1/external/offers`, {
    data: {
      external_item_id,
      seller_scope: seller,
      offer_key_scope: "f1 fixture offers",
      external_offer_key: "f1 offer",
      variant_evidence: evidence("F1 offer variant"),
    },
  });
  expect(offer.status()).toBe(201);
  const { data: { offer_id }, revision } = await offer.json();
  expect(typeof offer_id).toBe("string");
  return { offerId: offer_id as string, itemId: external_item_id, revision: revision as number, source };
}

export async function seedObservation(request: APIRequestContext, origin: string, offerId: string) {
  const response = await request.post(`${origin}/api/v1/observations`, {
    data: observation(offerId),
  });
  expect(response.status()).toBe(201);
  const { data: { event_id, report_id }, revision } = await response.json();
  return { eventId: event_id as string, reportId: report_id as string, revision: revision as number };
}
