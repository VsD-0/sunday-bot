"""Рендеринг PNG-сертификата экзамена (PIL, без зависимостей от бота и БД)."""

import tempfile


def _cert_font(size: int, bold: bool = False) -> None:
    """Подбирает шрифт для сертификата с откатом на встроенный."""
    from PIL import ImageFont
    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
    ]
    for p in paths:
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            # намеренно: шрифт не найден — пробуем следующий кандидат
            continue
    return ImageFont.load_default()


def render_certificate_png(name, score, total, percent, grade, date_str, learned, streak) -> str:
    """Рисует PNG-сертификат экзамена и возвращает путь к файлу."""
    from PIL import Image, ImageDraw
    W, H = 1200, 850
    BG, GOLD, JADE, VERM, TEXT, HINT = (13, 18, 32), (245, 196, 81), (79, 209, 165), (232, 84, 75), (244, 237, 224), (147, 160, 192)
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([30, 30, W - 30, H - 30], outline=GOLD, width=6)
    d.rectangle([48, 48, W - 48, H - 48], outline=JADE, width=2)

    def center(y, text, font, fill):
        w = d.textlength(text, font=font)
        d.text(((W - w) / 2, y), text, font=font, fill=fill)

    center(80, "SUNDAY · КОРЕЙСКИЙ ЯЗЫК", _cert_font(26, True), GOLD)
    center(130, "СЕРТИФИКАТ", _cert_font(72, True), TEXT)
    center(215, "о прохождении итогового экзамена", _cert_font(28), HINT)
    center(290, f"Выдан: {name}", _cert_font(40, True), TEXT)
    center(360, f"{score:g} / {total}", _cert_font(96, True), GOLD)
    center(480, f"{percent}%  ·  {grade}", _cert_font(44, True), JADE)
    center(560, f"Выучено слов: {learned}   ·   Стрик: {streak} дн.", _cert_font(30), HINT)
    center(615, date_str, _cert_font(28), HINT)
    cx, cy, r = W - 190, H - 190, 92
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=VERM, width=6)
    d.ellipse([cx - r + 14, cy - r + 14, cx + r - 14, cy + r - 14], outline=VERM, width=2)
    pw = d.textlength(f"{percent}%", font=_cert_font(44, True))
    d.text((cx - pw / 2, cy - 30), f"{percent}%", font=_cert_font(44, True), fill=GOLD)
    sw = d.textlength("EXAM", font=_cert_font(22, True))
    d.text((cx - sw / 2, cy + 22), "EXAM", font=_cert_font(22, True), fill=VERM)
    center(H - 90, "@sunday_vsd_bot", _cert_font(22), HINT)
    path = tempfile.NamedTemporaryFile(delete=False, suffix=".png").name
    img.save(path, "PNG")
    return path
