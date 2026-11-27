"""Turn an AliExpress product payload into paths, text, and markdown."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser


def product_id_from_url(url: str) -> str:
    match = re.search(r"/item/(\d+)", url)
    if not match:
        raise ValueError(f"Not an AliExpress item URL: {url}")
    return match.group(1)


def upgrade_image_url(url: str) -> str:
    """Drop AliExpress size suffixes so the CDN returns the full image."""
    url = (url or "").strip()
    if not url or url.startswith("data:"):
        return ""
    if url.startswith("//"):
        url = "https:" + url
    url = url.split("#", 1)[0].split("?", 1)[0]
    url = re.sub(
        r"\.(jpg|jpeg|png|webp)_\d+x\d+\.(?:jpg|jpeg|png|webp)_\.webp$",
        r".\1",
        url,
        flags=re.I,
    )
    url = re.sub(r"_\d+x\d+[qQ]\d+\.(?:jpg|jpeg|png|webp)(?:_\.webp)?$", "", url, flags=re.I)
    url = re.sub(r"_\d+x\d+\.(?:jpg|jpeg|png|webp)_\.webp$", "", url, flags=re.I)
    url = re.sub(r"_\d+x\d+\.(?:jpg|jpeg|png|webp)$", "", url, flags=re.I)
    url = re.sub(r"\.(jpg|jpeg|png)_\.webp$", r".\1", url, flags=re.I)
    return url


def parse_jsonp(text: str):
    raw = (text or "").strip()
    if not raw:
        return None
    if raw[0] in "{[":
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None


def product_result(payload: dict) -> dict:
    node = payload
    for key in ("data", "result"):
        if isinstance(node, dict) and isinstance(node.get(key), dict):
            node = node[key]
    if isinstance(node, dict) and "PRODUCT_TITLE" in node:
        return node
    return {}


def dedupe(urls: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for url in urls:
        upgraded = upgrade_image_url(url)
        if not upgraded or upgraded in seen:
            continue
        seen.add(upgraded)
        out.append(upgraded)
    return out


class _HtmlBits(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.images: list[str] = []
        self.videos: list[str] = []
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = {key: value or "" for key, value in attrs}
        if tag in {"script", "style", "noscript"}:
            self._skip += 1
        if tag == "img":
            for key in ("src", "data-src", "data-original", "image-src", "data-lazyload"):
                if data.get(key):
                    self.images.append(data[key])
        if tag in {"video", "source"}:
            for key in ("src", "data-src"):
                if data.get(key):
                    self.videos.append(data[key])
        if tag in {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "br"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._skip:
            self._skip -= 1
        if tag in {"p", "div", "li", "tr", "h1", "h2", "h3", "h4"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self.parts.append(data.strip() + " ")


def html_bits(html: str) -> tuple[str, list[str], list[str]]:
    parser = _HtmlBits()
    try:
        parser.feed(html or "")
    except Exception:
        return "", [], []
    text = re.sub(r"[ \t]+\n", "\n", "".join(parser.parts))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text, parser.images, parser.videos


def collect_reviews(payload) -> list[dict]:
    reviews: list[dict] = []

    def visit(obj):
        if isinstance(obj, dict):
            text = ""
            for key in ("buyerFeedback", "buyerEval", "reviewContent", "feedback", "evaluation"):
                value = obj.get(key)
                if isinstance(value, str) and len(value.strip()) > 1:
                    text = value.strip()
                    break
            if text and any(key in obj for key in ("buyerName", "buyerAddFbDays", "evalDate", "reviewDate", "skuInfo")):
                stars = obj.get("buyerEval")
                if not isinstance(stars, (int, float)):
                    stars = obj.get("starRating") or obj.get("star")
                reviews.append(
                    {
                        "buyer": obj.get("buyerName") or obj.get("buyerCountry") or "",
                        "date": obj.get("evalDate") or obj.get("reviewDate") or obj.get("buyerAddFbDays") or "",
                        "stars": stars,
                        "text": text,
                        "sku": obj.get("skuInfo") or obj.get("skuValue") or "",
                    }
                )
            for value in obj.values():
                visit(value)
        elif isinstance(obj, list):
            for value in obj:
                visit(value)

    visit(payload)
    unique = []
    seen = set()
    for review in reviews:
        if review["text"] in seen:
            continue
        seen.add(review["text"])
        unique.append(review)
    return unique[:40]


def clean(value):
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    return value


def render_markdown(listing: dict) -> str:
    price = listing.get("price") or {}
    store = listing.get("store") or {}
    rating = listing.get("rating") or {}
    shipping = listing.get("shipping") or {}
    lines = [
        f"# {listing.get('title') or 'AliExpress listing'}",
        "",
        f"- Source: {listing.get('source_url')}",
        f"- Product ID: {listing.get('product_id')}",
        "- Request: "
        + ", ".join(f"{key}={value}" for key, value in (listing.get("request") or {}).items()),
        f"- Scraped: {listing.get('scraped_at')}",
        "",
        "## Price",
        "",
        f"- Sale price: {price.get('sale')} (was {price.get('original')}) {price.get('currency') or ''}".rstrip(),
    ]
    if price.get("vat"):
        lines.append(f"- {price['vat']}")
    if listing.get("coupons"):
        lines.append(f"- Coupon: {', '.join(listing['coupons'])}")
    store_url = str(store.get("url") or "")
    if store_url.startswith("//"):
        store_url = "https:" + store_url
    lines += [
        "",
        "## Store",
        "",
        f"- {store.get('name')} ({store.get('country')})",
        f"- Positive feedback: {store.get('positive_rate')}% · store rating {store.get('rating')}",
        f"- Followers: {store.get('followers')} · open since {store.get('open_since')}",
        f"- {store_url}",
        "",
        "## Rating",
        "",
        f"- {rating.get('stars')} stars from {rating.get('reviews')} reviews · {rating.get('sold')}",
        "",
        "## Shipping",
        "",
        f"- {shipping.get('from')} to {shipping.get('to')}",
        f"- Delivery: {shipping.get('delivery')}",
        f"- {shipping.get('carrier')} · shown fee {shipping.get('fee')}",
        "",
        "## Quantity",
        "",
        f"- Available: {(listing.get('quantity') or {}).get('available')}",
    ]
    note = (listing.get("quantity") or {}).get("note")
    if note:
        lines.append(f"- {note}")
    lines += ["", "## Specifications", ""]
    for spec in listing.get("specs") or []:
        lines.append(f"- **{spec['name']}**: {spec['value']}")
    if listing.get("guarantees"):
        lines += ["", "## Guarantees", ""]
        lines.extend(f"- {item}" for item in listing["guarantees"])
    if listing.get("compliance"):
        lines += ["", "## Compliance", ""]
        for item in listing["compliance"]:
            lines.append(f"- **{item.get('title')}**: {item.get('content')}")
    lines += ["", "## Gallery images", ""]
    for image in listing.get("gallery_images") or []:
        lines.append(f"- {image.get('file') or image.get('error')}")
    lines += ["", "## Description images", ""]
    for image in listing.get("description_images") or []:
        lines.append(f"- {image.get('file') or image.get('error')}")
    if listing.get("files"):
        lines += ["", "## Files", ""]
        for item in listing["files"]:
            lines.append(f"- {item.get('file') or item.get('error')}")
    if listing.get("reviews"):
        lines += ["", "## Reviews", ""]
        for review in listing["reviews"]:
            who = review.get("buyer") or "Buyer"
            lines.append(f"- {who}: {review.get('text')}")
    lines += ["", "## Description", "", listing.get("description_text") or "(none captured)", ""]
    return "\n".join(lines)


def redact(secret: str, text: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "***")
