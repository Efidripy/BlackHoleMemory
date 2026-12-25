"""Compound names require joint support in the presence of a near neighbour."""

import pytest
from blackholememory.retrieval_corroboration import missing_subjects


@pytest.mark.parametrize(
    ("question", "nearby", "actual"),
    [
        (
            "Where does Jade Elm meet?",
            "Jade Elk meets in May.",
            "Jade Elm meets in July.",
        ),
        (
            "Когда приехала Вера Соловина?",
            "Вера Соловкина приехала в мае.",
            "Приезд Веры Соловиной состоялся в июле.",
        ),
        (
            "Where is Maple Forge located?",
            "Maple Forest is in the north.",
            "Maple Forge is in the east.",
        ),
    ],
)
def test_names_do_not_leak_between_records(question, nearby, actual):
    # The second source has the right surname or noun but belongs to someone else.
    wrong = [
        {"content": nearby},
        {"content": "Elm and Forge are labels. Соловина не участвовала."},
    ]
    assert missing_subjects(question, wrong)
    assert not missing_subjects(question, wrong + [{"content": actual}])


def test_date_terms_and_initial_questions_are_not_compound_names():
    assert not missing_subjects(
        "Which month did Coral open?", [{"content": "Coral opened in May."}]
    )
