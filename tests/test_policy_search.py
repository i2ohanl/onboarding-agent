import pytest
from policy_helpers import FakeEmbedder, FakeStore

from onboarding_agent.adapters.base import AdapterError
from onboarding_agent.models import Conditions, CustomFieldDef
from onboarding_agent.models.policies.policy import PolicyHit
from onboarding_agent.policies.audience import encode_audience, employee_filter, filterable_attributes
from onboarding_agent.policies.search import MAX_LIMIT, search_policies, search_filter
from onboarding_agent.policies.store import StoreError, vector_index_definition

FIELDS = [
    CustomFieldDef(name="department", allowed_values=["Engineering", "Sales"]),
    CustomFieldDef(name="tshirt_size"),
    CustomFieldDef(name="visa_expiry", type="date"),
]
ATTRS = filterable_attributes(FIELDS)


def test_filterable_attributes_are_standard_plus_string_custom_fields():
    assert ATTRS == ["role", "location", "employment_type", "department", "tshirt_size"]


def test_audience_stores_every_attribute_with_none_for_everyone():
    audience = encode_audience(Conditions({"location": ["London"], "department": ["Engineering", "Sales"]}), ATTRS)
    assert audience == {
        "role": None, "location": ["london"], "employment_type": None,
        "department": ["engineering", "sales"], "tshirt_size": None,
    }
    assert set(encode_audience(Conditions(), ATTRS).values()) == {None}


def test_audience_refuses_an_unfilterable_key():
    # Would silently drop the restriction if stored, so it must never get this far.
    with pytest.raises(ValueError, match="visa_expiry"):
        encode_audience(Conditions({"visa_expiry": ["2027-01-01"]}), ATTRS)


def test_employee_filter_is_my_value_or_everyone(london_employee):
    london_employee.custom_fields = {"department": "Engineering"}
    clauses = employee_filter(london_employee, ATTRS)["$and"]
    assert clauses[1] == {"$or": [{"audience.location": {"$in": ["london"]}}, {"audience.location": {"$eq": None}}]}
    assert clauses[3]["$or"][0] == {"audience.department": {"$in": ["engineering"]}}
    # No t-shirt size on record: only content unrestricted on it.
    assert clauses[4] == {"audience.tshirt_size": {"$eq": None}}


def test_filter_agrees_with_conditions_matches(london_employee, austin_contractor):
    """The Mongo filter must mean exactly what Conditions.matches means, evaluated here in Python."""
    def mongo_match(flt, doc):
        if "$and" in flt:
            return all(mongo_match(c, doc) for c in flt["$and"])
        if "$or" in flt:
            return any(mongo_match(c, doc) for c in flt["$or"])
        (path, op), = flt.items()
        stored = doc[path.split(".", 1)[1]]
        if "$eq" in op:
            return stored is None
        return stored is not None and any(v in stored for v in op["$in"])

    cases = [
        Conditions(), Conditions({"location": ["London"]}), Conditions({"location": ["Austin", "London"]}),
        Conditions({"employment_type": ["contractor"]}), Conditions({"location": ["London"], "employment_type": ["contractor"]}),
        Conditions({"department": ["Engineering"]}),
    ]
    for employee in (london_employee, austin_contractor):
        for cond in cases:
            stored = encode_audience(cond, ATTRS)
            assert mongo_match(employee_filter(employee, ATTRS), stored) == cond.matches(employee), (employee.name, cond)


def test_index_declares_every_filter_path():
    paths = [f["path"] for f in vector_index_definition(1024, ATTRS)["fields"]]
    assert paths == ["embedding", "embedding_model", *(f"audience.{a}" for a in ATTRS)]


def _hit(score: float) -> PolicyHit:
    return PolicyHit(policy_id="p", title="Leave", text="25 days.", score=score)


async def test_search_embeds_query_and_filters_by_model_and_audience(london_employee):
    embedder, store = FakeEmbedder(), FakeStore([_hit(0.9), _hit(0.6)])
    hits = await search_policies("  How much\n holiday? ", london_employee, embedder=embedder, store=store,
                                 attributes=ATTRS, limit=3)
    assert len(hits) == 2
    assert embedder.queries == ["How much holiday?"]
    call = store.searches[0]
    assert call["filter"] == search_filter(london_employee, ATTRS, "fake-embed")
    assert call["filter"]["$and"][0] == {"embedding_model": {"$eq": "fake-embed"}}
    assert call["limit"] == 3 and call["num_candidates"] >= 100


async def test_search_min_score_and_limits(london_employee):
    store = FakeStore([_hit(0.9), _hit(0.6)])
    hits = await search_policies("q", london_employee, embedder=FakeEmbedder(), store=store, attributes=ATTRS, min_score=0.7)
    assert [h.score for h in hits] == [0.9]
    await search_policies("q", london_employee, embedder=FakeEmbedder(), store=store, attributes=ATTRS, limit=500)
    assert store.searches[-1]["limit"] == MAX_LIMIT


async def test_blank_question_searches_nothing(london_employee):
    embedder, store = FakeEmbedder(), FakeStore([_hit(0.9)])
    assert await search_policies(" \n ", london_employee, embedder=embedder, store=store, attributes=ATTRS) == []
    assert embedder.queries == [] and store.searches == []


async def test_outages_raise_instead_of_looking_like_no_results(london_employee):
    with pytest.raises(AdapterError):
        await search_policies("q", london_employee, embedder=FakeEmbedder(fail=True), store=FakeStore(), attributes=ATTRS)
    with pytest.raises(StoreError):
        await search_policies("q", london_employee, embedder=FakeEmbedder(),
                              store=FakeStore(fail=StoreError("down")), attributes=ATTRS)


def test_citation_label():
    hit = PolicyHit(policy_id="p", title="Leave", section=["Annual", "Carry over"], text="t", score=1,
                    effective_date="2026-01-01")
    assert hit.citation_label == "Leave (effective 2026-01-01), Annual > Carry over"
    assert PolicyHit(policy_id="p", title="Handbook", page=4, text="t", score=1).citation_label == "Handbook, page 4"
    assert PolicyHit(policy_id="p", title="Handbook", text="t", score=1).citation_label == "Handbook"
