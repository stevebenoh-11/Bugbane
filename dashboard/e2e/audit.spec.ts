// Full UI audit: every page on desktop and mobile, console/page errors, failed requests,
// broken text, overflow and the read-only interactions. Writes e2e/.results/audit.json for
// scripts/ui_audit_report.py. Changes nothing on the stack except one Ask Sentinel question.
//   python scripts/run_e2e.py e2e/audit.spec.ts
import { mkdirSync, writeFileSync } from "node:fs";
import { type Page, expect, test } from "@playwright/test";

const USER = process.env.SENTINEL_E2E_USER;
const PASSWORD = process.env.SENTINEL_E2E_PASSWORD;

type Finding = {
  severity: "error" | "warning" | "info";
  area: string;
  check: string;
  detail: string;
};
const findings: Finding[] = [];
const passed: string[] = [];
const add = (
  severity: Finding["severity"],
  area: string,
  check: string,
  detail: string,
) => findings.push({ severity, area, check, detail: detail.slice(0, 600) });

const ROUTES = [
  "/",
  "/incidents",
  "/approvals",
  "/chaos",
  "/security",
  "/kb",
  "/eval",
  "/audit",
  "/no-such-page",
];
const BAD_TEXT =
  /\bundefined\b|\bNaN\b|\[object Object\]|Invalid Date|\bnull\b(?= ?[A-Za-z%$])/;

function watch(page: Page, area: () => string) {
  page.on("console", (m) => {
    // The wrong-password probe provokes a 401 on purpose; the browser logs it as a console error.
    const expected401 =
      area() === "login (wrong password)" && m.text().includes("401");
    if (m.type() === "error" && !expected401)
      add("error", area(), "console error", m.text());
    else if (m.type() === "warning")
      add("warning", area(), "console warning", m.text());
  });
  page.on("pageerror", (e) =>
    add("error", area(), "uncaught exception", `${e.name}: ${e.message}`),
  );
  page.on("requestfailed", (r) => {
    const why = r.failure()?.errorText ?? "";
    if (!/ERR_ABORTED|NS_BINDING_ABORTED/.test(why))
      add("error", area(), "request failed", `${r.method()} ${r.url()} ${why}`);
  });
  page.on("response", (r) => {
    if (r.status() >= 400 && !r.url().includes("/api/auth/login"))
      add(
        r.status() >= 500 ? "error" : "warning",
        area(),
        `HTTP ${r.status()}`,
        `${r.request().method()} ${r.url()}`,
      );
  });
}

async function login(page: Page) {
  await page.goto("/login");
  const form = page.getByRole("form", { name: "Sign in" });
  await form.getByLabel("Username").fill(USER!);
  await form.getByLabel("Password").fill(PASSWORD!);
  await form.getByRole("button", { name: "Sign in" }).click();
  await expect(form).toBeHidden();
}

async function settle(page: Page) {
  await page.waitForLoadState("domcontentloaded");
  await page.waitForTimeout(2500);
}

async function inspect(page: Page, area: string) {
  const text = await page.locator("body").innerText();
  const lines = text.split("\n").filter((l) => BAD_TEXT.test(l));
  if (lines.length)
    add(
      "error",
      area,
      "broken text rendered",
      [...new Set(lines)].slice(0, 5).join(" | "),
    );
  if (/something went wrong|error boundary|failed to load/i.test(text))
    add(
      "error",
      area,
      "error message shown",
      text.match(/.{0,80}(something went wrong|failed to load).{0,80}/i)?.[0] ??
        "",
    );
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  if (overflow > 4)
    add(
      "warning",
      area,
      "horizontal overflow",
      `page is ${overflow}px wider than the viewport`,
    );
  const broken = await page.evaluate(() =>
    [...document.images]
      .filter((i) => i.complete && i.naturalWidth === 0)
      .map((i) => i.src),
  );
  if (broken.length) add("error", area, "broken image", broken.join(", "));
  const unnamed = await page.evaluate(
    () =>
      [
        ...document.querySelectorAll(
          "button, a[href], input, select, textarea",
        ),
      ].filter((el) => {
        const e = el as HTMLElement;
        if (e.offsetParent === null) return false;
        const name =
          e.getAttribute("aria-label") ||
          e.getAttribute("title") ||
          e.innerText?.trim() ||
          (e.id &&
            document.querySelector(`label[for="${e.id}"]`)?.textContent) ||
          e.closest("label")?.textContent ||
          (e as HTMLInputElement).placeholder;
        return !name;
      }).length,
  );
  if (unnamed)
    add(
      "warning",
      area,
      "accessibility",
      `${unnamed} visible control(s) without an accessible name`,
    );
  if (!text.trim()) add("error", area, "blank page", "body has no text");
}

test.describe.configure({ mode: "serial" });

test.afterAll(() => {
  mkdirSync("e2e/.results", { recursive: true });
  writeFileSync(
    "e2e/.results/audit.json",
    JSON.stringify(
      { finished: new Date().toISOString(), passed, findings },
      null,
      2,
    ),
  );
});

test("login: rejects a wrong password, redirects when signed out", async ({
  page,
}) => {
  test.skip(!USER || !PASSWORD, "credentials missing");
  let area = "login";
  watch(page, () => area);
  await page.goto("/incidents");
  await expect(page).toHaveURL(/\/login/);
  passed.push("signed-out visit to /incidents redirects to /login");
  const form = page.getByRole("form", { name: "Sign in" });
  await form.getByLabel("Username").fill(USER!);
  area = "login (wrong password)";
  await form.getByLabel("Password").fill("definitely-wrong-password");
  await form.getByRole("button", { name: "Sign in" }).click();
  await page.waitForTimeout(1500);
  if (await form.isVisible())
    passed.push("wrong password is rejected (form stays)");
  else add("error", area, "auth", "a wrong password was accepted");
  const msg = await page
    .locator("[role=alert], .error, .form-error")
    .first()
    .textContent()
    .catch(() => null);
  if (msg)
    passed.push(`wrong password shows a message: "${msg.trim().slice(0, 80)}"`);
  else
    add(
      "warning",
      area,
      "login feedback",
      "no visible error message after a wrong password",
    );
  area = "login (valid)";
  await login(page);
  passed.push("valid login succeeds");
});

for (const [label, viewport] of [
  ["desktop", { width: 1440, height: 900 }],
  ["mobile", { width: 390, height: 844 }],
] as const) {
  test(`every page renders cleanly (${label})`, async ({ page }) => {
    test.skip(!USER || !PASSWORD, "credentials missing");
    test.setTimeout(180_000);
    await page.setViewportSize(viewport);
    let area = `${label} login`;
    watch(page, () => area);
    await login(page);
    for (const route of ROUTES) {
      area = `${label} ${route}`;
      await page.goto(route);
      await settle(page);
      await inspect(page, area);
      if (route === "/no-such-page") {
        const t = await page.locator("body").innerText();
        if (/not found|404/i.test(t))
          passed.push(`${label}: unknown route shows a not-found page`);
        else
          add(
            "warning",
            area,
            "routing",
            "unknown route shows no not-found message",
          );
      } else passed.push(`${label}: ${route} loaded`);
      if (label === "desktop")
        await page.screenshot({
          path: `e2e/.results/audit${route === "/" ? "-overview" : route.replace(/\//g, "-")}.png`,
          fullPage: true,
        });
    }
  });
}

test("incident pages, Ask Sentinel and navigation", async ({ page }) => {
  test.skip(!USER || !PASSWORD, "credentials missing");
  test.setTimeout(240_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  let area = "incidents";
  watch(page, () => area);
  await login(page);

  // Navigation links in the layout all lead somewhere real.
  const navs = await page
    .locator("nav a[href]")
    .evaluateAll((as) =>
      as.map((a) => (a as HTMLAnchorElement).getAttribute("href")),
    );
  for (const href of navs) {
    area = `nav ${href}`;
    await page.locator(`nav a[href="${href}"]`).first().click();
    await settle(page);
    if (!page.url().endsWith(href ?? ""))
      add(
        "error",
        area,
        "navigation",
        `clicked ${href}, landed on ${page.url()}`,
      );
  }
  passed.push(`${navs.length} navigation link(s) clicked`);

  area = "incidents list";
  await page.goto("/incidents");
  await settle(page);
  const ids = [
    ...new Set(
      await page
        .locator('a[href*="/incidents/INC-"]')
        .evaluateAll((as) =>
          as.map((a) =>
            (a as HTMLAnchorElement).getAttribute("href")!.split("/").pop()!,
          ),
        ),
    ),
  ].slice(0, 6);
  if (!ids.length)
    add(
      "warning",
      area,
      "data",
      "no incidents listed: incident pages were not checked",
    );
  passed.push(`incidents listed: ${ids.length} opened (${ids.join(", ")})`);

  for (const id of ids) {
    area = `incident ${id}`;
    await page.goto(`/incidents/${id}`);
    await settle(page);
    await inspect(page, area);
    if (!(await page.getByTestId("incident-timeline").isVisible()))
      add("error", area, "timeline", "timeline not visible");
    for (const name of [
      "Timeline",
      "Evidence",
      "Hypotheses",
      "Plans",
      "Actions",
      "Verification",
      "Report",
      "Trace",
    ]) {
      const tab = page.getByRole("tab", { name: new RegExp(name, "i") });
      if ((await tab.count()) > 0) {
        await tab.first().click();
        await page.waitForTimeout(500);
        await inspect(page, `${area} tab ${name}`);
      }
    }
    await page.screenshot({
      path: `e2e/.results/audit-${id}.png`,
      fullPage: true,
    });
  }

  if (ids.length) {
    const id = ids[0];
    area = `ask sentinel ${id}`;
    await page.goto(`/incidents/${id}`);
    await settle(page);
    const box = page.getByRole("textbox", { name: /ask|question/i }).first();
    if ((await box.count()) === 0)
      add("warning", area, "ask", "no Ask Sentinel input found");
    else {
      await box.fill("What was the root cause and which evidence supports it?");
      const resp = page
        .waitForResponse((r) => r.url().includes("/ask"), { timeout: 30_000 })
        .catch(() => null);
      await page.getByRole("button", { name: /ask/i }).first().click();
      const r = await resp;
      if (!r) add("error", area, "ask", "no /ask response within 30 s");
      else if (!r.ok()) add("error", area, "ask", `HTTP ${r.status()}`);
      else {
        await page.waitForTimeout(1000);
        passed.push(`Ask Sentinel answered on ${id} (HTTP ${r.status()})`);
        await inspect(page, area);
      }
    }
  }

  // Reload keeps the session; logout returns to the login page.
  area = "session";
  await page.goto("/incidents");
  await page.reload();
  await settle(page);
  if (/\/login/.test(page.url()))
    add("error", area, "session", "a reload logged the user out");
  else passed.push("reload keeps the session");
  const logout = page.getByRole("button", { name: /log ?out|sign ?out/i });
  if ((await logout.count()) > 0) {
    await logout.first().click();
    await page.waitForTimeout(1000);
    if (
      /\/login/.test(page.url()) ||
      (await page.getByRole("form", { name: "Sign in" }).isVisible())
    )
      passed.push("logout returns to sign-in");
    else add("error", area, "logout", `after logout the page is ${page.url()}`);
  } else add("warning", area, "logout", "no logout button found");
});
