# AliExpress listing scraper

Saves an AliExpress item page into a folder: title, price, specs, description, and images.

The page is opened through [Browserless](https://www.browserless.io/) on a sticky residential proxy. A ship-to cookie is set before the page loads, so the price and delivery estimate match that country. A datacenter IP gets sent to another AliExpress site and an empty page. Put the API token in `BROWSERLESS_TOKEN`.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
export BROWSERLESS_TOKEN=your-token
aliexpress-scrape "https://www.aliexpress.com/item/123.html"
```

Files go in `./scrapes/aliexpress/<item id>/`.

```
listing.md
listing.json
description.html
page.txt
images/gallery/
images/description/
files/
raw/product.json
```

`listing.md` is the readable copy. `raw/product.json` is the product API with the translation table removed. Gallery files come back as WebP even when the URL ends in `.jpg`. The saved extension follows the content type.

## Country and currency

The default is UK, GBP, locale `en_US`, proxy `gb`.

```bash
aliexpress-scrape URL --country US --currency USD --locale en_US
aliexpress-scrape URL --country DE --currency EUR --locale de_DE --proxy-country de
```

UK and US set the proxy country (`gb`, `us`). For any other region, pass `--proxy-country` yourself.

| Flag | Default | Effect |
| --- | --- | --- |
| `--country` | `UK` | `region` on the AliExpress cookie, and the default proxy |
| `--currency` | `GBP` | `c_tp` on that cookie |
| `--locale` | `en_US` | `b_locale`, and the Accept-Language header |
| `--proxy-country` | from `--country` | Browserless `proxyCountry` |
| `--out` | `./scrapes/aliexpress` | Parent folder. The item id is added under it |
| `--endpoint` | `https://production-sfo.browserless.io` | Browserless host. `BROWSERLESS_ENDPOINT` overrides this too |
| `--saved` | off | Rebuild from `raw/product.json` |

```bash
aliexpress-scrape "https://www.aliexpress.com/item/123.html" --saved
```

`--saved` reads the product JSON already on disk, downloads the description and images again, and rewrites `listing.md`. It does not open a browser. If `raw/product.json` is missing, it stops before deleting image folders.

## Python

```python
import os
from aliexpress_scraper import scrape

folder = scrape(
    "https://www.aliexpress.com/item/123.html",
    token=os.environ["BROWSERLESS_TOKEN"],
)
```

`scrape` returns the item folder. A bad URL, a missing token, or a page with no product data raises `ScrapeError`.

## How the page is read

AliExpress calls `mtop.aliexpress.pdp.pc.query` more than once. The first body is often `FAIL_SYS_TOKEN_EMPTY`. A later body contains `PRODUCT_TITLE`. A later one can be a captcha page. The scraper keeps the body that contains the product title. If that body never shows up, it runs the browser session a second time.

The seller description is `DESC.pcDescUrl` in that JSON. After the browser session, that URL is downloaded with `Referer: https://www.aliexpress.com/`.

The Browserless call asks for a 120 second timeout. That is the longest value the current plan accepts.

The review API can answer `FAIL_SYS_USER_VALIDATE`, which leaves `reviews` empty. The star rating and sold line still come from `PC_RATING`.

`page.txt` can be a close button and the site footer when a popup covers the product. Use `listing.json` for the item.

Some seller HTML hides extra words in white. Those words are included in the description text.

A manual PDF and a product video are saved when the JSON points at them. A failed download is an `error` on that file entry. The rest of the folder is still written.

## Tests

```bash
python -m unittest discover -s tests
```

The tests check the URL parser, image URL cleanup, the JSONP product body, the markdown, and a `--saved` rebuild. They do not call Browserless.

## License

GNU General Public License version 3. See [LICENSE](LICENSE).
