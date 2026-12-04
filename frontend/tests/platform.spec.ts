import { expect, marker, seedOffer, test, withRss } from "./fixture";

test("native API-only retains Swagger and makes absence of SPA explicit", async ({ request }) => {
  await withRss(async (origin) => {
    for (const path of ["/api/v1/health", "/docs", "/openapi.json"]) {
      expect((await request.get(origin + path)).status(), path).toBe(200);
    }
    for (const path of ["/redoc", "/ui/", "/ui"]) {
      const response = await request.get(origin + path);
      expect(response.status(), path).toBe(404);
      if (path === "/ui/") expect(await response.text()).toMatch(/UI|интерфейс/i);
    }
  }, true);
});

test("native SPA shell and Swagger run entirely on the local origin", async ({ origin, page, request }) => {
  const { offerId } = await seedOffer(request, origin);
  const usedPaths = new Set<string>();
  const externalOrigins: string[] = [];
  const pageErrors: Error[] = [];
  await page.context().route(
    (url) => ["http:", "https:"].includes(url.protocol) && url.origin !== origin,
    async (route) => {
      externalOrigins.push(new URL(route.request().url()).origin);
      await route.abort();
    },
  );
  page.on("response", (response) => {
    if (response.ok()) usedPaths.add(new URL(response.url()).pathname);
  });
  page.on("pageerror", (error) => pageErrors.push(error));
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", () => {
      document.documentElement.dataset.cspViolation = "true";
    });
  });
  const redirect = await request.get(origin + "/ui", { maxRedirects: 0 });
  expect([301, 302, 307, 308]).toContain(redirect.status());
  expect(new URL(redirect.headers().location ?? "", origin).href).toBe(origin + "/ui/");

  const shellResponse = await page.goto(origin + "/ui/");
  expect(shellResponse?.status()).toBe(200);
  const csp = (await shellResponse?.headerValue("content-security-policy")) ?? "";
  expect(csp).toMatch(/(?:^|;\s*)script-src 'self'(?:;|$)/);
  expect(csp).toMatch(/(?:^|;\s*)connect-src 'self'(?:;|$)/);
  expect(csp).toContain("frame-ancestors 'none'");
  expect(csp).toContain("base-uri 'none'");
  expect(csp).not.toContain("'unsafe-eval'");
  await expect(page.getByRole("heading", { name: "Внешние предложения" })).toBeVisible();

  const favicon = await page.locator('link[rel="icon"]').getAttribute("href");
  expect(favicon).toBeTruthy();
  const iconUrl = new URL(favicon ?? "", page.url());
  expect(iconUrl.origin).toBe(origin);
  expect((await request.get(iconUrl.href)).status()).toBe(200);
  expect([...usedPaths].some((path) => path.startsWith("/ui/") && path.endsWith(".js"))).toBe(true);
  expect([...usedPaths].some((path) => path.startsWith("/ui/") && path.endsWith(".css"))).toBe(true);
  await expect(page.locator("html")).not.toHaveAttribute("data-csp-violation", "true");

  await page.getByRole("link", { name: /f1 offer/i }).click();
  const detail = `${origin}/ui/#/offers/${offerId}`;
  await expect(page).toHaveURL(detail);
  await page.reload();
  await expect(page.getByText("F1 seller", { exact: true })).toBeVisible();
  expect(page.url()).toBe(detail);
  await expect(page.locator("html")).not.toHaveAttribute("data-csp-violation", "true");

  await page.goto(origin + "/docs");
  await expect(page.getByRole("heading", { name: "RSS", exact: false }).first()).toBeVisible();
  expect(usedPaths.has("/openapi.json")).toBe(true);
  expect([...usedPaths].some((path) => path.startsWith("/swagger-ui/") && path.endsWith(".js"))).toBe(true);
  await expect(page.locator("html")).not.toHaveAttribute("data-csp-violation", "true");
  expect((await request.get(origin + "/redoc")).status()).toBe(404);
  expect(externalOrigins).toEqual([]);
  expect(pageErrors).toEqual([]);
});

test("API restricts Host and write Origin, omits CORS access and marks data no-store", async ({ origin, request }) => {
  const url = origin + "/api/v1/external/items";
  const data = {
    source: marker,
    identity_evidence: [{ source: "F1 fixture", reference: marker }],
  };
  const hostCheck = await request.get(url, { headers: { Host: "synthetic.invalid" } });
  expect(hostCheck.status()).toBe(400);
  const originCheck = await request.post(url, {
    headers: { Origin: "http://synthetic.invalid" }, data,
  });
  expect([400, 403]).toContain(originCheck.status());
  expect(originCheck.headers()["access-control-allow-origin"]).toBeUndefined();
  const crossPort = await request.post(url, { headers: { Origin: "http://127.0.0.1:1" }, data });
  expect([400, 403]).toContain(crossPort.status());
  const preflight = await request.fetch(url, {
    method: "OPTIONS",
    headers: {
      Origin: "http://synthetic.invalid",
      "Access-Control-Request-Method": "POST",
    },
  });
  expect(preflight.headers()["access-control-allow-origin"]).toBeUndefined();

  const afterRejections = await request.get(url);
  expect(afterRejections.headers()["cache-control"]).toContain("no-store");
  expect((await afterRejections.json()).data).toEqual([]);
  const accepted = await request.post(url, { headers: { Origin: origin }, data });
  expect(accepted.status()).toBe(201);
  expect(accepted.headers()["cache-control"]).toContain("no-store");
  const cliAccepted = await request.post(url, { data });
  expect(cliAccepted.status()).toBe(201);
  const cached = await request.get(url, { headers: { Origin: "http://synthetic.invalid" } });
  expect(cached.headers()["access-control-allow-origin"]).toBeUndefined();
  expect(cached.headers()["cache-control"]).toContain("no-store");
  const rejection = await request.get(`${url}/${marker}`);
  expect(rejection.status()).toBe(404);
  expect(await rejection.text()).not.toContain(marker);
});
