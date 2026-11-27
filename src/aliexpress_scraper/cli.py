"""Save an AliExpress item page into a folder."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

from aliexpress_scraper.browser import DEFAULT_ENDPOINT, BrowserlessError, call_browserless
from aliexpress_scraper.parse import (
    clean,
    collect_reviews,
    dedupe,
    html_bits,
    parse_jsonp,
    product_id_from_url,
    product_result,
    render_markdown,
    upgrade_image_url,
)

REGION_TO_PROXY = {"UK": "gb", "GB": "gb", "US": "us", "USA": "us"}
IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "application/pdf": ".pdf",
    "video/mp4": ".mp4",
}


class ScrapeError(RuntimeError):
    pass


def ship_to(country: str, currency: str, locale: str, proxy_country: str) -> tuple[dict, str]:
    region = country.strip().upper()
    ship = {
        "currency": currency.strip().upper(),
        "region": region,
        "locale": locale.strip(),
        "acceptLanguage": locale.strip().replace("_", "-") + ",en;q=0.9",
    }
    proxy = (proxy_country or REGION_TO_PROXY.get(region, region)).strip().lower()
    return ship, proxy


def fetch_description(desc_url: str, captured_html: str) -> str:
    if "<img" in (captured_html or ""):
        return captured_html
    if not desc_url:
        return captured_html or ""
    fetched = httpx.get(
        desc_url,
        headers={"Referer": "https://www.aliexpress.com/", "User-Agent": "Mozilla/5.0"},
        timeout=60,
        follow_redirects=True,
    )
    if fetched.status_code == 200 and "<" in fetched.text:
        print(f"description fetched, {len(fetched.text)} bytes", flush=True)
        return fetched.text
    return captured_html or ""


def extension_for(url: str, content_type: str) -> str:
    ext = IMAGE_TYPES.get(content_type.split(";")[0].strip().lower())
    if ext:
        return ext
    match = re.search(r"\.(jpg|jpeg|png|webp|gif|avif|pdf|mp4)$", url, flags=re.I)
    if not match:
        return ".bin"
    ext = f".{match.group(1).lower()}"
    return ".jpg" if ext == ".jpeg" else ext


def save_url(client: httpx.Client, url: str, dest_stem: Path, folder: Path) -> dict:
    try:
        response = client.get(url, timeout=60)
        response.raise_for_status()
    except Exception as exc:
        return {"url": url, "file": "", "error": str(exc)}
    body = response.content
    if len(body) < 800:
        return {"url": url, "file": "", "error": f"tiny response {len(body)} bytes"}
    final = dest_stem.with_suffix(extension_for(url, response.headers.get("content-type", "")))
    final.write_bytes(body)
    return {"url": url, "file": str(final.relative_to(folder)), "bytes": len(body)}


def prepare_folders(out: Path, saved: bool) -> tuple[Path, Path, Path, Path]:
    raw = out / "raw"
    gallery_dir = out / "images" / "gallery"
    desc_dir = out / "images" / "description"
    files_dir = out / "files"
    if saved and not (raw / "product.json").is_file():
        raise ScrapeError(f"No saved product at {raw / 'product.json'}. Run a scrape before --saved.")
    for folder in (gallery_dir, desc_dir):
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
    files_dir.mkdir(parents=True, exist_ok=True)
    raw.mkdir(parents=True, exist_ok=True)
    return raw, gallery_dir, desc_dir, files_dir


def capture(token: str, url: str, ship: dict, proxy_country: str, endpoint: str) -> tuple[dict, dict]:
    last_error = ""
    for attempt in (1, 2):
        try:
            captured = call_browserless(token, url, ship, proxy_country, endpoint)
        except BrowserlessError as exc:
            last_error = str(exc)
            if attempt == 1 and exc.retryable:
                print("browser session failed, retrying once", flush=True)
                continue
            raise ScrapeError(last_error) from exc
        result = product_result(parse_jsonp(captured.get("pdp") or "") or {})
        if result:
            return captured, result
        if attempt == 1:
            print("product API missing, retrying once", flush=True)
            continue
        raise ScrapeError(
            "Browserless loaded a page but not the product API. "
            f"Title was {captured.get('documentTitle')!r}."
        )
    raise ScrapeError(last_error or "Browserless returned no product.")


def build_listing(
    *,
    url: str,
    product_id: str,
    ship: dict,
    proxy_country: str,
    result: dict,
    captured: dict,
    description_html: str,
    saved_gallery: list[dict],
    saved_description: list[dict],
    saved_files: list[dict],
) -> dict:
    global_data = (result.get("GLOBAL_DATA") or {}).get("globalData") or {}
    title = (
        (result.get("PRODUCT_TITLE") or {}).get("text")
        or global_data.get("subject")
        or captured.get("visibleTitle")
        or captured.get("documentTitle")
        or ""
    )
    price = (result.get("PRICE") or {}).get("targetSkuPriceInfo") or {}
    shipping_biz = {}
    layouts = (result.get("SHIPPING") or {}).get("deliveryLayoutInfo") or []
    if layouts and isinstance(layouts[0], dict):
        shipping_biz = layouts[0].get("bizData") or {}
    shop = result.get("SHOP_CARD_PC") or {}
    seller = shop.get("sellerInfo") or {}
    rating = result.get("PC_RATING") or {}
    quantity = result.get("QUANTITY_PC") or {}
    sku = result.get("SKU") or {}
    compliance = result.get("COMPLIANCE_PC") or {}
    desc_meta = result.get("DESC") or {}
    video = ((result.get("HEADER_IMAGE_PC") or {}).get("productVideo") or {}).get("videoPlayInfo") or {}
    video_url = video.get("webUrl") or video.get("iphoneUrl") or ""
    description_text, _, description_videos = html_bits(description_html)
    coupons = [
        re.sub(r"<[^>]+>", "", item.get("text") or "")
        for item in (result.get("COUPON_BLOCK_PC") or {}).get("upperCouponBlockViewList") or []
    ]
    guarantee = [
        item.get("content")
        for item in (result.get("DELIVERY_GUARANTEE_SERVICE") or {}).get("subContents") or []
        if item.get("content")
    ]
    reviews = collect_reviews(parse_jsonp(captured.get("reviews") or "") or {})
    listing = {
        "source_url": url,
        "request": {
            "country": ship["region"],
            "currency": ship["currency"],
            "locale": ship["locale"],
            "proxy_country": proxy_country,
        },
        "final_url": captured.get("href"),
        "product_id": product_id,
        "scraped_at": datetime.now(timezone.utc).isoformat(),
        "source": "browserless",
        "title": re.sub(r"\s+", " ", title).strip(),
        "document_title": captured.get("documentTitle"),
        "price": {
            "sale": price.get("salePriceString"),
            "original": (price.get("originalPrice") or {}).get("formatedAmount"),
            "currency": (price.get("originalPrice") or {}).get("currency"),
            "vat": "Price includes VAT" if (result.get("PRICE_EXTEND") or {}).get("buildText") else "",
        },
        "coupons": [item.strip() for item in coupons if item.strip()],
        "rating": {
            "stars": rating.get("rating"),
            "reviews": rating.get("totalValidNum"),
            "sold": rating.get("otherText"),
        },
        "store": {
            "name": shop.get("storeName") or global_data.get("storeName"),
            "url": seller.get("storeURL") or "",
            "positive_rate": shop.get("sellerPositiveRate"),
            "followers": (result.get("WISHLIST") or {}).get("storeWishedCount"),
            "open_since": seller.get("formatOpenTime"),
            "country": seller.get("countryCompleteName"),
            "rating": next(
                (item.get("value") for item in shop.get("benefitInfoList") or [] if item.get("title") == "store rating"),
                None,
            ),
        },
        "shipping": {
            "from": shipping_biz.get("shipFrom"),
            "to": shipping_biz.get("shipTo") or global_data.get("regionCountryName"),
            "delivery": f"{shipping_biz.get('displayEtaMinDate') or ''} - {shipping_biz.get('displayEtaMaxDate') or ''}".strip(" -"),
            "fee": shipping_biz.get("formattedAmount"),
            "carrier": shipping_biz.get("company") or shipping_biz.get("deliveryProviderName"),
            "choice_free_shipping": shipping_biz.get("choiceFreeShipping"),
        },
        "guarantees": guarantee,
        "quantity": {
            "available": quantity.get("totalAvailableInventory"),
            "max_per_buyer": (quantity.get("currentSkuQuantityView") or {}).get("maxBuyCount"),
            "note": (quantity.get("currentSkuQuantityView") or {}).get("hintText"),
        },
        "sku": {
            "selected_sku_id": sku.get("selectedSkuIdStr"),
            "stock": (sku.get("skuPaths") or [{}])[0].get("skuStock") if sku.get("skuPaths") else None,
            "properties": sku.get("skuProperties") or [],
        },
        "specs": [
            {"name": item.get("attrName", ""), "value": item.get("attrValue", "")}
            for item in (result.get("PRODUCT_PROP_PC") or {}).get("showedProps") or []
            if item.get("attrName")
        ],
        "compliance": [
            {
                "title": item.get("title"),
                "content": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", item.get("popText") or item.get("content") or "")).strip(),
            }
            for item in compliance.get("complianceList") or []
        ],
        "videos": [video_url, *description_videos] if video_url else description_videos,
        "manual": (desc_meta.get("instructionInfo") or {}).get("mediaUrl") or "",
        "files": saved_files,
        "gallery_images": saved_gallery,
        "description_images": saved_description,
        "description_text": description_text,
        "description_html_file": "description.html",
        "page_text_file": "page.txt",
        "reviews": reviews,
        "category_path": global_data.get("categoryPath"),
        "breadcrumbs": (global_data.get("breadcrumb") or {}).get("pathList"),
    }
    return clean(listing)


def scrape(
    url: str,
    *,
    token: str = "",
    out: Path | None = None,
    country: str = "UK",
    currency: str = "GBP",
    locale: str = "en_US",
    proxy_country: str = "",
    endpoint: str = "",
    saved: bool = False,
) -> Path:
    """Save one item folder and return its path."""
    token = (token or os.environ.get("BROWSERLESS_TOKEN") or "").strip()
    if not saved and not token:
        raise ScrapeError("Set BROWSERLESS_TOKEN or pass token=.")
    try:
        product_id = product_id_from_url(url)
    except ValueError as exc:
        raise ScrapeError(str(exc)) from exc
    parent = (out or Path.cwd() / "scrapes" / "aliexpress").expanduser().resolve()
    folder = parent / product_id
    ship, proxy = ship_to(country, currency, locale, proxy_country)
    endpoint = (endpoint or os.environ.get("BROWSERLESS_ENDPOINT") or DEFAULT_ENDPOINT).strip()
    raw, gallery_dir, desc_dir, files_dir = prepare_folders(folder, saved)
    print(
        f"item {product_id} country={ship['region']} currency={ship['currency']} "
        f"locale={ship['locale']} proxy={proxy}",
        flush=True,
    )
    print(f"folder {folder}", flush=True)

    if saved:
        result = json.loads((raw / "product.json").read_text(encoding="utf-8"))
        page_text = (folder / "page.txt").read_text(encoding="utf-8") if (folder / "page.txt").exists() else ""
        captured = {"href": url, "documentTitle": "", "visibleTitle": "", "text": page_text, "descriptionHtml": ""}
    else:
        captured, result = capture(token, url, ship, proxy, endpoint)
        (raw / "browserless.json").write_text(
            json.dumps({key: value for key, value in captured.items() if key != "pdp"}, ensure_ascii=False)[:2_000_000],
            encoding="utf-8",
        )
        if captured.get("pdp"):
            (raw / "pdp.jsonp.txt").write_text(captured["pdp"], encoding="utf-8")
        (folder / "page.txt").write_text(captured.get("text") or "", encoding="utf-8")
        global_data = (result.get("GLOBAL_DATA") or {}).get("globalData") or {}
        global_data.pop("i18n", None)
        (raw / "product.json").write_text(json.dumps(result, ensure_ascii=False)[:6_000_000], encoding="utf-8")

    images = (result.get("HEADER_IMAGE_PC") or {}).get("imagePathList") or captured.get("images") or []
    poster = ((result.get("HEADER_IMAGE_PC") or {}).get("productVideo") or {}).get("posterUrl") or ""
    video = ((result.get("HEADER_IMAGE_PC") or {}).get("productVideo") or {}).get("videoPlayInfo") or {}
    video_url = video.get("webUrl") or video.get("iphoneUrl") or ""
    desc_meta = result.get("DESC") or {}
    description_html = fetch_description(desc_meta.get("pcDescUrl") or "", captured.get("descriptionHtml") or "")
    (folder / "description.html").write_text(description_html, encoding="utf-8")
    _, description_images, _ = html_bits(description_html)
    if not description_images:
        description_images = re.findall(r"""src=["']([^"']+)["']""", description_html)
    gallery_urls = dedupe([*images, poster] if poster else list(images))
    description_urls = [item for item in dedupe(description_images) if upgrade_image_url(item) not in set(gallery_urls)]
    manual = (desc_meta.get("instructionInfo") or {}).get("mediaUrl") or ""

    headers = {"Referer": "https://www.aliexpress.com/", "User-Agent": "Mozilla/5.0"}
    saved_gallery = []
    saved_description = []
    saved_files = []
    with httpx.Client(headers=headers, follow_redirects=True) as client:
        for index, image_url in enumerate(gallery_urls, start=1):
            saved_gallery.append(save_url(client, image_url, gallery_dir / f"{index:02d}", folder))
        for index, image_url in enumerate(description_urls, start=1):
            saved_description.append(save_url(client, image_url, desc_dir / f"{index:02d}", folder))
        if manual:
            saved_files.append(save_url(client, manual, files_dir / "user-manual", folder))
        if video_url:
            saved_files.append(save_url(client, video_url, files_dir / "product-video", folder))

    listing = build_listing(
        url=url,
        product_id=product_id,
        ship=ship,
        proxy_country=proxy,
        result=result,
        captured=captured,
        description_html=description_html,
        saved_gallery=saved_gallery,
        saved_description=saved_description,
        saved_files=saved_files,
    )
    (folder / "listing.json").write_text(json.dumps(listing, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "listing.md").write_text(render_markdown(listing), encoding="utf-8")
    print(
        f"saved {folder}\n"
        f"title={listing['title']}\n"
        f"gallery={sum(1 for item in saved_gallery if item.get('file'))}/{len(saved_gallery)} "
        f"description_images={sum(1 for item in saved_description if item.get('file'))}/{len(saved_description)} "
        f"specs={len(listing['specs'])} reviews={len(listing['reviews'])}",
        flush=True,
    )
    return folder


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="aliexpress-scrape",
        description="Save an AliExpress listing folder: title, price, specs, description, and images.",
    )
    parser.add_argument("url", help="AliExpress item URL, such as https://www.aliexpress.com/item/123.html")
    parser.add_argument("--out", type=Path, default=None, help="Parent folder. Default: ./scrapes/aliexpress")
    parser.add_argument("--country", default="UK", help="Ship-to region. Default: UK")
    parser.add_argument("--currency", default="GBP", help="Currency code. Default: GBP")
    parser.add_argument("--locale", default="en_US", help="Page locale, such as en_US or en_GB. Default: en_US")
    parser.add_argument("--proxy-country", default="", help="Residential proxy country, such as gb or us.")
    parser.add_argument("--endpoint", default="", help=f"Browserless origin. Default: {DEFAULT_ENDPOINT}")
    parser.add_argument("--token", default="", help="Browserless API token. Defaults to BROWSERLESS_TOKEN.")
    parser.add_argument("--saved", action="store_true", help="Rebuild from raw/product.json without a new browser session.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    try:
        scrape(
            args.url,
            token=args.token,
            out=args.out,
            country=args.country,
            currency=args.currency,
            locale=args.locale,
            proxy_country=args.proxy_country,
            endpoint=args.endpoint,
            saved=args.saved,
        )
    except ScrapeError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main(sys.argv[1:])
