from tsmec.analysis.report import load_log

MPL = """<?xml version="1.0" encoding="utf-8"?>
<clsLogFileLayout xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <cfgVer>3</cfgVer>
  <progVer>2.0.0</progVer>
  <ConfigLayout>
    <clsGauge><GaugeType>dial</GaugeType><GaugeShortName>RPM</GaugeShortName><EcuSize>1</EcuSize>
      <ECUMinValue>0</ECUMinValue><ECUMaxValue>8160</ECUMaxValue><DisplayValueConstant>0</DisplayValueConstant>
      <AnalogPort>none</AnalogPort></clsGauge>
    <clsGauge><GaugeType>afr</GaugeType><GaugeShortName>AFR</GaugeShortName><EcuSize>1</EcuSize>
      <ECUMinValue>-14.7</ECUMinValue><ECUMaxValue>29.4</ECUMaxValue><DisplayValueConstant>0</DisplayValueConstant>
      <AnalogPort>none</AnalogPort><AfrParms>60,55,3.793,55,.740_Regular,2.5</AfrParms></clsGauge>
    <clsGauge><GaugeType>dial</GaugeType><GaugeShortName>Wideband</GaugeShortName><EcuSize>2</EcuSize>
      <ECUMinValue>7.35</ECUMinValue><ECUMaxValue>22.39</ECUMaxValue><DisplayValueConstant>0</DisplayValueConstant>
      <AnalogPort>Analog 1</AnalogPort></clsGauge>
  </ConfigLayout>
  <SampleRate>50</SampleRate>
  <DataLayout>
    <string>10/08/2026 12:00:00.000,100,85,512,12.1</string>
    <string>10/08/2026 12:00:00.250,110,90,520,12.0</string>
  </DataLayout>
</clsLogFileLayout>
"""


def test_reads_mp_scan_log(tmp_path):
    p = tmp_path / "pull.mpl"
    p.write_text(MPL)
    header, rows = load_log(p)
    assert header["source"] == "MP Scan" and len(rows) == 2
    r = rows[1]
    assert r["t"] == 0.25
    assert abs(r["RPM"] - 110 / 255 * 8160) < 1e-9
    assert abs(r["MAP"] - (90 / 255 * 44.1 - 14.7 + 14.7)) < 1e-9      # gauge psi -> absolute
    assert abs(r["WBAFR"] - (520 / 1023 * (22.39 - 7.35) + 7.35)) < 1e-9
    assert r["CalcAFR"] == 12.0 and "AFRatio" not in r


def test_refuses_entities(tmp_path):
    import pytest
    p = tmp_path / "x.mpl"
    p.write_text('<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "y">]><clsLogFileLayout/>')
    with pytest.raises(ValueError):
        load_log(p)
