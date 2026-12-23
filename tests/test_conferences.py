from pathlib import Path

from bracket_matrix.conferences import build_team_conference_rows_from_bart, load_team_conferences
from bracket_matrix.config import DATA_DIR, load_settings
from bracket_matrix.normalize import load_aliases, resolve_team_names


def test_build_team_conference_rows_uses_alias_identity(tmp_path: Path):
    aliases_path = tmp_path / "aliases.csv"
    aliases_path.write_text(
        "alias,canonical_slug,team_display,ncaa_id,espn_id\n"
        "Connecticut,uconn,UConn,,\n",
        encoding="utf-8",
    )
    bart_csv = "rank,team,conf\n1,Connecticut,BE\n2,South Carolina,SEC\n"

    rows = build_team_conference_rows_from_bart(bart_csv, aliases_path)
    rows_by_slug = {row["canonical_slug"]: row for row in rows}

    assert rows_by_slug["uconn"]["conference"] == "BE"
    assert rows_by_slug["uconn"]["team_display"] == "UConn"
    assert rows_by_slug["south-carolina"]["conference"] == "SEC"


def test_load_team_conferences_returns_slug_lookup(tmp_path: Path):
    conferences_path = tmp_path / "team_conferences.csv"
    conferences_path.write_text(
        "canonical_slug,team_display,conference,source_team,source_conference\n"
        "uconn,UConn,BE,Connecticut,BE\n",
        encoding="utf-8",
    )

    conferences = load_team_conferences(conferences_path)
    assert conferences == {"uconn": "BE"}


def test_espn_names_resolve_to_2027_conference_teams():
    expected = {
        "Abilene Chrstn": "abilene-christian",
        "Abilene Christian": "abilene-christian",
        "SC Upstate": "usc-upstate",
        "SC State": "south-carolina-state",
        "Miami": "miami-fl",
        "Miami (FL)": "miami-fl",
        "Miami OH": "miami-oh",
        "Miami (OH)": "miami-oh",
        "Pitt": "pittsburgh",
        "Bethune": "bethune-cookman",
        "MTSU": "middle-tennessee",
        "N'Western St": "northwestern-state",
        "W Carolina": "western-carolina",
        "Texas A&M-CC": "texas-a-and-m-corpus-chris",
    }
    settings = load_settings()
    resolved, unresolved = resolve_team_names(
        list(expected),
        load_aliases(DATA_DIR / "aliases.csv"),
        fuzzy_threshold=settings["fuzzy_threshold"],
        fuzzy_review_threshold=settings["fuzzy_review_threshold"],
        fuzzy_ambiguous_margin=settings["fuzzy_ambiguous_margin"],
    )
    conferences = load_team_conferences(DATA_DIR / "team_conferences_2027.csv")
    assert not unresolved
    assert {name: match.identity.canonical_slug for name, match in resolved.items()} == expected
    assert all(conferences.get(slug) for slug in expected.values())
