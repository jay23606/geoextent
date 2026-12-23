"""The feature list names the supported gazetteers and what they need (#121)."""

import inspect
import json
import re

import pytest

from geoextent.lib.features import get_supported_features, get_supported_features_json
from geoextent.lib.gazetteer import PlacenameExtractor
from geoextent.lib.period_gazetteer import get_period_gazetteer


@pytest.fixture
def gazetteers(monkeypatch):
    # The list must not depend on what is configured on this computer
    for name in ("GEONAMES_USERNAME", "NOMINATIM_USER_AGENT", "PHOTON_DOMAIN"):
        monkeypatch.delenv(name, raising=False)
    return {g["service"]: g for g in get_supported_features()["gazetteers"]}


def test_every_place_gazetteer_is_listed(gazetteers):
    places = {s for s, g in gazetteers.items() if g["type"] == "place"}
    assert places == set(PlacenameExtractor.SUPPORTED_SERVICES)


def test_period_gazetteer_is_listed(gazetteers):
    periods = [s for s, g in gazetteers.items() if g["type"] == "period"]
    assert periods == ["bundled"]
    assert get_period_gazetteer("bundled") is not None


def test_geonames_states_its_requirement(gazetteers):
    geonames = gazetteers["geonames"]
    assert geonames["requirements"] == (
        "requires GEONAMES_USERNAME environment variable to be set to a "
        "GeoNames user account"
    )
    required = [v["name"] for v in geonames["environment_variables"] if v["required"]]
    assert required == ["GEONAMES_USERNAME"]


@pytest.mark.parametrize("service", ["nominatim", "photon", "bundled"])
def test_gazetteers_without_requirements(gazetteers, service):
    assert gazetteers[service]["requirements"] is None
    assert not any(v["required"] for v in gazetteers[service]["environment_variables"])


@pytest.mark.parametrize("service", sorted(PlacenameExtractor.SUPPORTED_SERVICES))
def test_listed_variables_match_the_code(gazetteers, service):
    """Requirements stay in step with what each service reads and enforces."""
    service_class = PlacenameExtractor.SUPPORTED_SERVICES[service]
    source = inspect.getsource(service_class.__init__)
    listed = gazetteers[service]["environment_variables"]
    assert {v["name"] for v in listed} == set(re.findall(r'getenv\("(\w+)"', source))
    if any(v["required"] for v in listed):
        with pytest.raises(ValueError, match=listed[0]["name"]):
            service_class()
    else:
        service_class()


def test_gazetteers_are_in_the_json_output(gazetteers):
    listed = json.loads(get_supported_features_json())["gazetteers"]
    assert {g["service"]: g for g in listed} == gazetteers


def test_gazetteers_are_in_the_cli_output(script_runner):
    result = script_runner.run(["geoextent", "--list-features"])
    assert result.success, result.stderr
    assert "GEONAMES_USERNAME" in str(json.loads(result.stdout)["gazetteers"])
