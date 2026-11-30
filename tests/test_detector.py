"""The real OCR model on the synthetic pages, with the network cut off (conftest)."""

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from phosphorus import detector as D

PAGES = Path(__file__).parent / "fixtures" / "pages"


@pytest.fixture(scope="module")
def det():
    d = D.Detector()
    d.warm_up()  # the model ships with the app: loads with no network
    return d


def _page(name):
    return np.asarray(Image.open(PAGES / name).convert("RGB"))


def test_reads_pages_offline(det):
    labels = json.loads((PAGES / "labels.json").read_text())
    for name in ("Q3.png", "Q8.png"):
        got = det.detect(_page(name))
        assert got is not None and got.question == labels[name]["question"]
        assert got.status == labels[name]["status"]


def test_next_question_in_the_same_place_reads_just_the_header_and_tag(det, monkeypatch):
    img = _page("Q12.png")
    first = det.detect(img)
    h, w = img.shape[:2]
    calls = []
    real = det._rec
    monkeypatch.setattr(det, "_rec", lambda crops: calls.append(len(crops)) or real(crops))
    again = det.detect(img, first.rois(w, h), hint=[first.tag_box, first.question_box])
    assert again.key() == first.key()
    assert calls == [2]  # one read of two boxes, nothing else
    calls.clear()
    again = det.detect(img, hint=[first.tag_box, first.question_box])  # whole-screen read
    assert again.key() == first.key() and calls == [2]


def test_short_and_long_text_are_read_separately(det, monkeypatch):
    calls = []

    class Eng:
        def text_rec(self, crops, _):
            calls.append([c.shape[1] for c in crops])
            return [(str(c.shape[1]), 0.9) for c in crops], 0

    monkeypatch.setattr(det, "_get_engine", lambda: Eng())
    crops = [np.zeros((30, w, 3), np.uint8) for w in (90, 2000, 120, 60)]
    out = det._rec(crops)
    assert [t for t, _ in out] == ["90", "2000", "120", "60"]  # in the order given
    assert sorted(map(sorted, calls)) == [[60, 90, 120], [2000]]


def test_anchor_boxes_first():
    rects = [(0, 0, 50, 10), (100, 0, 160, 12), (170, 0, 200, 12), (0, 50, 80, 60)]
    header = (100, 0, 200, 12)  # read last time as one line; now in two pieces
    best, more = D._at([header], rects)
    assert best == [1] and more == [2]
