import io
import zipfile

import pytest

from onboarding_agent.policies.parsing import MAX_FILE_BYTES, ParseError, parse_policy_file, sections_to_markdown
from policy_helpers import make_docx, make_pdf

MD = b"""\xef\xbb\xbf# Leave Policy

Intro text.

## Annual leave

25 days.

### Carrying over

Up to 5 days.

```
# not a heading, it's in a code block
```

## Sick leave ##

Tell your manager.
"""


def test_markdown_keeps_heading_paths():
    sections = parse_policy_file("leave.md", MD)
    assert [(s.heading_path, s.text.splitlines()[0]) for s in sections] == [
        (["Leave Policy"], "Intro text."),
        (["Leave Policy", "Annual leave"], "25 days."),
        (["Leave Policy", "Annual leave", "Carrying over"], "Up to 5 days."),
        (["Leave Policy", "Sick leave"], "Tell your manager."),  # closing #'s stripped, back up a level
    ]
    assert "# not a heading" in sections[2].text


def test_markdown_text_before_any_heading_and_skipped_levels():
    sections = parse_policy_file("x.markdown", b"Preamble.\n\n### Deep\n\nText.\n# Top\n\nMore.")
    assert [s.heading_path for s in sections] == [[], ["Deep"], ["Top"]]


def test_markdown_must_be_utf8():
    with pytest.raises(ParseError, match="not UTF-8"):
        parse_policy_file("x.md", b"\xff\xfe\x00bad")


def test_docx_headings_lists_and_tables():
    sections = parse_policy_file("expenses.docx", make_docx())
    paths = [s.heading_path for s in sections]
    assert paths == [["Expenses Policy"], ["Expenses Policy", "Limits"], ["Expenses Policy", "Limits", "Hotels"]]
    limits = sections[1].text
    assert "- Meals up to £40 per day." in limits
    assert "Item | Limit" in limits and "Hotel | £180" in limits


def test_pdf_sections_are_pages():
    sections = parse_policy_file("handbook.pdf", make_pdf(["Page one text.", "", "Page three (final)."]))
    assert [(s.page, s.text) for s in sections] == [(1, "Page one text."), (3, "Page three (final).")]


@pytest.mark.parametrize(
    ("name", "data", "message"),
    [
        ("policy.txt", b"text", "unsupported file type"),
        ("policy.md", b"", "is empty"),
        ("policy.md", b"   \n\n  ", "contains no text"),
        ("policy.pdf", b"<html>not a pdf</html>", "isn't a PDF"),
        ("policy.pdf", b"%PDF-1.4 garbage", "isn't a readable PDF"),
        ("policy.pdf", make_pdf([""]), "no extractable text"),
        ("policy.docx", b"PK\x03\x04 not really a zip", "isn't a readable Word document"),
    ],
)
def test_unreadable_files_give_clear_errors(name, data, message):
    with pytest.raises(ParseError, match=message):
        parse_policy_file(name, data)


def test_docx_that_is_a_zip_but_not_word():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(ParseError, match="isn't a readable Word document"):
        parse_policy_file("policy.docx", buf.getvalue())


def test_oversized_file_rejected_before_parsing():
    with pytest.raises(ParseError, match="larger than"):
        parse_policy_file("big.md", b"x" * (MAX_FILE_BYTES + 1))


def test_password_protected_pdf():
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf(["Secret."]))))
    writer.encrypt(user_password="pw", owner_password="owner")
    buf = io.BytesIO()
    writer.write(buf)
    with pytest.raises(ParseError, match="password-protected"):
        parse_policy_file("locked.pdf", buf.getvalue())


def test_markdown_rendering_keeps_parent_headings():
    sections = parse_policy_file("x.md", b"# Leave\n## Annual\n\n25 days.\n## Sick\n\nCall in.")
    assert sections_to_markdown(sections) == "# Leave\n\n## Annual\n\n25 days.\n\n## Sick\n\nCall in."
