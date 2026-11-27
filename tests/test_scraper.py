import json
import tempfile
import unittest
from pathlib import Path

from aliexpress_scraper.browser import BROWSER_FUNCTION
from aliexpress_scraper.cli import ScrapeError, prepare_folders, scrape, ship_to
from aliexpress_scraper.parse import (
    dedupe,
    html_bits,
    parse_jsonp,
    product_id_from_url,
    product_result,
    redact,
    render_markdown,
    upgrade_image_url,
)


class ParseTests(unittest.TestCase):
    def test_product_id(self):
        self.assertEqual(
            product_id_from_url("https://www.aliexpress.com/item/1005010393350131.html?spm=1"),
            "1005010393350131",
        )
        with self.assertRaises(ValueError):
            product_id_from_url("https://www.aliexpress.com/")

    def test_upgrade_strips_size_suffix(self):
        self.assertEqual(
            upgrade_image_url("https://ae01.alicdn.com/kf/item.jpg_800x800.jpg"),
            "https://ae01.alicdn.com/kf/item.jpg",
        )
        self.assertEqual(upgrade_image_url("//ae01.alicdn.com/kf/item.png"), "https://ae01.alicdn.com/kf/item.png")
        self.assertEqual(upgrade_image_url("data:image/gif;base64,abc"), "")

    def test_jsonp_and_product_result(self):
        raw = 'mtopjsonp1({"data":{"result":{"PRODUCT_TITLE":{"text":"Lamp"},"keep":1}}})'
        result = product_result(parse_jsonp(raw))
        self.assertEqual(result["PRODUCT_TITLE"]["text"], "Lamp")
        self.assertEqual(product_result({"data": {"result": {"other": 1}}}), {})

    def test_html_bits_skip_script_and_keep_images(self):
        text, images, videos = html_bits(
            "<p>Hello</p><script>secret()</script><img src='//cdn.test/a.jpg'><video src='https://cdn.test/v.mp4'></video>"
        )
        self.assertIn("Hello", text)
        self.assertNotIn("secret", text)
        self.assertEqual(images, ["//cdn.test/a.jpg"])
        self.assertEqual(videos, ["https://cdn.test/v.mp4"])

    def test_dedupe_upgrades(self):
        self.assertEqual(
            dedupe(["//cdn.test/a.jpg_80x80.jpg", "https://cdn.test/a.jpg", ""]),
            ["https://cdn.test/a.jpg"],
        )

    def test_markdown_includes_spec_and_hides_token(self):
        listing = {
            "title": "Sample board",
            "source_url": "https://www.aliexpress.com/item/1.html",
            "product_id": "1",
            "request": {"country": "UK"},
            "scraped_at": "now",
            "price": {"sale": "£1", "original": "£2", "currency": "GBP", "vat": "Price includes VAT"},
            "store": {"name": "Shop", "country": "China", "url": "//shop.test"},
            "rating": {"stars": "4.6", "reviews": 2, "sold": "9 sold"},
            "shipping": {"from": "China", "to": "UK", "delivery": "Dec", "carrier": "AliExpress", "fee": "£1.99"},
            "quantity": {"available": 3, "note": "Max 1"},
            "specs": [{"name": "Type", "value": "LED"}],
            "gallery_images": [{"file": "images/gallery/01.webp"}],
            "description_images": [],
            "description_text": "Two boards.",
            "reviews": [{"buyer": "Ada", "text": "Bright"}],
        }
        markdown = render_markdown(listing)
        self.assertIn("# Sample board", markdown)
        self.assertIn("**Type**: LED", markdown)
        self.assertIn("https://shop.test", markdown)
        self.assertIn("Ada: Bright", markdown)
        self.assertNotIn("secret-token", redact("secret-token", "url?token=secret-token"))

    def test_ship_to_uk_uses_gb_proxy(self):
        ship, proxy = ship_to("UK", "gbp", "en_US", "")
        self.assertEqual(ship["currency"], "GBP")
        self.assertEqual(ship["region"], "UK")
        self.assertEqual(proxy, "gb")
        _, proxy_us = ship_to("USA", "USD", "en_US", "")
        self.assertEqual(proxy_us, "us")

    def test_browser_function_keeps_product_and_survives_redirect(self):
        self.assertIn("PRODUCT_TITLE", BROWSER_FUNCTION)
        self.assertIn("try {", BROWSER_FUNCTION)
        self.assertIn("aep_usuc_f", BROWSER_FUNCTION)


class SavedRebuildTests(unittest.TestCase):
    def test_saved_refuses_to_wipe_a_missing_product(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ScrapeError):
                prepare_folders(Path(tmp) / "123", saved=True)

    def test_saved_rebuilds_markdown_from_product_json(self):
        product = {
            "PRODUCT_TITLE": {"text": "Sample LED board"},
            "HEADER_IMAGE_PC": {"imagePathList": []},
            "PRICE": {
                "targetSkuPriceInfo": {
                    "salePriceString": "£8.99",
                    "originalPrice": {"formatedAmount": "£10.00", "currency": "GBP"},
                }
            },
            "PRODUCT_PROP_PC": {"showedProps": [{"attrName": "Type", "attrValue": "Board"}]},
            "SHOP_CARD_PC": {"storeName": "Example Store", "sellerPositiveRate": "99"},
            "PC_RATING": {"rating": "4.8", "totalValidNum": 4, "otherText": "12 sold"},
            "QUANTITY_PC": {"totalAvailableInventory": 2},
            "DESC": {},
            "GLOBAL_DATA": {"globalData": {}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            item = parent / "1005010393350131" / "raw"
            item.mkdir(parents=True)
            (item / "product.json").write_text(json.dumps(product), encoding="utf-8")
            folder = scrape(
                "https://www.aliexpress.com/item/1005010393350131.html",
                out=parent,
                saved=True,
            )
            self.assertTrue((folder / "listing.md").is_file())
            text = (folder / "listing.md").read_text(encoding="utf-8")
            self.assertIn("Sample LED board", text)
            self.assertIn("**Type**: Board", text)
            listing = json.loads((folder / "listing.json").read_text(encoding="utf-8"))
            self.assertEqual(listing["price"]["sale"], "£8.99")
            self.assertEqual(listing["request"]["proxy_country"], "gb")


if __name__ == "__main__":
    unittest.main()
