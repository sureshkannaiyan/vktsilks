import { chromium } from "playwright";

const baseURL = process.env.BASE_URL || "https://vktsilksandsarees.in";
const viewports = [
  { name: "mobile-360-portrait", width: 360, height: 800 },
  { name: "mobile-390-portrait", width: 390, height: 844 },
  { name: "mobile-430-portrait", width: 430, height: 932 },
  { name: "mobile-844-landscape", width: 844, height: 390 },
  { name: "tablet-768-portrait", width: 768, height: 1024 },
  { name: "tablet-1024-landscape", width: 1024, height: 768 },
  { name: "desktop-1366", width: 1366, height: 768 },
];

const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ deviceScaleFactor: 1 });
const failures = [];
page.on("console", message => { if (message.type() === "error") console.log("BROWSER_CONSOLE_ERROR:", message.text()); });
page.on("pageerror", error => console.log("BROWSER_PAGE_ERROR:", error.message));
page.on("requestfailed", request => console.log("BROWSER_REQUEST_FAILED:", request.url(), request.failure()?.errorText));
try {
  // Do not block the smoke test on DOMContentLoaded: third-party or
  // deferred storefront scripts can delay that event even after the HTML
  // response has arrived. Start at the document commit, then assert that the
  // actual storefront shell becomes visible.
  const response = await page.goto(baseURL, { waitUntil: "commit", timeout: 30000 });
  if (!response || response.status() >= 400) {
    throw new Error(`Storefront returned HTTP ${response?.status() ?? "no response"}`);
  }
  // VKT uses a WebP asset inside the brandmark anchor. Validate that exact
  // asset rather than treating ".logo" as a filename or accepting unrelated images.
  const logoAssetURL = new URL("/assets/images/vkt-brand-logo.webp", baseURL).toString();
  const logoAssetResponse = await page.request.get(logoAssetURL, { timeout: 20000 });
  const logoContentType = logoAssetResponse.headers()["content-type"] || "";
  if (!logoAssetResponse.ok() || !logoContentType.toLowerCase().includes("image/webp")) {
    throw new Error(`VKT WebP logo asset failed: HTTP ${logoAssetResponse.status()}, content-type "${logoContentType}", URL ${logoAssetURL}`);
  }

  const logoLocator = page.locator('a.brandmark > img.logo[src="/assets/images/vkt-brand-logo.webp"]').first();
  try {
    await logoLocator.waitFor({ state: "visible", timeout: 20000 });
    await logoLocator.evaluate(async image => {
      if (!image.complete) await new Promise((resolve, reject) => {
        image.addEventListener("load", resolve, { once: true });
        image.addEventListener("error", () => reject(new Error("WebP logo image failed to load")), { once: true });
      });
      if (image.naturalWidth <= 0) throw new Error("WebP logo has zero naturalWidth");
    });
  } catch (error) {
    const diagnostics = await page.evaluate(() => ({
      title: document.title,
      url: location.href,
      readyState: document.readyState,
      bodyText: (document.body?.innerText || "").slice(0, 1800),
      images: [...document.images].slice(0, 20).map(img => ({
        src: img.currentSrc || img.src, alt: img.alt, className: img.className,
        complete: img.complete, naturalWidth: img.naturalWidth
      }))
    })).catch(diagnosticError => ({ diagnosticError: diagnosticError.message }));
    console.error("VKT_WEBP_LOGO_FAILURE:", JSON.stringify({
      logoAssetURL, logoStatus: logoAssetResponse.status(), logoContentType, diagnostics
    }));
    await page.screenshot({ path: "artifacts/storefront-webp-logo-failure.png", fullPage: false }).catch(() => {});
    throw new Error(`VKT WebP logo is missing or failed to render: ${error.message}`);
  }

  // DOMContentLoaded is useful diagnostic information, but it must not turn
  // a slow non-critical script into a false-negative responsive test.
  try {
    await page.waitForLoadState("domcontentloaded", { timeout: 15000 });
  } catch {
    console.warn("DOM_CONTENT_LOADED_DELAYED: continuing because the storefront shell is visible.");
  }
  await page.waitForTimeout(2500);
  const initial = await page.evaluate(() => ({
    title: document.title,
    url: location.href,
    body: (document.body?.innerText || "").slice(0, 1200),
    productCards: document.querySelectorAll(".products .product").length,
    productGrids: document.querySelectorAll(".products").length,
    logos: document.querySelectorAll('img.logo, .brandmark img, header img[alt*="VKT" i], img[alt*="VKT Silks" i]').length,
  }));
  console.log("INITIAL_PAGE_DIAGNOSTICS:", JSON.stringify(initial));
  let catalogueCount = null;
  try {
    const apiURL = new URL("/api/v1/products?limit=24&skip=0&sort=newest", baseURL).toString();
    const apiResponse = await page.request.get(apiURL, { timeout: 20000 });
    const apiText = await apiResponse.text();
    let parsed;
    try { parsed = JSON.parse(apiText); } catch { throw new Error("Catalogue API returned invalid JSON (HTTP " + apiResponse.status() + ")."); }
    const validArray = Array.isArray(parsed);
    const validEnvelope = parsed && typeof parsed === "object" && Number.isInteger(parsed.count) && parsed.count >= 0 && Array.isArray(parsed.sample);
    if (!apiResponse.ok() || (!validArray && !validEnvelope)) throw new Error("Catalogue API response is invalid (HTTP " + apiResponse.status() + "): " + apiText.slice(0, 500));
    catalogueCount = validArray ? parsed.length : parsed.count;
    console.log("CATALOGUE_API_DIAGNOSTICS:", JSON.stringify({ status: apiResponse.status(), count: catalogueCount, sample: validArray ? parsed.slice(0, 2) : parsed.sample.slice(0, 2) }));
  } catch (error) {
    console.log("CATALOGUE_API_DIAGNOSTICS_ERROR:", error.message);
    failures.push("Catalogue API validation failed: " + error.message);
  }
  // Empty catalogue is valid until the retailer uploads products.
  if (catalogueCount > 0 && !initial.productCards) failures.push("Catalogue API reports " + catalogueCount + " products, but no product cards rendered.");

  // The storefront may use .logo as a link/container around the actual image.
  // Check the rendered image inside it rather than reading image-only
  // properties from the wrapper element.
  const logoOk = await logoLocator.evaluate(image =>
    image.complete && image.naturalWidth > 0 &&
    new URL(image.currentSrc || image.src).pathname === "/assets/images/vkt-brand-logo.webp"
  );
  if (!logoOk) failures.push("VKT WebP brand logo did not load from /assets/images/vkt-brand-logo.webp.");

  const kioskStyleLoaded = await page.evaluate(() =>
    [...document.querySelectorAll("style")].some(style => style.textContent.includes("#vkt-kiosk-mode"))
  );
  if (!kioskStyleLoaded) failures.push("Virtual Try-On Kiosk responsive styles were not initialized.");

  for (const viewport of viewports) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await page.waitForTimeout(350);
    const layout = await page.evaluate(() => {
      const grid = document.querySelector(".products");
      const columns = grid ? getComputedStyle(grid).gridTemplateColumns.trim().split(" ").length : 0;
      const overflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
      const hero = document.querySelector(".hero");
      const heroRect = hero?.getBoundingClientRect();
      const offenders = overflow > 2 ? [...document.querySelectorAll("body *")].map(el => {
        const rect = el.getBoundingClientRect();
        return { tag: el.tagName, id: el.id, className: typeof el.className === "string" ? el.className.slice(0, 100) : "", left: Math.round(rect.left), right: Math.round(rect.right), width: Math.round(rect.width), scrollWidth: el.scrollWidth };
      }).filter(el => el.width > 0 && (el.right > window.innerWidth + 2 || el.left < -2)).sort((a,b) => (b.right-window.innerWidth)-(a.right-window.innerWidth)).slice(0, 12) : [];
      return {
        width: window.innerWidth,
        scrollWidth: document.documentElement.scrollWidth,
        overflow,
        columns,
        offenders,
        heroVisible: !!heroRect && heroRect.width > 0 && heroRect.right <= window.innerWidth + 2,
      };
    });
    if (layout.overflow > 2) failures.push(`${viewport.name}: horizontal overflow of ${layout.overflow}px.`);
    if (!layout.heroVisible) failures.push(`${viewport.name}: hero extends beyond the viewport.`);
    if (viewport.width <= 600 && layout.columns !== 2) {
      failures.push(`${viewport.name}: expected a two-column product grid, found ${layout.columns} columns.`);
    }
    await page.screenshot({ path: `artifacts/${viewport.name}.png`, fullPage: false });
    console.log(`${viewport.name}: ${JSON.stringify(layout)}`);
  }

  await page.setViewportSize({ width: 360, height: 800 });

  // Scheduled CMS announcements can cover the header controls during the
  // smoke test. Dismiss them through their visible close control before
  // testing the account modal; the popup is unrelated to responsive layout.
  const cmsPopup = page.locator(".vkt-cms-popup-overlay:visible").first();
  if (await cmsPopup.count()) {
    const closeControl = cmsPopup.locator(
      'button[aria-label*="close" i], button[title*="close" i], button:has-text("×"), button:has-text("✕")'
    ).first();
    if (await closeControl.count()) {
      await closeControl.click({ force: true, timeout: 5000 }).catch(() => {});
      await cmsPopup.waitFor({ state: "hidden", timeout: 3000 }).catch(() => {});
    }
    // A scheduled popup may be an iframe-backed creative with no accessible
    // close button. Hide only that transient overlay in this isolated test
    // page so it cannot intercept the sign-in interaction being tested.
    if (await cmsPopup.isVisible().catch(() => false)) {
      await cmsPopup.evaluate(el => {
        el.style.setProperty("display", "none", "important");
        el.setAttribute("aria-hidden", "true");
      });
    }
  }
  const tryOnAnnouncement = page.locator("#tryonAnnouncement.open");
  if (await tryOnAnnouncement.count()) {
    await page.locator(".tryon-pop-close").click({ force: true }).catch(() => {});
  }

  // At phone widths, Sign In is intentionally inside the collapsed
  // hamburger navigation. Open that menu before looking for the visible item.
  const mobileMenuToggle = page.locator(".menu-toggle:visible").first();
  if (await mobileMenuToggle.count()) {
    await mobileMenuToggle.click();
    await page.locator("#primaryNav").waitFor({ state: "visible", timeout: 5000 });
  }
  // Select the visible navigation control; hidden desktop/mobile copies must
  // not be mistaken for the actionable sign-in entry.
  const signInButton = page.locator(".signin-tool:visible").first();
  if (await signInButton.count()) {
    await signInButton.waitFor({ state: "visible", timeout: 5000 });
    await signInButton.click();
    await page.locator("#account").waitFor({ state: "visible", timeout: 10000 });
    const accountLayout = await page.locator("#account .modal").evaluate(el => {
      const rect = el.getBoundingClientRect();
      return {
        left: rect.left,
        right: rect.right,
        width: rect.width,
        scrollWidth: el.scrollWidth,
        clientWidth: el.clientWidth,
      };
    });
    if (accountLayout.left < -1 || accountLayout.right > 361 || accountLayout.scrollWidth > accountLayout.clientWidth + 2) {
      failures.push(`mobile-360 account modal overflow: ${JSON.stringify(accountLayout)}`);
    }
    await page.screenshot({ path: "artifacts/mobile-360-account-modal.png", fullPage: false });
  } else {
    failures.push("Customer sign-in control is missing from the storefront.");
  }

  if (failures.length) {
    console.error("Responsive acceptance failures:");
    failures.forEach(item => console.error(" - " + item));
    process.exitCode = 1;
  } else {
    console.log("Responsive browser acceptance passed for all tested viewports.");
  }
} finally {
  await browser.close();
}
