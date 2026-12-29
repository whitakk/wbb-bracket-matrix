from __future__ import annotations

import os
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from bracket_matrix.analytics import (
    BART_POWER_URL,
    NCAA_AUTO_BIDS_URL,
    NCAA_NET_RANKING_URL,
    NCAA_WAB_RANKING_URL,
    assign_greedy_cross_source_matches,
    combine_ncaa_wab_and_net_rows,
    merge_analytics_rows,
    parse_ncaa_auto_bids_table,
    parse_bart_power_table,
    parse_bart_power_csv,
    parse_ncaa_net_table,
    parse_ncaa_wab_table,
    suggest_cross_source_matches,
)
from bracket_matrix.conferences import (
    DEFAULT_BART_SEASON,
    TEAM_CONFERENCE_FIELDNAMES,
    build_team_conference_rows_from_bart,
    fetch_bart_team_results_csv,
    load_team_conferences,
)
from bracket_matrix.config import PipelinePaths, get_default_paths, load_settings, load_sources
from bracket_matrix.io_utils import cleanup_old_csv, ensure_dirs, read_dict_csv, utc_compact_timestamp, utc_now_iso, write_dict_csv
from bracket_matrix.merge import build_matrix_rows
from bracket_matrix.normalize import is_placeholder_team, load_aliases, resolve_team_names
from bracket_matrix.render import render_index_html
from bracket_matrix.scrapers import PARSERS
from bracket_matrix.scrapers.common import fetch_html, fetch_html_playwright, normalize_ws, to_soup
from bracket_matrix.scrapers.espn import is_probably_blocked
from bracket_matrix.scrapers.common import parse_seed_value
from bracket_matrix.types import SourceMeta, SourceProjectionRow
from bracket_matrix.season import SourceUnavailable, validate_update_date, validate_ncaa_rankings_date


DEFAULT_RAW_FIELDNAMES = [
    "source_key",
    "source_name",
    "source_url",
    "source_updated_at_raw",
    "source_updated_at_iso",
    "team_raw",
    "seed",
    "is_play_in",
    "scraped_at_iso",
]

DEFAULT_META_FIELDNAMES = [
    "source_key",
    "source_name",
    "source_url",
    "source_updated_at_raw",
    "source_updated_at_iso",
    "scraped_at_iso",
    "status",
    "error_message",
    "row_count",
]


def _latest_paths(paths: PipelinePaths) -> dict[str, Path]:
    return {
        "raw": paths.latest_dir / "source_rows_latest.csv",
        "meta": paths.latest_dir / "source_status_latest.csv",
        "resolved": paths.latest_dir / "resolved_rows_latest.csv",
        "matrix": paths.latest_dir / "matrix_latest.csv",
        "unresolved": paths.latest_dir / "unresolved_matches_latest.csv",
        "analytics_ncaa": paths.latest_dir / "analytics_ncaa_metrics_latest.csv",
        "analytics_bart": paths.latest_dir / "analytics_bart_power_latest.csv",
        "analytics_merged": paths.latest_dir / "analytics_merged_latest.csv",
        "analytics_mapping_issues": paths.latest_dir / "analytics_mapping_issues_latest.csv",
        "analytics_match_suggestions": paths.latest_dir / "analytics_match_suggestions_latest.csv",
        "analytics_match_assignments": paths.latest_dir / "analytics_match_assignments_latest.csv",
        "analytics_auto_bids": paths.latest_dir / "analytics_auto_bids_latest.csv",
    }


ANALYTICS_NCAA_FIELDS = [
    "team",
    "conference",
    "net_rank",
    "wab_rank",
    "wab",
    "q1_w",
    "q1_l",
    "q2_w",
    "q2_l",
    "q3_w",
    "q3_l",
    "q4_w",
    "q4_l",
]

ANALYTICS_BART_FIELDS = ["team", "conference", "bart_rank", "barthag"]

ANALYTICS_MERGED_FIELDS = [
    "canonical_slug",
    "team_display",
    "conference",
    "ncaa_team",
    "ncaa_conference",
    "net_rank",
    "wab_rank",
    "wab",
    "q1_w",
    "q1_l",
    "q2_w",
    "q2_l",
    "q3_w",
    "q3_l",
    "q4_w",
    "q4_l",
    "bart_team",
    "bart_conference",
    "bart_rank",
    "barthag",
    "present_in_ncaa",
    "present_in_bart",
]

ANALYTICS_MAPPING_ISSUE_FIELDS = [
    "issue_type",
    "source",
    "team_raw",
    "canonical_slug",
    "detail",
]

ANALYTICS_MATCH_SUGGESTION_FIELDS = [
    "ncaa_team",
    "ncaa_conference",
    "ncaa_canonical_slug",
    "bart_team_candidate",
    "bart_conference",
    "bart_canonical_slug",
    "candidate_rank",
    "name_score",
    "conference_match",
    "combined_score",
    "confidence",
    "suggested_alias",
]

ANALYTICS_MATCH_ASSIGNMENT_FIELDS = [
    "assignment_rank",
    "ncaa_team",
    "ncaa_conference",
    "ncaa_canonical_slug",
    "bart_team_candidate",
    "bart_conference",
    "bart_canonical_slug",
    "name_score",
    "conference_match",
    "combined_score",
    "confidence",
    "suggested_alias",
]

ANALYTICS_AUTO_BIDS_FIELDS = [
    "conference",
    "team_raw",
    "canonical_slug",
    "team_display",
    "resolution_method",
    "resolution_confidence",
]


def _serialize_row(row: SourceProjectionRow) -> dict[str, str | int | bool]:
    payload = row.to_dict()
    payload["seed"] = str(payload["seed"]) if isinstance(payload["seed"], str) else int(payload["seed"])
    payload["is_play_in"] = bool(payload["is_play_in"])
    return payload


def _parse_raw_row(row: dict[str, str]) -> SourceProjectionRow:
    seed_value = parse_seed_value(row["seed"])
    if seed_value is None:
        raise ValueError(f"Invalid seed value: {row['seed']}")
    return SourceProjectionRow(
        source_key=row["source_key"],
        source_name=row["source_name"],
        source_url=row["source_url"],
        source_updated_at_raw=row.get("source_updated_at_raw", ""),
        source_updated_at_iso=row.get("source_updated_at_iso", ""),
        team_raw=row["team_raw"],
        seed=seed_value,
        is_play_in=str(row.get("is_play_in", "")).lower() in {"1", "true", "yes"},
        scraped_at_iso=row.get("scraped_at_iso", ""),
    )


def _extract_manual_article_url_from_html(html: str) -> str:
    soup = to_soup(html)

    for selector, attribute in [
        ("meta[property='og:url']", "content"),
        ("meta[name='og:url']", "content"),
        ("link[rel='canonical']", "href"),
    ]:
        node = soup.select_one(selector)
        if node is None:
            continue
        value = normalize_ws(str(node.attrs.get(attribute, "")))
        if value:
            return value

    return ""


def _load_previous_latest_rows_by_source(paths: PipelinePaths) -> dict[str, list[SourceProjectionRow]]:
    latest_raw_path = _latest_paths(paths)["raw"]
    if not latest_raw_path.exists():
        return {}

    rows_by_source: dict[str, list[SourceProjectionRow]] = {}
    for raw_row in read_dict_csv(latest_raw_path):
        try:
            row = _parse_raw_row(raw_row)
        except Exception:  # noqa: BLE001
            continue
        rows_by_source.setdefault(row.source_key, []).append(row)
    return rows_by_source


def _load_previous_latest_meta_by_source(paths: PipelinePaths) -> dict[str, dict[str, str]]:
    latest_meta_path = _latest_paths(paths)["meta"]
    if not latest_meta_path.exists():
        return {}

    meta_by_source: dict[str, dict[str, str]] = {}
    for meta_row in read_dict_csv(latest_meta_path):
        source_key = meta_row.get("source_key", "")
        if source_key:
            meta_by_source[source_key] = meta_row
    return meta_by_source


def _validate_projection(rows: list[SourceProjectionRow], updated_iso: str, settings: dict[str, Any]) -> None:
    if not rows:
        raise SourceUnavailable("No projection rows found; page may be blocked or not yet updated")
    validate_update_date(updated_iso, settings)
    expected_count = settings.get("tournament_field_size")
    field_count = sum(isinstance(row.seed, int) for row in rows)
    if expected_count and field_count != int(expected_count):
        raise SourceUnavailable(f"Expected {expected_count} field teams, found {field_count}")


def run_scrape(
    *,
    paths: PipelinePaths | None = None,
    enable_playwright_fallback: bool = True,
    fetcher: Callable[[str, int, str], str] = fetch_html,
    playwright_fetcher: Callable[[str, int], str] = fetch_html_playwright,
) -> dict[str, Path]:
    active_paths = paths or get_default_paths()
    settings = load_settings(active_paths)
    sources = load_sources(active_paths)

    ensure_dirs([active_paths.data_dir, active_paths.latest_dir, active_paths.snapshot_dir, active_paths.site_dir])

    timestamp = utc_compact_timestamp()
    scraped_at_iso = utc_now_iso()

    previous_rows_by_source = _load_previous_latest_rows_by_source(active_paths)
    previous_meta_by_source = _load_previous_latest_meta_by_source(active_paths)

    all_rows: list[dict[str, str | int | bool]] = []
    all_meta: list[dict[str, str | int]] = []

    for source in sources:
        source_key = source["source_key"]
        source_name = source["source_name"]
        source_url = source["source_url"]
        parser_key = source["parser"]
        parser_fn = PARSERS[parser_key]

        source_rows: list[SourceProjectionRow] = []
        updated_at_raw = ""
        updated_at_iso = ""
        status = "ok"
        error_message = ""

        try:
            if not source.get("enabled", True):
                raise SourceUnavailable(str(source.get("disabled_reason", "Source disabled")))
            manual_html_path_raw = str(source.get("manual_html_path", "") or "").strip()
            html = ""
            parse_source_url = source_url

            if manual_html_path_raw:
                manual_html_path = Path(manual_html_path_raw)
                if not manual_html_path.is_absolute():
                    manual_html_path = active_paths.root_dir / manual_html_path

                if manual_html_path.exists():
                    html = manual_html_path.read_text(encoding="utf-8")
                    parse_source_url = _extract_manual_article_url_from_html(html) or parse_source_url

            if not html:
                html = fetcher(
                    str(source.get("data_url") or source_url),
                    timeout_seconds=int(settings["request_timeout_seconds"]),
                    user_agent=str(settings["user_agent"]),
                )

            result = parser_fn(
                source_key=source_key,
                source_name=source_name,
                source_url=parse_source_url,
                html=html,
                scraped_at_iso=scraped_at_iso,
            )
            source_rows = result.rows
            updated_at_raw = result.updated_at_raw
            updated_at_iso = result.updated_at_iso

            min_rows_for_fallback = int(source.get("min_rows_for_playwright_fallback", 0) or 0)
            too_few_rows = min_rows_for_fallback > 0 and len(source_rows) < min_rows_for_fallback

            should_try_playwright = (
                enable_playwright_fallback
                and bool(source.get("use_playwright_fallback", False))
                and (not source_rows or too_few_rows or (parser_key == "espn" and is_probably_blocked(html)))
            )
            if should_try_playwright:
                html_pw = playwright_fetcher(
                    source_url,
                    timeout_seconds=int(settings["request_timeout_seconds"]),
                )
                result_pw = parser_fn(
                    source_key=source_key,
                    source_name=source_name,
                    source_url=source_url,
                    html=html_pw,
                    scraped_at_iso=scraped_at_iso,
                )
                if result_pw.rows:
                    source_rows = result_pw.rows
                    updated_at_raw = result_pw.updated_at_raw
                    updated_at_iso = result_pw.updated_at_iso

            _validate_projection(source_rows, updated_at_iso, settings)
        except SourceUnavailable as exc:
            status = "unavailable"
            error_message = str(exc)
            source_rows = []
        except Exception as exc:  # noqa: BLE001
            status = "error"
            error_message = str(exc)
            source_rows = []

        # A bracket may roll off a news page before its successor is published.
        if source.get("enabled", True) and source.get("require_newer_than_previous", False):
            previous_rows = previous_rows_by_source.get(source_key, [])
            previous_meta = previous_meta_by_source.get(source_key, {})
            previous_iso = previous_meta.get("source_updated_at_iso", "")
            if previous_rows and previous_iso and (not source_rows or updated_at_iso <= previous_iso):
                try:
                    _validate_projection(previous_rows, previous_iso, settings)
                except SourceUnavailable:
                    pass
                else:
                    if error_message:
                        error_message = f"Keeping previous bracket. {error_message}"
                    source_rows = previous_rows
                    updated_at_raw = previous_meta.get("source_updated_at_raw", "")
                    updated_at_iso = previous_iso
                    status = "ok"
            if source_rows:
                source_url = source_rows[0].source_url

        if error_message:
            print(f"[scrape] {source_key} {status}: {error_message}")

        all_rows.extend(_serialize_row(row) for row in source_rows)
        all_meta.append(
            asdict(
                SourceMeta(
                    source_key=source_key,
                    source_name=source_name,
                    source_url=source_url,
                    source_updated_at_raw=updated_at_raw,
                    source_updated_at_iso=updated_at_iso,
                    scraped_at_iso=scraped_at_iso,
                    status=status,
                    error_message=error_message,
                    row_count=len(source_rows),
                )
            )
        )

    latest = _latest_paths(active_paths)
    write_dict_csv(latest["raw"], all_rows, fieldnames=DEFAULT_RAW_FIELDNAMES)
    write_dict_csv(latest["meta"], all_meta, fieldnames=DEFAULT_META_FIELDNAMES)

    write_dict_csv(active_paths.snapshot_dir / f"source_rows_{timestamp}.csv", all_rows, fieldnames=DEFAULT_RAW_FIELDNAMES)
    write_dict_csv(active_paths.snapshot_dir / f"source_status_{timestamp}.csv", all_meta, fieldnames=DEFAULT_META_FIELDNAMES)

    return latest


def run_build(*, paths: PipelinePaths | None = None) -> dict[str, Path]:
    active_paths = paths or get_default_paths()
    settings = load_settings(active_paths)
    latest = _latest_paths(active_paths)
    timestamp = utc_compact_timestamp()

    raw_rows = [_parse_raw_row(row) for row in read_dict_csv(latest["raw"])]
    source_meta_rows = read_dict_csv(latest["meta"])
    source_keys = [row["source_key"] for row in source_meta_rows]

    filtered_rows = []
    for row in raw_rows:
        try:
            validate_update_date(row.source_updated_at_iso, settings)
        except SourceUnavailable:
            continue
        if not is_placeholder_team(row.team_raw):
            filtered_rows.append(row)
    filtered_placeholder_names = sorted(
        {
            normalize_ws(row.team_raw)
            for row in raw_rows
            if is_placeholder_team(row.team_raw)
        }
    )
    if filtered_placeholder_names:
        preview_count = 12
        preview = ", ".join(filtered_placeholder_names[:preview_count])
        remainder = len(filtered_placeholder_names) - preview_count
        suffix = f" (+{remainder} more)" if remainder > 0 else ""
        print(f"[build] filtered placeholder teams: {preview}{suffix}")

    aliases = load_aliases(active_paths.data_dir / "aliases.csv")
    team_names = [row.team_raw for row in filtered_rows]

    resolved, unresolved = resolve_team_names(
        team_names=team_names,
        aliases=aliases,
        fuzzy_threshold=float(settings["fuzzy_threshold"]),
        fuzzy_review_threshold=float(settings["fuzzy_review_threshold"]),
        fuzzy_ambiguous_margin=float(settings["fuzzy_ambiguous_margin"]),
    )

    matrix_input_rows = [row for row in filtered_rows if row.team_raw in resolved]
    matrix_rows = build_matrix_rows(matrix_input_rows, resolved, source_keys)
    conference_file = f"team_conferences_{settings['season_end_year']}.csv" if settings.get("season_end_year") else "team_conferences.csv"
    team_conferences = load_team_conferences(active_paths.data_dir / conference_file)

    missing_conference_slugs: set[str] = set()
    for matrix_row in matrix_rows:
        matrix_row.conference = team_conferences.get(matrix_row.canonical_slug, "")
        if not matrix_row.conference:
            missing_conference_slugs.add(matrix_row.canonical_slug)
    for slug in sorted(missing_conference_slugs):
        print(f"[build] WARNING: no conference found for team slug '{slug}'")

    resolved_rows: list[dict[str, str | int | float]] = []
    for row in matrix_input_rows:
        resolution = resolved[row.team_raw]
        resolved_rows.append(
            {
                **_serialize_row(row),
                "canonical_slug": resolution.identity.canonical_slug,
                "team_display": resolution.identity.team_display,
                "ncaa_id": resolution.identity.ncaa_id,
                "espn_id": resolution.identity.espn_id,
                "conference": team_conferences.get(resolution.identity.canonical_slug, ""),
                "resolution_method": resolution.method,
                "resolution_confidence": round(resolution.confidence, 2),
            }
        )

    matrix_flat = [row.to_flat_dict(source_keys) for row in matrix_rows]
    unresolved_rows = [
        {
            "team_raw": item.team_raw,
            "normalized": item.normalized,
            "best_match_slug": item.best_match_slug,
            "best_score": item.best_score,
            "second_score": item.second_score,
            "reason": item.reason,
        }
        for item in unresolved
    ]

    resolved_fields = DEFAULT_RAW_FIELDNAMES + [
        "canonical_slug",
        "team_display",
        "ncaa_id",
        "espn_id",
        "conference",
        "resolution_method",
        "resolution_confidence",
    ]

    matrix_fields = [
        "canonical_slug",
        "team_display",
        "ncaa_id",
        "espn_id",
        "appearances",
        "avg_seed",
        "conference",
    ] + source_keys

    unresolved_fields = [
        "team_raw",
        "normalized",
        "best_match_slug",
        "best_score",
        "second_score",
        "reason",
    ]

    write_dict_csv(latest["resolved"], resolved_rows, fieldnames=resolved_fields)
    write_dict_csv(latest["matrix"], matrix_flat, fieldnames=matrix_fields)
    write_dict_csv(latest["unresolved"], unresolved_rows, fieldnames=unresolved_fields)

    analytics_ncaa_rows: list[dict[str, str]] = []
    analytics_bart_rows: list[dict[str, str]] = []

    ncaa_wab_url = str(settings.get("analytics_ncaa_wab_url", NCAA_WAB_RANKING_URL))
    ncaa_net_url = str(settings.get("analytics_ncaa_net_url", NCAA_NET_RANKING_URL))
    ncaa_auto_bids_url = str(settings.get("analytics_ncaa_auto_bids_url", NCAA_AUTO_BIDS_URL))
    bart_url = str(settings.get("analytics_bart_power_url", BART_POWER_URL))

    try:
        ncaa_wab_html = fetch_html(
            ncaa_wab_url,
            timeout_seconds=int(settings["request_timeout_seconds"]),
            user_agent=str(settings["user_agent"]),
        )
        ncaa_net_html = fetch_html(
            ncaa_net_url,
            timeout_seconds=int(settings["request_timeout_seconds"]),
            user_agent=str(settings["user_agent"]),
        )
        validate_ncaa_rankings_date(ncaa_wab_html, settings)
        validate_ncaa_rankings_date(ncaa_net_html, settings)
        wab_rows = parse_ncaa_wab_table(ncaa_wab_html)
        net_rows = parse_ncaa_net_table(ncaa_net_html)
        analytics_ncaa_rows, ncaa_mapping_issues = combine_ncaa_wab_and_net_rows(
            wab_rows=wab_rows,
            net_rows=net_rows,
            aliases_path=active_paths.data_dir / "aliases.csv",
            fuzzy_threshold=float(settings["fuzzy_threshold"]),
            fuzzy_review_threshold=float(settings["fuzzy_review_threshold"]),
            fuzzy_ambiguous_margin=float(settings["fuzzy_ambiguous_margin"]),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[build] analytics ncaa fetch/parse failed: {exc}")
        ncaa_mapping_issues = []
        if latest["analytics_ncaa"].exists():
            analytics_ncaa_rows = read_dict_csv(latest["analytics_ncaa"])

    try:
        if settings.get("season_end_year"):
            csv_text = fetch_bart_team_results_csv(
                season=int(settings["season_end_year"]),
                timeout_seconds=int(settings["request_timeout_seconds"]),
                user_agent=str(settings["user_agent"]),
            )
            analytics_bart_rows = parse_bart_power_csv(csv_text)
        else:
            bart_html = fetch_html_playwright(
                bart_url,
                timeout_seconds=max(40, int(settings["request_timeout_seconds"])),
            )
            try:
                analytics_bart_rows = parse_bart_power_table(bart_html)
            except Exception:  # noqa: BLE001
                bart_html = fetch_html(
                    bart_url,
                    timeout_seconds=int(settings["request_timeout_seconds"]),
                    user_agent=str(settings["user_agent"]),
                )
                analytics_bart_rows = parse_bart_power_table(bart_html)
    except Exception as exc:  # noqa: BLE001
        print(f"[build] analytics bart fetch/parse failed: {exc}")
        if latest["analytics_bart"].exists():
            analytics_bart_rows = read_dict_csv(latest["analytics_bart"])

    analytics_merged_rows, analytics_mapping_issues = merge_analytics_rows(
        ncaa_rows=analytics_ncaa_rows,
        bart_rows=analytics_bart_rows,
        aliases_path=active_paths.data_dir / "aliases.csv",
        fuzzy_threshold=float(settings["fuzzy_threshold"]),
        fuzzy_review_threshold=float(settings["fuzzy_review_threshold"]),
        fuzzy_ambiguous_margin=float(settings["fuzzy_ambiguous_margin"]),
    )
    analytics_mapping_issues = ncaa_mapping_issues + analytics_mapping_issues
    analytics_match_suggestions = suggest_cross_source_matches(analytics_merged_rows)
    analytics_match_assignments = assign_greedy_cross_source_matches(analytics_merged_rows)

    analytics_auto_bids_rows: list[dict[str, str | float]] = []
    try:
        if not ncaa_auto_bids_url:
            raise SourceUnavailable("No current-season auto-bid article configured")
        if settings.get("season_end_year") and f"/{settings['season_end_year']}-" not in ncaa_auto_bids_url:
            raise SourceUnavailable("Auto-bid article URL is not from the tournament year")
        auto_bids_html = fetch_html(
            ncaa_auto_bids_url,
            timeout_seconds=int(settings["request_timeout_seconds"]),
            user_agent=str(settings["user_agent"]),
        )
        auto_bids_rows = parse_ncaa_auto_bids_table(auto_bids_html)
        auto_bid_team_names = [row["team"] for row in auto_bids_rows]
        aliases = load_aliases(active_paths.data_dir / "aliases.csv")
        resolved_auto_bids, _ = resolve_team_names(
            team_names=auto_bid_team_names,
            aliases=aliases,
            fuzzy_threshold=float(settings["fuzzy_threshold"]),
            fuzzy_review_threshold=float(settings["fuzzy_review_threshold"]),
            fuzzy_ambiguous_margin=float(settings["fuzzy_ambiguous_margin"]),
        )
        for row in auto_bids_rows:
            team_raw = row["team"]
            resolution = resolved_auto_bids.get(team_raw)
            if resolution is None:
                continue
            analytics_auto_bids_rows.append(
                {
                    "conference": row["conference"],
                    "team_raw": team_raw,
                    "canonical_slug": resolution.identity.canonical_slug,
                    "team_display": resolution.identity.team_display,
                    "resolution_method": resolution.method,
                    "resolution_confidence": resolution.confidence,
                }
            )
    except Exception as exc:  # noqa: BLE001
        print(f"[build] analytics auto-bids fetch/parse failed: {exc}")
        if latest["analytics_auto_bids"].exists():
            analytics_auto_bids_rows = read_dict_csv(latest["analytics_auto_bids"])

    write_dict_csv(latest["analytics_ncaa"], analytics_ncaa_rows, fieldnames=ANALYTICS_NCAA_FIELDS)
    write_dict_csv(latest["analytics_bart"], analytics_bart_rows, fieldnames=ANALYTICS_BART_FIELDS)
    write_dict_csv(latest["analytics_merged"], analytics_merged_rows, fieldnames=ANALYTICS_MERGED_FIELDS)
    write_dict_csv(
        latest["analytics_mapping_issues"],
        analytics_mapping_issues,
        fieldnames=ANALYTICS_MAPPING_ISSUE_FIELDS,
    )
    write_dict_csv(
        latest["analytics_match_suggestions"],
        analytics_match_suggestions,
        fieldnames=ANALYTICS_MATCH_SUGGESTION_FIELDS,
    )
    write_dict_csv(
        latest["analytics_match_assignments"],
        analytics_match_assignments,
        fieldnames=ANALYTICS_MATCH_ASSIGNMENT_FIELDS,
    )
    write_dict_csv(
        latest["analytics_auto_bids"],
        analytics_auto_bids_rows,
        fieldnames=ANALYTICS_AUTO_BIDS_FIELDS,
    )

    write_dict_csv(active_paths.snapshot_dir / f"resolved_rows_{timestamp}.csv", resolved_rows, fieldnames=resolved_fields)
    write_dict_csv(active_paths.snapshot_dir / f"matrix_{timestamp}.csv", matrix_flat, fieldnames=matrix_fields)
    write_dict_csv(active_paths.snapshot_dir / f"unresolved_matches_{timestamp}.csv", unresolved_rows, fieldnames=unresolved_fields)
    write_dict_csv(
        active_paths.snapshot_dir / f"analytics_ncaa_metrics_{timestamp}.csv",
        analytics_ncaa_rows,
        fieldnames=ANALYTICS_NCAA_FIELDS,
    )
    write_dict_csv(
        active_paths.snapshot_dir / f"analytics_bart_power_{timestamp}.csv",
        analytics_bart_rows,
        fieldnames=ANALYTICS_BART_FIELDS,
    )
    write_dict_csv(
        active_paths.snapshot_dir / f"analytics_merged_{timestamp}.csv",
        analytics_merged_rows,
        fieldnames=ANALYTICS_MERGED_FIELDS,
    )
    write_dict_csv(
        active_paths.snapshot_dir / f"analytics_mapping_issues_{timestamp}.csv",
        analytics_mapping_issues,
        fieldnames=ANALYTICS_MAPPING_ISSUE_FIELDS,
    )
    write_dict_csv(
        active_paths.snapshot_dir / f"analytics_match_suggestions_{timestamp}.csv",
        analytics_match_suggestions,
        fieldnames=ANALYTICS_MATCH_SUGGESTION_FIELDS,
    )
    write_dict_csv(
        active_paths.snapshot_dir / f"analytics_match_assignments_{timestamp}.csv",
        analytics_match_assignments,
        fieldnames=ANALYTICS_MATCH_ASSIGNMENT_FIELDS,
    )
    write_dict_csv(
        active_paths.snapshot_dir / f"analytics_auto_bids_{timestamp}.csv",
        analytics_auto_bids_rows,
        fieldnames=ANALYTICS_AUTO_BIDS_FIELDS,
    )

    return latest


def run_publish(*, paths: PipelinePaths | None = None) -> dict[str, Path]:
    active_paths = paths or get_default_paths()
    settings = load_settings(active_paths)
    latest = _latest_paths(active_paths)

    matrix_rows_raw = read_dict_csv(latest["matrix"])
    source_meta_rows = read_dict_csv(latest["meta"])
    analytics_rows = read_dict_csv(latest["analytics_merged"]) if latest["analytics_merged"].exists() else []
    analytics_auto_bids_rows = read_dict_csv(latest["analytics_auto_bids"]) if latest["analytics_auto_bids"].exists() else []
    forced_ebs_autobid_slugs = {
        (row.get("canonical_slug") or "").strip()
        for row in analytics_auto_bids_rows
        if (row.get("canonical_slug") or "").strip()
    }

    source_keys = [row["source_key"] for row in source_meta_rows]
    source_key_to_name = {row["source_key"]: row["source_name"] for row in source_meta_rows}

    matrix_rows = []
    for row in matrix_rows_raw:
        source_seeds = {
            source_key: parse_seed_value(row[source_key]) if row.get(source_key) else None
            for source_key in source_keys
        }
        from bracket_matrix.types import MatrixRow

        matrix_rows.append(
            MatrixRow(
                canonical_slug=row["canonical_slug"],
                team_display=row["team_display"],
                ncaa_id=row.get("ncaa_id", ""),
                espn_id=row.get("espn_id", ""),
                appearances=int(row.get("appearances", 0)),
                avg_seed=float(row.get("avg_seed", 99)),
                conference=row.get("conference", ""),
                source_seeds=source_seeds,
            )
        )

    render_index_html(
        matrix_rows=matrix_rows,
        source_meta_rows=source_meta_rows,
        source_keys=source_keys,
        source_key_to_name=source_key_to_name,
        generated_at_iso=utc_now_iso(),
        analytics_rows=analytics_rows,
        forced_aggregate_autobid_slugs=forced_ebs_autobid_slugs,
        forced_ebs_autobid_slugs=forced_ebs_autobid_slugs,
        output_path=active_paths.site_dir / "index.html",
        field_size=int(settings.get("tournament_field_size", 76)),
        opening_round_teams=int(settings.get("opening_round_teams_per_category", 12)),
        season_label=str(settings.get("season", "")),
    )

    # Copy latest CSV artifacts into site output for download.
    for key in [
        "matrix",
        "resolved",
        "unresolved",
        "meta",
        "analytics_merged",
        "analytics_mapping_issues",
        "analytics_match_suggestions",
        "analytics_match_assignments",
        "analytics_auto_bids",
    ]:
        src = latest[key]
        dst = active_paths.site_dir / src.name
        if src.exists():
            dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    return {"site_index": active_paths.site_dir / "index.html"}


def run_refresh_conferences(
    *,
    paths: PipelinePaths | None = None,
    season: int | None = None,
) -> Path:
    active_paths = paths or get_default_paths()
    settings = load_settings(active_paths)
    season = season or int(settings.get("season_end_year", DEFAULT_BART_SEASON))

    csv_text = fetch_bart_team_results_csv(
        season=season,
        timeout_seconds=int(settings["request_timeout_seconds"]),
        user_agent=str(settings["user_agent"]),
    )
    rows = build_team_conference_rows_from_bart(
        csv_text,
        aliases_path=active_paths.data_dir / "aliases.csv",
    )

    conference_file = f"team_conferences_{season}.csv" if settings.get("season_end_year") else "team_conferences.csv"
    output_path = active_paths.data_dir / conference_file
    write_dict_csv(output_path, rows, fieldnames=TEAM_CONFERENCE_FIELDNAMES)
    return output_path


def run_all(
    *,
    paths: PipelinePaths | None = None,
    enable_playwright_fallback: bool = True,
    retention_days: int | None = None,
) -> dict[str, Path]:
    active_paths = paths or get_default_paths()
    settings = load_settings(active_paths)
    sources = load_sources(active_paths)

    run_scrape(paths=active_paths, enable_playwright_fallback=enable_playwright_fallback)
    run_build(paths=active_paths)
    output = run_publish(paths=active_paths)

    has_athletic_source = any(source.get("source_key") == "the_athletic" for source in sources)
    if has_athletic_source:
        notify_email = os.getenv("GMAIL_TO", "")
        use_playwright_check = os.getenv("BRACKET_MATRIX_CHECK_ATHLETIC_USE_PLAYWRIGHT", "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        try:
            from bracket_matrix.athletic_updates import check_for_new_athletic_update

            check_result = check_for_new_athletic_update(
                notify_email=notify_email,
                use_playwright=use_playwright_check,
            )
            print(
                "[athletic-update] "
                f"status={check_result['status']} "
                f"latest_url={check_result['latest_url']}"
            )
            if check_result.get("status") == "missing_manual_url":
                print(
                    "[athletic-update] manual url file missing/empty; "
                    f"set {check_result['state_file']}"
                )
            if check_result.get("status") == "updated" and not notify_email:
                print("[athletic-update] update detected but email skipped (GMAIL_TO not set)")
        except Exception as exc:  # noqa: BLE001
            print(f"[athletic-update] check failed: {exc}")

    days = retention_days if retention_days is not None else int(settings["retention_days"])
    for prefix in [
        "source_rows",
        "source_status",
        "resolved_rows",
        "matrix",
        "unresolved_matches",
        "analytics_ncaa_metrics",
        "analytics_bart_power",
        "analytics_merged",
        "analytics_mapping_issues",
        "analytics_match_suggestions",
        "analytics_match_assignments",
        "analytics_auto_bids",
    ]:
        cleanup_old_csv(active_paths.snapshot_dir, prefix=prefix, retention_days=days)

    return output
