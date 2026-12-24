"""The brand images follow Home Assistant's rules and every image the README shows exists.

Rules (home-assistant/brands): PNG, transparent, trimmed to the subject, a square icon of 256 px
(512 px at @2x) and a logo whose shortest side is 128-256 px (256-512 px at @2x). The dark_
variants are for dark backgrounds. Custom integrations ship them in their own ``brand`` folder.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).parent.parent
BRAND = ROOT / "custom_components" / "predictive_heating" / "brand"

ICONS = {"icon.png": 256, "icon@2x.png": 512}
LOGOS = {
    "logo.png": (128, 256),
    "logo@2x.png": (256, 512),
    "dark_logo.png": (128, 256),
    "dark_logo@2x.png": (256, 512),
}


def test_every_brand_file_is_present_and_not_a_symlink() -> None:
    for name in (*ICONS, *LOGOS):
        path = BRAND / name
        assert path.is_file(), f"missing {path.relative_to(ROOT)}"
        assert not path.is_symlink(), f"{name} must not be a symlink"


@pytest.mark.parametrize("name", [*ICONS, *LOGOS])
def test_image_is_a_transparent_trimmed_png(name: str) -> None:
    with Image.open(BRAND / name) as image:
        assert image.format == "PNG"
        alpha = image.convert("RGBA").getchannel("A")
        assert alpha.getpixel((0, 0)) == 0, "the corner must be transparent, not a coloured background"
        assert alpha.getbbox() == (0, 0, *image.size), "empty space around the subject: trim the image"


@pytest.mark.parametrize(("name", "side"), ICONS.items())
def test_icon_is_square_with_the_required_size(name: str, side: int) -> None:
    with Image.open(BRAND / name) as image:
        assert image.size == (side, side)


@pytest.mark.parametrize(("name", "shortest"), LOGOS.items())
def test_logo_is_landscape_with_the_required_shortest_side(name: str, shortest: tuple[int, int]) -> None:
    with Image.open(BRAND / name) as image:
        width, height = image.size
        assert width > height, "the logo is landscape"
        assert shortest[0] <= height <= shortest[1]


def test_dark_logo_differs_from_the_light_logo() -> None:
    assert (BRAND / "dark_logo.png").read_bytes() != (BRAND / "logo.png").read_bytes()


def test_readme_images_exist() -> None:
    sources = re.findall(r'src="([^"]+)"', (ROOT / "README.md").read_text(encoding="utf-8"))
    local = [source for source in sources if not source.startswith(("http://", "https://"))]
    assert local, "the README shows the brand banner and diagrams"
    for source in local:
        assert (ROOT / source).is_file(), f"README.md shows {source}, which does not exist"
