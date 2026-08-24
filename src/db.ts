import { Database } from "bun:sqlite";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export const projectRoot = dirname(dirname(fileURLToPath(import.meta.url)));
export const databasePath = join(projectRoot, "data", "lexicon.sqlite");

mkdirSync(dirname(databasePath), { recursive: true });
export const db = new Database(databasePath, { create: true });
db.run("PRAGMA busy_timeout = 5000");
db.run("PRAGMA foreign_keys = ON");

const schemaPath = join(projectRoot, "db", "schema.sql");
if (!existsSync(schemaPath)) throw new Error(`Schema is missing: ${schemaPath}`);
db.exec(readFileSync(schemaPath, "utf8"));

export type SortKey = "repositories" | "documents" | "occurrences";

export function rankingOrder(sort: string | undefined): SortKey {
  if (sort === "documents" || sort === "occurrences") return sort;
  return "repositories";
}
