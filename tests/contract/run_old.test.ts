/*
 * Contract baseline from the ORIGINAL in-process Node backend (frozen-toggle storefront zip).
 * Copy into that project's src/server/ and run:  CONTRACT_OUT=/tmp/contract/old.json npx vitest run src/server/run_old.test.ts
 */
import { readFileSync, writeFileSync } from "node:fs";
import { it } from "vitest";
import { handleApi } from "./handler";
import { overrideSiteSettings } from "./settings";

type Step = { jar: string; method: string; path: string; body: unknown; frozen: boolean };

it("records responses", async () => {
  const steps: Step[] = JSON.parse(readFileSync(process.env.CONTRACT_SCENARIOS!, "utf8"));
  const jars: Record<string, Record<string, string>> = {};
  const out = [];
  for (const s of steps) {
    overrideSiteSettings({ frozenRangeEnabled: s.frozen });
    const jar = (jars[s.jar] ??= {});
    const [pathname, search = ""] = s.path.split("?");
    const r = await handleApi({ method: s.method, path: pathname, query: new URLSearchParams(search), body: s.body ?? undefined, cookies: { ...jar } });
    for (const c of r.cookies) {
      if (c.maxAge > 0) jar[c.name] = c.value;
      else delete jar[c.name];
    }
    out.push({ status: r.status, data: r.data, cookies: r.cookies.map((c) => ({ name: c.name, set: c.maxAge > 0, maxAge: c.maxAge })) });
  }
  writeFileSync(process.env.CONTRACT_OUT!, JSON.stringify(out));
}, 120_000);
