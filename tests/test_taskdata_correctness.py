import xml.etree.ElementTree as ET

from src.services.taskdata_service import _build_taskdata_xml


def test_taskdata_xml_encodes_mass_rate_in_ddi_0006_units():
    xml = _build_taskdata_xml(
        field_name='Field A & B <North> "1"',
        field_id=1,
        zones=[{"name": "Low", "rate": 150.25}],
        product_name='Urea "46%" & S',
        farm_name="Farm & Sons",
        grid_meta={
            "cols": 2,
            "rows": 3,
            "lat": 48.0,
            "lon": 18.0,
            "lat_res": 0.0001,
            "lon_res": 0.0001,
        },
    )
    root = ET.fromstring(xml)

    assert root.find(".//PFD").attrib["C"] == 'Field A & B <North> "1"'
    assert root.find(".//PDT").attrib["B"] == 'Urea "46%" & S'
    assert root.find(".//FRM").attrib["B"] == "Farm & Sons"
    pdv = root.find(".//TZN[@A='1']/PDV[@A='0006']")
    vpn = root.find(".//VPN")
    assert int(pdv.attrib["B"]) == 15025
    assert (int(pdv.attrib["B"]) + int(vpn.attrib["B"])) * float(vpn.attrib["C"]) == 150.25
