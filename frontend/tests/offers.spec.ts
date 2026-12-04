import type { Locator, Page, Response } from "@playwright/test";
import { exactPrice, expect, known, marker, seedObservation, seedOffer, test, unknown } from "./fixture";

const button = (page: Page | Locator, name: string) =>
  page.getByRole("button", { name, exact: true })
    .or(page.getByRole("button", { name: `loading ${name}`, exact: true }));
const text = (page: Page | Locator, name: string) =>
  page.getByRole("textbox", { name, exact: true })
    .or(page.getByRole("textbox", { name: `* ${name}`, exact: true }));

async function choose(page: Page, name: string, value: string) {
  const control = page.getByRole("combobox", { name, exact: true });
  await control.click();
  await expect(control).toHaveAttribute("aria-expanded", "true");
  const listId = await control.getAttribute("aria-controls");
  expect(listId).toBeTruthy();
  await page.locator(`[id="${listId}"]`).getByRole("option", { name: value, exact: true }).click();
  await expect(control).toHaveAttribute("aria-expanded", "false");
}

async function evidence(form: Page | Locator, reference: string) {
  await text(form, "Источник свидетельства").fill("Синтетика F1");
  await text(form, "Ссылка или описание свидетельства").fill(reference);
}

function post(page: Page, operation: string) {
  return page.waitForResponse((response) =>
    new URL(response.url()).pathname === `/api/v1${operation}` && response.request().method() === "POST");
}

function apiPath(operation: string) {
  return (url: URL) => url.pathname === `/api/v1${operation}`;
}

function gate() {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => { resolve = done; });
  return { promise, resolve };
}

async function knownText(page: Page, label: string, value: string) {
  await choose(page, `${label}: состояние`, "Известно");
  await text(page, label).fill(value);
}

async function fillObservation(page: Page, eventKey: string) {
  await text(page, "Ключ события").fill(eventKey);
  await knownText(page, "Время наблюдения", "2026-01-03T11:00:00+03:00");
  await knownText(page, "Номер модели", "M01");
  await choose(page, "Доступность: состояние", "Известно");
  await choose(page, "Доступность", "В наличии");
  await knownText(page, "Регион", "K");
  await knownText(page, "Валюта", "RUB");
  await knownText(page, "Обычная цена", exactPrice);
  await evidence(page.locator("form"), marker);
}

async function submitObservation(page: Page): Promise<Response> {
  const submitted = post(page, "/observations");
  await button(page, "Сохранить наблюдение").click();
  return submitted;
}

async function openOffer(page: Page, origin: string, offerId: string) {
  await page.goto(`${origin}/ui/#/offers/${offerId}`);
  await expect(button(page, "Добавить наблюдение")).toBeVisible();
}

async function continueDraft(page: Page) {
  await button(page, "Продолжить редактирование").click();
}

test("list has distinct loading, empty and recoverable error states and keyboard shell navigation", async ({ origin, page }) => {
  const hold = gate();
  let failure = false;
  await page.route(apiPath("/external/offers"), async (route) => {
    await hold.promise;
    if (failure) {
      await route.fulfill({ status: 503, json: { error: { code: "database_busy", message: "Synthetic", details: {} } } });
    } else {
      await route.continue();
    }
  });
  const response = page.goto(origin + "/ui/#/offers", { waitUntil: "domcontentloaded" });
  try {
    await response;
    await expect(page.getByLabel("Загрузка предложений")).toBeVisible();
  } finally {
    hold.resolve();
  }
  await expect(page.getByRole("heading", { name: "Внешние предложения" })).toBeVisible();
  await expect(page.getByRole("table").getByText("Предложений пока нет")).toBeVisible();

  const collapse = button(page, "Свернуть меню");
  await collapse.focus();
  await expect(collapse).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("navigation", { name: "Рабочие области" })).toBeHidden();
  await button(page, "Развернуть меню").press("Enter");
  await expect(page.getByRole("navigation", { name: "Рабочие области" })).toBeVisible();

  failure = true;
  await button(page, "Обновить").click();
  await expect(page.getByText("Не удалось обновить данные", { exact: true })).toBeVisible();
  failure = false;
  await button(page, "Обновить").click();
  await expect(page.getByRole("table").getByText("Предложений пока нет")).toBeVisible();
});

test("operator registers an offer and nested fact before master, repeats it and records a conflict", async ({ origin, page, request }) => {
  const leakChecks: string[] = [];
  page.on("console", (message) => { if (message.text().includes(marker)) leakChecks.push("console"); });
  page.on("request", (network) => { if (network.url().includes(marker)) leakChecks.push("URL"); });

  await page.goto(origin + "/ui/");
  await button(page, "Добавить предложение").click();
  await button(page, "Новая внешняя позиция").click();
  await text(page, "Источник").fill("F1 источник");
  await text(page, "Область ключа позиции").fill("F1 позиции");
  await text(page, "Ключ позиции").fill("публичная синтетическая позиция");
  await evidence(page, "Искусственное описание позиции F1");

  const itemReply = post(page, "/external/items");
  await button(page, "Сохранить позицию").click();
  expect((await itemReply).status()).toBe(201);
  await button(page, "К предложению").click();

  await text(page, "Продавец").fill("F1 продавец");
  await text(page, "Область ключа предложения").fill("F1 предложения");
  await text(page, "Ключ предложения").fill("публичное синтетическое предложение");
  await evidence(page, "Искусственное описание предложения F1");
  const offerReply = post(page, "/external/offers");
  await button(page, "Сохранить предложение").click();
  const offer = await offerReply;
  expect(offer.status()).toBe(201);
  const { data: { offer_id } } = await offer.json();
  await page.getByRole("link", { name: "Открыть предложение", exact: true }).click();
  await expect(page).toHaveURL(`${origin}/ui/#/offers/${offer_id}`);

  await button(page, "Добавить наблюдение").click();
  await fillObservation(page, "синтетическое событие F1");
  await knownText(page, "Условная цена", "00009.9900");
  await choose(page, "Условная цена пропорциональна количеству форм: состояние", "Известно");
  await choose(page, "Условная цена пропорциональна количеству форм", "Нет");
  await choose(page, "Условие скидки: состояние", "Известно");
  await choose(page, "Условие скидки: тип", "Карта");
  await text(page, "Условие скидки").fill("f1-card");
  const original = await submitObservation(page);
  expect(original.status()).toBe(201);
  expect(original.request().postDataJSON().report).toMatchObject({
    observed_at: known("2026-01-03T11:00:00+03:00"),
    variant_properties: { mpn: known("M01") },
    context: {
      availability: known("available"),
      scope: { location_scope: known({ kind: "exact", key: "K" }) },
    },
    price_facts: {
      ordinary: { amount: known(exactPrice) },
      conditional: { amount: known("00009.9900"), linear_for_n: known(false) },
      discount_condition: known({ kind: "card", key: "f1-card" }),
    },
  });
  const first = await original.json();
  await expect(page.getByText("Запись сохранена", { exact: true })).toBeVisible();

  await continueDraft(page);
  const repeated = await submitObservation(page);
  expect(repeated.status()).toBe(200);
  expect(await repeated.json()).toEqual({ revision: first.revision, data: { ...first.data, outcome: "repeated" } });
  await expect(page.getByText("Повтор: сохранённое сообщение уже есть", { exact: true })).toBeVisible();

  await continueDraft(page);
  await text(page, "Обычная цена").fill("12.000");
  const conflicted = await submitObservation(page);
  expect(conflicted.status()).toBe(200);
  expect(await conflicted.json()).toMatchObject({
    revision: first.revision + 1,
    data: { outcome: "conflict", event_id: first.data.event_id, issues: ["event_conflict"] },
  });
  await expect(page.getByText("Сообщение сохранено с конфликтом", { exact: true })).toBeVisible();
  const event = await request.get(origin + "/api/v1/observations", { params: { event_id: first.data.event_id } });
  const reports = (await event.json()).data[0].reports;
  expect(reports).toHaveLength(2);
  expect(reports.find((report: { report_id: string }) => report.report_id === first.data.report_id).report.price_facts)
    .toMatchObject({ ordinary: { amount: known(exactPrice) }, mandatory_delivery: unknown });
  expect((await (await request.get(origin + "/api/v1/catalog")).json()).data).toEqual({ products: [], trade_items: [] });
  expect((await (await request.get(origin + "/api/v1/assortment")).json()).data).toEqual([]);
  expect(await page.evaluate(() => ({
    keys: [...Object.keys(localStorage), ...Object.keys(sessionStorage)],
    cookies: document.cookie,
  }))).toEqual({ keys: [], cookies: "" });
  expect(leakChecks).toEqual([]);
});

test("dirty draft survives revalidation and read failure and navigation requires an explicit discard", async ({ origin, page, request }) => {
  const { offerId } = await seedOffer(request, origin);
  await openOffer(page, origin, offerId);
  await button(page, "Добавить наблюдение").click();
  await text(page, "Ключ события").fill(marker);
  await seedObservation(request, origin, offerId);

  let failRead = false;
  await page.route(apiPath("/observations"), async (route) => {
    if (route.request().method() === "GET" && failRead) {
      await route.fulfill({ status: 503, json: { error: { code: "database_busy", message: "Synthetic", details: {} } } });
    } else {
      await route.continue();
    }
  });
  await button(page, "Обновить").click();
  await expect(page.getByText("f1-1100", { exact: true })).toBeVisible();
  await expect(text(page, "Ключ события")).toHaveValue(marker);
  failRead = true;
  await button(page, "Обновить").click();
  await expect(page.getByText("Не удалось обновить данные", { exact: true })).toBeVisible();
  await expect(text(page, "Ключ события")).toHaveValue(marker);

  await page.getByRole("link", { name: "Предложения", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Завершить редактирование?");
  await button(dialog, "Остаться").click();
  await expect(text(page, "Ключ события")).toHaveValue(marker);
  await page.getByRole("link", { name: "Предложения", exact: true }).click();
  await button(dialog, "Отказаться от черновика").click();
  await expect(page).toHaveURL(origin + "/ui/#/offers");
});

test("guarded correction rejects stale grounds through a failed re-read and reports successful write separately from refresh", async ({ origin, page, request }) => {
  const { offerId } = await seedOffer(request, origin);
  const original = await seedObservation(request, origin, offerId);
  await openOffer(page, origin, offerId);
  await button(page, "Исправить цену").click();
  await text(page, "Обычная цена").fill("13.000");
  await text(page, "Причина исправления").fill("Проверили синтетическую исходную котировку");
  await evidence(page.locator("form"), marker);
  await page.getByRole("checkbox", { name: "Основания просмотрены", exact: true }).check();

  const outside = await seedOffer(request, origin, "F1 concurrent seller");
  let failRead = true;
  await page.route(apiPath("/observations"), async (route) => {
    if (route.request().method() === "GET" && failRead) {
      await route.fulfill({ status: 503, json: { error: { code: "database_busy", message: "Synthetic", details: {} } } });
    } else {
      await route.continue();
    }
  });
  const save = button(page, "Сохранить исправление");
  const stale = post(page, "/corrections/observations");
  await save.click();
  const rejected = await stale;
  expect(rejected.status()).toBe(409);
  expect(rejected.request().postDataJSON().expected_revision).toBe(original.revision);
  expect((await rejected.json()).error).toMatchObject({
    code: "stale_revision", details: { current_revision: outside.revision },
  });
  await expect(page.getByText("Данные изменились", { exact: true })).toBeVisible();
  await expect(page.getByText("Не удалось обновить данные", { exact: true })).toBeVisible();
  await expect(save).toBeDisabled();
  await expect(text(page, "Обычная цена")).toHaveValue("13.000");

  failRead = false;
  await button(page, "Обновить").click();
  await expect(page.getByText("Не удалось обновить данные", { exact: true })).toBeHidden();
  await expect(save).toBeDisabled();
  await button(page, "Показать актуальные основания").click();
  const review = page.getByRole("checkbox", { name: "Основания просмотрены", exact: true });
  await expect(review).not.toBeChecked();
  await review.check();

  failRead = true;
  const accepted = post(page, "/corrections/observations");
  await save.click();
  const reply = await accepted;
  expect(reply.status()).toBe(201);
  expect(reply.request().postDataJSON().expected_revision).toBe(outside.revision);
  await expect(page.getByText("Запись сохранена", { exact: true })).toBeVisible();
  await expect(page.getByText("Не удалось обновить данные", { exact: true })).toBeVisible();
  await expect(save).toBeDisabled();
  const stored = await request.get(origin + "/api/v1/observations", { params: { event_id: original.eventId } });
  const reports = (await stored.json()).data[0].reports;
  expect(reports).toHaveLength(2);
  expect(reports).toContainEqual(expect.objectContaining({
    report: expect.objectContaining({ price_facts: expect.objectContaining({
      ordinary: expect.objectContaining({ amount: known("13.000") }),
    }) }),
  }));
});

for (const outcome of ["lost response", "500", "503"] as const) {
  test(`commit followed by ${outcome}: unknown outcome, no auto-repeat and addressed reconciliation`, async ({ origin, page, request }) => {
    const { offerId } = await seedOffer(request, origin);
    const hold = gate();
    let writes = 0;
    let checked = false;
    let failReconciliation = false;
    await page.route(apiPath("/observations"), async (route) => {
      if (route.request().method() === "GET") {
        const query = new URL(route.request().url()).searchParams;
        checked ||= query.get("subject_id") === offerId;
        if (failReconciliation) {
          await route.fulfill({
            status: 503,
            json: { error: { code: "database_busy", message: "Synthetic", details: {} } },
          });
        } else {
          await route.continue();
        }
        return;
      }
      writes += 1;
      await hold.promise;
      const committed = await route.fetch();
      expect(committed.status()).toBe(201);
      if (outcome === "lost response") {
        await route.abort("connectionreset");
      } else {
        await route.fulfill({
          status: Number(outcome), json: { error: {
            code: outcome === "500" ? "internal_error" : "database_busy", message: "Synthetic", details: {},
          } },
        });
      }
    });
    await openOffer(page, origin, offerId);
    await button(page, "Добавить наблюдение").click();
    await text(page, "Ключ события").fill("f1 synth uncertain");
    await evidence(page.locator("form"), marker);
    checked = false;
    try {
      await button(page, "Сохранить наблюдение").click();
      await expect(page.getByText("Команда выполняется", { exact: true })).toBeVisible();
      await expect(button(page, "Сохранить наблюдение")).toBeDisabled();
      await page.getByRole("link", { name: "Предложения", exact: true }).click();
      const dialog = page.getByRole("dialog");
      await expect(dialog).toContainText("Команда выполняется");
      await expect(dialog.getByRole("button", { name: "Отказаться от черновика" })).toHaveCount(0);
      await button(dialog, "Остаться").click();
      await expect(dialog).toBeHidden();
    } finally {
      hold.resolve();
    }
    await expect(page.getByRole("alert").getByText("Исход записи неизвестен", { exact: true })).toBeVisible();
    await expect(page.getByText("Запись сохранена", { exact: true })).toHaveCount(0);
    await expect(page.getByText("Запись отклонена", { exact: true })).toHaveCount(0);
    await expect(text(page, "Ключ события")).toHaveValue("f1 synth uncertain");
    expect(writes).toBe(1);

    if (outcome === "lost response") {
      failReconciliation = true;
      await button(page, "Проверить состояние записи").click();
      await expect(page.getByText("Чтение не подтвердило запись. Команда могла ещё не завершиться.")).toBeVisible();
      await expect(page.getByRole("alert").getByText("Исход записи неизвестен", { exact: true })).toBeVisible();
      expect(writes).toBe(1);
      failReconciliation = false;
    }
    await button(page, "Проверить состояние записи").click();
    await expect(page.getByText("Проверка обнаружила соответствующую запись", { exact: true })).toBeVisible();
    expect(checked).toBe(true);
    expect(writes).toBe(1);
    const result = await request.get(origin + "/api/v1/observations", {
      params: { subject_kind: "offer", subject_id: offerId },
    });
    const saved = (await result.json()).data;
    expect(saved).toHaveLength(1);
    expect(saved[0].reports).toHaveLength(1);
  });
}

test("subject error and structural rejection leave draft editable and are distinct from stale or uncertain", async ({ origin, page, request }) => {
  const { offerId } = await seedOffer(request, origin);
  const another = await seedOffer(request, origin, "F1 separate subject");
  const { eventId } = await seedObservation(request, origin, another.offerId);
  let rejection = 409;
  let writes = 0;
  await page.route(apiPath("/observations"), async (route) => {
    if (route.request().method() !== "POST") {
      await route.continue();
      return;
    }
    const original = route.request().postDataJSON();
    writes += 1;
    const postData = rejection === 409
      ? { ...original, event_key: null, event_id: eventId }
      : { unrecognized: marker };
    const response = await route.fetch({ postData });
    expect(response.status()).toBe(rejection);
    await route.fulfill({ response });
  });

  await openOffer(page, origin, offerId);
  await button(page, "Добавить наблюдение").click();
  await fillObservation(page, "синтетический черновик F1");
  expect((await submitObservation(page)).status()).toBe(409);
  await expect(page.getByText("Запись отклонена", { exact: true })).toBeVisible();
  await expect(page.getByText("event_subject_mismatch", { exact: true })).toBeVisible();
  await expect(page.getByText("Данные изменились", { exact: true })).toHaveCount(0);
  await expect(text(page, "Ключ события")).toHaveValue("синтетический черновик F1");

  rejection = 422;
  await continueDraft(page);
  expect((await submitObservation(page)).status()).toBe(422);
  await expect(page.getByText("Запись отклонена", { exact: true })).toBeVisible();
  await expect(page.getByText("invalid_request", { exact: true })).toBeVisible();
  await expect(page.getByRole("alert").getByText("Исход записи неизвестен", { exact: true })).toHaveCount(0);
  await expect(text(page, "Ключ события")).toHaveValue("синтетический черновик F1");
  expect(writes).toBe(2);

  const result = await request.get(origin + "/api/v1/observations", {
    params: { subject_kind: "offer", subject_id: offerId },
  });
  expect((await result.json()).data).toEqual([]);
});

test("leaving an uncertain editor requires a fresh read before another write", async ({ origin, page, request }) => {
  const { offerId } = await seedOffer(request, origin);
  let failRead = false;
  let writes = 0;
  let failedReads = 0;
  await page.route(apiPath("/observations"), async (route) => {
    if (route.request().method() === "POST") {
      writes += 1;
      const committed = await route.fetch();
      expect(committed.status()).toBe(201);
      await route.abort("connectionreset");
    } else if (failRead) {
      failedReads += 1;
      await route.fulfill({
        status: 503,
        json: { error: { code: "database_busy", message: "Synthetic", details: {} } },
      });
    } else {
      await route.continue();
    }
  });

  await openOffer(page, origin, offerId);
  const add = button(page, "Добавить наблюдение");
  await add.click();
  await text(page, "Ключ события").fill("f1 abandoned uncertain write");
  await evidence(page.locator("form"), marker);
  await button(page, "Сохранить наблюдение").click();
  await expect(page.getByRole("alert").getByText("Исход записи неизвестен", { exact: true })).toBeVisible();

  failRead = true;
  await button(page, "Закрыть форму").click();
  const dialog = page.getByRole("dialog");
  await button(dialog, "Выйти с неизвестным результатом").click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("Не удалось обновить данные", { exact: true })).toBeVisible();
  expect(failedReads).toBeGreaterThan(0);
  await expect(add).toBeDisabled();
  await expect(button(page, "Исправить цену")).toHaveCount(0);

  failRead = false;
  await button(page, "Обновить").click();
  await expect(page.getByText("f1 abandoned uncertain write", { exact: true })).toBeVisible();
  await expect(add).toBeEnabled();
  expect(writes).toBe(1);
});
