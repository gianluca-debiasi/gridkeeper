"""Grid type labels: composing, parsing legacy labels, the admin text format."""
import pytest

from gridkeeper import gridtypes as gt

CAT = gt.load_catalog(None)


@pytest.mark.parametrize("label, expected", [
    ("Quantifoil R 2/1 Cu 200", {"film": "Quantifoil", "hole": "R 2/1", "metal": "Cu", "mesh": "200"}),
    ("Quantifoil R 1.2/1.3 Cu", {"film": "Quantifoil", "hole": "R 1.2/1.3", "metal": "Cu", "mesh": ""}),
    ("UltrAuFoil R 1.2/1.3", {"film": "UltrAuFoil", "hole": "R 1.2/1.3", "metal": "Au", "mesh": ""}),
    ("Quantifoil R2/1 Au 300", {"film": "Quantifoil", "hole": "R 2/1", "metal": "Au", "mesh": "300"}),
    ("Quantifoil R 2/1 Cu 300 + 2 nm C", {"film": "Quantifoil + 2 nm C", "hole": "R 2/1", "metal": "Cu", "mesh": "300"}),
])
def test_parse_legacy_labels(label, expected):
    assert {k: v for k, v in gt.parse(label, CAT).items() if k != "custom"} == expected


def test_unknown_labels_become_other():
    assert gt.parse("C-flat 2/2 Au", CAT) == {**gt.EMPTY, "film": "Other", "custom": "C-flat 2/2 Au"}
    assert gt.parse("Other", CAT)["film"] == "Other"


def test_compose_roundtrip():
    for label in ("Quantifoil R 2/1 Cu 200", "Quantifoil R 2/1 Cu 300 + 2 nm C", "UltrAuFoil R 1.2/1.3 Au 300"):
        assert gt.compose(gt.parse(label, CAT)) == label
    assert gt.compose({"film": "Other", "custom": "Lacey carbon"}) == "Lacey carbon"


def test_catalog_text_roundtrip():
    text = gt.catalog_to_text(CAT)
    back = gt.catalog_from_text(text["films"], text["holes"], text["metals"], text["meshes"])
    assert back == CAT
    with pytest.raises(ValueError):
        gt.catalog_from_text("", "R 2/1", "Cu", "300")
