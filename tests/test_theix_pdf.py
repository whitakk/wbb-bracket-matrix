import io
from collections import Counter
from pathlib import Path

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from bracket_matrix.scrapers import theix


FIXTURES = Path(__file__).parent / "fixtures"


def test_pdf_discovery_accepts_download_link_and_skips_unrelated_pdf():
    soup = theix.to_soup(
        '<article><a href="/schedule.pdf">Schedule</a>'
        '<a href="/uploads/preseason-bracket.PDF?download=1">Download</a></article>'
    )
    assert theix._bracket_pdf_url(soup, "https://example.com/story/") == (
        "https://example.com/uploads/preseason-bracket.PDF?download=1"
    )


def _bracket_pdf(*, wrong_seed=False, duplicate=False, missing_slot=False):
    """Build a text-layer fixture with two regions per side and a separate key."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=1024, height=768)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
    commands = []

    def label(x, y, name):
        commands.append(f"BT /F1 10 Tf {x} {y} Td ({name}) Tj ET")

    for side, x in enumerate([26, 922]):
        for row in reversed(range(32)):
            if missing_slot and side == 0 and row == 0:
                continue
            y = 600 - row * 17
            slot = side * 32 + row
            if row % 16 in (1, 9, 15):
                seed = {1: 16, 9: 11, 15: 15}[row % 16]
                label(x, y, "A/B")
                label(250, 650 + slot, f"{1 if wrong_seed else seed}. Alpha{slot} vs. Beta{slot}")
            elif slot == 6:
                label(x, y, "Fair")
                label(x + 18, y, "!")
                label(x + 24, y, "eld")
            else:
                label(x, y, f"Team{0 if duplicate and slot == 32 else slot}")
    label(120, 566, "Host City")
    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode())
    page.replace_contents(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_pdf_precedes_photos_and_expands_opening_games(monkeypatch):
    article = (FIXTURES / "theix_pdf_article.html").read_text(encoding="utf-8")
    monkeypatch.setattr(theix, "_fetch_html", lambda _: article)
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    monkeypatch.setattr(theix, "_extract_pairs_with_openai", lambda **kw: pytest.fail("unexpected vision call"))

    def fetch(url):
        assert url == "https://www.theixsports.com/uploads/bracket1223.pdf"
        return _bracket_pdf()

    monkeypatch.setattr(theix, "_fetch_bytes", fetch)
    result = theix.parse_the_ix(
        source_key="the_ix",
        source_name="The IX",
        source_url="https://www.theixsports.com/category/bracketology/",
        html=(FIXTURES / "theix_category.html").read_text(encoding="utf-8"),
        scraped_at_iso="2026-12-23T19:00:00+00:00",
    )
    assert result.updated_at_iso.startswith("2026-12-23")
    assert len(result.rows) == 84
    teams = {row.team_raw: row for row in result.rows}
    assert len(teams) == 84
    assert teams["Fairfield"].seed == 4
    assert teams["Team32"].seed == 1
    assert teams["Team62"].seed == 2
    assert teams["Alpha1"].seed == teams["Beta1"].seed == 16
    assert Counter(row.seed for row in result.rows if row.is_play_in) == {11: 8, 15: 8, 16: 8}
    assert [row.team_raw for row in result.rows if row.seed == "FFO"] == ["Harvard", "Iowa State", "Pittsburgh", "Auburn"]
    assert [row.team_raw for row in result.rows if row.seed == "NFO"] == ["Virginia", "Tulane", "Tulsa", "Arizona"]


@pytest.mark.parametrize("problem, message", [
    ("missing_slot", "32 slots"),
    ("wrong_seed", "opening-round"),
    ("duplicate", "distinct teams"),
])
def test_pdf_rejects_inconsistent_field(problem, message):
    with pytest.raises(RuntimeError, match=message):
        theix._pdf_pairs(_bracket_pdf(**{problem: True}))
