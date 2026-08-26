from __future__ import annotations

import argparse
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path
from typing import Any

from collector import DEFAULT_DB, SCHEMA_PATH, now_tokyo
from phrase_compare import (
    DEFAULT_DIFFERENCE_LIMIT,
    MIN_OCCURRENCES,
    Difference,
    PhraseStat,
    decreased_rank_key,
    difference,
    increased_rank_key,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OLD_DB = PROJECT_ROOT / "data" / "lexicon-2022-2023.sqlite"
DEFAULT_OUTPUT = PROJECT_ROOT / ".cache" / "ginza-comparison.json"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compare GiNZA bunsetsu between two corpora")
    parser.add_argument("--new-db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--old-db", type=Path, default=DEFAULT_OLD_DB)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--difference-limit",
        type=int,
        default=DEFAULT_DIFFERENCE_LIMIT,
        help="Maximum number of increased and decreased bunsetsu stored",
    )
    return parser.parse_args()


def load_corpus(path: Path) -> tuple[int, int, dict[tuple[str, int], PhraseStat]]:
    connection = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(ginza_analysis_meta)")
        }
        if "total_occurrences" not in columns:
            raise RuntimeError(f"GiNZA total occurrence metadata is missing: {path}")
        meta = connection.execute(
            "SELECT documents_analyzed, total_occurrences "
            "FROM ginza_analysis_meta WHERE id = 1"
        ).fetchone()
        if meta is None:
            raise RuntimeError(f"GiNZA analysis metadata is missing: {path}")
        total_occurrences = int(meta["total_occurrences"])
        if total_occurrences <= 0:
            raise RuntimeError(f"GiNZA total occurrences are missing: {path}")
        rows = connection.execute(
            "SELECT phrase_key, display, token_count, repositories, occurrences "
            "FROM ginza_phrases"
        ).fetchall()
        if not rows:
            raise RuntimeError(f"GiNZA phrase rankings are missing: {path}")
        return int(meta["documents_analyzed"]), total_occurrences, {
            (str(row["phrase_key"]), int(row["token_count"])): PhraseStat(
                key=str(row["phrase_key"]),
                display=str(row["display"]),
                token_count=int(row["token_count"]),
                repositories=int(row["repositories"]),
                occurrences=int(row["occurrences"]),
            )
            for row in rows
        }
    finally:
        connection.close()


def build_differences(
    new_documents: int,
    old_documents: int,
    new_total_occurrences: int,
    old_total_occurrences: int,
    new_stats: dict[tuple[str, int], PhraseStat],
    old_stats: dict[tuple[str, int], PhraseStat],
    limit: int,
) -> tuple[list[Difference], list[Difference]]:
    differences = [
        difference(
            identity,
            new_stats.get(identity),
            old_stats.get(identity),
            new_documents,
            old_documents,
            new_total_occurrences,
            old_total_occurrences,
            True,
            True,
        )
        for identity in set(new_stats) | set(old_stats)
    ]
    increased = sorted(
        (
            item for item in differences
            if item.new_occurrences >= MIN_OCCURRENCES and item.share_delta > 0
        ),
        key=increased_rank_key,
    )[:limit]
    decreased = sorted(
        (
            item for item in differences
            if item.old_occurrences >= MIN_OCCURRENCES and item.share_delta < 0
        ),
        key=decreased_rank_key,
    )[:limit]
    return increased, decreased


def persist(
    database: Path,
    new_documents: int,
    old_documents: int,
    new_phrases: int,
    old_phrases: int,
    new_total_occurrences: int,
    old_total_occurrences: int,
    increased: list[Difference],
    decreased: list[Difference],
) -> None:
    connection = sqlite3.connect(database)
    connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    compared_at = now_tokyo()
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute("DELETE FROM ginza_phrase_differences")
        for direction, rows in (("increased", increased), ("decreased", decreased)):
            connection.executemany(
                """
                INSERT INTO ginza_phrase_differences(
                  direction, rank, phrase_key, display, token_count,
                  new_repositories, old_repositories,
                  new_occurrences, old_occurrences, delta_occurrences,
                  new_share, old_share, share_ratio, share_delta, compared_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        direction,
                        rank,
                        item.phrase_key,
                        item.display,
                        item.token_count,
                        item.new_repositories,
                        item.old_repositories,
                        item.new_occurrences,
                        item.old_occurrences,
                        item.delta_occurrences,
                        item.new_share,
                        item.old_share,
                        item.share_ratio,
                        item.share_delta,
                        compared_at,
                    )
                    for rank, item in enumerate(rows, start=1)
                ),
            )
        connection.execute(
            """
            INSERT INTO ginza_phrase_comparison_meta(
              id, new_documents, old_documents, new_phrases, old_phrases,
              new_total_occurrences, old_total_occurrences, compared_at
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              new_documents=excluded.new_documents,
              old_documents=excluded.old_documents,
              new_phrases=excluded.new_phrases,
              old_phrases=excluded.old_phrases,
              new_total_occurrences=excluded.new_total_occurrences,
              old_total_occurrences=excluded.old_total_occurrences,
              compared_at=excluded.compared_at
            """,
            (
                new_documents,
                old_documents,
                new_phrases,
                old_phrases,
                new_total_occurrences,
                old_total_occurrences,
                compared_at,
            ),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def serialize(items: list[Difference]) -> list[dict[str, Any]]:
    return [dict(asdict(item), rank=rank) for rank, item in enumerate(items, start=1)]


def main() -> int:
    args = parse_args()
    if args.difference_limit < 1:
        raise ValueError("--difference-limit must be at least 1")
    new_documents, new_total_occurrences, new_stats = load_corpus(args.new_db)
    old_documents, old_total_occurrences, old_stats = load_corpus(args.old_db)
    increased, decreased = build_differences(
        new_documents,
        old_documents,
        new_total_occurrences,
        old_total_occurrences,
        new_stats,
        old_stats,
        args.difference_limit,
    )
    persist(
        args.new_db,
        new_documents,
        old_documents,
        len(new_stats),
        len(old_stats),
        new_total_occurrences,
        old_total_occurrences,
        increased,
        decreased,
    )
    output = {
        "newDocuments": new_documents,
        "oldDocuments": old_documents,
        "newPhrases": len(new_stats),
        "oldPhrases": len(old_stats),
        "newTotalOccurrences": new_total_occurrences,
        "oldTotalOccurrences": old_total_occurrences,
        "increased": serialize(increased),
        "decreased": serialize(decreased),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({
        "status": "completed",
        "increased": len(increased),
        "decreased": len(decreased),
        "output": str(args.output),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
