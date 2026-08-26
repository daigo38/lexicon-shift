BEGIN IMMEDIATE;

DELETE FROM term_rankings;

INSERT INTO term_rankings(
  term_key, display, pos, occurrences, documents, repositories
)
WITH display_totals AS (
  SELECT
    term_key,
    pos,
    display,
    SUM(occurrences) AS display_occurrences
  FROM term_counts
  GROUP BY term_key, pos, display
),
preferred_displays AS (
  SELECT term_key, pos, display
  FROM (
    SELECT
      term_key,
      pos,
      display,
      ROW_NUMBER() OVER (
        PARTITION BY term_key, pos
        ORDER BY display_occurrences DESC, display ASC
      ) AS display_rank
    FROM display_totals
  )
  WHERE display_rank = 1
)
SELECT
  tc.term_key,
  preferred_displays.display,
  tc.pos,
  SUM(tc.occurrences),
  COUNT(*),
  COUNT(DISTINCT documents.repository_id)
FROM term_counts tc
JOIN documents ON documents.id = tc.document_id
JOIN preferred_displays
  ON preferred_displays.term_key = tc.term_key
 AND preferred_displays.pos = tc.pos
GROUP BY tc.term_key, tc.pos;

INSERT INTO term_ranking_meta(id, source_rows, refreshed_at)
VALUES (
  1,
  (SELECT COUNT(*) FROM term_counts),
  strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
ON CONFLICT(id) DO UPDATE SET
  source_rows = excluded.source_rows,
  refreshed_at = excluded.refreshed_at;

COMMIT;
