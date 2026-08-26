from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from analyzer import AnalysisResult, JapaneseMarkdownAnalyzer


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "data" / "lexicon.sqlite"
SCHEMA_PATH = PROJECT_ROOT / "db" / "schema.sql"
TERM_RANKING_SQL_PATH = PROJECT_ROOT / "db" / "refresh_term_rankings.sql"
CACHE_ROOT = PROJECT_ROOT / ".cache" / "repos"
LOGS_DIR = PROJECT_ROOT / "logs"
MAX_DOCUMENT_BYTES = 1_000_000


def now_tokyo() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def cleanup_logs() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone().timestamp()
    for path in LOGS_DIR.iterdir():
        if not path.is_file():
            continue
        age_seconds = now - path.stat().st_mtime
        if path.name.startswith("app-") and age_seconds > 24 * 60 * 60:
            path.unlink(missing_ok=True)
        elif path.name.startswith("error-") and age_seconds > 7 * 24 * 60 * 60:
            path.unlink(missing_ok=True)
        elif path.name in {"stdout.log", "stderr.log"} and (
            path.stat().st_size > 10 * 1024 * 1024 or age_seconds > 7 * 24 * 60 * 60
        ):
            path.write_text("", encoding="utf-8")


def log(level: str, message: str, **fields: Any) -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": now_tokyo(),
        "level": level,
        "service": "github-japanese-lexicon-worker",
        "message": message,
        **fields,
    }
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    day = entry["ts"][:10]
    with (LOGS_DIR / f"app-{day}.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(line)
    if level in {"error", "fatal"}:
        with (LOGS_DIR / f"error-{day}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(line)


def run_command(args: list[str], cwd: Path | None = None, text: bool = True) -> str | bytes:
    result = subprocess.run(
        args,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=text,
    )
    if result.returncode != 0:
        stderr = result.stderr if text else result.stderr.decode("utf-8", errors="replace")
        raise RuntimeError(f"Command failed ({result.returncode}): {' '.join(args[:4])}: {stderr.strip()}")
    return result.stdout


def gh_json(args: list[str]) -> Any:
    output = run_command(["gh", *args])
    return json.loads(str(output))


def open_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def refresh_term_rankings(connection: sqlite3.Connection) -> None:
    connection.commit()
    try:
        connection.executescript(TERM_RANKING_SQL_PATH.read_text(encoding="utf-8"))
    except BaseException:
        connection.rollback()
        raise


@dataclass(frozen=True)
class RepositoryMetadata:
    full_name: str
    html_url: str
    default_branch: str
    description: str | None
    stars: int
    pushed_at: str | None


@dataclass(frozen=True)
class DocumentCandidate:
    path: str
    html_url: str
    blob_oid: str
    last_commit_at: str
    content: str


def repository_metadata(full_name: str) -> RepositoryMetadata:
    data = gh_json([
        "repo", "view", full_name,
        "--json", "nameWithOwner,url,defaultBranchRef,description,stargazerCount,pushedAt,isFork,isArchived,isPrivate",
    ])
    if data.get("isPrivate"):
        raise ValueError("Private repository")
    if data.get("isArchived"):
        raise ValueError("Archived repository")
    if data.get("isFork"):
        raise ValueError("Fork repository")
    default_branch = (data.get("defaultBranchRef") or {}).get("name")
    if not default_branch:
        raise ValueError("Repository has no default branch")
    return RepositoryMetadata(
        full_name=data["nameWithOwner"],
        html_url=data["url"],
        default_branch=default_branch,
        description=data.get("description"),
        stars=int(data.get("stargazerCount") or 0),
        pushed_at=data.get("pushedAt"),
    )


def cache_path(full_name: str) -> Path:
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "--", full_name)
    return CACHE_ROOT / f"{safe_name}.git"


def ensure_bare_clone(metadata: RepositoryMetadata, since: str) -> Path:
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    destination = cache_path(metadata.full_name)
    refspec = f"+refs/heads/{metadata.default_branch}:refs/heads/{metadata.default_branch}"
    if destination.exists():
        run_command([
            "git", "-C", str(destination), "fetch", "--prune",
            f"--shallow-since={since}T00:00:00Z", "origin", refspec,
        ])
    else:
        run_command([
            "git", "clone", "--bare", "--filter=blob:none", "--single-branch",
            "--branch", metadata.default_branch, f"--shallow-since={since}T00:00:00Z",
            f"https://github.com/{metadata.full_name}.git", str(destination),
        ])
    return destination


def changed_markdown_paths(repository: Path, ref: str, since: str) -> list[str]:
    output = str(run_command([
        "git", "-C", str(repository), "log", ref,
        f"--since={since}T00:00:00Z", "--diff-filter=AM", "--name-only", "--pretty=format:", "--",
    ]))
    paths = {
        line.strip()
        for line in output.splitlines()
        if line.strip().lower().endswith(".md")
    }
    return sorted(paths)


def document_candidates(metadata: RepositoryMetadata, repository: Path, since: str) -> Iterable[DocumentCandidate]:
    ref = f"refs/heads/{metadata.default_branch}"
    changed_paths = set(changed_markdown_paths(repository, ref, since))
    if not changed_paths:
        return

    # A single default-branch archive is substantially faster than asking a
    # partial clone to lazily fetch hundreds of Markdown blobs one by one.
    with tempfile.NamedTemporaryFile(prefix="github-lexicon-", suffix=".tar.gz") as archive_file:
        download = subprocess.run(
            ["gh", "api", f"repos/{metadata.full_name}/tarball/{metadata.default_branch}"],
            check=False,
            stdout=archive_file,
            stderr=subprocess.PIPE,
        )
        if download.returncode != 0:
            error = download.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Failed to download repository archive: {error}")
        archive_file.flush()
        yield from candidates_from_archive(metadata, repository, ref, changed_paths, archive_file.name)


def candidates_from_archive(
    metadata: RepositoryMetadata,
    repository: Path,
    ref: str,
    changed_paths: set[str],
    archive_path: str,
) -> Iterable[DocumentCandidate]:
    with tarfile.open(archive_path, mode="r:gz") as tar:
        members: dict[str, tarfile.TarInfo] = {}
        for member in tar.getmembers():
            if not member.isfile() or "/" not in member.name:
                continue
            relative_path = member.name.split("/", 1)[1]
            if relative_path in changed_paths:
                members[relative_path] = member

        for path in sorted(members):
            member = members[path]
            if member.size > MAX_DOCUMENT_BYTES:
                continue
            extracted = tar.extractfile(member)
            if extracted is None:
                continue
            raw = extracted.read()
            content = raw.decode("utf-8", errors="replace")
            blob_oid = hashlib.sha1(raw).hexdigest()
            last_commit_at = str(run_command([
                "git", "-C", str(repository), "log", "-1", "--format=%cI", ref, "--", path,
            ])).strip()
            encoded_path = quote(path, safe="/")
            yield DocumentCandidate(
                path=path,
                html_url=f"{metadata.html_url}/blob/{metadata.default_branch}/{encoded_path}",
                blob_oid=blob_oid,
                last_commit_at=last_commit_at,
                content=content,
            )


def upsert_repository(connection: sqlite3.Connection, metadata: RepositoryMetadata) -> int:
    connection.execute(
        """
        INSERT INTO repositories(full_name, html_url, default_branch, description, stars, pushed_at, collected_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(full_name) DO UPDATE SET
          html_url=excluded.html_url,
          default_branch=excluded.default_branch,
          description=excluded.description,
          stars=excluded.stars,
          pushed_at=excluded.pushed_at,
          collected_at=excluded.collected_at
        """,
        (
            metadata.full_name, metadata.html_url, metadata.default_branch,
            metadata.description, metadata.stars, metadata.pushed_at, now_tokyo(),
        ),
    )
    row = connection.execute("SELECT id FROM repositories WHERE full_name = ?", (metadata.full_name,)).fetchone()
    assert row is not None
    return int(row["id"])


def save_analysis(
    connection: sqlite3.Connection,
    repository_id: int,
    candidate: DocumentCandidate,
    analysis: AnalysisResult,
) -> None:
    content_hash = hashlib.sha256(candidate.content.encode("utf-8")).hexdigest()
    connection.execute(
        """
        INSERT INTO documents(
          repository_id, path, title, html_url, blob_oid, last_commit_at,
          content_hash, japanese_score, japanese_chars, analyzed_chars, collected_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(repository_id, path) DO UPDATE SET
          title=excluded.title,
          html_url=excluded.html_url,
          blob_oid=excluded.blob_oid,
          last_commit_at=excluded.last_commit_at,
          content_hash=excluded.content_hash,
          japanese_score=excluded.japanese_score,
          japanese_chars=excluded.japanese_chars,
          analyzed_chars=excluded.analyzed_chars,
          collected_at=excluded.collected_at
        """,
        (
            repository_id, candidate.path, analysis.title, candidate.html_url,
            candidate.blob_oid, candidate.last_commit_at, content_hash,
            analysis.japanese_score, analysis.japanese_chars, analysis.analyzed_chars, now_tokyo(),
        ),
    )
    row = connection.execute(
        "SELECT id FROM documents WHERE repository_id = ? AND path = ?",
        (repository_id, candidate.path),
    ).fetchone()
    assert row is not None
    document_id = int(row["id"])
    connection.execute("DELETE FROM term_counts WHERE document_id = ?", (document_id,))
    connection.execute("DELETE FROM contexts WHERE document_id = ?", (document_id,))
    connection.executemany(
        "INSERT INTO term_counts(document_id, term_key, display, pos, occurrences) VALUES (?, ?, ?, ?, ?)",
        [(document_id, term.key, term.display, term.pos, term.occurrences) for term in analysis.terms],
    )
    connection.executemany(
        "INSERT INTO contexts(document_id, term_key, snippet, line_number) VALUES (?, ?, ?, ?)",
        [(document_id, context.key, context.snippet, context.line_number) for context in analysis.contexts],
    )


def update_run(connection: sqlite3.Connection, run_id: int, **values: Any) -> None:
    assignments = ", ".join(f"{key} = ?" for key in values)
    connection.execute(f"UPDATE crawl_runs SET {assignments} WHERE id = ?", [*values.values(), run_id])
    connection.commit()


def search_repositories(query: str, limit: int) -> list[str]:
    rows = gh_json(["search", "repos", query, "--limit", str(limit), "--json", "fullName"])
    return [row["fullName"] for row in rows]


def repository_names_from_file(path: Path) -> list[str]:
    names: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        name = line.strip().strip('"')
        if not name or name.lower() in {"repo_name", "repository"}:
            continue
        if re.fullmatch(r"[^/\s]+/[^/\s]+", name):
            names.append(name)
    return names


def collect_remote(
    connection: sqlite3.Connection,
    analyzer: JapaneseMarkdownAnalyzer,
    names: list[str],
    since: str,
    run_id: int,
) -> tuple[int, int, int, list[str]]:
    documents_seen = 0
    documents_analyzed = 0
    documents_skipped = 0
    repositories_collected = 0
    errors: list[str] = []
    update_run(connection, run_id, repositories_seen=len(names))

    for index, name in enumerate(names, start=1):
        try:
            log("info", "collecting repository", repository=name, index=index, total=len(names))
            metadata = repository_metadata(name)
            repository = ensure_bare_clone(metadata, since)
            repository_id = upsert_repository(connection, metadata)
            for candidate in document_candidates(metadata, repository, since):
                documents_seen += 1
                result = analyzer.analyze(candidate.content, Path(candidate.path).name)
                if result is None:
                    documents_skipped += 1
                    continue
                save_analysis(connection, repository_id, candidate, result)
                documents_analyzed += 1
            repositories_collected += 1
            connection.commit()
        except Exception as error:  # continue across independently owned repositories
            message = f"{name}: {error}"
            errors.append(message)
            log("error", "repository collection failed", repository=name, error=str(error))
        update_run(
            connection,
            run_id,
            repositories_collected=repositories_collected,
            documents_seen=documents_seen,
            documents_analyzed=documents_analyzed,
            documents_skipped=documents_skipped,
        )
    return documents_seen, documents_analyzed, documents_skipped, errors


def collect_local(
    connection: sqlite3.Connection,
    analyzer: JapaneseMarkdownAnalyzer,
    source: Path,
    run_id: int,
) -> tuple[int, int, int, list[str]]:
    metadata = RepositoryMetadata(
        full_name=f"local/{source.name}",
        html_url=source.resolve().as_uri(),
        default_branch="local",
        description="Local Markdown import",
        stars=0,
        pushed_at=now_tokyo(),
    )
    repository_id = upsert_repository(connection, metadata)
    files = sorted(path for path in source.rglob("*") if path.is_file() and path.suffix.lower() == ".md")
    analyzed = 0
    skipped = 0
    for path in files:
        content = path.read_text(encoding="utf-8", errors="replace")
        result = analyzer.analyze(content, path.name)
        if result is None:
            skipped += 1
            continue
        relative = path.relative_to(source).as_posix()
        stat = path.stat()
        candidate = DocumentCandidate(
            path=relative,
            html_url=path.resolve().as_uri(),
            blob_oid=hashlib.sha1(content.encode("utf-8")).hexdigest(),
            last_commit_at=datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds"),
            content=content,
        )
        save_analysis(connection, repository_id, candidate, result)
        analyzed += 1
    connection.commit()
    update_run(
        connection,
        run_id,
        repositories_seen=1,
        repositories_collected=1,
        documents_seen=len(files),
        documents_analyzed=analyzed,
        documents_skipped=skipped,
    )
    return len(files), analyzed, skipped, []


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect and analyze Japanese Markdown")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--search", help="GitHub repository search query")
    source.add_argument("--repo", action="append", help="owner/repository; repeatable")
    source.add_argument("--repo-file", type=Path, help="newline or one-column CSV repository list")
    source.add_argument("--local", type=Path, help="local directory containing Markdown")
    parser.add_argument("--max-repos", type=int, default=10)
    parser.add_argument("--since", default="2025-01-01")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cleanup_logs()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.since):
        raise SystemExit("--since must be YYYY-MM-DD")
    connection = open_database(args.db)
    if args.search:
        source_name = "github-search"
        query = args.search
    elif args.repo:
        source_name = "github-repositories"
        query = ",".join(args.repo)
    elif args.repo_file:
        source_name = "repository-file"
        query = str(args.repo_file)
    else:
        source_name = "local"
        query = str(args.local)

    cursor = connection.execute(
        "INSERT INTO crawl_runs(source, query, since, status, started_at) VALUES (?, ?, ?, 'running', ?)",
        (source_name, query, args.since, now_tokyo()),
    )
    run_id = int(cursor.lastrowid)
    connection.commit()
    log("info", "collection run started", run_id=run_id, source=source_name, query=query, since=args.since)

    try:
        analyzer = JapaneseMarkdownAnalyzer()
        if args.local:
            result = collect_local(connection, analyzer, args.local, run_id)
        else:
            if args.search:
                names = search_repositories(args.search, min(max(args.max_repos, 1), 1000))
            elif args.repo_file:
                names = repository_names_from_file(args.repo_file)[: args.max_repos]
            else:
                names = args.repo[: args.max_repos]
            result = collect_remote(connection, analyzer, names, args.since, run_id)
        documents_seen, analyzed, skipped, errors = result
        status = "partial" if errors else "completed"
        refresh_term_rankings(connection)
        update_run(
            connection,
            run_id,
            status=status,
            finished_at=now_tokyo(),
            error="\n".join(errors[:20]) if errors else None,
        )
        summary = {
            "runId": run_id,
            "status": status,
            "documentsSeen": documents_seen,
            "documentsAnalyzed": analyzed,
            "documentsSkipped": skipped,
            "errors": len(errors),
        }
        log("info", "collection run finished", **summary)
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if status == "completed" else 2
    except BaseException as error:
        status = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
        update_run(connection, run_id, status=status, finished_at=now_tokyo(), error=str(error))
        log("error" if status == "interrupted" else "fatal", "collection run failed", run_id=run_id, status=status, error=str(error))
        raise
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
