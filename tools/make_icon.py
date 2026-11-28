"""Build phosphorous/assets/logo.ico from logo.png (run after replacing the logo).

    python tools/make_icon.py            # uses phosphorous/assets/logo.png
    python tools/make_icon.py my.png     # copies my.png in as the new logo first
"""
import shutil
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ASSETS = Path(__file__).resolve().parents[1] / "phosphorous" / "assets"


def placeholder(size: int = 256) -> Image.Image:
    """A soft phosphor-green glow - stand-in until the real logo arrives."""
    s = size
    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(glow)
    d.ellipse([s * .14, s * .14, s * .86, s * .86], fill=(70, 255, 150, 170))
    glow = glow.filter(ImageFilter.GaussianBlur(s * .07))
    core = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(core)
    d.ellipse([s * .27, s * .27, s * .73, s * .73], fill=(150, 255, 195, 255))
    d.ellipse([s * .38, s * .36, s * .54, s * .52], fill=(235, 255, 240, 255))
    return Image.alpha_composite(glow, core)


def main() -> None:
    png = ASSETS / "logo.png"
    if len(sys.argv) > 1:
        shutil.copyfile(sys.argv[1], png)
    if not png.exists():
        placeholder().save(png)
    img = Image.open(png).convert("RGBA")
    img.save(ASSETS / "logo.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote", ASSETS / "logo.ico")


if __name__ == "__main__":
    main()
