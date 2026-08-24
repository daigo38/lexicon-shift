import { join } from "node:path";
import { databasePath, projectRoot } from "./db";
import { logger } from "./logger";

export type JobState = {
  running: boolean;
  startedAt?: string;
  query?: string;
  maxRepos?: number;
  pid?: number;
  exitCode?: number;
  error?: string;
};

let state: JobState = { running: false };

export function getJobState(): JobState {
  return { ...state };
}

export function startSearchJob(query: string, maxRepos: number, since: string): JobState {
  if (state.running) throw new Error("A collection job is already running");

  const args = [
    join(projectRoot, ".venv", "bin", "python"),
    join(projectRoot, "worker", "collector.py"),
    "--search",
    query,
    "--max-repos",
    String(maxRepos),
    "--since",
    since,
    "--db",
    databasePath,
  ];

  const process = Bun.spawn(args, {
    cwd: projectRoot,
    stdout: "pipe",
    stderr: "pipe",
  });

  state = {
    running: true,
    startedAt: new Date().toISOString(),
    query,
    maxRepos,
    pid: process.pid,
  };
  logger.info("collection job started", { query, maxRepos, since, pid: process.pid });

  void (async () => {
    const [stdout, stderr, exitCode] = await Promise.all([
      new Response(process.stdout).text(),
      new Response(process.stderr).text(),
      process.exited,
    ]);
    const accepted = exitCode === 0 || exitCode === 2;
    state = {
      ...state,
      running: false,
      exitCode,
      error: accepted ? undefined : stderr.trim().slice(-2000),
    };
    if (stdout.trim()) logger.info("collection job output", { output: stdout.trim().slice(-4000) });
    if (exitCode === 0) logger.info("collection job completed", { query, maxRepos });
    else if (exitCode === 2) logger.warn("collection job partially completed", { query, maxRepos, error: stderr.trim().slice(-2000) || undefined });
    else logger.error("collection job failed", { query, maxRepos, exitCode, error: stderr.trim().slice(-2000) });
  })();

  return getJobState();
}

export function startDirectJob(maxRepos: number, since: string): JobState {
  if (state.running) throw new Error("A collection job is already running");

  const args = [
    join(projectRoot, ".venv", "bin", "python"),
    join(projectRoot, "worker", "direct_collector.py"),
    "--target-repos",
    String(maxRepos),
    "--since",
    since,
    "--db",
    databasePath,
  ];
  const process = Bun.spawn(args, { cwd: projectRoot, stdout: "pipe", stderr: "pipe" });
  const query = "GitHub Code Search · Markdown direct";
  state = { running: true, startedAt: new Date().toISOString(), query, maxRepos, pid: process.pid };
  logger.info("direct collection job started", { maxRepos, since, pid: process.pid });

  void (async () => {
    const [stdout, stderr, exitCode] = await Promise.all([
      new Response(process.stdout).text(),
      new Response(process.stderr).text(),
      process.exited,
    ]);
    const accepted = exitCode === 0 || exitCode === 2;
    state = { ...state, running: false, exitCode, error: accepted ? undefined : stderr.trim().slice(-2000) };
    if (stdout.trim()) logger.info("direct collection job output", { output: stdout.trim().slice(-4000) });
    if (exitCode === 0) logger.info("direct collection job completed", { maxRepos });
    else if (exitCode === 2) logger.warn("direct collection job partially completed", { maxRepos, error: stderr.trim().slice(-2000) || undefined });
    else logger.error("direct collection job failed", { maxRepos, exitCode, error: stderr.trim().slice(-2000) });
  })();

  return getJobState();
}
