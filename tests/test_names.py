from tsmec.cal import names
from tsmec.cal.parser import CalFile


def test_humanize_and_placeholders():
    assert names.humanize("TempSwitchPointForCurveAHoldDecay") == "Temp switch point for curve A hold decay"
    assert names.humanize("NoCellUpdateAboveThisMAP") == "No cell update above this MAP"
    assert names.is_placeholder("Detailed Description3")
    assert names.is_placeholder("AutoCalMapCellBoundary1", "AutoCalMapCellBoundary1")
    assert not names.is_placeholder("Fuel at Full Throttle.")


def test_every_table_gets_a_readable_name_and_description(car_mpt):
    cal = CalFile.load(car_mpt)
    for t in cal.tables:
        assert names.display_name(t).strip()
        doc = names.description(t)
        assert doc.text.strip() and not names.is_placeholder(doc.text)
