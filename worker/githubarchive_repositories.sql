-- High-coverage repository enumeration for GitHub PushEvents.
-- Run in BigQuery and export the single repo_name column to CSV, then pass it to:
--   bun run collect --repo-file repositories.csv --max-repos N
--
-- This enumerates repositories with public PushEvents. It is not a mathematical
-- inventory of every public repository and does not include private/deleted repos.
SELECT DISTINCT repo.name AS repo_name
FROM `githubarchive.month.*`
WHERE _TABLE_SUFFIX BETWEEN '202501' AND FORMAT_DATE('%Y%m', CURRENT_DATE())
  AND type = 'PushEvent'
  AND repo.name IS NOT NULL
ORDER BY repo_name;
