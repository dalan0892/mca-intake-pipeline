"""Properties of `rank_candidates`: one entry per case, its strongest link, a stable order."""

import random
import uuid
from datetime import UTC, datetime, timedelta
from itertools import pairwise

from hypothesis import given
from hypothesis import strategies as st

from mca_intake.api.cases import CaseFacts, CaseLink, Match, rank_candidates

T0 = datetime(2026, 12, 1, tzinfo=UTC)

_CASE_IDS = st.lists(st.uuids(), min_size=1, max_size=6, unique=True)


@st.composite
def ranking_input(
    draw: st.DrawFn,
) -> tuple[list[CaseLink], dict[uuid.UUID, CaseFacts]]:
    case_ids = draw(_CASE_IDS)
    facts = {
        case_id: CaseFacts(
            case_id=case_id,
            open=draw(st.booleans()),
            # few distinct times, so ties between cases are common
            updated_at=T0 + timedelta(minutes=draw(st.integers(0, 3))),
        )
        for case_id in case_ids
    }
    links = draw(
        st.lists(
            st.builds(CaseLink, st.sampled_from(case_ids), st.sampled_from(Match)), max_size=12
        )
    )
    return links, facts


Ranking = tuple[list[CaseLink], dict[uuid.UUID, CaseFacts]]


@given(ranking_input())
def test_every_linked_case_appears_once_with_its_strongest_link(given_input: Ranking) -> None:
    links, facts = given_input
    ranked = rank_candidates(links, facts)
    assert len({r.case_id for r in ranked}) == len(ranked)
    assert {r.case_id for r in ranked} == {link.case_id for link in links}
    for entry in ranked:
        assert entry.match == min(link.match for link in links if link.case_id == entry.case_id)


@given(ranking_input())
def test_stronger_link_first_then_open_then_newer(given_input: Ranking) -> None:
    links, facts = given_input
    ranked = rank_candidates(links, facts)
    for before, after in pairwise(ranked):
        first, second = facts[before.case_id], facts[after.case_id]
        assert before.match <= after.match
        if before.match == after.match:
            assert first.open or not second.open
            if first.open == second.open:
                assert first.updated_at >= second.updated_at


@given(ranking_input(), st.randoms())
def test_order_of_links_does_not_change_the_ranking(
    given_input: Ranking, rnd: random.Random
) -> None:
    links, facts = given_input
    shuffled = list(links)
    rnd.shuffle(shuffled)
    assert rank_candidates(shuffled, facts) == rank_candidates(links, facts)


@given(ranking_input(), st.randoms())
def test_order_of_case_facts_does_not_change_the_ranking(
    given_input: Ranking, rnd: random.Random
) -> None:
    links, facts = given_input
    keys = list(facts)
    rnd.shuffle(keys)
    assert rank_candidates(links, {k: facts[k] for k in keys}) == rank_candidates(links, facts)
