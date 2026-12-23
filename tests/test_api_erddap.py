"""Network test for the generic ERDDAP provider (issue #147).

Offline tests (identifiers, longitudes, error handling) are in
``test_erddap.py``.
"""

import pytest

import geoextent.lib.extent as geoextent
from conftest import NETWORK_SKIP_EXCEPTIONS

pytestmark = pytest.mark.network  # every test here needs the internet


def test_erddap_metadata_only_extraction():
    """Provider sample test: a fixed mooring at the Azores (EMSO ERIC)."""
    try:
        result = geoextent.from_remote(
            "https://erddap.emso.eu/erddap/tabledap/"
            "EMSO-AZORES_SBE53_East_2016_2017.html",
            bbox=True,
            tbox=True,
        )
    except NETWORK_SKIP_EXCEPTIONS as e:
        pytest.skip(f"Network error: {e}")

    # Native EPSG:4326 order [minlat, minlon, maxlat, maxlon]
    assert result["envelope"] == pytest.approx([37.2831, -32.08088, 37.2831, -32.08088])
    assert result["tbox"] == ["2016-08-30", "2017-07-24"]
