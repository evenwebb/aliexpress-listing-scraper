"""One Browserless session that captures the AliExpress product API."""

from __future__ import annotations

import httpx

from aliexpress_scraper.parse import redact

DEFAULT_ENDPOINT = "https://production-sfo.browserless.io"

# AliExpress redirects after the region cookie. Any evaluate after that can
# lose its execution context, so each step after goto is allowed to fail and
# the caller retries the whole session once.
BROWSER_FUNCTION = r"""
export default async ({ page, context }) => {
  const bag = { pdp: "", descriptionHtml: "", reviews: "", seo: "", notes: [] };
  const pending = [];
  page.on("response", (response) => {
    const url = response.url();
    const interesting = url.includes("mtop.aliexpress.pdp.pc.query")
      || url.includes("/product/description/")
      || url.includes("desc.htm")
      || url.includes("mtop.aliexpress.review.pc.list")
      || url.includes("/aeglodetailweb/api/seo/");
    if (!interesting) return;
    pending.push((async () => {
      try {
        const text = await response.text();
        if (url.includes("mtop.aliexpress.pdp.pc.query")) {
          bag.notes.push("pdp " + response.status() + " " + text.slice(0, 80));
          const hasProduct = text.includes("PRODUCT_TITLE");
          const keptHasProduct = bag.pdp.includes("PRODUCT_TITLE");
          if ((hasProduct && (!keptHasProduct || text.length > bag.pdp.length))
              || (!keptHasProduct && text.length > bag.pdp.length)) {
            bag.pdp = text;
          }
        } else if (url.includes("/product/description/") || url.includes("desc.htm")) {
          if (text.includes("<") && text.length > bag.descriptionHtml.length) bag.descriptionHtml = text;
        } else if (url.includes("mtop.aliexpress.review.pc.list") && text.length > bag.reviews.length) {
          bag.reviews = text.slice(0, 500000);
        } else if (url.includes("/aeglodetailweb/api/seo/") && text.length > bag.seo.length) {
          bag.seo = text.slice(0, 200000);
        }
      } catch (err) {
        bag.notes.push(String(err).slice(0, 180));
      }
    })());
  });

  const ship = context.ship || {};
  await page.setExtraHTTPHeaders({ "Accept-Language": ship.acceptLanguage || "en-GB,en;q=0.9" });
  await page.setCookie({
    name: "aep_usuc_f",
    value: "site=glo&c_tp=" + (ship.currency || "GBP")
      + "&region=" + (ship.region || "UK")
      + "&b_locale=" + (ship.locale || "en_US"),
    domain: ".aliexpress.com",
    path: "/",
  });
  await page.goto(context.url, { waitUntil: "domcontentloaded", timeout: 45000 });
  await page.waitForSelector("[data-pl='product-title'], h1", { timeout: 20000 }).catch(() => {});
  await new Promise((resolve) => setTimeout(resolve, 3000));
  const settle = async () => {
    await page.evaluate(() => window.scrollTo(0, Math.max(document.body.scrollHeight * 0.45, 1400)));
    await new Promise((resolve) => setTimeout(resolve, 2000));
    const buttons = await page.$$("button");
    for (const button of buttons) {
      let label = "";
      try {
        label = await page.evaluate((el) => (el.innerText || "").trim(), button);
      } catch (err) {
        bag.notes.push(String(err).slice(0, 120));
        break;
      }
      if (/^view more$/i.test(label)) {
        try { await button.click(); } catch (err) {}
      }
    }
  };
  try {
    await settle();
  } catch (err) {
    bag.notes.push(String(err).slice(0, 180));
    await new Promise((resolve) => setTimeout(resolve, 2500));
    try { await settle(); } catch (err2) { bag.notes.push(String(err2).slice(0, 180)); }
  }
  await new Promise((resolve) => setTimeout(resolve, 1500));
  await Promise.allSettled(pending);
  if (!bag.pdp.includes("PRODUCT_TITLE")) {
    bag.notes.push("reload after token cookie");
    try {
      await page.reload({ waitUntil: "domcontentloaded", timeout: 45000 });
      await new Promise((resolve) => setTimeout(resolve, 4000));
      try { await settle(); } catch (err2) { bag.notes.push(String(err2).slice(0, 180)); }
      await Promise.allSettled(pending);
    } catch (err) {
      bag.notes.push(String(err).slice(0, 180));
    }
  }
  try {
    await page.evaluate(() => {
      const nodes = [...document.querySelectorAll("button, [class*='close'], [aria-label='Close']")];
      const target = nodes.find((el) => /^(关闭|close)$/i.test((el.innerText || el.getAttribute("aria-label") || "").trim()));
      if (target) target.click();
    });
  } catch (err) {
    bag.notes.push(String(err).slice(0, 180));
  }

  if (!bag.descriptionHtml && bag.pdp.includes("pcDescUrl")) {
    const match = bag.pdp.match(/"pcDescUrl":"([^"]+)"/);
    if (match) {
      const descUrl = match[1].replace(/\\u0026/g, "&").replace(/\\\//g, "/");
      try {
        bag.descriptionHtml = await page.evaluate(async (url) => {
          const response = await fetch(url, { credentials: "include" });
          return await response.text();
        }, descUrl);
      } catch (err) {
        bag.descriptionError = String(err);
      }
    }
  }

  let dom = { href: "", documentTitle: "", visibleTitle: "", text: "", images: [] };
  try {
    dom = await page.evaluate(() => {
      const textOf = (el) => ((el && (el.innerText || el.textContent)) || "").trim();
      const titleEl = document.querySelector("[data-pl='product-title']") || document.querySelector("h1");
      return {
        href: location.href,
        documentTitle: document.title,
        visibleTitle: textOf(titleEl),
        text: textOf(document.body).slice(0, 180000),
        images: (window._d_c_ && window._d_c_.DCData && window._d_c_.DCData.imagePathList) || [],
      };
    });
  } catch (err) {
    bag.notes.push(String(err).slice(0, 180));
  }
  return {
    href: dom.href,
    documentTitle: dom.documentTitle,
    visibleTitle: dom.visibleTitle,
    text: dom.text,
    images: dom.images,
    pdp: bag.pdp,
    descriptionHtml: bag.descriptionHtml,
    reviews: bag.reviews,
    seo: bag.seo,
    descriptionError: bag.descriptionError || "",
    notes: bag.notes.slice(0, 12),
  };
};
"""


class BrowserlessError(RuntimeError):
    def __init__(self, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


def call_browserless(token: str, url: str, ship: dict, proxy_country: str, endpoint: str) -> dict:
    payload = {"code": BROWSER_FUNCTION, "context": {"url": url, "ship": ship}}
    target = endpoint.rstrip("/") + "/function"
    params = {
        "token": token,
        "timeout": "120000",
        "proxy": "residential",
        "proxyCountry": proxy_country,
        "proxySticky": "true",
    }
    try:
        with httpx.Client(follow_redirects=True, timeout=150) as client:
            response = client.post(target, params=params, headers={"Content-Type": "application/json"}, json=payload)
    except Exception as exc:
        raise BrowserlessError(f"Browserless request failed: {redact(token, str(exc))[:500]}", retryable=True) from exc
    text = response.text
    print(f"browserless HTTP {response.status_code}, {len(text)} bytes", flush=True)
    if response.status_code >= 400:
        retryable = response.status_code >= 500 or "Execution context was destroyed" in text
        raise BrowserlessError(
            f"Browserless HTTP {response.status_code}: {redact(token, text[:800])}",
            retryable=retryable,
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise BrowserlessError(f"Browserless returned non-JSON: {redact(token, text[:800])}") from exc
    if isinstance(data, dict) and data.get("data") and "pdp" not in data and "href" not in data:
        data = data["data"]
    if not isinstance(data, dict):
        raise BrowserlessError(f"Browserless returned {type(data).__name__}")
    print(
        f"page={data.get('href')} title={data.get('documentTitle')!r} "
        f"pdp={len(data.get('pdp') or '')} description={len(data.get('descriptionHtml') or '')}",
        flush=True,
    )
    for note in data.get("notes") or []:
        print(f"note: {redact(token, str(note))}", flush=True)
    return data
