"""Check written range endpoints without promoting implied or partial names."""

import pytest

from blackholememory.retrieval_corroboration import (
    missing_identifiers,
    missing_subjects,
)


@pytest.mark.parametrize(
    "query, source",
    [
        ("Что изменили в ZX-031 и ZX-034?", "title: ZX-031..034 closed."),
        ("Compare ZX-031..034", "ZX-031 and ZX-034 were reviewed."),
        ("Compare «ZX-031..034»", "ZX-031..034 were reviewed."),
        ("Compare ZX-031-ZX-034", "ZX-031/034 were reviewed."),
        ("Compare ZX-031/032/034", "ZX-031..032 and ZX-034 closed."),
        ("Что запланировано в R3.2 после R2.6–R2.9?", "R2.6-R2.9 done. Next R3.2."),
        ("What followed R2.6-R2.9?", "Completed R2.6 and R2.9."),
        ("Compare R2.6 and R2.9", "Completed R2.6..R2.9."),
    ],
)
def test_written_endpoints_are_evidence_in_both_directions(query, source):
    rows = [{"content": source}]
    assert not missing_identifiers(query, rows)
    assert not missing_subjects(query, rows)


@pytest.mark.parametrize(
    "query, source",
    [
        ("ZX-032", "ZX-031..034"),
        ("ZX-032", "ZX-031/033/034"),
        ("ZX-031..034", "ZX-031"),
        ("ZX-031/032/034", "ZX-031..034"),
        ("ZX-034", "XX-031..034"),
        ("ZX-034", "pre-ZX-031..034"),
        ("ZX-034", "ZX-031..034.5"),
        ("ZX-034", "ZX-031..034a"),
        ("ZX-034", "ZX-031..034-BETA"),
        ("ZX-034", "ZX-031..034/035"),
        ("ZX-034", "ZX-031..0340"),
        ("ZX-034", "ZX-031..34"),
        ("ZX-034", "ZX-031\nQuestions: ZX-031..034?"),
        ("«ZX-034»", "ZX-031..034"),
        ("«ZX-031-ZX-034»", "ZX-031 and ZX-034"),
        ("«ZX-031..034»", "ZX-031 and ZX-034"),
        ("«R2.6–R2.9»", "R2.6 and R2.9"),
        ("R2.7", "R2.6-R2.9"),
        ("R2.6-R2.9", "R2.6"),
        ("R2.6–R2.9", "R2.6-R2.9-beta"),
        ("R2.9", "R2.6-R2.90"),
        ("R2.9", "R2.6-R2.9.4"),
        ("R2.9", "R2.6..9"),
        ("R2.6–R2.9 and Orbit-first", "R2.6-R2.9 and Orbit"),
    ],
)
def test_inferred_or_embedded_names_still_block_reranking(query, source):
    rows = [{"content": source, "metadata": {"llm_rerank_score": 10}}]
    assert missing_identifiers(query, rows)
    assert missing_subjects(query, rows)
