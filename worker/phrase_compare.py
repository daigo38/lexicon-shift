from __future__ import annotations

import argparse
import csv
import json
import math
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from analyzer import JapaneseMarkdownAnalyzer
from collector import DEFAULT_DB, SCHEMA_PATH, now_tokyo


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OLD_DB = PROJECT_ROOT / "data" / "lexicon-2022-2023.sqlite"
DEFAULT_OUTPUT = PROJECT_ROOT / ".cache" / "phrase-comparison.json"
MIN_OCCURRENCES = 20
DEFAULT_DIFFERENCE_LIMIT = 10_000
PREVIEW_LIMIT = 100
COMPLETE_PARTICLE_ENDINGS = (
    "として",
    "について",
    "によって",
    "により",
    "において",
    "に対して",
    "に関して",
    "を通じて",
    "を使って",
    "を用いて",
)


@dataclass(frozen=True)
class PhraseStat:
    key: str
    display: str
    token_count: int
    repositories: int
    occurrences: int


@dataclass(frozen=True)
class Difference:
    display: str
    phrase_key: str
    token_count: int
    new_repositories: int
    old_repositories: int
    new_occurrences: int
    old_occurrences: int
    delta_occurrences: int
    new_share: float
    old_share: float
    share_ratio: float | None
    share_delta: float
    new_rate: float
    old_rate: float
    delta_points: float
    lift: float
    z_score: float
    complete: bool
    closed: bool


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compare phrase occurrence counts between two corpora")
    parser.add_argument("--new-db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--old-db", type=Path, default=DEFAULT_OLD_DB)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--difference-limit",
        type=int,
        default=DEFAULT_DIFFERENCE_LIMIT,
        help="Maximum number of increased and decreased expressions stored in the database",
    )
    return parser.parse_args()


def load_corpus(path: Path) -> tuple[int, int, dict[tuple[str, int], PhraseStat]]:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        meta = connection.execute(
            "SELECT documents_analyzed, total_occurrences "
            "FROM phrase_analysis_meta WHERE id = 1"
        ).fetchone()
        if meta is None:
            raise RuntimeError(f"Phrase analysis metadata is missing: {path}")
        total_occurrences = int(meta["total_occurrences"])
        if total_occurrences <= 0:
            raise RuntimeError(f"Total phrase occurrences are missing: {path}")
        rows = connection.execute(
            "SELECT phrase_key, display, token_count, repositories, occurrences FROM phrases"
        ).fetchall()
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


def is_complete_expression(display: str, analyzer: JapaneseMarkdownAnalyzer) -> bool:
    if display.endswith(("ではなく", "ではない", "ではありません")):
        return True
    tokens = list(analyzer.tokenizer.tokenize(display, analyzer.mode))
    if not tokens:
        return False
    pos = tokens[-1].part_of_speech()
    conjugation = pos[5] if len(pos) > 5 else "*"
    if pos[0] == "助詞" and not display.endswith(COMPLETE_PARTICLE_ENDINGS):
        return False
    if pos[0] in {"動詞", "形容詞", "助動詞"} and (
        conjugation.startswith("連用形") or conjugation.startswith("未然形")
    ):
        return False
    return True


def closed_phrases(
    stats: dict[tuple[str, int], PhraseStat],
    analyzer: JapaneseMarkdownAnalyzer,
) -> set[tuple[str, int]]:
    closed = set(stats)
    for identity, longer in stats.items():
        if longer.token_count < 3:
            continue
        tokens = list(analyzer.tokenizer.tokenize(longer.display, analyzer.mode))
        if len(tokens) != longer.token_count:
            continue
        surfaces = [token.surface() for token in tokens]
        for length in range(2, len(surfaces)):
            for start in range(0, len(surfaces) - length + 1):
                display = analyzer.join_phrase_surfaces(surfaces[start:start + length])
                shorter_identity = (analyzer.normalize_key(display), length)
                shorter = stats.get(shorter_identity)
                if shorter and longer.occurrences >= 0.9 * shorter.occurrences:
                    closed.discard(shorter_identity)
    return closed


def difference(
    identity: tuple[str, int],
    new: PhraseStat | None,
    old: PhraseStat | None,
    new_documents: int,
    old_documents: int,
    new_total_occurrences: int,
    old_total_occurrences: int,
    complete: bool,
    closed: bool,
) -> Difference:
    new_repositories = new.repositories if new else 0
    old_repositories = old.repositories if old else 0
    new_rate = new_repositories / new_documents
    old_rate = old_repositories / old_documents
    pooled = (new_repositories + old_repositories) / (new_documents + old_documents)
    standard_error = math.sqrt(
        pooled * (1 - pooled) * (1 / new_documents + 1 / old_documents)
    ) if 0 < pooled < 1 else 0.0
    smoothed_new = (new_repositories + 0.5) / (new_documents + 1)
    smoothed_old = (old_repositories + 0.5) / (old_documents + 1)
    new_occurrences = new.occurrences if new else 0
    old_occurrences = old.occurrences if old else 0
    new_share = max(new_occurrences, 1) / new_total_occurrences
    old_share = max(old_occurrences, 1) / old_total_occurrences
    primary = new or old
    assert primary is not None
    return Difference(
        display=primary.display,
        phrase_key=identity[0],
        token_count=identity[1],
        new_repositories=new_repositories,
        old_repositories=old_repositories,
        new_occurrences=new_occurrences,
        old_occurrences=old_occurrences,
        delta_occurrences=new_occurrences - old_occurrences,
        new_share=new_share,
        old_share=old_share,
        share_ratio=new_share / old_share,
        share_delta=new_share - old_share,
        new_rate=new_rate,
        old_rate=old_rate,
        delta_points=(new_rate - old_rate) * 100,
        lift=smoothed_new / smoothed_old,
        z_score=(new_rate - old_rate) / standard_error if standard_error else 0.0,
        complete=complete,
        closed=closed,
    )


def serialize(item: Difference, rank: int) -> dict[str, Any]:
    result = asdict(item)
    result["rank"] = rank
    return result


def increased_rank_key(item: Difference) -> tuple[float, float, str, int]:
    return (
        -(item.share_ratio or 0),
        -item.new_share,
        item.phrase_key,
        item.token_count,
    )


def decreased_rank_key(item: Difference) -> tuple[float, float, str, int]:
    return (
        item.share_ratio if item.share_ratio is not None else math.inf,
        -item.old_share,
        item.phrase_key,
        item.token_count,
    )


def overall_change_key(item: Difference) -> tuple[float, str, int]:
    strength = max(item.share_ratio or 0, 1 / (item.share_ratio or math.inf))
    return (-strength, item.phrase_key, item.token_count)


def rank_corpus(
    stats: dict[tuple[str, int], PhraseStat],
    complete: set[tuple[str, int]],
    closed: set[tuple[str, int]],
    mode: str,
) -> list[dict[str, Any]]:
    identities = set(stats)
    if mode in {"complete", "closed"}:
        identities &= complete
    if mode == "closed":
        identities &= closed
    ranked = sorted(
        identities,
        key=lambda identity: (
            -stats[identity].repositories,
            -stats[identity].occurrences,
            stats[identity].key,
            stats[identity].token_count,
        ),
    )[:100]
    return [
        {
            "rank": rank,
            "display": stats[identity].display,
            "tokenCount": stats[identity].token_count,
            "repositories": stats[identity].repositories,
            "occurrences": stats[identity].occurrences,
        }
        for rank, identity in enumerate(ranked, start=1)
    ]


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
    existing_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(phrase_differences)")
    }
    integer_columns = ("new_occurrences", "old_occurrences", "delta_occurrences")
    for name in integer_columns:
        if name not in existing_columns:
            connection.execute(
                f"ALTER TABLE phrase_differences ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0"
            )
    real_columns = ("new_share", "old_share", "share_delta")
    for name in real_columns:
        if name not in existing_columns:
            connection.execute(
                f"ALTER TABLE phrase_differences ADD COLUMN {name} REAL NOT NULL DEFAULT 0"
            )
    if "share_ratio" not in existing_columns:
        connection.execute("ALTER TABLE phrase_differences ADD COLUMN share_ratio REAL")
    comparison_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(phrase_comparison_meta)")
    }
    for name in ("new_total_occurrences", "old_total_occurrences"):
        if name not in comparison_columns:
            connection.execute(
                f"ALTER TABLE phrase_comparison_meta ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0"
            )
    compared_at = now_tokyo()
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute("DELETE FROM phrase_differences")
        for direction, rows in (("increased", increased), ("decreased", decreased)):
            for rank, item in enumerate(rows, start=1):
                connection.execute(
                    """
                    INSERT INTO phrase_differences(
                      direction, rank, phrase_key, display, token_count,
                      new_repositories, old_repositories,
                      new_occurrences, old_occurrences, delta_occurrences,
                      new_share, old_share, share_ratio, share_delta,
                      new_rate, old_rate,
                      delta_points, lift, z_score, complete, closed, compared_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        direction, rank, item.phrase_key, item.display, item.token_count,
                        item.new_repositories, item.old_repositories,
                        item.new_occurrences, item.old_occurrences, item.delta_occurrences,
                        item.new_share, item.old_share, item.share_ratio, item.share_delta,
                        item.new_rate, item.old_rate,
                        item.delta_points, item.lift, item.z_score,
                        int(item.complete), int(item.closed), compared_at,
                    ),
                )
        connection.execute(
            """
            INSERT INTO phrase_comparison_meta(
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
                new_documents, old_documents, new_phrases, old_phrases,
                new_total_occurrences, old_total_occurrences, compared_at,
            ),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def write_csv_exports(output_path: Path, output: dict[str, Any]) -> tuple[Path, Path, Path]:
    difference_path = output_path.with_name(f"{output_path.stem}-largest-differences.csv")
    old_raw_path = output_path.with_name(f"{output_path.stem}-2022-2023-raw-top100.csv")
    old_closed_path = output_path.with_name(f"{output_path.stem}-2022-2023-closed-top100.csv")
    with difference_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=(
                "rank", "display", "token_count", "direction", "delta_occurrences",
                "old_occurrences", "new_occurrences", "old_share", "new_share",
                "share_ratio",
            ),
        )
        writer.writeheader()
        for item in output["largestDifferences"]:
            writer.writerow({
                "rank": item["rank"],
                "display": item["display"],
                "token_count": item["token_count"],
                "direction": "increased" if item["share_delta"] > 0 else "decreased",
                "delta_occurrences": item["delta_occurrences"],
                "old_occurrences": item["old_occurrences"],
                "new_occurrences": item["new_occurrences"],
                "old_share": item["old_share"],
                "new_share": item["new_share"],
                "share_ratio": item["share_ratio"],
            })
    for path, mode in ((old_raw_path, "raw"), (old_closed_path, "closed")):
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=("rank", "display", "token_count", "repositories", "occurrences"),
            )
            writer.writeheader()
            for item in output["oldRankings"][mode]:
                writer.writerow({
                    "rank": item["rank"],
                    "display": item["display"],
                    "token_count": item["tokenCount"],
                    "repositories": item["repositories"],
                    "occurrences": item["occurrences"],
                })
    return difference_path, old_raw_path, old_closed_path


def main() -> int:
    args = parse_args()
    if args.difference_limit < 1:
        raise ValueError("--difference-limit must be at least 1")
    new_documents, new_total_occurrences, new_stats = load_corpus(args.new_db)
    old_documents, old_total_occurrences, old_stats = load_corpus(args.old_db)
    analyzer = JapaneseMarkdownAnalyzer()
    complete = {
        identity
        for identity, stat in {**old_stats, **new_stats}.items()
        if is_complete_expression(stat.display, analyzer)
    }
    new_closed = closed_phrases(new_stats, analyzer)
    old_closed = closed_phrases(old_stats, analyzer)
    differences = [
        difference(
            identity,
            new_stats.get(identity),
            old_stats.get(identity),
            new_documents,
            old_documents,
            new_total_occurrences,
            old_total_occurrences,
            identity in complete,
            identity in new_closed or identity in old_closed,
        )
        for identity in set(new_stats) | set(old_stats)
    ]
    increased = sorted(
        (
            item for item in differences
            if item.complete and (item.phrase_key, item.token_count) in new_closed
            and item.new_occurrences >= MIN_OCCURRENCES and item.share_delta > 0
        ),
        key=increased_rank_key,
    )[:args.difference_limit]
    decreased = sorted(
        (
            item for item in differences
            if item.complete and (item.phrase_key, item.token_count) in old_closed
            and item.old_occurrences >= MIN_OCCURRENCES and item.share_delta < 0
        ),
        key=decreased_rank_key,
    )[:args.difference_limit]
    largest_differences = sorted(
        (*increased, *decreased),
        key=overall_change_key,
    )[:100]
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
        "newRankings": {
            mode: rank_corpus(new_stats, complete, new_closed, mode)
            for mode in ("raw", "complete", "closed")
        },
        "oldRankings": {
            mode: rank_corpus(old_stats, complete, old_closed, mode)
            for mode in ("raw", "complete", "closed")
        },
        "storedDifferences": {
            "increased": len(increased),
            "decreased": len(decreased),
            "limitPerDirection": args.difference_limit,
        },
        "increased": [
            serialize(item, rank)
            for rank, item in enumerate(increased[:PREVIEW_LIMIT], start=1)
        ],
        "decreased": [
            serialize(item, rank)
            for rank, item in enumerate(decreased[:PREVIEW_LIMIT], start=1)
        ],
        "largestDifferences": [
            serialize(item, rank) for rank, item in enumerate(largest_differences, start=1)
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    write_csv_exports(args.output, output)
    print(json.dumps({
        "newDocuments": new_documents,
        "oldDocuments": old_documents,
        "newPhrases": len(new_stats),
        "oldPhrases": len(old_stats),
        "storedDifferences": output["storedDifferences"],
        "output": str(args.output),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
