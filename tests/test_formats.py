import pytest
from PIL import Image
from PySide6.QtGui import QImageReader


@pytest.mark.parametrize(
    "kind,animated", [("png", False), ("gif", True), ("webp", True), ("webp", False)]
)
def test_images(qapp, tmp_path, kind, animated):
    assert kind.encode() in [bytes(s) for s in QImageReader.supportedImageFormats()]
    path = tmp_path / f"sample.{kind}"
    frames = []
    for color in ("red", "blue"):
        frame = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        frame.paste(color, (0, 0, 12, 12))
        frames.append(frame)
    options = (
        {"save_all": True, "append_images": frames[1:], "duration": [100, 200], "loop": 0}
        if animated
        else {}
    )
    frames[0].save(path, **options)
    reader = QImageReader(str(path))
    first = reader.read()
    assert first.hasAlphaChannel() and first.pixelColor(25, 25).alpha() == 0
    if animated:
        assert reader.nextImageDelay() == 100
        assert reader.read().pixelColor(4, 4).blue() > 200
        assert reader.nextImageDelay() == 200
