"""Generate synthetic CBT review pages for tests/CI.

They mimic the layout of the real review screen (blue header with
"Question N of M" + "Review Sequence N", the "My Answer : CORRECT/INCORRECT"
tag, options, score box, faint diagonal watermark) but every word is made up,
so they can live in a public repo. Real screenshots stay local in
Sample_Images/ (git-ignored).

    python tools/make_synthetic.py   # writes tests/fixtures/pages/*.png + labels.json
                                     # and tests/fixtures/review/ (Show Answer flow)
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "fixtures" / "pages"
REVIEW = ROOT / "tests" / "fixtures" / "review"
BLUE = (66, 144, 222)       # the picked answer's dot
FAINT_BLUE = (170, 200, 240)  # the right answer after "Show Answer"

FONT_DIRS = [Path("/usr/share/fonts/liberation"), Path("C:/Windows/Fonts")]
FONT_FILES = {
    "reg": ["LiberationSans-Regular.ttf", "arial.ttf"],
    "bold": ["LiberationSans-Bold.ttf", "arialbd.ttf"],
    "italic": ["LiberationSans-Italic.ttf", "ariali.ttf"],
}


def font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    for d in FONT_DIRS:
        for f in FONT_FILES[kind]:
            if (d / f).exists():
                return ImageFont.truetype(str(d / f), size)
    sys.exit("No Liberation Sans / Arial font found")


QUESTIONS = [
    ("A bakery sells 48 muffins in the morning and 3/4 as many in the afternoon.",
     "How many muffins did it sell in total?", ["72", "84", "96", "36", "60"]),
    ("Sam walks 2.4 km to school and takes the bus 5.1 km to the library.",
     "How far does Sam travel altogether?", ["6.5 km", "7.5 km", "7.1 km", "8.0 km", "5.9 km"]),
    ("A rectangle has a perimeter of 30 cm and a width of 6 cm.",
     "What is the area of the rectangle?", ["36", "54", "45", "60", "72"]),
    ("Four friends share 3 pizzas equally and each eats 1/8 extra from a fourth.",
     "Which of the following statements are correct?",
     ["Statement 1 only", "Statement 2 only", "Statement 3 only", "Statements 1 and 3", "Statements 2 and 3"]),
    ("The table shows the number of books borrowed on each weekday.",
     "On which day were exactly 40 books borrowed?", ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]),
    ("A train leaves at 9:45 and arrives 2 hours 35 minutes later.",
     "At what time does the train arrive?", ["11:80", "12:20", "12:10", "11:20", "12:30"]),
    ("Mia has 5 red, 3 blue and 4 green marbles in a bag.",
     "What fraction of the marbles are not blue?", ["1/4", "3/4", "5/12", "7/12", "2/3"]),
    ("The pattern 3, 7, 15, 31 continues in the same way.",
     "What is the next number in the pattern?", ["47", "62", "63", "64", "65"]),
]

# (question, total, status or None = test still running, no tag on screen)
PAGES = [
    (3, 35, "INCORRECT"), (8, 35, "CORRECT"), (12, 35, "INCORRECT"), (19, 35, "CORRECT"),
    (24, 40, "INCORRECT"), (31, 35, "INCORRECT"), (35, 35, "CORRECT"), (9, 35, None),
]


def radio(img: Image.Image, cx: int, cy: int, r: int = 14, dot=None) -> None:
    """A radio button like the real one: grey disc, darker rim, optional dot (anti-aliased)."""
    k = 4
    s = (2 * r + 4) * k
    big = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    c = s / 2
    d.ellipse([c - r * k, c - r * k, c + r * k, c + r * k], fill=(170, 170, 170, 255))
    d.ellipse([c - (r - 2) * k, c - (r - 2) * k, c + (r - 2) * k, c + (r - 2) * k],
              fill=(221, 221, 221, 255))
    if dot:
        h = r * k // 2
        d.ellipse([c - h, c - h, c + h, c + h], fill=dot + (255,))
    small = big.resize((2 * r + 4, 2 * r + 4), Image.LANCZOS)
    img.paste(small, (cx - r - 2, cy - r - 2), small)


# (question, total, status, picked, right, seed)
REVIEW_PAGES = [
    (24, 35, "INCORRECT", 1, 3, 11),
    (31, 35, "INCORRECT", 0, 2, 12),
    (35, 35, "CORRECT", 3, 3, 13),
]


def page(q: int, total: int, status: str | None, seed: int, chosen: int | None = None,
         revealed: int | None = None, button: str = "Show Answer") -> Image.Image:
    """``revealed``: index of the right answer once "Show Answer" was clicked."""
    rnd = random.Random(seed)
    W, H = 980, 650
    img = Image.new("RGB", (W, H), (190, 199, 209))
    d = ImageDraw.Draw(img)
    x0, x1 = 40, W - 40
    d.rectangle([x0, 0, x1, H - 28], fill=(255, 255, 255))

    # faint diagonal watermark
    wm = Image.new("RGBA", (W * 2, H * 2), (0, 0, 0, 0))
    wd = ImageDraw.Draw(wm)
    f_wm = font("bold", 15)
    for yy in range(0, H * 2, 48):
        for xx in range(-200 + (yy // 48 % 2) * 60, W * 2, 190):
            wd.text((xx, yy), "Practice Centre", font=f_wm, fill=(0, 0, 0, 22))
    wm = wm.rotate(12, resample=Image.BICUBIC, center=(W, H)).crop((W // 2, H // 2, W // 2 + W, H // 2 + H))
    img.paste(wm, (0, 0), wm)
    d = ImageDraw.Draw(img)

    # header
    d.rectangle([x0, 0, x1, 46], fill=(36, 116, 186))
    d.rectangle([x0, 0, x0 + 40, 46], fill=(28, 96, 160))
    d.ellipse([x0 + 10, 12, x0 + 26, 28], fill=(255, 255, 255))
    d.rectangle([330, 0, 650, 46], fill=(240, 241, 243))
    navy = (22, 62, 110)
    fq, fn, fo = font("bold", 18), font("bold", 27), font("bold", 18)
    parts = [("Question ", fq, 9), (str(q), fn, 2), (" of ", fo, 9), (str(total), fn, 2)]
    width = sum(d.textlength(t, font=f) for t, f, _ in parts)
    cx = 490 - width / 2 - 14
    for t, f, dy in parts:
        d.text((cx, dy), t, font=f, fill=navy)
        cx += d.textlength(t, font=f)
    for gy in range(3):  # grid icon
        for gx in range(4):
            d.rectangle([cx + 10 + gx * 5, 16 + gy * 5, cx + 13 + gx * 5, 19 + gy * 5], fill=navy)
    fs = font("bold", 8)
    seq = f"Review Sequence {q}"
    d.text((490 - d.textlength(seq, font=fs) / 2 - 14, 33), seq, font=fs, fill=navy)

    d.line([490, 50, 490, H - 70], fill=(220, 220, 220))
    d.text((x1 - 215, 56), "PRACTICE CENTRE", font=font("bold", 11), fill=(150, 150, 150))
    d.text((x1 - 100, 56), "| Review", font=font("italic", 11), fill=(150, 150, 150))

    # result tag
    top = 70
    if revealed is not None:
        fb = font("bold", 14)
        w = d.textlength("Correct Answer", font=fb)
        d.rounded_rectangle([x0 + 34, 52, x0 + 54 + w, 80], 6, fill=(255, 255, 255),
                            outline=(225, 225, 225))
        d.text((x0 + 44, 58), "Correct Answer", font=fb, fill=(20, 20, 20))
        top = 92
    elif status:
        fb = font("bold", 14)
        label, col = "My Answer : ", (40, 40, 40)
        scol = (230, 40, 40) if status == "INCORRECT" else (40, 160, 60)
        w = d.textlength(label, font=fb) + d.textlength(status, font=fb)
        d.rounded_rectangle([x0 + 34, 52, x0 + 54 + w, 80], 6, fill=(255, 255, 255),
                            outline=(225, 225, 225))
        d.text((x0 + 44, 58), label, font=fb, fill=col)
        d.text((x0 + 44 + d.textlength(label, font=fb), 58), status, font=fb, fill=scol)
        top = 92

    stem, ask, opts = QUESTIONS[seed % len(QUESTIONS)]
    fr = font("reg", 12)
    y = top
    words, line = stem.split(), ""
    for wd_ in words:
        if d.textlength(line + " " + wd_, font=fr) > 380:
            d.text((x0 + 42, y), line.strip(), font=fr, fill=(20, 20, 20))
            y += 18
            line = ""
        line += " " + wd_
    d.text((x0 + 42, y), line.strip(), font=fr, fill=(20, 20, 20))

    d.text((530, 92), ask, font=fr, fill=(20, 20, 20))
    pick = rnd.randrange(5)
    chosen = pick if chosen is None else chosen
    for i, o in enumerate(opts):
        oy = 128 + i * 35
        dot = BLUE if i == chosen else None
        if revealed is not None and i == revealed:
            dot = FAINT_BLUE
        radio(img, 545, oy + 13, dot=dot)
        d.text((578, oy + 6), o, font=fr, fill=(20, 20, 20))

    # score box + footer
    fsb = font("bold", 11)
    d.rectangle([800, 490, 925, 540], outline=(190, 205, 220), fill=(232, 240, 248))
    for t, xx in (("TC", 806), ("OC", 832), ("Your Score", 858)):
        d.text((xx, 497), t, font=fsb, fill=(20, 20, 20))
    for t, xx in ((f"{rnd.randrange(10, 90)}%", 805), (f"{rnd.randrange(10, 90)}%", 832),
                  (f"{rnd.randrange(20, total)} / {total}", 868)):
        d.text((xx, 522), t, font=font("reg", 9), fill=(20, 20, 20))
    d.rectangle([x0, 575, x1, H - 28], fill=(228, 234, 245))
    d.rectangle([x1 - 95, 577, x1, H - 30], fill=(255, 255, 255), outline=(220, 220, 220))
    d.text((x1 - 48 - d.textlength(button, font=fsb) / 2, 595), button, font=fsb, fill=(20, 20, 20))
    d.text((440, H - 20), "PRACTICE_CBT", font=font("reg", 10), fill=(90, 90, 90))
    return img


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    labels = {}
    for i, (q, total, status) in enumerate(PAGES):
        name = f"Q{q}.png"
        page(q, total, status, seed=i).save(OUT / name, optimize=True)
        labels[name] = {"question": q, "total": total, "status": status}
    (OUT / "labels.json").write_text(json.dumps(labels, indent=2) + "\n")
    print(f"wrote {len(labels)} pages to {OUT}")

    # A short review for the Show Answer flow (tools/ci_e2e.ps1 clicks through it):
    # each page, then the same page after "Show Answer" (the button says "Hide Answer").
    REVIEW.mkdir(parents=True, exist_ok=True)
    review = {}
    for n, (q, total, status, chosen, right, seed) in enumerate(REVIEW_PAGES, start=1):
        page(q, total, status, seed, chosen=chosen).save(REVIEW / f"R{n}.png", optimize=True)
        page(q, total, status, seed, chosen=chosen, revealed=right, button="Hide Answer").save(
            REVIEW / f"R{n}a.png", optimize=True)
        review[f"R{n}"] = {"question": q, "status": status, "mine": "ABCDE"[chosen],
                           "correct": "ABCDE"[right]}
    (REVIEW / "labels.json").write_text(json.dumps(review, indent=2) + "\n")
    print(f"wrote {len(review)} review pages to {REVIEW}")


LONG = ROOT / "tests" / "fixtures" / "long"


def long_question() -> None:
    """A question taller than the screen, in three parts for tools/ci_e2e.ps1: the
    fixed top (header + tag), the scrolling question pane, the fixed bottom bar."""
    LONG.mkdir(parents=True, exist_ok=True)
    full = page(7, 35, "CORRECT", seed=7, chosen=2)
    full.crop((0, 0, 980, 88)).save(LONG / "top.png", optimize=True)
    full.crop((0, 650 - 60, 980, 650)).save(LONG / "bottom.png", optimize=True)
    rnd = random.Random(7)
    pane = Image.new("RGB", (900, 1700), (255, 255, 255))
    d = ImageDraw.Draw(pane)
    fr, fb = font("reg", 15), font("bold", 15)
    y, n = 12, 0
    while y < pane.height - 40:
        n += 1
        if n % 6 == 0:  # a figure now and then
            h = rnd.randrange(60, 130)
            w = rnd.randrange(160, 420)
            d.rectangle([60, y, 60 + w, y + h], outline=(40, 40, 40), width=2,
                        fill=tuple(rnd.randrange(180, 250) for _ in range(3)))
            d.text((72, y + 10), f"Figure {n // 6}", font=fb, fill=(20, 20, 20))
            y += h + 16
            continue
        words = " ".join(rnd.choice(["the", "tank", "fills", "at", "litres", "per", "minute",
                                     "while", "a", "pipe", "drains", str(rnd.randrange(2, 99))])
                         for _ in range(rnd.randrange(5, 14)))
        d.text((44, y), f"{n}. {words}", font=fr, fill=(20, 20, 20))
        y += rnd.randrange(22, 34)
    d.text((44, pane.height - 32), "END OF QUESTION", font=fb, fill=(200, 30, 30))
    pane.save(LONG / "pane.png", optimize=True)
    print(f"wrote the long question to {LONG}")


if __name__ == "__main__":
    if sys.argv[1:] == ["long"]:
        long_question()
    else:
        main()
        long_question()
