"""Flask application for laboratory assignment 1, variant 16."""

import base64
from contextlib import closing
import hashlib
import hmac
import io
import logging
import os
import re
import secrets
import sqlite3
import time
import warnings
from datetime import date, datetime, timezone
from pathlib import Path

from flask import Flask, make_response, render_template, request, session
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError
from werkzeug.exceptions import RequestEntityTooLarge

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 6_000_000
MAX_BORDER = 200
CAPTCHA_SECONDS = 300
FORMATS = ("JPEG", "PNG", "WEBP")
VERIFY_TOKEN = "TUSUR-GOGLOV-20261219-549E3C99"

# Enforce the pixel ceiling at Pillow level so DecompressionBombWarning/Error triggers early.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS

logger = logging.getLogger(__name__)


def resolve_secret_key(instance_path: Path) -> str:
    """Return SECRET_KEY from environment or a shared local key file for multi-worker dev."""
    env_key = os.environ.get("SECRET_KEY", "").strip()
    if env_key:
        return env_key

    if os.environ.get("RENDER") == "true" or os.environ.get("REQUIRE_SECRET_KEY") == "1":
        raise RuntimeError("SECRET_KEY environment variable must be set in production.")

    instance_path.mkdir(parents=True, exist_ok=True)
    key_file = instance_path / ".secret_key"
    try:
        fd = os.open(str(key_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        key = key_file.read_text(encoding="utf-8").strip()
        if not key:
            key = secrets.token_hex(32)
            key_file.write_text(key, encoding="utf-8")
    else:
        key = secrets.token_hex(32)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(key)

    logger.warning(
        "SECRET_KEY is not set; using shared local key file %s. "
        "Set SECRET_KEY explicitly in production.",
        key_file,
    )
    return key


app = Flask(__name__)
app.config.update(
    SECRET_KEY=resolve_secret_key(Path(app.instance_path)),
    DATABASE_PATH=os.environ.get("UPLOAD_DB_PATH")
    or str(Path(app.instance_path) / "uploads.db"),
    MAX_CONTENT_LENGTH=MAX_FILE_BYTES + 64 * 1024,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE") == "1",
)


def get_db_connection() -> sqlite3.Connection:
    db_path = Path(app.config["DATABASE_PATH"])
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with closing(get_db_connection()) as conn:
        with conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS uploaded_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filename TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    uploaded_at TEXT NOT NULL
                )
                """
            )


def record_upload(filename: str, size_bytes: int) -> None:
    init_db()
    uploaded_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    with closing(get_db_connection()) as conn:
        with conn:
            conn.execute(
                "INSERT INTO uploaded_files (filename, size_bytes, uploaded_at) VALUES (?, ?, ?)",
                (filename, size_bytes, uploaded_at),
            )


def list_uploads() -> list[dict]:
    init_db()
    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            "SELECT id, filename, size_bytes, uploaded_at FROM uploaded_files ORDER BY id DESC"
        ).fetchall()
    return [
        {
            "id": row["id"],
            "filename": row["filename"],
            "size_bytes": row["size_bytes"],
            "size_display": format_file_size(row["size_bytes"]),
            "uploaded_at": row["uploaded_at"],
        }
        for row in rows
    ]


def format_file_size(size_bytes: int) -> str:
    grouped = f"{size_bytes:,}".replace(",", "\u00a0")
    if size_bytes < 1024:
        return f"{grouped}\u00a0Б"
    if size_bytes < 1024 * 1024:
        kb = f"{size_bytes / 1024:.1f}".replace(".", ",")
        return f"{kb}\u00a0КБ ({grouped}\u00a0Б)"
    mb = f"{size_bytes / (1024 * 1024):.2f}".replace(".", ",")
    return f"{mb}\u00a0МБ ({grouped}\u00a0Б)"


def normalize_html(html: str) -> str:
    """Приводит HTML к каноническому виду для хэширования.

    Правила нормализации:
    1. Убираем пробелы в начале и конце каждой строки (strip)
    2. Убираем пустые строки
    3. Заменяем все последовательности пробелов на один пробел
    4. Объединяем строки одинарным \n
    """
    lines = [line.strip() for line in html.split("\n")]
    lines = [line for line in lines if line]
    lines = [re.sub(r"\s+", " ", line) for line in lines]
    return "\n".join(lines)


def png_uri(image: Image.Image) -> str:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def captcha_digest(nonce: str, answer: str) -> str:
    return hmac.new(
        app.secret_key.encode("utf-8"),
        f"{nonce}:{answer}".encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def new_captcha() -> str:
    # Store a keyed digest, keeping the digits out of the client-side session.
    answer = "".join(secrets.choice("23456789") for _ in range(5))
    nonce = secrets.token_hex(16)
    session["captcha"] = (nonce, captcha_digest(nonce, answer), time.time())
    image = Image.new("RGB", (214, 62), "#e9efed")
    draw = ImageDraw.Draw(image)
    for _ in range(180):
        draw.point((secrets.randbelow(214), secrets.randbelow(62)), fill="#789691")
    font = ImageFont.load_default(size=35)
    for i, digit in enumerate(answer):
        draw.text((20 + i * 38, 6 + secrets.randbelow(10)), digit, "#173a38", font=font)
    for _ in range(4):
        draw.line((0, secrets.randbelow(62), 214, secrets.randbelow(62)), fill="#9ab2ad")
    return png_uri(image)


def valid_captcha(answer: str) -> bool:
    # Replace this challenge on the next rendered page, including after errors.
    challenge = session.pop("captcha", None)
    if not challenge or not re.fullmatch(r"[2-9]{5}", answer.strip()):
        return False
    nonce, expected, issued = challenge
    return (
        0 <= time.time() - issued <= CAPTCHA_SECONDS
        and hmac.compare_digest(expected, captcha_digest(nonce, answer.strip()))
    )


def load_image(upload) -> tuple[Image.Image, str, int]:
    if upload is None or not upload.filename:
        raise ValueError("Выберите изображение.")
    content = upload.stream.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise RequestEntityTooLarge()
    safe_name = Path(upload.filename).name.strip() or "image"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content), formats=FORMATS) as image:
                if image.width * image.height > MAX_PIXELS:
                    raise ValueError("Изображение должно содержать не более 6 млн пикселей.")
                if getattr(image, "is_animated", False):
                    raise ValueError("Выберите статичное изображение без анимации.")
                oriented = ImageOps.exif_transpose(image)
                # Preserve transparency when present and normalize other image modes.
                transparent = "A" in oriented.getbands() or "transparency" in oriented.info
                converted = oriented.convert("RGBA" if transparent else "RGB")
                return converted, safe_name, len(content)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ValueError("Изображение должно содержать не более 6 млн пикселей.") from None
    except (UnidentifiedImageError, OSError, SyntaxError):
        raise ValueError("Файл не удалось открыть. Загрузите исправный JPEG, PNG или WebP.") from None


def process_image(source: Image.Image, thickness: int, color: str):
    # Count each RGB level on the original before adding any frame pixels.
    histogram = source.convert("RGB").histogram()
    channels = [histogram[start : start + 256] for start in (0, 256, 512)]
    framed = ImageOps.expand(source, border=thickness, fill=color)
    return framed, channels


def page(*, error=None, status=200, result=None, thickness="24", color="#f3bf5b"):
    return render_template(
        "index.html",
        captcha=new_captcha(),
        error=error,
        result=result,
        thickness=thickness,
        color=color,
        max_border=MAX_BORDER,
    ), status


@app.after_request
def prevent_result_caching(response):
    if request.endpoint in {"index", "files", "verify"}:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(RequestEntityTooLarge)
def file_too_large(_error):
    return page(error="Размер файла превышает 8 МБ. Выберите файл меньшего размера.", status=413)


@app.route("/", methods=["GET", "POST"])
def index():
    if request.method == "GET":
        return page()

    thickness = request.form.get("thickness", "").strip()
    color = request.form.get("color", "").strip()
    color_is_valid = re.fullmatch(r"#[0-9a-fA-F]{6}", color)
    form_values = {"thickness": thickness, "color": color if color_is_valid else "#f3bf5b"}
    try:
        if not valid_captcha(request.form.get("captcha", "")):
            raise ValueError("Код с картинки неверен или истёк. Введите новый код и снова выберите файл.")
        if not re.fullmatch(r"[0-9]{1,3}", thickness) or not 1 <= int(thickness) <= MAX_BORDER:
            raise ValueError(f"Толщина рамки должна быть целым числом от 1 до {MAX_BORDER} пикселей.")
        if not color_is_valid:
            raise ValueError("Выберите допустимый цвет рамки.")
        source, filename, size_bytes = load_image(request.files.get("image"))
    except ValueError as error:
        return page(error=str(error), status=400, **form_values)

    record_upload(filename, size_bytes)
    framed, channels = process_image(source, int(thickness), color)
    preview = source.copy()
    preview.thumbnail((900, 900), Image.Resampling.LANCZOS)
    return page(
        **form_values,
        result={
            "original": png_uri(preview),
            "framed": png_uri(framed),
            "original_size": source.size,
            "framed_size": framed.size,
            "pixels": f"{source.width * source.height:,}".replace(",", "\u00a0"),
            "channels": channels,
        },
    )


@app.route("/files")
def files():
    return render_template("files.html", uploads=list_uploads())


@app.route("/verify")
def verify():
    today = date.today().isoformat()
    html = (
        "<!doctype html>\n"
        '<html lang="ru">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        "  <title>Verification</title>\n"
        "</head>\n"
        "<body>\n"
        "  <h1>Verification</h1>\n"
        f"  <p>Token: {VERIFY_TOKEN}</p>\n"
        f"  <p>Date: {today}</p>\n"
        "</body>\n"
        "</html>\n"
    )
    normalized = normalize_html(html)
    body_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    response = make_response(html)
    response.headers["X-Verify-Hash"] = body_hash
    return response


init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
