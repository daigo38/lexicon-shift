import { existsSync } from "node:fs";
import { join } from "node:path";
import { Hono } from "hono";
import { serveStatic } from "hono/bun";
import { db, projectRoot, rankingOrder } from "./db";
import { getJobState, startDirectJob, startSearchJob } from "./jobs";
import { logger } from "./logger";

const app = new Hono();
const port = 10010;

app.use("*", async (c, next) => {
  const start = Date.now();
  const requestId = crypto.randomUUID();
  c.header("X-Request-Id", requestId);
  try {
    await next();
    logger.info("request", {
      requestId,
      method: c.req.method,
      path: c.req.path,
      status: c.res.status,
      durationMs: Date.now() - start,
    });
  } catch (error) {
    const detail = error instanceof Error ? error : new Error(String(error));
    logger.error("request failed", {
      requestId,
      method: c.req.method,
      path: c.req.path,
      status: 500,
      durationMs: Date.now() - start,
      error: detail.message,
      stack: detail.stack,
    });
    return c.json({ error: "Internal server error", requestId }, 500);
  }
});

app.get("/api/health", (c) => c.json({ ok: true, service: "lexicon-shift" }));

app.get("/api/summary", (c) => {
  const totals = db.query(`
    SELECT
      (SELECT COUNT(DISTINCT repository_id) FROM documents) AS repositories,
      (SELECT COUNT(*) FROM documents) AS documents,
      (SELECT COUNT(DISTINCT term_key) FROM term_rankings) AS terms,
      (SELECT COALESCE(SUM(occurrences), 0) FROM term_rankings) AS occurrences
  `).get();
  const phrases = db.query(`
    SELECT
      COALESCE((SELECT documents_analyzed FROM phrase_analysis_meta WHERE id = 1), 0) AS documents,
      COALESCE((SELECT candidate_phrases FROM phrase_analysis_meta WHERE id = 1), 0) AS candidates,
      COALESCE((SELECT stored_phrases FROM phrase_analysis_meta WHERE id = 1), 0) AS stored,
      COALESCE((SELECT SUM(occurrences) FROM phrases), 0) AS occurrences
  `).get();
  const ginza = db.query(`
    SELECT
      COALESCE((SELECT documents_analyzed FROM ginza_analysis_meta WHERE id = 1), 0) AS documents,
      COALESCE((SELECT candidate_phrases FROM ginza_analysis_meta WHERE id = 1), 0) AS candidates,
      COALESCE((SELECT stored_phrases FROM ginza_analysis_meta WHERE id = 1), 0) AS stored,
      COALESCE((SELECT SUM(occurrences) FROM ginza_phrases), 0) AS occurrences
  `).get();
  const differences = db.query(`
    SELECT
      COALESCE((SELECT old_documents FROM phrase_comparison_meta WHERE id = 1), 0) AS oldDocuments,
      COALESCE((SELECT new_documents FROM phrase_comparison_meta WHERE id = 1), 0) AS newDocuments,
      COALESCE((SELECT COUNT(*) FROM phrase_differences WHERE direction = 'increased'), 0) AS increased,
      COALESCE((SELECT COUNT(*) FROM phrase_differences WHERE direction = 'decreased'), 0) AS decreased
  `).get();
  const ginzaDifferences = db.query(`
    SELECT
      COALESCE((SELECT old_documents FROM ginza_phrase_comparison_meta WHERE id = 1), 0) AS oldDocuments,
      COALESCE((SELECT new_documents FROM ginza_phrase_comparison_meta WHERE id = 1), 0) AS newDocuments,
      COALESCE((SELECT COUNT(*) FROM ginza_phrase_differences WHERE direction = 'increased'), 0) AS increased,
      COALESCE((SELECT COUNT(*) FROM ginza_phrase_differences WHERE direction = 'decreased'), 0) AS decreased
  `).get();
  const lastRun = db.query("SELECT * FROM crawl_runs ORDER BY id DESC LIMIT 1").get();
  return c.json({
    totals,
    analyses: { phrases, ginza, differences, ginzaDifferences },
    lastRun,
    job: getJobState(),
  });
});

app.get("/api/terms", (c) => {
  const query = c.req.query("q")?.trim() ?? "";
  const pos = c.req.query("pos")?.trim() ?? "";
  const sort = rankingOrder(c.req.query("sort"));
  const limit = Math.min(Math.max(Number(c.req.query("limit") ?? 100), 1), 500);
  const offset = Math.max(Number(c.req.query("offset") ?? 0), 0);
  const orderClause = sort === "occurrences"
    ? "occurrences DESC, documents DESC, repositories DESC"
    : sort === "documents"
      ? "documents DESC, repositories DESC, occurrences DESC"
      : "repositories DESC, documents DESC, occurrences DESC";
  const conditions: string[] = [];
  const params: Record<string, string | number> = { $limit: limit, $offset: offset };
  if (query) {
    conditions.push("(term_key LIKE $query OR display LIKE $query)");
    params.$query = `%${query}%`;
  }
  if (pos) {
    conditions.push("pos = $pos");
    params.$pos = pos;
  }
  const where = conditions.length ? `WHERE ${conditions.join(" AND ")}` : "";
  const rows = db.query(`
    SELECT
      term_key AS termKey,
      display,
      pos,
      occurrences,
      documents,
      repositories
    FROM term_rankings
    ${where}
    ORDER BY ${orderClause}, term_key ASC
    LIMIT $limit OFFSET $offset
  `).all(params);
  return c.json({ rows, sort, limit, offset });
});

app.get("/api/terms/:key", (c) => {
  const key = decodeURIComponent(c.req.param("key"));
  const summary = db.query(`
    SELECT
      term_key AS termKey,
      display,
      pos,
      occurrences,
      documents,
      repositories
    FROM term_rankings
    WHERE term_key = $key
    ORDER BY occurrences DESC
  `).all({ $key: key });
  const contexts = db.query(`
    SELECT
      c.snippet,
      c.line_number AS lineNumber,
      d.title,
      d.path,
      d.html_url AS documentUrl,
      r.full_name AS repository,
      r.html_url AS repositoryUrl,
      tc.occurrences
    FROM contexts c
    JOIN documents d ON d.id = c.document_id
    JOIN repositories r ON r.id = d.repository_id
    JOIN term_counts tc ON tc.document_id = d.id AND tc.term_key = c.term_key
    WHERE c.term_key = $key
    ORDER BY tc.occurrences DESC, r.stars DESC
    LIMIT 40
  `).all({ $key: key });
  if (!summary.length) return c.json({ error: "Term not found" }, 404);
  return c.json({ summary, contexts });
});

app.get("/api/phrases", (c) => {
  const query = c.req.query("q")?.trim() ?? "";
  const sort = rankingOrder(c.req.query("sort"));
  const limit = Math.min(Math.max(Number(c.req.query("limit") ?? 100), 1), 500);
  const offset = Math.max(Number(c.req.query("offset") ?? 0), 0);
  const orderClause = sort === "occurrences"
    ? "occurrences DESC, documents DESC, repositories DESC"
    : sort === "documents"
      ? "documents DESC, repositories DESC, occurrences DESC"
      : "repositories DESC, documents DESC, occurrences DESC";
  const rows = db.query(`
    SELECT
      id,
      phrase_key AS phraseKey,
      display,
      token_count AS tokenCount,
      occurrences,
      documents,
      repositories
    FROM phrases
    WHERE ($query = '' OR phrase_key LIKE $like OR display LIKE $like)
    ORDER BY ${orderClause}, phrase_key ASC, token_count ASC
    LIMIT $limit OFFSET $offset
  `).all({ $query: query, $like: `%${query}%`, $limit: limit, $offset: offset });
  return c.json({ rows, sort, limit, offset });
});

app.get("/api/phrases/:id", (c) => {
  const id = Number(c.req.param("id"));
  if (!Number.isInteger(id) || id < 1) return c.json({ error: "Phrase not found" }, 404);
  const summary = db.query(`
    SELECT
      id,
      phrase_key AS phraseKey,
      display,
      token_count AS tokenCount,
      occurrences,
      documents,
      repositories
    FROM phrases WHERE id = $id
  `).get({ $id: id });
  if (!summary) return c.json({ error: "Phrase not found" }, 404);
  const contexts = db.query(`
    SELECT
      pc.snippet,
      pc.line_number AS lineNumber,
      d.title,
      d.path,
      d.html_url AS documentUrl,
      r.full_name AS repository,
      r.html_url AS repositoryUrl,
      pc.occurrences
    FROM phrase_contexts pc
    JOIN documents d ON d.id = pc.document_id
    JOIN repositories r ON r.id = d.repository_id
    WHERE pc.phrase_id = $id
    ORDER BY pc.occurrences DESC, r.stars DESC
    LIMIT 40
  `).all({ $id: id });
  return c.json({ summary, contexts });
});

app.get("/api/ginza-phrases", (c) => {
  const query = c.req.query("q")?.trim() ?? "";
  const sort = rankingOrder(c.req.query("sort"));
  const limit = Math.min(Math.max(Number(c.req.query("limit") ?? 100), 1), 500);
  const offset = Math.max(Number(c.req.query("offset") ?? 0), 0);
  const orderClause = sort === "occurrences"
    ? "occurrences DESC, documents DESC, repositories DESC"
    : sort === "documents"
      ? "documents DESC, repositories DESC, occurrences DESC"
      : "repositories DESC, documents DESC, occurrences DESC";
  const rows = db.query(`
    SELECT
      id,
      phrase_key AS phraseKey,
      display,
      token_count AS tokenCount,
      occurrences,
      documents,
      repositories
    FROM ginza_phrases
    WHERE ($query = '' OR phrase_key LIKE $like OR display LIKE $like)
    ORDER BY ${orderClause}, phrase_key ASC, token_count ASC
    LIMIT $limit OFFSET $offset
  `).all({ $query: query, $like: `%${query}%`, $limit: limit, $offset: offset });
  return c.json({ rows, sort, limit, offset });
});

app.get("/api/ginza-phrases/:id", (c) => {
  const id = Number(c.req.param("id"));
  if (!Number.isInteger(id) || id < 1) return c.json({ error: "GiNZA phrase not found" }, 404);
  const summary = db.query(`
    SELECT
      id,
      phrase_key AS phraseKey,
      display,
      token_count AS tokenCount,
      occurrences,
      documents,
      repositories
    FROM ginza_phrases WHERE id = $id
  `).get({ $id: id });
  if (!summary) return c.json({ error: "GiNZA phrase not found" }, 404);
  const contexts = db.query(`
    SELECT
      pc.snippet,
      pc.line_number AS lineNumber,
      d.title,
      d.path,
      d.html_url AS documentUrl,
      r.full_name AS repository,
      r.html_url AS repositoryUrl,
      pc.occurrences
    FROM ginza_phrase_contexts pc
    JOIN documents d ON d.id = pc.document_id
    JOIN repositories r ON r.id = d.repository_id
    WHERE pc.phrase_id = $id
    ORDER BY pc.occurrences DESC, r.stars DESC
    LIMIT 40
  `).all({ $id: id });
  return c.json({ summary, contexts });
});

app.get("/api/phrase-differences", (c) => {
  const unit = c.req.query("unit") === "ginza" ? "ginza" : "phrases";
  const direction = c.req.query("direction") === "decreased" ? "decreased" : "increased";
  const query = c.req.query("q")?.trim() ?? "";
  const limit = Math.min(Math.max(Number(c.req.query("limit") ?? 100), 1), 500);
  const offset = Math.max(Number(c.req.query("offset") ?? 0), 0);
  const differenceTable = unit === "ginza"
    ? "ginza_phrase_differences"
    : "phrase_differences";
  const phraseTable = unit === "ginza" ? "ginza_phrases" : "phrases";
  const metaTable = unit === "ginza"
    ? "ginza_phrase_comparison_meta"
    : "phrase_comparison_meta";
  const rows = db.query(`
    SELECT
      pd.rank,
      pd.display,
      pd.token_count AS tokenCount,
      pd.new_occurrences AS newOccurrences,
      pd.old_occurrences AS oldOccurrences,
      pd.delta_occurrences AS deltaOccurrences,
      pd.new_share AS newShare,
      pd.old_share AS oldShare,
      pd.share_ratio AS shareRatio,
      pd.share_delta AS shareDelta,
      p.id AS phraseId
    FROM ${differenceTable} pd
    LEFT JOIN ${phraseTable} p
      ON p.phrase_key = pd.phrase_key AND p.token_count = pd.token_count
    WHERE pd.direction = $direction
      AND ($query = '' OR pd.phrase_key LIKE $like OR pd.display LIKE $like)
    ORDER BY pd.rank
    LIMIT $limit OFFSET $offset
  `).all({ $direction: direction, $query: query, $like: `%${query}%`, $limit: limit, $offset: offset });
  const count = db.query(`
    SELECT COUNT(*) AS total
    FROM ${differenceTable}
    WHERE direction = $direction
      AND ($query = '' OR phrase_key LIKE $like OR display LIKE $like)
  `).get({ $direction: direction, $query: query, $like: `%${query}%` }) as { total: number };
  const meta = db.query(`SELECT * FROM ${metaTable} WHERE id = 1`).get();
  return c.json({ rows, unit, direction, query, limit, offset, total: count.total, meta });
});

app.get("/api/repositories", (c) => {
  const rows = db.query(`
    SELECT
      r.full_name AS fullName,
      r.html_url AS htmlUrl,
      r.stars,
      r.pushed_at AS pushedAt,
      COUNT(DISTINCT d.id) AS documents,
      COUNT(DISTINCT tc.term_key) AS terms
    FROM repositories r
    LEFT JOIN documents d ON d.repository_id = r.id
    LEFT JOIN term_counts tc ON tc.document_id = d.id
    GROUP BY r.id
    ORDER BY documents DESC, r.stars DESC
    LIMIT 100
  `).all();
  return c.json({ rows });
});

app.get("/api/jobs/current", (c) => c.json(getJobState()));

app.post("/api/jobs/search", async (c) => {
  const body = await c.req.json<{ query?: string; maxRepos?: number; since?: string }>();
  const query = body.query?.trim();
  if (!query || query.length > 300) return c.json({ error: "検索条件を1〜300文字で指定してください。" }, 400);
  const maxRepos = Math.min(Math.max(Math.floor(body.maxRepos ?? 10), 1), 100);
  const since = body.since && /^\d{4}-\d{2}-\d{2}$/.test(body.since) ? body.since : "2025-01-01";
  try {
    return c.json(startSearchJob(query, maxRepos, since), 202);
  } catch (error) {
    return c.json({ error: error instanceof Error ? error.message : String(error) }, 409);
  }
});

app.post("/api/jobs/direct", async (c) => {
  const body = await c.req.json<{ maxRepos?: number; since?: string }>();
  const maxRepos = Math.min(Math.max(Math.floor(body.maxRepos ?? 10_000), 1), 10_000);
  const since = body.since && /^\d{4}-\d{2}-\d{2}$/.test(body.since) ? body.since : "2025-01-01";
  try {
    return c.json(startDirectJob(maxRepos, since), 202);
  } catch (error) {
    return c.json({ error: error instanceof Error ? error.message : String(error) }, 409);
  }
});

app.all("/api/*", (c) => c.json({ error: "API endpoint not found" }, 404));

const distDir = join(projectRoot, "dist");
if (existsSync(distDir)) {
  app.use("/*", serveStatic({ root: distDir }));
  app.get("*", async (c) => c.html(await Bun.file(join(distDir, "index.html")).text()));
} else {
  app.get("/", (c) => c.text("UI is not built. Run `bun run build`."));
}

logger.info("server starting", { port, hostname: "127.0.0.1" });

export default {
  port,
  hostname: "127.0.0.1",
  fetch: app.fetch,
};
