"""P0: 单次请求的图片体积预算（防御网关 413）。"""

from __future__ import annotations

from backend.core.legacy.agent import (
    _MAX_REQUEST_IMAGE_BYTES,
    _select_images_within_budget,
)


def test_budget_constant_is_ten_mib():
    assert _MAX_REQUEST_IMAGE_BYTES == 10 * 1024 * 1024


def test_keeps_all_when_within_budget():
    images = ["a" * 100, "b" * 100]
    kept, dropped = _select_images_within_budget(images, 10_000)
    assert kept == images
    assert dropped == 0


def test_drops_oldest_first_and_keeps_newest():
    images = ["o" * 6000, "n" * 6000]
    kept, dropped = _select_images_within_budget(images, 6500)
    assert kept == [images[1]]
    assert dropped == 1


def test_keeps_newest_even_if_over_budget_alone():
    images = ["x" * 20_000]
    kept, dropped = _select_images_within_budget(images, 1000)
    assert kept == images
    assert dropped == 0


def test_empty_list():
    assert _select_images_within_budget([], 1000) == ([], 0)
