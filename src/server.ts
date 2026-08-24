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

app.get("/api/health", (c) => c.json({ ok: true, service: "github-japanese-lexicon" }));

app.get("/api/summary", (c) => {
  const totals = db.query(`
    SELECT
      (SELECT COUNT(DISTINCT repository_id) FROM documents) AS repositories,
      (SELECT COUNT(*) FROM documents) AS documents,
      (SELECT COUNT(DISTINCT term_key) FROM term_counts) AS terms,
      (SELECT COALESCE(SUM(occurrences), 0) FROM term_counts) AS occurrences
  `).get();
  const lastRun = db.query("SELECT * FROM crawl_runs ORDER BY id DESC LIMIT 1").get();
  return c.json({ totals, lastRun, job: getJobState() });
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
    conditions.push("(tc.term_key LIKE $query OR tc.display LIKE $query)");
    params.$query = `%${query}%`;
  }
  if (pos) {
    conditions.push("tc.pos = $pos");
    params.$pos = pos;
  }
  const where = conditions.length ? `WHERE ${conditions.join(" AND ")}` : "";
  const rows = db.query(`
    SELECT
      tc.term_key AS termKey,
      (
        SELECT tc_display.display
        FROM term_counts tc_display
        WHERE tc_display.term_key = tc.term_key AND tc_display.pos = tc.pos
        GROUP BY tc_display.display
        ORDER BY SUM(tc_display.occurrences) DESC, tc_display.display ASC
        LIMIT 1
      ) AS display,
      tc.pos,
      SUM(tc.occurrences) AS occurrences,
      COUNT(DISTINCT tc.document_id) AS documents,
      COUNT(DISTINCT d.repository_id) AS repositories
    FROM term_counts tc
    JOIN documents d ON d.id = tc.document_id
    ${where}
    GROUP BY tc.term_key, tc.pos
    ORDER BY ${orderClause}, tc.term_key ASC
    LIMIT $limit OFFSET $offset
  `).all(params);
  return c.json({ rows, sort, limit, offset });
});

app.get("/api/terms/:key", (c) => {
  const key = decodeURIComponent(c.req.param("key"));
  const summary = db.query(`
    SELECT
      tc.term_key AS termKey,
      (
        SELECT tc_display.display
        FROM term_counts tc_display
        WHERE tc_display.term_key = tc.term_key AND tc_display.pos = tc.pos
        GROUP BY tc_display.display
        ORDER BY SUM(tc_display.occurrences) DESC, tc_display.display ASC
        LIMIT 1
      ) AS display,
      tc.pos,
      SUM(tc.occurrences) AS occurrences,
      COUNT(DISTINCT tc.document_id) AS documents,
      COUNT(DISTINCT d.repository_id) AS repositories
    FROM term_counts tc
    JOIN documents d ON d.id = tc.document_id
    WHERE tc.term_key = $key
    GROUP BY tc.term_key, tc.pos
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
