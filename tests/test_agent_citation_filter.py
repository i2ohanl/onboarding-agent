"""Citation markers become Citation events, however the text is split while streaming."""

import pytest

from onboarding_agent.agent.citation_filter import CitationFilter
from onboarding_agent.models.agent.citations import CitationRegistry
from onboarding_agent.models.agent.events import Citation, TextChunk
from onboarding_agent.models.policies.policy import PolicyHit

LEAVE = PolicyHit(policy_id="annual-leave-uk", title="UK Annual Leave Policy", section=["Entitlement"],
                  text="25 days.", score=0.7)
CARRY = PolicyHit(policy_id="annual-leave-uk", title="UK Annual Leave Policy", section=["Carrying over"],
                  text="5 days.", score=0.7)


@pytest.fixture
def registry():
    reg = CitationRegistry()
    reg.add(LEAVE)
    reg.add(CARRY)
    return reg


def run(registry, pieces):
    f = CitationFilter(registry)
    events = [e for p in pieces for e in f.feed(p)] + f.flush()
    return f, events


def flatten(events):
    """Text with citations shown as {n}, for compact assertions."""
    return "".join(e.text if isinstance(e, TextChunk) else f"{{{e.number}}}" for e in events)


@pytest.mark.parametrize("pieces", [
    ["You get 25 days [P1]. You can carry 5 [P2]."],
    ["You get 25 days [", "P1]. You can carry 5 [P", "2", "]."],
    list("You get 25 days [P1]. You can carry 5 [P2]."),  # one character at a time
])
def test_markers_become_citations_however_the_text_is_split(registry, pieces):
    _, events = run(registry, pieces)
    assert flatten(events) == "You get 25 days{1}. You can carry 5{2}."
    citations = [e for e in events if isinstance(e, Citation)]
    assert [(c.number, c.label) for c in citations] == [
        (1, "UK Annual Leave Policy, Entitlement"), (2, "UK Annual Leave Policy, Carrying over"),
    ]


def test_several_references_in_one_marker_and_repeats_keep_their_number(registry):
    _, events = run(registry, ["Both apply [P2, P1]. Again [P2][P1]."])
    assert flatten(events) == "Both apply{1}{2}. Again{1}{2}."


def test_numbers_follow_first_use_not_the_reference(registry):
    _, events = run(registry, ["Carry [P2], then leave [P1]."])
    assert [(e.number, e.section) for e in events if isinstance(e, Citation)] == [
        (1, ("Carrying over",)), (2, ("Entitlement",)),
    ]


def test_made_up_references_are_dropped_and_reported(registry):
    f, events = run(registry, ["Pets are allowed [P9]."])
    assert flatten(events) == "Pets are allowed."
    assert f.unknown == ["P9"]


@pytest.mark.parametrize("text", ["See [the handbook] for more.", "Use [brackets] and [P] and [Px1] freely.", "Ends with ["])
def test_ordinary_brackets_are_left_alone(registry, text):
    _, events = run(registry, list(text))
    assert flatten(events) == text


def test_text_is_not_held_back_longer_than_needed(registry):
    f = CitationFilter(registry)
    assert flatten(f.feed("Hello there. ")) == "Hello there."  # only the trailing space waits
    assert flatten(f.feed("Next [P")) == " Next"
    assert flatten(f.feed("1] done")) == "{1} done"


def test_newlines_are_kept(registry):
    _, events = run(registry, ["Tasks:\n- one [P1]\n- two"])
    assert flatten(events) == "Tasks:\n- one{1}\n- two"
