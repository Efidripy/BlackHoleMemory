import pytest

from blackholememory.retrieval_measurements import measurement_span
from blackholememory.retrieval_corroboration import missing_identifiers
from blackholememory.retrieval_clauses import local_evidence, reserve_reading
from blackholememory.retrieval_parts import assess_parts, split_parts
from blackholememory.retrieval_supporting import _anchors, _WORD

GRAPH = "Сколько узлов и рёбер у GraphLab при живой проверке?"
DRAIN = "Сколько записей прошло через очередь Orion?"
HTTP = "Какой код ответа HTTP у Atlas?"
RESTART = "Сколько перезапусков контейнера Orion?"


@pytest.mark.parametrize(
    ("query", "reading"),
    [
        (GRAPH, "GraphLab ...\nchecks: 894 nodes, 1232 edges"),
        (GRAPH, "GraphLab checks: 894 nodes, 1232 edges"),
        (GRAPH, "GraphLab live check:\r\n  checks: 894 nodes, 1232 edges"),
        (GRAPH, "GraphLab\r\nПроверки: узлов=894 и рёбер=1232."),
        (DRAIN, "Orion outbox drain 35/35"),
        (HTTP, "Atlas HTTP status 503"),
        (RESTART, "Orion container healthy with restart count 0"),
        ("How many edges does Quartz v2.1 have?", "Quartz 2.1: 72 nodes, 96 edges"),
        ("Сколько рёбер у Вега?", "Вега: 8 рёбер"),
        ("What was the HTTP response code for zephyr-2?", "zephyr-2 HTTP 201"),
        (
            "How many times did the Amber container restart?",
            "Amber container RestartCount=4",
        ),
        (
            "How many messages passed through Nova queue?",
            "Nova queue processed 18 messages",
        ),
        ("Сколько узлов в Orion?", "Orion: 9 узлов."),
    ],
)
def test_original_offsets(query, reading):
    prefix = "⚓ Проверка завершена.\r\n  "
    source = prefix + reading + "  \r\nOther HTTP 502"
    assert measurement_span(query, source) == (len(prefix), len(prefix) + len(reading))


@pytest.mark.parametrize(
    ("query", "source"),
    [
        (GRAPH, "GraphLab ...\nchecks: 894 nodes, id 1232"),
        (GRAPH, "GraphLab ...\nchecks: 894 nodes, 1232 nodes"),
        (GRAPH, "GraphLab ...\nchecks: 894 nodes, Vega 1232 edges"),
        (GRAPH, "GraphLab and Vega\nchecks: 894 nodes, 1232 edges"),
        (GRAPH, "GraphLab ...\n\nchecks: 894 nodes, 1232 edges"),
        (GRAPH, "GraphLab planned\nchecks: 894 nodes, 1232 edges"),
        (GRAPH, "GraphLab: 894 nodes, 1232 edges?"),
        (GRAPH, "GraphLab: 894 nodes, 1232 edges if deployed"),
        (GRAPH, "GraphLab: 894 nodes, 1232 edges or 3 edges"),
        (GRAPH, "GraphLab: nodes, edges, 894, 1232"),
        (DRAIN, "Orion queue depth 35/35"),
        (DRAIN, "Orion outbox drain 36/35"),
        (DRAIN, "Orion outbox drain 35/35 pending"),
        (RESTART, "Orion container healthy with retry count 0"),
        (RESTART, "Orion container restart count -1"),
        (RESTART, "Orion container restart count 0.9"),
        (HTTP, "Atlas HTTP status 600"),
        (HTTP, "Atlas HTTP status 503.2"),
        (HTTP, "Atlas HTTP ID 503"),
        (HTTP, "Atlas HTTP status 503 ms"),
        (HTTP, "Atlas HTTP status 503\nAtlas HTTP status 200"),
        (HTTP, "Atlas-2 HTTP status 503"),
        (HTTP, "Atlas/green HTTP status 503"),
        (HTTP, "Atlas may return HTTP 503"),
        (HTTP, "Atlas HTTP status not 503"),
        (HTTP, "Atlas HTTP status 503 if offline"),
        (HTTP, "Plans:\nAtlas HTTP status 503"),
        (HTTP, "Ожидаемые результаты:\nAtlas HTTP status 503"),
        (HTTP, "Mock results:\r\nAtlas HTTP status 503"),
        (HTTP, "Atlas HTTP status 503:\nnot observed"),
        (HTTP, "При отказе:\nAtlas HTTP status 503"),
        (HTTP, "Синонимы:\nAtlas HTTP status 503"),
        (HTTP, "If unavailable:\nAtlas HTTP status 503"),
        (HTTP, "Atlas\nchecks: Nova HTTP status 503"),
        ("Какой код ответа HTTP у Atlas v1.2?", "Atlas v1.20 HTTP status 503"),
        ("Какой код ответа HTTP у Atlas v1.2?", "Atlas HTTP status 503"),
        ("Какой код ответа HTTP у Atlas после обновления?", "Atlas HTTP status 503"),
        ("Сколько узлов у Atlas при отказе?", "Atlas 35 nodes"),
        ("Как изменить код ответа HTTP у Atlas?", "Atlas HTTP status 503"),
        (" " * 513 + HTTP, "Atlas HTTP status 503"),
        (HTTP, "Atlas HTTP status 503\n" + "x" * 12288),
        (HTTP, "Atlas\n" + " " * 321 + "checks: HTTP 503"),
    ],
)
def test_no_direct_measurement(query, source):
    assert measurement_span(query, source) is None


def hit(text, **metadata):
    return {
        "content": text,
        "score": 0.63,
        "metadata": {
            "project": "demo",
            "semantic_rank": 2,
            "lexical_rank": 5,
            **metadata,
        },
    }


@pytest.mark.parametrize(
    "identifier, other",
    [("DEV-20.8", "DEV-20.81"), ("P11.10", "P11.1"), ("P11.1", "P11.1.2")],
)
def test_dotted_work_item_is_atomic(identifier, other):
    assert missing_identifiers(identifier + "?", [hit(other)])
    assert not missing_identifiers(identifier + "?", [hit(identifier + ".")])


def test_intro_and_reported_fact_are_not_independent_subjects():
    q = "Сколько строк у Nova?"
    assert _anchors(q, _WORD.findall(q))[0] == {"nova"}
    assert _anchors("Чему равна «Сколько»?", [])[1] == [("сколько",)]
    assert not missing_identifiers(
        "Какой HTTP-статус у DEV-22?", [hit("DEV-22 HTTP 201")]
    )
    assert missing_identifiers("Какой HTTP-статус у DEV-22?", [hit("DEV-23 HTTP 201")])
    parts = split_parts(
        "Как проверили, что очередь пуста, и какие счётчики использовали?"
    )
    assert len(parts) == 2 and "что очередь" in parts[0]


def test_two_independent_measurements_retain_source_offsets():
    rows = [hit("Orion outbox drain 35/35"), hit("Atlas HTTP status 503")]
    q = DRAIN + " " + HTTP
    proof = local_evidence(q, rows)
    assert len(proof) == 2
    assert assess_parts(q, rows, {})["signals"]["part_evidence"] == proof
    for pos, ref in enumerate(proof, 1):
        assert ref["position"] == pos
        assert ref["end"] == len(rows[pos - 1]["content"])
    assert not local_evidence(q, [rows[0], hit("Atlas HTTP status 503 if offline")])
    assert not local_evidence(
        q, [rows[0], hit("Atlas HTTP status 503", project="other")]
    )
    assert not local_evidence(HTTP, [rows[1], hit("Atlas HTTP status 200")])


def test_scoped_live_reading_survives_diversity_cap_but_not_model_veto():
    q = "Сколько узлов и рёбер получили при живой проверке парсера метаданных Vega?"
    reading = "live 7/7 parsed, 0 errors, 42 nodes, 63 edges"
    text = (
        "done: Vega metadata parser verified.\nnext: review docs\nchecks: 7 passed; "
        + reading
        + "; 2 warnings"
    )
    row = hit(text, semantic_rank=5, lexical_rank=14)
    rows = [hit("Other") for _ in range(3)] + [row]
    ranked = reserve_reading(q, rows)
    assert ranked[:2] == rows[:2] and ranked[2] is row and rows[3] is row
    (ref,) = local_evidence(q, ranked[:3])
    assert text[ref["start"] : ref["end"]] == reading
    for bad in (
        text.replace("Vega", "Vega2"),
        text.replace("live", "expected"),
        text.replace("63 edges", "63 tests"),
        text + "; " + reading,
    ):
        assert not local_evidence(q, [hit(bad)])
    row["metadata"]["llm_rerank_score"] = 2
    assert reserve_reading(q, rows) is rows
    assert not local_evidence(q, [row])


def test_elliptical_test_counts_require_the_right_work_items():
    q = "Сколько целевых тестов прошло при введении лимитов для валидаторов в AX-11 и сколько при введении лимитов для процессов в AX-12?"
    a = hit(
        "done: AX-11 validator bounds applied\nchecks: 8 focused tests passed; docs ok"
    )
    b = hit("done: AX-12 process limits applied\nchecks: 23 focused tests passed")
    refs = local_evidence(q, [b, a])
    assert [r["position"] for r in refs] == [2, 1]
    assert not local_evidence(q.replace("AX-12", "AX-13"), [b, a])
    assert not local_evidence(q.replace("процессов", "валидаторов"), [b, a])
    assert not local_evidence(q, [a, hit(b["content"].replace("passed", "failed"))])


@pytest.mark.parametrize(
    "line",
    [
        "done: Vega metadata parser verified.\nchecks: Nova parser only; live 42 nodes, 63 edges",
        "done: Vega metadata parser verified.\nchecks: live 8/7 parsed, 0 errors, 42 nodes, 63 edges",
        "done: Vega parser not implemented.\nchecks: live 42 nodes, 63 edges",
        "done: Vega parser verified.\nchecks: live 42 nodes, 63 edges; results invalid",
        "Examples:\ndone: Vega parser verified.\nchecks: live 42 nodes, 63 edges",
    ],
)
def test_reject_ambiguous_or_impossible_checkpoints(line):
    q = "Сколько узлов и рёбер получили при живой проверке парсера метаданных Vega?"
    assert not local_evidence(q, [hit(line)])


def test_rejected_check_cannot_supply_a_test_count():
    q = "Сколько целевых тестов прошло при введении лимитов для валидаторов в AX-11?"
    assert not local_evidence(
        q,
        [
            hit(
                "done: AX-11 validator bounds not implemented\nchecks: 8 focused tests passed; all results invalid"
            )
        ],
    )
