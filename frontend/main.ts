import "./styles.css";

type Summary = {
  totals: { repositories: number; documents: number; terms: number; occurrences: number };
  lastRun: Run | null;
  job: Job;
};

type Run = {
  status: string;
  started_at: string;
  finished_at?: string;
  repositories_seen: number;
  repositories_collected: number;
  documents_seen: number;
  documents_analyzed: number;
  documents_skipped: number;
  error?: string;
};

type Job = { running: boolean; startedAt?: string; query?: string; maxRepos?: number; exitCode?: number; error?: string };
type Term = { termKey: string; display: string; pos: string; occurrences: number; documents: number; repositories: number };
type TermDetail = {
  summary: Term[];
  contexts: Array<{
    snippet: string;
    lineNumber: number;
    title: string;
    path: string;
    documentUrl: string;
    repository: string;
    repositoryUrl: string;
    occurrences: number;
  }>;
};

const number = new Intl.NumberFormat("ja-JP");
const state = { sort: "repositories", pos: "", query: "" };

const metrics = document.querySelector<HTMLDListElement>("#metrics")!;
const ranking = document.querySelector<HTMLDivElement>("#ranking")!;
const resultCount = document.querySelector<HTMLParagraphElement>("#result-count")!;
const searchInput = document.querySelector<HTMLInputElement>("#term-search")!;
const sortControls = document.querySelector<HTMLDivElement>("#sort-controls")!;
const posControls = document.querySelector<HTMLDivElement>("#pos-controls")!;
const collectForm = document.querySelector<HTMLFormElement>("#collect-form")!;
const collectButton = document.querySelector<HTMLButtonElement>("#collect-button")!;
const collectorStatus = document.querySelector<HTMLParagraphElement>("#collector-status")!;
const drawer = document.querySelector<HTMLElement>("#term-drawer")!;
const drawerContent = document.querySelector<HTMLDivElement>("#drawer-content")!;
const drawerBackdrop = document.querySelector<HTMLDivElement>("#drawer-backdrop")!;
const drawerClose = document.querySelector<HTMLButtonElement>("#drawer-close")!;

function escapeHtml(value: string): string {
  return value.replace(/[&<>'"]/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;",
  })[character] ?? character);
}

function setActive(container: HTMLElement, attribute: string, value: string): void {
  for (const button of container.querySelectorAll<HTMLButtonElement>("button")) {
    button.classList.toggle("active", button.dataset[attribute] === value);
  }
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error ?? `HTTP ${response.status}`);
  return body as T;
}

function renderMetrics(summary: Summary): void {
  const labels: Array<[string, number]> = [
    ["リポジトリ", summary.totals.repositories],
    ["文書", summary.totals.documents],
    ["語彙", summary.totals.terms],
    ["出現", summary.totals.occurrences],
  ];
  metrics.innerHTML = labels.map(([label, value]) => `
    <div><dt>${label}</dt><dd>${number.format(value)}</dd></div>
  `).join("");
}

function renderJob(summary: Summary): void {
  const run = summary.lastRun;
  collectButton.disabled = summary.job.running;
  collectButton.querySelector("span")!.textContent = summary.job.running ? "収集中…" : "収集を開始";
  if (summary.job.running) {
    collectorStatus.innerHTML = `<span class="status-pulse"></span>収集ジョブを実行中です。完了すると自動でランキングを更新します。`;
  } else if (summary.job.error) {
    collectorStatus.textContent = `直前のジョブに失敗しました: ${summary.job.error}`;
    collectorStatus.classList.add("error");
  } else if (run) {
    const label = run.status === "completed" ? "完了" : run.status === "partial" ? "一部完了" : run.status;
    collectorStatus.textContent = `直近の収集: ${label} · ${number.format(run.repositories_collected)}リポジトリ · ${number.format(run.documents_analyzed)}文書を解析`;
    collectorStatus.classList.toggle("error", run.status === "failed");
  }
}

async function loadSummary(): Promise<Summary> {
  const summary = await fetchJson<Summary>("/api/summary");
  renderMetrics(summary);
  renderJob(summary);
  return summary;
}

async function loadTerms(): Promise<void> {
  ranking.innerHTML = `<div class="state-card"><span class="spinner"></span>語彙を集計しています</div>`;
  const params = new URLSearchParams({ sort: state.sort, pos: state.pos, q: state.query, limit: "100" });
  try {
    const response = await fetchJson<{ rows: Term[] }>(`/api/terms?${params}`);
    const max = Math.max(...response.rows.map((term) => term.repositories), 1);
    resultCount.textContent = `${number.format(response.rows.length)}語を表示`;
    if (!response.rows.length) {
      ranking.innerHTML = `<div class="state-card"><strong>該当する語彙がありません</strong><span>検索条件を変えるか、コーパスを追加してください。</span></div>`;
      return;
    }
    ranking.innerHTML = response.rows.map((term, index) => `
      <button class="rank-row" type="button" data-key="${encodeURIComponent(term.termKey)}">
        <span class="rank-term">
          <span class="rank-number">${String(index + 1).padStart(2, "0")}</span>
          <span class="term-stack"><strong>${escapeHtml(term.display)}</strong><i style="--bar:${Math.max(2, term.repositories / max * 100)}%"></i></span>
        </span>
        <span><em class="pos-tag">${escapeHtml(term.pos)}</em></span>
        <span class="numeric">${number.format(term.occurrences)}</span>
        <span class="numeric">${number.format(term.documents)}</span>
        <span class="numeric primary-value">${number.format(term.repositories)}</span>
      </button>
    `).join("");
  } catch (error) {
    ranking.innerHTML = `<div class="state-card error"><strong>ランキングを読み込めませんでした</strong><span>${escapeHtml(String(error))}</span></div>`;
  }
}

function highlightSnippet(snippet: string, display: string): string {
  const escaped = escapeHtml(snippet);
  const needle = escapeHtml(display).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return escaped.replace(new RegExp(needle, "gi"), (match) => `<mark>${match}</mark>`);
}

async function openTerm(key: string): Promise<void> {
  drawerBackdrop.hidden = false;
  drawer.setAttribute("aria-hidden", "false");
  drawer.classList.add("open");
  drawerContent.innerHTML = `<div class="drawer-loading"><span class="spinner"></span>用例を取得中</div>`;
  try {
    const detail = await fetchJson<TermDetail>(`/api/terms/${encodeURIComponent(key)}`);
    const primary = detail.summary[0]!;
    drawerContent.innerHTML = `
      <p class="section-kicker">Usage trace</p>
      <h2 id="drawer-title">${escapeHtml(primary.display)}</h2>
      <div class="drawer-meta">
        <span>${escapeHtml(primary.pos)}</span>
        <span>${number.format(primary.repositories)}リポジトリ</span>
        <span>${number.format(primary.occurrences)}回</span>
      </div>
      <p class="drawer-lead">集計値の根拠になった文書と周辺文です。</p>
      <div class="contexts">
        ${detail.contexts.map((context) => `
          <article class="context-card">
            <div class="context-source">
              <a href="${escapeHtml(context.repositoryUrl)}" target="_blank" rel="noreferrer">${escapeHtml(context.repository)}</a>
              <span>${number.format(context.occurrences)}回</span>
            </div>
            <blockquote>${highlightSnippet(context.snippet, primary.display)}</blockquote>
            <a class="document-link" href="${escapeHtml(context.documentUrl)}#L${context.lineNumber}" target="_blank" rel="noreferrer">
              ${escapeHtml(context.path)} · L${context.lineNumber} <span aria-hidden="true">↗</span>
            </a>
          </article>
        `).join("")}
      </div>
    `;
  } catch (error) {
    drawerContent.innerHTML = `<div class="state-card error"><strong>用例を取得できませんでした</strong><span>${escapeHtml(String(error))}</span></div>`;
  }
}

function closeDrawer(): void {
  drawer.classList.remove("open");
  drawer.setAttribute("aria-hidden", "true");
  window.setTimeout(() => { drawerBackdrop.hidden = true; }, 180);
}

let searchTimer: number | undefined;
searchInput.addEventListener("input", () => {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(() => {
    state.query = searchInput.value.trim();
    void loadTerms();
  }, 180);
});

sortControls.addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>("button[data-sort]");
  if (!button?.dataset.sort) return;
  state.sort = button.dataset.sort;
  setActive(sortControls, "sort", state.sort);
  void loadTerms();
});

posControls.addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>("button[data-pos]");
  if (!button || button.dataset.pos === undefined) return;
  state.pos = button.dataset.pos;
  setActive(posControls, "pos", state.pos);
  void loadTerms();
});

ranking.addEventListener("click", (event) => {
  const row = (event.target as HTMLElement).closest<HTMLButtonElement>("button[data-key]");
  if (row?.dataset.key) void openTerm(decodeURIComponent(row.dataset.key));
});

collectForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  collectorStatus.classList.remove("error");
  collectButton.disabled = true;
  collectButton.querySelector("span")!.textContent = "開始中…";
  try {
    const maxRepos = Number(document.querySelector<HTMLInputElement>("#collect-limit")!.value);
    const since = document.querySelector<HTMLInputElement>("#collect-since")!.value;
    await fetchJson<Job>("/api/jobs/direct", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ maxRepos, since }),
    });
    collectorStatus.innerHTML = `<span class="status-pulse"></span>収集ジョブを開始しました。`;
    pollJob();
  } catch (error) {
    collectButton.disabled = false;
    collectButton.querySelector("span")!.textContent = "収集を開始";
    collectorStatus.textContent = String(error);
    collectorStatus.classList.add("error");
  }
});

function pollJob(): void {
  window.setTimeout(async () => {
    const summary = await loadSummary();
    if (summary.job.running) pollJob();
    else await loadTerms();
  }, 2500);
}

drawerClose.addEventListener("click", closeDrawer);
drawerBackdrop.addEventListener("click", closeDrawer);
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    searchInput.focus();
  }
  if (event.key === "Escape") closeDrawer();
});

void Promise.all([loadSummary(), loadTerms()]).then(([summary]) => {
  if (summary.job.running) pollJob();
});
