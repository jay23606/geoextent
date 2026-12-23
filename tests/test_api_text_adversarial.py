"""Adversarial phrasings for the text/NER source (issue #118).

These are characterisation tests: they pin what geoextent does today with vague
regions, negations, misspellings etc., also where that is not what a reader
would want. ``DIFFERS`` marks behaviour that is not what issue #118 expected. If
a change alters a pinned result on purpose, update the expectation with it.

The sentences are in ``testdata/text/adversarial/``: one file per category, one
sentence per line. ``CASES`` has one entry per line, in the same order.

NER and dispatch are real, only the gazetteer is replaced (no network). So
``matched`` never tells whether the real Nominatim knows a name; the tests check
which names are looked up and what geoextent does with an answer.

Expectations hold for en_core_web_sm 3.6, 3.7 and 3.8. Mentions that only some
of these versions find are listed as ``varies`` and not required.
"""

import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import ANY

import pytest

spacy = pytest.importorskip("spacy")

from geoextent.lib import extent, gazetteer  # noqa: E402


def _model_available(name="en_core_web_sm"):
    try:
        spacy.load(name)
        return True
    except OSError:  # spaCy: model not installed
        return False


pytestmark = pytest.mark.skipif(
    not _model_available(), reason="spaCy model en_core_web_sm not installed"
)

FIXTURES = Path(__file__).parent / "testdata" / "text" / "adversarial"


@dataclass
class Case:
    """Expected mentions in one sentence, each given as a phrase of it."""

    places: list = field(default_factory=list)  # found as a place
    missed: list = field(default_factory=list)  # a place, but not found as one
    varies: list = field(default_factory=list)  # depends on the model version
    dates: dict = field(default_factory=dict)  # phrase -> resolved to a range?
    tbox: list | None = None


CASES = {
    # DIFFERS: the issue expects unmatched mentions. NER takes "the Florida Keys"
    # for an organisation, so there is no place mention at all.
    "vague_region": [
        Case(missed=["the Florida Keys"]),
        Case(
            missed=["the Florida Panhandle"],
            dates={"March 2019": True},
            tbox=["2019-03-01", "2019-03-31"],
        ),
        Case(missed=["the Black Forest"]),
        Case(places=["Central Valley"]),
        Case(places=["Lake District"]),
        Case(places=["Midwest"]),
    ],
    "transnational_region": [
        Case(places=["Rocky Mountains"]),
        Case(places=["Alps"]),
        Case(
            missed=["Sahel"],
            dates={"the 1980s": True},
            tbox=["1980-01-01", "1989-12-31"],
        ),
        Case(places=["Amazon Basin"]),
        Case(places=["Sahara"]),
        Case(varies=["Himalayas"]),  # 3.8: not found
    ],
    "urban_vernacular": [
        # 3.8 takes "the Bay last summer" as one place, older models find the
        # place "the Bay" and the (unresolved) date "last summer".
        Case(places=["the Bay"], varies=["last summer"]),
        Case(missed=["downtown", "the Mission"]),
        Case(missed=["the East End"]),
        Case(missed=["the Loop"], varies=["8 am"]),
        Case(missed=["the Old Town"], varies=["every Monday"]),
        Case(varies=["the Upper West Side"]),  # 3.8: not found
    ],
    "spatial_relation": [
        Case(places=["Florida", "Miami"]),
        Case(places=["Hamburg", "Berlin"]),
        Case(places=["Paris"]),
        Case(places=["Madrid", "Toledo"]),
        Case(places=["Portugal", "Lisbon"]),
        Case(places=["Germany", "Bavaria"]),
    ],
    "ambiguous_toponym": [
        Case(places=["Springfield"]),
        Case(places=["Paris", "Texas", "Berlin"]),
        Case(places=["Cambridge", "Boston"]),
        Case(places=["Georgia"]),
        Case(
            places=["Victoria"],
            dates={"2011": True},
            tbox=["2011-01-01", "2011-12-31"],
        ),
        Case(missed=["Santiago"]),
    ],
    "negated_location": [
        Case(places=["Antarctica"]),
        Case(places=["Norway"]),
        Case(places=["Brazil", "Kenya"]),
        Case(places=["Japan"]),
        Case(
            places=["Berlin"],
            dates={"2020": True},
            tbox=["2020-01-01", "2020-12-31"],
        ),
        Case(places=["Spain", "Italy"]),
    ],
    "decade_century": [
        Case(
            places=["Nile"],
            dates={"the 1980s": True},
            tbox=["1980-01-01", "1989-12-31"],
        ),
        Case(
            varies=["Rhine"],  # 3.8: not found
            dates={"the 19th century": True},
            tbox=["1801-01-01", "1900-12-31"],
        ),
        # "early", "mid" and "late" give the whole decade.
        Case(
            places=["Iceland"],
            dates={"late 1960s": True},
            tbox=["1960-01-01", "1969-12-31"],
        ),
        Case(
            places=["Norway"],
            dates={"the 18th century": True},
            tbox=["1701-01-01", "1800-12-31"],
        ),
        # "the 1800s" means the decade, not the century.
        Case(
            places=["Siberia"],
            dates={"1800s": True},
            tbox=["1800-01-01", "1809-12-31"],
        ),
        # Without a century, '30s to '90s are in the 20th.
        Case(
            places=["Mekong"],
            dates={"'90s": True},
            tbox=["1990-01-01", "1999-12-31"],
        ),
    ],
    # DIFFERS: the issue expects "Buennos Aires" as an unmatched mention. NER
    # takes it for an organisation, so there is no place mention at all.
    "misspelling": [
        Case(missed=["Buennos Aires"]),
        Case(
            missed=["Buennos Aires"],
            dates={"2018": True},
            tbox=["2018-01-01", "2018-12-31"],
        ),
        Case(places=["Reykjavick"]),
        Case(varies=["Phillipines"]),  # 3.8: not found
        Case(places=["Johannesberg"], dates={"hourly": False}),
        Case(
            varies=["Rotterdamm"],  # 3.8: not found
            dates={"3 May 2021": True},
            tbox=["2021-05-03", "2021-05-03"],
        ),
    ],
    "mixed_language": [
        Case(
            places=["München", "Deutschland"],
            dates={"2024-05": True},
            tbox=["2024-05-01", "2024-05-31"],
        ),
        Case(missed=["Köln", "Rhein"]),
        # 3.8 finds "en mai 2019" and does not resolve it, older models find 2019.
        Case(missed=["Île-de-France"], varies=["en mai 2019"], tbox=ANY),
        Case(
            missed=["São Paulo", "Brasil"],
            dates={"2015": True},
            tbox=["2015-01-01", "2015-12-31"],
        ),
        Case(
            places=["Wien"],
            varies=["Österreich"],  # 3.8: not found
            dates={"2022": True},
            tbox=["2022-01-01", "2022-12-31"],
        ),
        Case(places=["Москва"], varies=["−20"]),  # 3.8: no place "−20"
    ],
}


def _sentences(category):
    path = FIXTURES / f"{category}.txt"
    return path.read_text(encoding="utf-8").splitlines()


SENTENCE_CASES = [
    pytest.param(sentence, case, id=f"{category}-{line}")
    for category, cases in CASES.items()
    for line, (sentence, case) in enumerate(zip(_sentences(category), cases), 1)
]


@pytest.fixture
def ask_gazetteer(monkeypatch):
    """Replace Nominatim's answers; return a function to set them.

    The function takes ``{name: [(lat, lon), ...]}``, one point per candidate;
    any other name gets ``default``. It returns the list of names that geoextent
    looks up, filled while the test runs.
    """

    def install(answers, default=()):
        looked_up = []

        def geocode(self, query, limit=5):
            looked_up.append(query)
            return [
                {
                    "name": f"candidate {i} for {query}",
                    "lat": lat,
                    "lon": lon,
                    "id": f"stub:{i}",
                    "url": None,
                    "boundary": None,
                }
                for i, (lat, lon) in enumerate(answers.get(query, default))
            ]

        monkeypatch.setattr(gazetteer.NominatimService, "geocode", geocode)
        return looked_up

    return install


def _from_text(text, **kwargs):
    """Run from_text with its defaults (Nominatim, drop ambiguous names)."""
    return extent.from_text(text, tbox=True, ner_auto_download=False, **kwargs)


def _span(sentence, phrase):
    start = sentence.index(phrase)
    return start, start + len(phrase)


def _covers(record, span):
    return record["char_start"] <= span[0] and span[1] <= record["char_end"]


def _overlaps(record, span):
    return record["char_start"] < span[1] and span[0] < record["char_end"]


def _assert_offsets(result):
    """Every mention's offsets point to its own text in ``source_text``."""
    assert result["source_offset_unit"] == "python_codepoint"
    assert result["source_normalisation"] == "nfc"
    for record in result["place_names"] + result["date_entities"]:
        surface = record["name"] if "name" in record else record["text"]
        start, end = record["char_start"], record["char_end"]
        assert result["source_text"][start:end] == surface


def test_every_sentence_has_a_case():
    assert {path.stem for path in FIXTURES.iterdir()} == set(CASES)
    for category, cases in CASES.items():
        sentences = _sentences(category)
        assert 6 <= len(sentences) <= 10, category
        assert len(sentences) == len(cases), category


@pytest.mark.parametrize("sentence, case", SENTENCE_CASES)
def test_mentions(sentence, case, ask_gazetteer):
    """Which mentions are found, where, and which names are looked up.

    The gazetteer stub knows no name: a stand-in for "no result", not a claim
    about these places.
    """
    looked_up = ask_gazetteer({})
    result = _from_text(sentence)
    places, dates = result["place_names"], result["date_entities"]

    assert result["source_text"] == sentence
    _assert_offsets(result)

    for phrase in case.places:
        span = _span(sentence, phrase)
        found = [r for r in places if _covers(r, span)]
        assert found, f"{phrase!r} not found as a place"
        assert found[0]["label"] in ("LOC", "GPE")
    for phrase in case.missed:
        span = _span(sentence, phrase)
        assert not [r for r in places if _overlaps(r, span)], f"{phrase!r} found"
    for phrase, resolved in case.dates.items():
        span = _span(sentence, phrase)
        found = [r for r in dates if _covers(r, span)]
        assert found, f"{phrase!r} not found as a date"
        assert found[0]["matched"] is resolved
    assert result.get("tbox") == case.tbox

    # Nothing else is found.
    known = [_span(sentence, p) for p in case.places + case.varies]
    assert all(any(_overlaps(r, s) for s in known) for r in places), places
    known = [_span(sentence, p) for p in [*case.dates, *case.varies]]
    assert all(any(_overlaps(r, s) for s in known) for r in dates), dates

    # Names are looked up as written. Without an answer the mention is kept, but
    # it adds no coordinates.
    assert looked_up == [r["name"] for r in places]
    for record in places:
        assert record["matched"] is False
        assert record["candidate_count"] == 0
        assert "lat" not in record and "lon" not in record
    assert "envelope" not in result


@pytest.mark.parametrize("category", CASES)
def test_from_file(category, ask_gazetteer):
    """The files reach the text handler; offsets count from the file's start.

    The stub answers every name with the same point.
    """
    ask_gazetteer({}, default=[(1.0, 2.0)])
    path = FIXTURES / f"{category}.txt"
    result = extent.from_file(
        str(path), bbox=True, text_method="ner", ner_auto_download=False
    )
    assert result["geoextent_handler"] == "handle_text"
    assert result["source_text"] == path.read_text(encoding="utf-8")
    assert result["place_names"]
    _assert_offsets(result)


@pytest.mark.parametrize("convex_hull", [False, True])
def test_from_file_keeps_unmatched_mentions(convex_hull, ask_gazetteer):
    """from_file reports the mentions even if none matched, like from_text."""
    looked_up = ask_gazetteer({})
    path = FIXTURES / "misspelling.txt"
    result = extent.from_file(
        str(path),
        bbox=True,
        convex_hull=convex_hull,
        text_method="ner",
        ner_auto_download=False,
    )
    assert "Reykjavick" in looked_up
    assert [r["name"] for r in result["place_names"]] == looked_up
    assert not any(r["matched"] for r in result["place_names"])
    assert result["source_text"] == path.read_text(encoding="utf-8")
    assert result["extraction_method"] == "ner"
    _assert_offsets(result)
    assert "envelope" not in result
    assert "geometry" not in result


def test_from_file_without_mentions_does_not_echo_the_text(tmp_path, ask_gazetteer):
    """Without any mention there is nothing the echoed text could explain."""
    looked_up = ask_gazetteer({})
    path = tmp_path / "plain.txt"
    path.write_text("The filter was cleaned and dried.\n", encoding="utf-8")
    result = extent.from_file(
        str(path), bbox=True, text_method="ner", ner_auto_download=False
    )
    assert looked_up == []
    assert "source_text" not in result
    assert "place_names" not in result


def test_from_directory_details_keep_unmatched_mentions(tmp_path, ask_gazetteer):
    """A file without a match does not change the extent of the directory."""
    ask_gazetteer({"Norway": [(60.0, 8.0)]})
    (tmp_path / "a.txt").write_text("No samples were taken in Norway.\n")
    (tmp_path / "b.txt").write_text("Soil cores were drilled near Reykjavick.\n")
    result = extent.from_directory(
        str(tmp_path),
        bbox=True,
        details=True,
        show_progress=False,
        text_method="ner",
        ner_auto_download=False,
    )
    assert result["envelope"] == [60.0, 8.0, 60.0, 8.0]
    (record,) = result["details"]["b.txt"]["place_names"]
    assert (record["name"], record["matched"]) == ("Reykjavick", False)
    assert "envelope" not in result["details"]["b.txt"]


def test_vernacular_name_takes_any_single_answer(ask_gazetteer):
    """DIFFERS: "the Bay" is unmatched only if the gazetteer has no answer.

    A single answer is used without a plausibility check. The stub stands for a
    gazetteer that knows one unrelated place of that name.
    """
    sentence = _sentences("urban_vernacular")[0]
    looked_up = ask_gazetteer({})
    _from_text(sentence)
    (name,) = looked_up
    assert name.startswith("the Bay")

    ask_gazetteer({name: [(-33.0, 151.0)]})
    result = _from_text(sentence)
    assert result["place_names"][0]["matched"] is True
    assert result["envelope"] == [-33.0, 151.0, -33.0, 151.0]


@pytest.mark.parametrize(
    "category, line, answers, envelope",
    [
        pytest.param(
            "spatial_relation",
            1,
            {"Florida": [(28.0, -82.0)], "Miami": [(25.8, -80.2)]},
            [25.8, -82.0, 28.0, -80.2],
            id="south-of",
        ),
        pytest.param(
            "spatial_relation",
            3,
            {"Paris": [(48.9, 2.4)]},
            [48.9, 2.4, 48.9, 2.4],
            id="40-km-north-of",
        ),
        pytest.param(
            "spatial_relation",
            6,
            {"Germany": [(51.2, 10.5)], "Bavaria": [(48.8, 11.5)]},
            [48.8, 10.5, 51.2, 11.5],
            id="except",
        ),
        pytest.param(
            "negated_location",
            1,
            {"Antarctica": [(-80.0, 0.0)]},
            [-80.0, 0.0, -80.0, 0.0],
            id="not-collected-in",
        ),
        pytest.param(
            "negated_location",
            3,
            {"Brazil": [(-10.0, -53.0)], "Kenya": [(1.0, 38.0)]},
            [-10.0, -53.0, 1.0, 38.0],
            id="unlike",
        ),
    ],
)
def test_relations_and_negations_are_ignored(
    category, line, answers, envelope, ask_gazetteer
):
    """Every matched place counts fully, whatever the sentence says about it.

    The stub's points are rounded positions of the places.
    """
    ask_gazetteer(answers)
    result = _from_text(_sentences(category)[line - 1])
    assert [r["name"] for r in result["place_names"]] == list(answers)
    assert result["envelope"] == envelope


@pytest.mark.parametrize("ambiguity, matched", [("drop", False), ("top", True)])
def test_ambiguous_toponym(ambiguity, matched, ask_gazetteer):
    """Two candidates: "drop" gives no coordinates, "top" takes the first.

    ``candidate_count`` is the only hint in the provenance; neither the policy
    nor the other candidates are reported.
    """
    ask_gazetteer({"Springfield": [(39.8, -89.7), (37.2, -93.3)]})
    result = _from_text(_sentences("ambiguous_toponym")[0], ner_ambiguity=ambiguity)
    (record,) = result["place_names"]
    assert record["candidate_count"] == 2
    assert record["matched"] is matched
    if matched:
        assert record["gazetteer_id"] == "stub:0"
        assert result["envelope"] == [39.8, -89.7, 39.8, -89.7]
    else:
        assert "lat" not in record
        assert "envelope" not in result


def test_qualified_toponym_is_looked_up_in_parts(ask_gazetteer):
    """The parts of "Paris, Texas" are looked up separately, context is lost."""
    looked_up = ask_gazetteer({})
    _from_text(_sentences("ambiguous_toponym")[1])
    assert looked_up == ["Paris", "Texas", "Berlin"]


def test_misspelling_corrected_by_gazetteer(ask_gazetteer):
    """A misspelled name is matched if the gazetteer tolerates the error.

    The stub stands for such a gazetteer. The provenance keeps both spellings.
    """
    ask_gazetteer({"Reykjavick": [(64.1, -21.9)]})
    result = _from_text(_sentences("misspelling")[2])
    (record,) = result["place_names"]
    assert record["matched"] is True
    assert record["name"] == "Reykjavick"
    assert record["match_name"] == "candidate 0 for Reykjavick"


def test_decade_and_place_give_both_extents(ask_gazetteer):
    ask_gazetteer({"Nile": [(20.0, 31.0)]})
    result = _from_text(_sentences("decade_century")[0])
    assert result["envelope"] == [20.0, 31.0, 20.0, 31.0]
    assert result["tbox"] == ["1980-01-01", "1989-12-31"]


def test_mixed_language_looked_up_untranslated(ask_gazetteer):
    """The German names are looked up as written, also from decomposed input."""
    looked_up = ask_gazetteer({"München": [(48.1, 11.6)]})
    sentence = _sentences("mixed_language")[0]
    result = _from_text(unicodedata.normalize("NFD", sentence))
    assert looked_up == ["München", "Deutschland"]
    assert [r["matched"] for r in result["place_names"]] == [True, False]
    assert result["place_names"][1]["char_start"] == sentence.index("Deutschland")
    assert result["envelope"] == [48.1, 11.6, 48.1, 11.6]
    assert result["tbox"] == ["2024-05-01", "2024-05-31"]
