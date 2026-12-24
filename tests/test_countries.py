"""Countries are counted as places, not as the words a study used."""

import pytest

from slr_studio.core.countries import countries_in
from slr_studio.gaps.detect import Dataset, context_categories
from slr_studio.synthesis.grading import GradingRules, Vote, grade_link


@pytest.mark.parametrize("text, expected", [
    ("China (mainland)", ("China",)),
    ("Macau SAR, China (Chinese tourists)", ("Macau",)),
    ("China (Study 1); USA (Study 2)", ("China", "United States")),
    ("UK, Ireland and US", ("United Kingdom", "Ireland", "United States")),
    ("Germany (all but one of us resident there)", ("Germany",)),
    ("Türkiye", ("Turkey",)),
    ("Not reported (stimuli on Hong Kong)", ()),
    ("Multinational online sample; countries not reported", ()),
    ("Nigeria", ("Nigeria",)),
    ("", ()),
    ("Kashmir", ("Kashmir",)),
])
def test_the_countries_a_field_names(text, expected):
    assert countries_in(text) == expected


def test_one_country_in_two_wordings_is_not_replication_in_two():
    votes = [
        Vote(dataset_id=i, direction="positive", country=c, evidence_basis="tested")
        for i, c in enumerate(["China", "China (mainland)", "not reported"] * 3)
    ]
    graded = grade_link(votes, GradingRules())
    assert graded.countries == ["China"]
    assert graded.grade != "strong"


def test_free_text_seen_once_is_not_a_category_in_a_large_review():
    datasets = [
        Dataset(dataset_id=i, setting=f"Survey number {i}",
                country="Spain" if i < 5 else f"Place {i}")
        for i in range(40)
    ]
    assert context_categories("setting", datasets) == []
    assert context_categories("country", datasets) == ["Spain"]
    assert context_categories("region", datasets) == []


def test_a_gap_map_of_a_large_review_is_quick_to_draw():
    import time

    from slr_studio.gaps.detect import Link
    from slr_studio.gaps.gapmap import build_grid

    names = [f"C{i}" for i in range(40)]
    datasets = [
        Dataset(dataset_id=i, record_ids=(i,), country=f"Spain (study {i}); Italy; India; Peru")
        for i in range(400)
    ]
    links = [Link(i, names[i % 40], names[(i + 1) % 40], record_ids=tuple(range(400)))
             for i in range(200)]
    started = time.perf_counter()
    grid = build_grid(names, datasets, links, dimension="country")
    assert time.perf_counter() - started < 3
    assert grid.columns == ["India", "Italy", "Peru", "Spain"]
