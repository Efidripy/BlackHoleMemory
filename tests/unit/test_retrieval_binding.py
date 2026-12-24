"""Regression cases for local assertion binding."""

import pytest

from blackholememory.retrieval_binding import assertion_matches


@pytest.mark.parametrize(
    "part, sentence",
    [
        (
            "Atlas timeout 3 seconds",
            "Atlas timeout 3 seconds, Beacon timeout 8 seconds.",
        ),
        (
            "Beacon timeout 8 seconds",
            "Atlas timeout 3 seconds and Beacon timeout 8 seconds.",
        ),
        ("Какой таймаут у Atlas?", "Atlas timeout is 250ms."),
        ("Какой размер у Atlas?", "Atlas size is 3.5 GiB."),
        ("На каком порту слушает AL-8?", "AL-8 listens on port 5000."),
        (
            "After restart, what is the Atlas timeout?",
            "After restart, Atlas timeout is 2s.",
        ),
        ("Where is the Atlas recovery plan?", "Atlas recovery plan is on disk."),
        ("Где задать таймаут?", "Set the timeout in settings."),
        ("Cache timeout", "Cache timeout is 2 сек."),
        ("How to restart a service?", "Перезапустите службу."),
        ('Where is "blue sky"?', "Find blue sky in the registry."),
        ("What is Atlas v2.1 timeout?", "Atlas v2.1 timeout is 20 seconds."),
        ("Почему Atlas не запущен?", "Atlas не запущен из-за сбоя."),
    ],
)
def test_preserves_local_evidence(part, sentence):
    assert assertion_matches(part, sentence)


@pytest.mark.parametrize(
    "part, sentence",
    [
        (
            "Atlas timeout 8 seconds",
            "Atlas timeout 3 seconds, Beacon timeout 8 seconds.",
        ),
        (
            "Beacon timeout 3 seconds",
            "Atlas timeout 3 seconds and Beacon timeout 8 seconds.",
        ),
        (
            "Какой таймаут у Atlas?",
            "Atlas timeout is documented, Beacon timeout is 8s.",
        ),
        ("Atlas timeout", "Atlas version 2.0 has 8 GB."),
        ("Atlas timeout", "Atlas timeout will be 8 seconds."),
        ("Atlas timeout", "Atlas timeout is not 8 seconds."),
        ("Atlas timeout", "Atlas timeout is 8 seconds if the cache fails."),
        ("Atlas timeout", "Atlas timeout is 3s or 8s."),
        ("Atlas timeout", "Beacon timeout is 8 seconds."),
        ("Где журналы Atlas?", "Atlas is active, Beacon logs are on disk."),
        ("How to restore Atlas?", "Atlas is online and Beacon was restored."),
        ("Atlas timeout", "Plan: Atlas timeout is 3 seconds."),
        ("Atlas timeout", "Планируется таймаут Atlas 8 сек."),
        ("Какой размер у Atlas?", "Atlas size 10 seconds."),
        ("Какой порт у Atlas?", "Atlas port 70000."),
        ("Какой порт у Atlas?", "Atlas port 0."),
        ("Какой порт у Atlas?", "Atlas port 2.1."),
        ("Какой порт у Atlas?", "Atlas or Beacon listens on port 5000."),
        ("На каком порту слушает AL-8?", "AL-8 is offline, AL-9 listens on port 5000."),
        (
            "После перезапуска, какой таймаут у Atlas?",
            "До перезапуска, Atlas timeout is 2s.",
        ),
        (
            "After restart, what is the Atlas timeout?",
            "After recovery, Atlas timeout is 2s.",
        ),
        ('Where is "blue sky"?', "Blue followed by sky."),
        (
            "What is Atlas v2.1 timeout?",
            "Atlas v2.1 archived, v3.1 timeout is 8 seconds.",
        ),
        (
            "What is the current Atlas timeout?",
            "Previously Atlas timeout was 8 seconds.",
        ),
    ],
)
def test_rejects_misattribution(part, sentence):
    assert not assertion_matches(part, sentence)


@pytest.mark.parametrize(
    "sentence,expected",
    [
        ("Atlas tests 11 passed.", True),
        ("Atlas tests passed: 11.", True),
        ("Atlas tests passed, Beacon tests 11 passed.", False),
        ("Atlas tests 11 passed or 16 passed.", False),
        ("Atlas tests passed in release 11.", False),
        ("Atlas tests 11 failed.", False),
    ],
)
def test_pass_count_is_local_to_the_subject(sentence, expected):
    assert assertion_matches("How many tests passed for Atlas?", sentence) is expected


@pytest.mark.parametrize(
    "value",
    [
        "95%",
        "95 %",
        "17 minutes ago",
        "1.5 hours ago",
        "12,5 процента",
        "17 секунд назад",
    ],
)
def test_elapsed_time_and_percentages_are_not_test_counts(value):
    assert not assertion_matches(
        "How many tests passed for Atlas?", f"Atlas tests passed {value}."
    )
