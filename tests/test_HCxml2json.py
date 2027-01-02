"""Tests for the XML to JSON conversion."""

from HCxml2json import xml2json

FEATURES = """<featureMappingFile>
  <featureDescription />
  <featureDescription>
    <feature refUID="0001">BSH.Common.Status.OperationState</feature>
    <feature refUID="0002">BSH.Common.Status.Other</feature>
  </featureDescription>
  <errorDescription />
  <enumDescriptionList>
    <enumDescription refENID="0203" enumKey="BSH.Common.EnumType.OperationState">
      <enumMember refValue="0">Inactive</enumMember>
      <enumMember refValue="1">Ready</enumMember>
      <enumMember refValue="3">Run</enumMember>
    </enumDescription>
  </enumDescriptionList>
</featureMappingFile>"""

DESCRIPTION = """<device>
  <description><type>Hood</type></description>
  <statusList>
    <status uid="0001" enumerationType="1019" />
    <status uid="0002" enumerationType="2000" />
  </statusList>
  <enumerationTypeList>
    <enumerationType enid="1019" subsetOf="1018">
      <enumeration value="3" />
    </enumerationType>
    <enumerationType enid="1018" subsetOf="0203">
      <enumeration value="0" />
      <enumeration value="3" />
    </enumerationType>
  </enumerationTypeList>
  <pairableDeviceTypes />
</device>"""


def test_enum_subset_takes_names_from_its_parent():
    features = xml2json(FEATURES, DESCRIPTION)["features"]

    assert features[1]["values"] == {3: "Run"}
    # an enumeration nothing defines is skipped instead of raising KeyError
    assert "values" not in features[2]
