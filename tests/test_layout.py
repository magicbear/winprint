import pytest
from PIL import Image

from server.documents import DocumentError, page_ranges
from server.layout import Rect, Settings, Sheet, landscape_for, place, rasterize


@pytest.mark.parametrize("text,pages", [("", [1, 2, 3, 4, 5]), ("3-5, 1,3", [1, 3, 4, 5])])
def test_page_ranges(text, pages):
    assert page_ranges(text, 5) == pages


@pytest.mark.parametrize("text", ["0", "6", "4-2", "1,,2", "1-", "a"])
def test_invalid_ranges(text):
    with pytest.raises(DocumentError):
        page_ranges(text, 5)


def test_fit_fill_actual_and_margin():
    sheet = Sheet(100, 100, Rect(5, 5, 90, 90))
    settings = Settings(paper_id=9, margin_mm=5)
    assert landscape_for((100, 50), settings)
    assert place((100, 50), sheet, settings) == (Rect(10, 30, 80, 40), Rect(10, 10, 80, 80))
    fill = settings.model_copy(update={"fit": "fill"})
    assert place((100, 50), sheet, fill)[0] == Rect(-30, 10, 160, 80)
    actual = settings.model_copy(update={"fit": "actual", "align": "top-left"})
    assert place((100, 50), sheet, actual)[0] == Rect(10, 10, 100, 50)
    with Image.new("RGB", (100, 50)) as image:
        raster, x, y = rasterize(image, place((100, 50), sheet, fill), 1, 1)
        with raster:
            assert (raster.size, x, y) == ((80, 80), 10, 10)
    with pytest.raises(ValueError, match="边距"):
        place((100, 50), sheet, settings.model_copy(update={"margin_mm": 45}))
