import { appendFileSync, existsSync, mkdirSync, readdirSync, statSync, truncateSync, unlinkSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

type Level = "debug" | "info" | "warn" | "error" | "fatal";
type Fields = Record<string, unknown>;

const projectRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const logsDir = join(projectRoot, "logs");
const service = "github-japanese-lexicon";

function tokyoTimestamp(date = new Date()): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Tokyo",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).formatToParts(date);
  const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  const hour = values.hour === "24" ? "00" : values.hour;
  return `${values.year}-${values.month}-${values.day}T${hour}:${values.minute}:${values.second}+09:00`;
}

function dayStamp(): string {
  return tokyoTimestamp().slice(0, 10);
}

function cleanup(): void {
  mkdirSync(logsDir, { recursive: true });
  const now = Date.now();
  for (const name of readdirSync(logsDir)) {
    const path = join(logsDir, name);
    const stat = statSync(path);
    const age = now - stat.mtimeMs;
    const datedMatch = name.match(/^(?:app|error)-(\d{4}-\d{2}-\d{2})\.jsonl$/);
    const fileDateAge = datedMatch ? now - Date.parse(`${datedMatch[1]}T00:00:00+09:00`) : 0;
    if (name.startsWith("app-") && (age > 24 * 60 * 60 * 1000 || fileDateAge > 2 * 24 * 60 * 60 * 1000)) unlinkSync(path);
    if (name.startsWith("error-") && age > 7 * 24 * 60 * 60 * 1000) unlinkSync(path);
    if ((name === "stdout.log" || name === "stderr.log") &&
        (stat.size > 10 * 1024 * 1024 || age > 7 * 24 * 60 * 60 * 1000)) {
      truncateSync(path, 0);
    }
  }
}

function write(level: Level, message: string, fields: Fields = {}): void {
  const entry = JSON.stringify({ ts: tokyoTimestamp(), level, service, message, ...fields });
  appendFileSync(join(logsDir, `app-${dayStamp()}.jsonl`), `${entry}\n`);
  if (level === "error" || level === "fatal") {
    appendFileSync(join(logsDir, `error-${dayStamp()}.jsonl`), `${entry}\n`);
  }
}

if (!existsSync(logsDir)) mkdirSync(logsDir, { recursive: true });
cleanup();

export const logger = {
  debug: (message: string, fields?: Fields) => write("debug", message, fields),
  info: (message: string, fields?: Fields) => write("info", message, fields),
  warn: (message: string, fields?: Fields) => write("warn", message, fields),
  error: (message: string, fields?: Fields) => write("error", message, fields),
  fatal: (message: string, fields?: Fields) => write("fatal", message, fields),
};
