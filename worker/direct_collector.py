from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

from analyzer import JapaneseMarkdownAnalyzer
from collector import (
    DEFAULT_DB,
    DocumentCandidate,
    RepositoryMetadata,
    cleanup_logs,
    log,
    now_tokyo,
    open_database,
    save_analysis,
    update_run,
    upsert_repository,
)


SEARCH_TERMS = (
    # These are particles, auxiliary expressions, or analyzer stop terms. Using
    # them for discovery avoids directly boosting the content words we rank.
    "の", "に", "は", "を", "が", "で", "と", "です", "ます",
    "こと", "これ", "それ", "ため", "よう", "場合", "ところ", "とき",
    "また", "さらに", "そして", "ただし", "なお", "以下", "以上", "今回",
    "現在", "可能", "必要", "ください", "方法",
)

# GitHub Code Search indexes ordinary text files only up to a bounded size.
# Disjoint ranges both avoid duplicate coverage and break the 1,000-result cap
# into independently pageable queries.
SIZE_BUCKETS = (
    (1, 511),
    (512, 1_023),
    (1_024, 2_047),
    (2_048, 4_095),
    (4_096, 8_191),
    (8_192, 16_383),
    (16_384, 32_767),
    (32_768, 65_535),
    (65_536, 131_071),
    (131_072, 262_143),
    (262_144, 384_000),
)

MAX_CANDIDATES_PER_REPOSITORY = 3
GRAPHQL_BATCH_SIZE = 100
DOWNLOAD_WORKERS = 24
VERIFY_WORKERS = 50
ANALYZE_BATCH_SIZE = 25
MAX_DOCUMENT_BYTES = 1_000_000
ATOM_UPDATED_RE = re.compile(rb"<updated>([^<]+)</updated>")


@dataclass(frozen=True)
class SearchCandidate:
    repository: str
    path: str
    blob_oid: str
    ref: str
    html_url: str
    search_query: str


class GitHubClient:
    def __init__(self) -> None:
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if not token:
            result = subprocess.run(
                ["gh", "auth", "token"], check=False, capture_output=True, text=True
            )
            if result.returncode != 0 or not result.stdout.strip():
                raise RuntimeError("GitHub authentication is required (`gh auth login`)")
            token = result.stdout.strip()
        self.token = token
        self._blocked_until: dict[str, float] = {}

    def _wait_for_rate_limit(self, resource: str) -> None:
        delay = self._blocked_until.get(resource, 0) - time.time()
        if delay > 0:
            log("info", "waiting for GitHub rate limit", resource=resource, seconds=math.ceil(delay))
            time.sleep(delay)

    def request_json(
        self,
        url: str,
        *,
        resource: str = "core",
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> Any:
        self._wait_for_rate_limit(resource)
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(
            url,
            data=body,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "User-Agent": "github-japanese-lexicon",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        for attempt in range(4):
            try:
                with urlopen(request, timeout=45) as response:
                    remaining = response.headers.get("x-ratelimit-remaining")
                    reset = response.headers.get("x-ratelimit-reset")
                    actual_resource = response.headers.get("x-ratelimit-resource", resource)
                    if remaining == "0" and reset:
                        self._blocked_until[actual_resource] = float(reset) + 1
                    return json.load(response)
            except HTTPError as error:
                if error.code in {403, 429}:
                    reset = error.headers.get("x-ratelimit-reset")
                    wait_until = float(reset) + 1 if reset else time.time() + 61
                    self._blocked_until[resource] = wait_until
                    if attempt < 3:
                        self._wait_for_rate_limit(resource)
                        continue
                detail = error.read().decode("utf-8", errors="replace")[:1000]
                raise RuntimeError(f"GitHub API {error.code}: {detail}") from error
            except (URLError, TimeoutError) as error:
                if attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise RuntimeError(f"GitHub request failed: {error}") from error
        raise RuntimeError("GitHub request failed after retries")

    def search_code(self, query: str, page: int) -> dict[str, Any]:
        params = urlencode({"q": query, "per_page": 100, "page": page})
        return self.request_json(
            f"https://api.github.com/search/code?{params}", resource="code_search"
        )

    def search_repositories(self, query: str, page: int) -> dict[str, Any]:
        params = urlencode({"q": query, "per_page": 100, "page": page})
        return self.request_json(
            f"https://api.github.com/search/repositories?{params}", resource="search"
        )

    def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        result = self.request_json(
            "https://api.github.com/graphql",
            resource="graphql",
            method="POST",
            payload={"query": query, "variables": variables},
        )
        if result.get("errors") and not result.get("data"):
            raise RuntimeError(f"GitHub GraphQL failed: {result['errors'][:3]}")
        return result


def parse_search_ref(html_url: str, path: str) -> str:
    parsed_path = urlparse(html_url).path
    marker = "/blob/"
    if marker not in parsed_path:
        raise ValueError(f"Unexpected code-search URL: {html_url}")
    suffix = parsed_path.split(marker, 1)[1]
    encoded_path = quote(path, safe="/")
    if suffix.endswith(f"/{encoded_path}"):
        return suffix[: -(len(encoded_path) + 1)]
    return suffix.split("/", 1)[0]


def search_plan(max_pages: int) -> Iterable[tuple[str, int]]:
    # Exhaust multiple result pages for one excluded function word before
    # switching words. This yields fewer duplicate repositories than taking
    # the top-ranked page for many overlapping Japanese terms.
    for term in SEARCH_TERMS:
        for page in range(1, max_pages + 1):
            for minimum, maximum in SIZE_BUCKETS:
                yield f'"{term}" extension:md size:{minimum}..{maximum}', page


def repository_search_plan(since: str, max_pages: int) -> Iterable[tuple[str, int]]:
    cursor = datetime.strptime(since, "%Y-%m-%d").date().replace(day=1)
    today = date.today()
    months: list[tuple[date, date]] = []
    while cursor <= today:
        next_month = (
            date(cursor.year + 1, 1, 1)
            if cursor.month == 12
            else date(cursor.year, cursor.month + 1, 1)
        )
        months.append((cursor, min(next_month - timedelta(days=1), today)))
        cursor = next_month
    for start, end in reversed(months):
        query = (
            f'"の" in:readme created:{start.isoformat()}..{end.isoformat()} '
            "archived:false fork:false"
        )
        for page in range(1, max_pages + 1):
            yield query, page


def candidate_from_item(item: dict[str, Any], query: str) -> SearchCandidate | None:
    repository = item.get("repository") or {}
    if repository.get("private") or repository.get("fork"):
        return None
    full_name = repository.get("full_name")
    path = item.get("path")
    html_url = item.get("html_url")
    blob_oid = item.get("sha")
    if not all(isinstance(value, str) and value for value in (full_name, path, html_url, blob_oid)):
        return None
    if not path.lower().endswith(".md"):
        return None
    return SearchCandidate(
        repository=full_name,
        path=path,
        blob_oid=blob_oid,
        ref=parse_search_ref(html_url, path),
        html_url=html_url,
        search_query=query,
    )


def insert_search_results(
    connection: sqlite3.Connection,
    items: list[dict[str, Any]],
    query: str,
    since: str,
) -> int:
    inserted = 0
    for item in items:
        candidate = candidate_from_item(item, query)
        if candidate is None:
            continue
        existing = connection.execute(
            """
            SELECT COUNT(*) AS count,
                   MAX(CASE WHEN status = 'analyzed' THEN 1 ELSE 0 END) AS analyzed
            FROM direct_candidates WHERE repository = ? AND since = ?
            """,
            (candidate.repository, since),
        ).fetchone()
        if existing and (
            int(existing["analyzed"] or 0) == 1
            or int(existing["count"]) >= MAX_CANDIDATES_PER_REPOSITORY
        ):
            continue
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO direct_candidates(
              repository, path, blob_oid, ref, html_url, search_query, since, discovered_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                candidate.repository,
                candidate.path,
                candidate.blob_oid,
                candidate.ref,
                candidate.html_url,
                candidate.search_query,
                since,
                now_tokyo(),
            ),
        )
        inserted += cursor.rowcount
    connection.commit()
    return inserted


def insert_repository_results(
    connection: sqlite3.Connection,
    items: list[dict[str, Any]],
    query: str,
    since: str,
) -> int:
    inserted = 0
    for item in items:
        if item.get("private") or item.get("fork") or item.get("archived"):
            continue
        repository = item.get("full_name")
        branch = item.get("default_branch")
        repository_url = item.get("html_url")
        if not all(isinstance(value, str) and value for value in (repository, branch, repository_url)):
            continue
        existing = connection.execute(
            """
            SELECT COUNT(*) AS count,
                   MAX(CASE WHEN status = 'analyzed' THEN 1 ELSE 0 END) AS analyzed
            FROM direct_candidates WHERE repository = ? AND since = ?
            """,
            (repository, since),
        ).fetchone()
        if existing and (
            int(existing["analyzed"] or 0) == 1
            or int(existing["count"]) >= MAX_CANDIDATES_PER_REPOSITORY
        ):
            continue
        path = "README.md"
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO direct_candidates(
              repository, path, blob_oid, ref, html_url, search_query, since, status,
              default_branch, repository_url, description, stars, pushed_at, discovered_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'metadata_ready', ?, ?, ?, ?, ?, ?)
            """,
            (
                repository,
                path,
                f"branch:{branch}",
                branch,
                f"{repository_url}/blob/{quote(branch, safe='')}/{path}",
                query,
                since,
                branch,
                repository_url,
                item.get("description"),
                int(item.get("stargazers_count") or 0),
                item.get("pushed_at"),
                now_tokyo(),
            ),
        )
        inserted += cursor.rowcount
    connection.commit()
    return inserted


def build_metadata_query(rows: list[sqlite3.Row]) -> tuple[str, dict[str, Any]]:
    definitions: list[str] = []
    fields: list[str] = []
    variables: dict[str, Any] = {}
    for index, row in enumerate(rows):
        owner, name = str(row["repository"]).split("/", 1)
        definitions.extend([f"$owner{index}: String!", f"$name{index}: String!"])
        variables[f"owner{index}"] = owner
        variables[f"name{index}"] = name
        fields.append(
            f"""
            r{index}: repository(owner: $owner{index}, name: $name{index}) {{
              nameWithOwner url description stargazerCount pushedAt isPrivate isFork isArchived
              defaultBranchRef {{ name }}
            }}
            """
        )
    return f"query({', '.join(definitions)}) {{ {' '.join(fields)} }}", variables


def atom_updated_at(raw: bytes) -> str:
    match = ATOM_UPDATED_RE.search(raw)
    if match is None:
        raise ValueError("Commit feed has no updated timestamp")
    return match.group(1).decode("utf-8").strip()


def fetch_last_commit(row: sqlite3.Row) -> tuple[int, str]:
    repository = str(row["repository"])
    ref = quote(str(row["ref"]), safe="")
    path = quote(str(row["path"]), safe="/")
    url = f"https://github.com/{repository}/commits/{ref}/{path}.atom"
    result = subprocess.run(
        [
            "curl", "--fail", "--location", "--silent", "--show-error",
            "--max-time", "15", "--max-filesize", "64000", url,
        ],
        check=False,
        capture_output=True,
        timeout=20,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"commit feed failed ({result.returncode}): {detail[:500]}")
    return int(row["id"]), atom_updated_at(result.stdout)


def verify_discovered(
    connection: sqlite3.Connection,
    client: GitHubClient,
    since: str,
) -> int:
    rows = connection.execute(
        """
        SELECT * FROM direct_candidates
        WHERE since = ? AND status = 'discovered'
        ORDER BY id LIMIT ?
        """,
        (since, GRAPHQL_BATCH_SIZE),
    ).fetchall()
    if rows:
        query, variables = build_metadata_query(rows)
        result = client.graphql(query, variables)
        data = result.get("data") or {}
        for index, row in enumerate(rows):
            repository = data.get(f"r{index}")
            status = "metadata_ready"
            values: dict[str, Any] = {
                "default_branch": None,
                "repository_url": None,
                "description": None,
                "stars": None,
                "pushed_at": None,
                "last_commit_at": None,
                "error": None,
            }
            if repository is None:
                status = "unavailable"
            elif repository.get("isPrivate") or repository.get("isFork") or repository.get("isArchived"):
                status = "excluded"
            else:
                branch = repository.get("defaultBranchRef") or {}
                values.update(
                    default_branch=branch.get("name"),
                    repository_url=repository.get("url"),
                    description=repository.get("description"),
                    stars=int(repository.get("stargazerCount") or 0),
                    pushed_at=repository.get("pushedAt"),
                )
            connection.execute(
                """
                UPDATE direct_candidates SET
                  status = ?, default_branch = ?, repository_url = ?, description = ?, stars = ?,
                  pushed_at = ?, last_commit_at = ?, error = ?, verified_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    values["default_branch"],
                    values["repository_url"],
                    values["description"],
                    values["stars"],
                    values["pushed_at"],
                    values["last_commit_at"],
                    values["error"],
                    now_tokyo(),
                    row["id"],
                ),
            )
        connection.commit()

    metadata_ready = connection.execute(
        """
        SELECT * FROM direct_candidates
        WHERE since = ? AND status = 'metadata_ready'
        ORDER BY id LIMIT ?
        """,
        (since, GRAPHQL_BATCH_SIZE),
    ).fetchall()
    with ThreadPoolExecutor(max_workers=VERIFY_WORKERS) as executor:
        futures = {executor.submit(fetch_last_commit, row): int(row["id"]) for row in metadata_ready}
        for future in as_completed(futures):
            candidate_id = futures[future]
            try:
                _, updated_at = future.result()
                updated = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                threshold = datetime.fromisoformat(f"{since}T00:00:00+00:00")
                future_limit = datetime.now(timezone.utc) + timedelta(days=1)
                if updated > future_limit:
                    status = "future_dated"
                else:
                    status = "eligible" if updated >= threshold else "stale"
                connection.execute(
                    """
                    UPDATE direct_candidates
                    SET status = ?, last_commit_at = ?, verified_at = ?, error = NULL
                    WHERE id = ?
                    """,
                    (status, updated_at, now_tokyo(), candidate_id),
                )
            except Exception as error:
                connection.execute(
                    """
                    UPDATE direct_candidates
                    SET status = 'verification_error', error = ?, verified_at = ?
                    WHERE id = ?
                    """,
                    (str(error)[:1000], now_tokyo(), candidate_id),
                )
    connection.commit()
    return len(rows) + len(metadata_ready)


def download_markdown(row: sqlite3.Row) -> tuple[int, bytes]:
    repository = str(row["repository"])
    ref = str(row["ref"])
    path = quote(str(row["path"]), safe="/")
    url = f"https://raw.githubusercontent.com/{repository}/{quote(ref, safe='')}/{path}"
    result = subprocess.run(
        [
            "curl", "--fail", "--location", "--silent", "--show-error",
            "--max-time", "30", "--max-filesize", str(MAX_DOCUMENT_BYTES), url,
        ],
        check=False,
        capture_output=True,
        timeout=35,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"raw download failed ({result.returncode}): {detail[:500]}")
    content = result.stdout
    if len(content) > MAX_DOCUMENT_BYTES:
        raise ValueError("Markdown exceeds 1 MB")
    return int(row["id"]), content


def analyze_eligible(
    connection: sqlite3.Connection,
    analyzer: JapaneseMarkdownAnalyzer,
    client: GitHubClient,
    limit: int,
) -> tuple[int, int, int]:
    rows = connection.execute(
        """
        SELECT c.* FROM direct_candidates c
        WHERE c.status = 'eligible'
          AND c.id = (
            SELECT MIN(next.id) FROM direct_candidates next
            WHERE next.repository = c.repository
              AND next.since = c.since
              AND next.status = 'eligible'
          )
          AND NOT EXISTS (
            SELECT 1 FROM direct_candidates done
            WHERE done.repository = c.repository AND done.since = c.since AND done.status = 'analyzed'
          )
        ORDER BY c.id LIMIT ?
        """,
        (limit,),
    ).fetchall()
    if not rows:
        return 0, 0, 0

    by_id = {int(row["id"]): row for row in rows}
    downloaded: dict[int, bytes] = {}
    failed = 0
    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as executor:
        futures = {
            executor.submit(download_markdown, row): int(row["id"])
            for row in rows
        }
        for future in as_completed(futures):
            candidate_id = futures[future]
            try:
                _, content = future.result()
                downloaded[candidate_id] = content
            except Exception as error:
                connection.execute(
                    "UPDATE direct_candidates SET status = 'download_error', error = ? WHERE id = ?",
                    (str(error)[:1000], candidate_id),
                )
                failed += 1

    analyzed = 0
    skipped = 0
    for candidate_id, raw in downloaded.items():
        row = by_id[candidate_id]
        content = raw.decode("utf-8", errors="replace")
        result = analyzer.analyze(content, Path(str(row["path"])).name)
        if result is None:
            connection.execute(
                "UPDATE direct_candidates SET status = 'non_japanese' WHERE id = ?", (candidate_id,)
            )
            skipped += 1
            continue
        metadata = RepositoryMetadata(
            full_name=str(row["repository"]),
            html_url=str(row["repository_url"]),
            default_branch=str(row["default_branch"]),
            description=row["description"],
            stars=int(row["stars"] or 0),
            pushed_at=row["pushed_at"],
        )
        repository_id = upsert_repository(connection, metadata)
        path = str(row["path"])
        candidate = DocumentCandidate(
            path=path,
            html_url=str(row["html_url"]),
            blob_oid=hashlib.sha1(raw).hexdigest(),
            last_commit_at=str(row["last_commit_at"]),
            content=content,
        )
        save_analysis(connection, repository_id, candidate, result)
        connection.execute(
            "UPDATE direct_candidates SET status = 'analyzed', error = NULL WHERE id = ?",
            (candidate_id,),
        )
        connection.execute(
            """
            UPDATE direct_candidates SET status = 'duplicate'
            WHERE repository = ? AND since = ? AND id != ? AND status IN ('discovered', 'eligible')
            """,
            (row["repository"], row["since"], candidate_id),
        )
        analyzed += 1
    connection.commit()
    return len(rows), analyzed, skipped + failed


def count_analyzed_repositories(connection: sqlite3.Connection, since: str) -> int:
    row = connection.execute(
        "SELECT COUNT(DISTINCT repository) AS count FROM direct_candidates WHERE since = ? AND status = 'analyzed'",
        (since,),
    ).fetchone()
    return int(row["count"])


def next_unfinished_search(
    connection: sqlite3.Connection, max_pages: int, since: str
) -> tuple[str, int] | None:
    for query, page in search_plan(max_pages):
        row = connection.execute(
            "SELECT 1 FROM direct_search_pages WHERE search_query = ? AND page = ? AND since = ?",
            (query, page, since),
        ).fetchone()
        if row is None:
            return query, page
    return None


def next_unfinished_repository_search(
    connection: sqlite3.Connection,
    since: str,
    max_pages: int,
) -> tuple[str, int] | None:
    for query, page in repository_search_plan(since, max_pages):
        row = connection.execute(
            "SELECT 1 FROM direct_search_pages WHERE search_query = ? AND page = ? AND since = ?",
            (query, page, since),
        ).fetchone()
        if row is None:
            return query, page
    return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Discover Japanese Markdown directly with GitHub Code Search"
    )
    parser.add_argument("--target-repos", type=int, default=10_000)
    parser.add_argument("--since", default="2025-01-01")
    parser.add_argument("--max-search-pages", type=int, default=10)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    return parser.parse_args()


def reset_retryable_candidates(connection: sqlite3.Connection, since: str) -> None:
    connection.execute(
        """
        UPDATE direct_candidates SET status = 'discovered', error = NULL
        WHERE since = ? AND status = 'verification_error'
        """,
        (since,),
    )
    connection.execute(
        """
        UPDATE direct_candidates SET status = 'eligible', error = NULL
        WHERE since = ? AND status = 'download_error'
        """,
        (since,),
    )
    connection.commit()


def quarantine_future_candidates(connection: sqlite3.Connection, since: str) -> int:
    limit = datetime.now(timezone.utc) + timedelta(days=1)
    rows = connection.execute(
        """
        SELECT id, repository, path, last_commit_at FROM direct_candidates
        WHERE since = ? AND status = 'analyzed' AND last_commit_at IS NOT NULL
        """,
        (since,),
    ).fetchall()
    future_rows = [
        row
        for row in rows
        if datetime.fromisoformat(str(row["last_commit_at"]).replace("Z", "+00:00")) > limit
    ]
    for row in future_rows:
        connection.execute(
            "UPDATE direct_candidates SET status = 'future_dated', error = ? WHERE id = ?",
            ("Commit timestamp is more than one day in the future", row["id"]),
        )
        connection.execute(
            """
            DELETE FROM documents
            WHERE path = ? AND repository_id = (
              SELECT id FROM repositories WHERE full_name = ?
            )
            """,
            (row["path"], row["repository"]),
        )
    connection.execute(
        "DELETE FROM repositories WHERE NOT EXISTS (SELECT 1 FROM documents WHERE repository_id = repositories.id)"
    )
    connection.commit()
    return len(future_rows)


def main() -> int:
    args = parse_args()
    if args.target_repos < 1:
        raise SystemExit("--target-repos must be positive")
    if args.max_search_pages not in range(1, 11):
        raise SystemExit("--max-search-pages must be between 1 and 10")
    try:
        datetime.strptime(args.since, "%Y-%m-%d")
    except ValueError as error:
        raise SystemExit("--since must be YYYY-MM-DD") from error

    cleanup_logs()
    connection = open_database(args.db)
    reset_retryable_candidates(connection, args.since)
    quarantined = quarantine_future_candidates(connection, args.since)
    if quarantined:
        log("warning", "future-dated candidates quarantined", count=quarantined, since=args.since)
    cursor = connection.execute(
        "INSERT INTO crawl_runs(source, query, since, status, started_at) VALUES (?, ?, ?, 'running', ?)",
        ("github-code-search-direct", f"target={args.target_repos}", args.since, now_tokyo()),
    )
    run_id = int(cursor.lastrowid)
    connection.commit()
    client = GitHubClient()
    analyzer = JapaneseMarkdownAnalyzer()
    documents_seen = 0
    documents_skipped = 0

    try:
        while count_analyzed_repositories(connection, args.since) < args.target_repos:
            while True:
                processed = verify_discovered(connection, client, args.since)
                seen, analyzed, skipped = analyze_eligible(
                    connection,
                    analyzer,
                    client,
                    min(
                        ANALYZE_BATCH_SIZE,
                        args.target_repos - count_analyzed_repositories(connection, args.since),
                    ),
                )
                documents_seen += seen
                documents_skipped += skipped
                if analyzed:
                    collected = count_analyzed_repositories(connection, args.since)
                    update_run(
                        connection,
                        run_id,
                        repositories_seen=collected + documents_skipped,
                        repositories_collected=collected,
                        documents_seen=collected + documents_skipped,
                        documents_analyzed=collected,
                        documents_skipped=documents_skipped,
                    )
                    log(
                        "info",
                        "direct corpus progress",
                        run_id=run_id,
                        repositories=collected,
                        target=args.target_repos,
                    )
                if processed == 0 and seen == 0:
                    break
                if count_analyzed_repositories(connection, args.since) >= args.target_repos:
                    break
            if count_analyzed_repositories(connection, args.since) >= args.target_repos:
                break

            shard = next_unfinished_repository_search(
                connection, args.since, args.max_search_pages
            )
            search_kind = "repository-readme"
            if shard is None:
                shard = next_unfinished_search(connection, args.max_search_pages, args.since)
                search_kind = "code"
            if shard is None:
                break
            query, page = shard
            response = (
                client.search_repositories(query, page)
                if search_kind == "repository-readme"
                else client.search_code(query, page)
            )
            items = response.get("items") or []
            inserted = (
                insert_repository_results(connection, items, query, args.since)
                if search_kind == "repository-readme"
                else insert_search_results(connection, items, query, args.since)
            )
            connection.execute(
                """
                INSERT INTO direct_search_pages(
                  search_query, page, since, total_count, result_count, incomplete, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    query,
                    page,
                    args.since,
                    int(response.get("total_count") or 0),
                    len(items),
                    1 if response.get("incomplete_results") else 0,
                    now_tokyo(),
                ),
            )
            connection.commit()
            log(
                "info",
                "code search page collected",
                search_kind=search_kind,
                query=query,
                page=page,
                results=len(items),
                inserted=inserted,
            )

        # Drain candidates already discovered by the last search page.
        while count_analyzed_repositories(connection, args.since) < args.target_repos:
            processed = verify_discovered(connection, client, args.since)
            seen, _, skipped = analyze_eligible(
                connection,
                analyzer,
                client,
                min(
                    ANALYZE_BATCH_SIZE,
                    args.target_repos - count_analyzed_repositories(connection, args.since),
                ),
            )
            documents_seen += seen
            documents_skipped += skipped
            if processed == 0 and seen == 0:
                break

        collected = count_analyzed_repositories(connection, args.since)
        status = "completed" if collected >= args.target_repos else "partial"
        update_run(
            connection,
            run_id,
            status=status,
            finished_at=now_tokyo(),
            repositories_seen=collected + documents_skipped,
            repositories_collected=collected,
            documents_seen=collected + documents_skipped,
            documents_analyzed=collected,
            documents_skipped=documents_skipped,
            error=None if status == "completed" else "Search plan exhausted before target",
        )
        summary = {
            "runId": run_id,
            "status": status,
            "repositoriesAnalyzed": collected,
            "targetRepositories": args.target_repos,
            "documentsSeen": documents_seen,
            "documentsSkipped": documents_skipped,
        }
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if status == "completed" else 2
    except BaseException as error:
        status = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
        update_run(connection, run_id, status=status, finished_at=now_tokyo(), error=str(error))
        log("error", "direct collection failed", run_id=run_id, status=status, error=str(error))
        raise
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
