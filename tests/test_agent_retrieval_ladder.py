from edara.agent.retrieval_ladder import citation_expansion_queries, query_variants, should_expand


def test_query_ladder_is_deterministic_and_bounded():
    query = {"text": "robust retrieval under distributed rate limit failures"}
    variants = query_variants(query)
    assert len(variants) == 3
    assert variants[0]["text"] == query["text"]
    assert len({item["text"] for item in variants}) == len(variants)
    assert should_expand(result_count=0, attempt_index=0)
    assert not should_expand(result_count=1, attempt_index=0)
    assert not should_expand(result_count=0, attempt_index=2)


def test_citation_expansion_has_one_seed_by_default():
    seeds = [{"doi": "10.1234/example"}, {"arxiv_id": "2401.12345"}]
    assert citation_expansion_queries(seeds) == [
        {"text": "10.1234/example", "seed_id": "10.1234/example"}
    ]
