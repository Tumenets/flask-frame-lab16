import hashlib
import io
import json
import os
import re
import tempfile
import unittest
import warnings
from collections import Counter
from datetime import date
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from werkzeug.test import EnvironBuilder

from app import (
    MAX_FILE_BYTES,
    VERIFY_TOKEN,
    app,
    init_db,
    normalize_html,
    process_image,
    resolve_secret_key,
)


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.prev_db = app.config["DATABASE_PATH"]
        app.config["DATABASE_PATH"] = str(Path(self.temp_dir.name) / "test_uploads.db")
        init_db()
        self.client = app.test_client()

    def tearDown(self):
        app.config["DATABASE_PATH"] = self.prev_db
        self.temp_dir.cleanup()

    def begin(self):
        with patch("app.secrets.choice", return_value="3"):
            response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn(b"data:image/png;base64,", response.data)

    def submit(self, *, code="33333", thickness="24", color="#f3bf5b", image=None):
        if image is None:
            image = (io.BytesIO(Path(__file__).with_name("example.png").read_bytes()), "example.png")
        form = {"image": image, "thickness": thickness, "color": color, "captcha": code}
        builder = EnvironBuilder(path="/", method="POST", data=form)
        try:
            environ = builder.get_environ()
            with environ["wsgi.input"]:
                return self.client.open(environ)
        finally:
            builder.close()

    def test_full_request_reports_original_histogram(self):
        self.begin()
        response = self.submit()
        self.assertEqual(response.status_code, 200)
        self.assertIn("648 × 408".encode(), response.data)
        data = re.search(rb'id="histogram-data">(.*?)</script>', response.data).group(1)
        channels = json.loads(data)
        self.assertEqual([len(channel) for channel in channels], [256] * 3)
        with Image.open(Path(__file__).with_name("example.png")) as source:
            rgb = source.convert("RGB")
            pixels = list(rgb.get_flattened_data() if hasattr(rgb, "get_flattened_data") else rgb.getdata())
        for index, channel in enumerate(channels):
            counts = Counter(pixel[index] for pixel in pixels)
            self.assertEqual(channel, [counts[level] for level in range(256)])

    def test_border_preserves_every_inner_pixel_and_alpha(self):
        source = Image.new("RGBA", (2, 1))
        source.putdata([(10, 40, 80, 0), (20, 50, 90, 128)])
        for thickness in (1, 200):
            with self.subTest(thickness=thickness):
                framed, channels = process_image(source, thickness, "#f3bf5b")
                self.assertEqual(framed.size, (2 + 2 * thickness, 1 + 2 * thickness))
                self.assertEqual(framed.getpixel((0, 0)), (243, 191, 91, 255))
                box = (thickness, thickness, thickness + 2, thickness + 1)
                self.assertEqual(framed.crop(box).tobytes(), source.tobytes())
                self.assertEqual([sum(channel) for channel in channels], [2, 2, 2])

    def test_wrong_code_and_previous_challenge_are_rejected(self):
        self.begin()
        with patch("app.secrets.choice", return_value="4"):
            wrong = self.submit(code="22222")
        self.assertEqual(wrong.status_code, 400)
        self.assertNotIn(b"histogram-data", wrong.data)
        self.assertEqual(self.submit().status_code, 400)

    def test_expired_and_missing_code_are_rejected(self):
        self.assertEqual(self.submit().status_code, 400)
        self.begin()
        with self.client.session_transaction() as user_session:
            nonce, digest, issued = user_session["captcha"]
            user_session["captcha"] = (nonce, digest, issued - 301)
        self.assertEqual(self.submit().status_code, 400)

    def test_invalid_thickness_and_color(self):
        for value in ("0", "201", "-1", "12.5"):
            with self.subTest(thickness=value):
                self.begin()
                self.assertEqual(self.submit(thickness=value).status_code, 400)
        self.begin()
        self.assertEqual(self.submit(color="yellow").status_code, 400)

    def test_invalid_oversized_and_missing_files(self):
        for image, expected in (
            ((io.BytesIO(b"not an image"), "fake.png"), 400),
            ((io.BytesIO(), ""), 400),
            ((io.BytesIO(b"x" * (MAX_FILE_BYTES + 1)), "large.png"), 413),
        ):
            self.begin()
            self.assertEqual(self.submit(image=image).status_code, expected)

    def test_jpeg_exif_orientation_and_webp(self):
        for format_name, width, height in (("JPEG", 4, 2), ("WEBP", 2, 4)):
            with self.subTest(format=format_name):
                contents = io.BytesIO()
                image = Image.new("RGB", (2, 4), "#a96949")
                if format_name == "JPEG":
                    exif = image.getexif()
                    exif[274] = 6
                    image.save(contents, format=format_name, exif=exif)
                else:
                    image.save(contents, format=format_name)
                contents.seek(0)
                self.begin()
                response = self.submit(image=(contents, "photo." + format_name.lower()))
                self.assertEqual(response.status_code, 200)
                self.assertIn(f"{width} × {height}".encode(), response.data)

    def test_animation_and_decompression_bomb_warning(self):
        large = io.BytesIO()
        Image.new("RGB", (3000, 2001)).save(large, format="PNG")
        large.seek(0)
        self.begin()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            response = self.submit(image=(large, "large.png"))
        self.assertEqual(response.status_code, 400)
        bomb_warnings = [w for w in caught if issubclass(w.category, Image.DecompressionBombWarning)]
        self.assertEqual(bomb_warnings, [])

        animated = io.BytesIO()
        Image.new("RGB", (2, 2), "white").save(
            animated,
            format="PNG",
            save_all=True,
            append_images=[Image.new("RGB", (2, 2), "black")],
            duration=50,
        )
        animated.seek(0)
        self.begin()
        self.assertEqual(self.submit(image=(animated, "animation.png")).status_code, 400)

    def test_files_table_records_uploads_in_sqlite(self):
        empty = self.client.get("/files")
        self.assertEqual(empty.status_code, 200)
        self.assertIn("Файлы ещё не загружались".encode(), empty.data)

        self.begin()
        self.assertEqual(self.submit().status_code, 200)

        page = self.client.get("/files")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"example.png", page.data)
        self.assertIn("20\u00a0507\u00a0Б".encode(), page.data)
        self.assertIn(b"UTC", page.data)

    def test_verify_endpoint_returns_matching_sha256_hash(self):
        response = self.client.get("/verify")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn(VERIFY_TOKEN, body)
        self.assertIn(date.today().isoformat(), body)
        expected_hash = hashlib.sha256(normalize_html(body).encode("utf-8")).hexdigest()
        self.assertEqual(response.headers.get("X-Verify-Hash"), expected_hash)
        self.assertRegex(expected_hash, r"^[0-9a-f]{64}$")

    def test_secret_key_shared_locally_and_required_in_production(self):
        with tempfile.TemporaryDirectory() as tmp:
            instance = Path(tmp)
            with patch.dict(os.environ, {}, clear=True):
                first = resolve_secret_key(instance)
                second = resolve_secret_key(instance)
            self.assertEqual(first, second)
            self.assertEqual(len(first), 64)

            with patch.dict(os.environ, {"RENDER": "true"}, clear=True):
                with self.assertRaises(RuntimeError):
                    resolve_secret_key(instance)

            with patch.dict(os.environ, {"RENDER": "true", "SECRET_KEY": "prod-secret"}, clear=True):
                self.assertEqual(resolve_secret_key(instance), "prod-secret")


if __name__ == "__main__":
    unittest.main()
