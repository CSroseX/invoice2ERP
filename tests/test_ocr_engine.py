"""The strip version of EasyOCR's text detector must match the original network.

Needs torch and EasyOCR (requirements-full.txt); skipped where they are not installed.
Random weights are enough: the two versions have to agree for any weights, so no model
is downloaded.
"""
import pytest

torch = pytest.importorskip("torch")
craft = pytest.importorskip("easyocr.craft")

from src.ocr_engine import _in_strips, _limit_detector_memory


@pytest.mark.parametrize("height,width", [(640, 96), (608, 128), (288, 64), (32, 64)])
def test_strip_detector_matches_the_original(height, width):
    torch.manual_seed(0)
    net = craft.CRAFT(pretrained=False).eval()
    page = torch.rand(1, 3, height, width)
    with torch.no_grad():
        expected, _ = net(page.clone())
        _limit_detector_memory(net)
        actual, _ = net(page.clone())
    assert actual.shape == expected.shape
    assert torch.allclose(actual, expected, atol=1e-4, rtol=1e-4)


def test_strips_need_context_rows():
    """Guards the check above: without enough context rows the result would differ."""
    torch.manual_seed(0)
    conv = torch.nn.Conv2d(1, 1, 3, padding=1)
    x = torch.rand(1, 1, 64, 8)
    with torch.no_grad():
        whole = conv(x)
        assert torch.allclose(_in_strips(conv, [x], rows=16, pad=1), whole, atol=1e-6)
        assert not torch.allclose(_in_strips(conv, [x], rows=16, pad=0), whole, atol=1e-6)
