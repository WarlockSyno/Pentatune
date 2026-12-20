"""Synthetic twin of ticket 01's fixture-backed checks (marker `synth_twin`, see tests/conftest.py):
`;mpassmfile` -> platform resolution on an invented tune, so the behaviour is covered on CI too."""
import pytest

from tsmec import platform as P
from tsmec.cal.parser import CalFile


def test_a_synth_tune_is_refused_without_the_tag_and_resolves_with_it(tmp_path):
    import synth

    plain = synth.write_synth_mpt(tmp_path / "plain.mpt", synth.LF)
    cal = CalFile.load(plain)
    assert P.ASSMFILE_TAG not in cal.header          # the invented tune carries no platform tag
    with pytest.raises(P.UnknownPlatformError) as exc:
        P.platform_for_header(cal.header)
    assert P.ASSMFILE_TAG in str(exc.value)          # and the refusal says so, naming the tag

    tagged = synth.write_synth_mpt(tmp_path / "tagged.mpt", synth.LF,
                                   header={**synth.HEADER, P.ASSMFILE_TAG: "T-SMEC_v19.asm"})
    assert P.platform_for_header(CalFile.load(tagged).header) is P.TSMEC_V19
