from onboarding_agent.policies.chunking import Chunk, chunk_sections, embedding_text
from onboarding_agent.policies.parsing import Section


def test_short_paragraphs_are_packed_within_a_section():
    sections = [Section(["Leave"], "Para one.\n\nPara two.\n\nPara three.")]
    chunks = chunk_sections(sections, max_chars=25)
    assert [c.text for c in chunks] == ["Para one.\n\nPara two.", "Para three."]
    assert all(c.heading_path == ["Leave"] for c in chunks)


def test_chunks_never_span_sections():
    sections = [Section(["A"], "Short."), Section(["B"], "Also short.")]
    assert [(c.heading_path, c.text) for c in chunk_sections(sections, max_chars=1000)] == [
        (["A"], "Short."), (["B"], "Also short."),
    ]


def test_long_paragraph_splits_at_sentences_and_rejoins_with_spaces():
    text = "First sentence here. Second sentence here. Third sentence here."
    chunks = chunk_sections([Section([], text)], max_chars=45)
    assert [c.text for c in chunks] == ["First sentence here. Second sentence here.", "Third sentence here."]


def test_long_sentence_splits_at_words_and_huge_word_is_cut():
    chunks = chunk_sections([Section([], "alpha beta gamma delta " + "x" * 25)], max_chars=12)
    assert all(len(c.text) <= 12 for c in chunks)
    assert "".join(c.text.replace(" ", "") for c in chunks) == "alphabetagammadelta" + "x" * 25


def test_no_chunk_exceeds_the_cap():
    text = "\n\n".join(" ".join(f"word{i}{j}." for j in range(40)) for i in range(20))
    assert max(len(c.text) for c in chunk_sections([Section([], text)], max_chars=200)) <= 200


def test_title_heading_is_dropped_from_paths():
    sections = [Section(["UK Leave Policy"], "Intro."), Section(["uk leave policy", "Entitlement"], "25 days.")]
    chunks = chunk_sections(sections, max_chars=100, title="UK Leave Policy")
    assert [c.heading_path for c in chunks] == [[], ["Entitlement"]]


def test_embedding_text_carries_title_and_path():
    assert embedding_text("Leave Policy", Chunk("Up to 5 days.", ["Annual", "Carry over"])) == (
        "Leave Policy > Annual > Carry over\n\nUp to 5 days."
    )
    assert embedding_text("Handbook", Chunk("Text.", [], page=3)) == "Handbook (page 3)\n\nText."
