import hashlib
import json
import unittest
from html.parser import HTMLParser
from pathlib import Path


class PresetImages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "img" and "data-preset" in attrs:
            self.images.append((attrs["data-preset"], attrs["src"]))


class PageAssetsTests(unittest.TestCase):
    def test_preset_photos_share_export_format_and_size_budget(self):
        from PIL import Image

        root = Path(__file__).resolve().parents[1]
        menu = json.loads((root / "food_link/menu.json").read_text("utf-8"))
        files = list((root / "pages/00-food-link/images").glob("*.webp"))
        self.assertCountEqual(
            [dish["id"] for dish in menu], (path.stem for path in files)
        )
        for path in files:
            with self.subTest(dish=path.stem):
                self.assertLessEqual(path.stat().st_size, 32 * 1024)
                with Image.open(path) as photo:
                    photo.load()
                    self.assertEqual(
                        (photo.format, photo.size, photo.mode, photo.n_frames),
                        ("WEBP", (304, 304), "RGB", 1),
                    )

    def test_menu_images_and_dashboard_manifest_agree(self):
        root = Path(__file__).resolve().parents[1]
        page = root / "pages" / "00-food-link"
        menu = json.loads((root / "food_link" / "menu.json").read_text("utf-8"))
        images = {f"images/{dish['id']}.webp" for dish in menu}
        declarations = PresetImages()
        declarations.feed((page / "index.html").read_text("utf-8"))
        self.assertCountEqual(
            declarations.images,
            [(dish["id"], "./images/" + dish["id"] + ".webp") for dish in menu],
        )
        manifest = json.loads((page / "assets.json").read_text("utf-8"))
        self.assertCountEqual(
            (entry["path"] for entry in manifest["assets"]),
            images | {"index.html", "app.js", "styles.css"},
        )
        for entry in manifest["assets"]:
            data = (page / entry["path"]).read_bytes()
            self.assertEqual(
                hashlib.sha256(data).hexdigest(), entry["sha256"], entry["path"]
            )
