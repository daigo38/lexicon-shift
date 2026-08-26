import "./styles.css";

type Summary = {
  totals: {
    repositories: number;
    documents: number;
    terms: number;
    occurrences: number;
  };
  analyses: {
    phrases: {
      documents: number;
      candidates: number;
      stored: number;
      occurrences: number;
    };
    ginza: {
      documents: number;
      candidates: number;
      stored: number;
      occurrences: number;
    };
    differences: {
      oldDocuments: number;
      newDocuments: number;
      increased: number;
      decreased: number;
    };
    ginzaDifferences: {
      oldDocuments: number;
      newDocuments: number;
      increased: number;
      decreased: number;
    };
  };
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

type Job = {
  running: boolean;
  startedAt?: string;
  query?: string;
  maxRepos?: number;
  exitCode?: number;
  error?: string;
};
type Term = {
  termKey: string;
  display: string;
  pos: string;
  occurrences: number;
  documents: number;
  repositories: number;
};
type Phrase = {
  id: number;
  phraseKey: string;
  display: string;
  tokenCount: number;
  occurrences: number;
  documents: number;
  repositories: number;
};
type PhraseDifference = {
  rank: number;
  display: string;
  tokenCount: number;
  newRepositories: number;
  oldRepositories: number;
  newOccurrences: number;
  oldOccurrences: number;
  deltaOccurrences: number;
  newShare: number;
  oldShare: number;
  shareRatio: number | null;
  shareDelta: number;
  phraseId?: number;
};
type UsageContext = {
  snippet: string;
  lineNumber: number;
  title: string;
  path: string;
  documentUrl: string;
  repository: string;
  repositoryUrl: string;
  occurrences: number;
};
type TermDetail = {
  summary: Term[];
  contexts: UsageContext[];
};
type PhraseDetail = { summary: Phrase; contexts: UsageContext[] };
type RankingSnapshot = {
  resultCount: string;
  html: string;
  pagination?: { offset: number; limit: number; total: number };
};

const number = new Intl.NumberFormat("ja-JP");
const DIFFERENCE_PAGE_SIZE = 100;
type RankingMode = "terms" | "phrases" | "ginza" | "differences";
type RankingUnit = Exclude<RankingMode, "differences">;
type RankingView = "ranking" | "differences";
type RankingSort = "repositories" | "documents" | "occurrences";
type DifferenceDirection = "increased" | "decreased";
type DifferenceUnit = "phrases" | "ginza";
const state = {
  view: "differences" as RankingView,
  unit: "terms" as RankingUnit,
  sort: "occurrences" as RankingSort,
  pos: "",
  query: "",
  direction: "increased" as DifferenceDirection,
  differenceUnit: "phrases" as DifferenceUnit,
  differenceOffset: 0,
};

const metrics = document.querySelector<HTMLDListElement>("#metrics")!;
const ranking = document.querySelector<HTMLDivElement>("#ranking")!;
const resultCount =
  document.querySelector<HTMLParagraphElement>("#result-count")!;
const searchInput = document.querySelector<HTMLInputElement>("#term-search")!;
const viewControls = document.querySelector<HTMLDivElement>("#view-controls")!;
const unitControls = document.querySelector<HTMLDivElement>("#unit-controls")!;
const unitControlBlock = document.querySelector<HTMLDivElement>(
  "#unit-control-block",
)!;
const sortMenu = document.querySelector<HTMLDetailsElement>("#sort-menu")!;
const sortControls = document.querySelector<HTMLDivElement>("#sort-controls")!;
const sortLabel = document.querySelector<HTMLElement>("#sort-label")!;
const posControls = document.querySelector<HTMLDivElement>("#pos-controls")!;
const differenceControls = document.querySelector<HTMLDivElement>(
  "#difference-controls",
)!;
const differenceUnitControls = document.querySelector<HTMLDivElement>(
  "#difference-unit-controls",
)!;
const differenceUnitControlBlock = document.querySelector<HTMLDivElement>(
  "#difference-unit-control-block",
)!;
const posFilter = document.querySelector<HTMLDivElement>("#pos-filter")!;
const differenceFilter =
  document.querySelector<HTMLDivElement>("#difference-filter")!;
const scopeLabel = document.querySelector<HTMLSpanElement>("#scope-label")!;
const scopeValue = document.querySelector<HTMLElement>("#scope-value")!;
const workbench = document.querySelector<HTMLElement>(".workbench")!;
const rankingLabel = document.querySelector<HTMLSpanElement>("#ranking-label")!;
const metaLabel = document.querySelector<HTMLSpanElement>("#meta-label")!;
const thirdLabel = document.querySelector<HTMLSpanElement>("#third-label")!;
const fourthLabel = document.querySelector<HTMLSpanElement>("#fourth-label")!;
const fifthLabel = document.querySelector<HTMLSpanElement>("#fifth-label")!;
const pagination = document.querySelector<HTMLElement>("#ranking-pagination")!;
const previousPage =
  document.querySelector<HTMLButtonElement>("#previous-page")!;
const nextPage = document.querySelector<HTMLButtonElement>("#next-page")!;
const pageStatus = document.querySelector<HTMLSpanElement>("#page-status")!;
const collectForm = document.querySelector<HTMLFormElement>("#collect-form")!;
const collectButton =
  document.querySelector<HTMLButtonElement>("#collect-button")!;
const collectorStatus =
  document.querySelector<HTMLParagraphElement>("#collector-status")!;
const collectorDetails =
  document.querySelector<HTMLDetailsElement>("#collector-details")!;
const collectorSummaryStatus = document.querySelector<HTMLSpanElement>(
  "#collector-summary-status",
)!;
const drawer = document.querySelector<HTMLElement>("#term-drawer")!;
const drawerContent =
  document.querySelector<HTMLDivElement>("#drawer-content")!;
const drawerBackdrop =
  document.querySelector<HTMLDivElement>("#drawer-backdrop")!;
const drawerClose = document.querySelector<HTMLButtonElement>("#drawer-close")!;
const rankingCache = new Map<string, RankingSnapshot>();
let rankingRequest = 0;
let latestSummary: Summary | null = null;

function currentMode(): RankingMode {
  return state.view === "differences" ? "differences" : state.unit;
}

function escapeHtml(value: string): string {
  return value.replace(
    /[&<>'"]/g,
    (character) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        "'": "&#39;",
        '"': "&quot;",
      })[character] ?? character,
  );
}

function formatShareRatio(ratio: number | null): string {
  if (ratio === null) return "—";
  const digits =
    ratio >= 100
      ? 0
      : ratio >= 10
        ? 1
        : ratio >= 0.1
          ? 2
          : ratio >= 0.01
            ? 3
            : ratio >= 0.001
              ? 4
              : 5;
  return `${ratio.toFixed(digits)}倍`;
}

function setActive(
  container: HTMLElement,
  attribute: string,
  value: string,
): void {
  for (const button of container.querySelectorAll<HTMLButtonElement>(
    "button",
  )) {
    button.classList.toggle("active", button.dataset[attribute] === value);
  }
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error ?? `HTTP ${response.status}`);
  return body as T;
}

function renderMetricItems(labels: Array<[string, number]>): void {
  metrics.innerHTML = labels
    .map(
      ([label, value]) => `
    <div><dt>${label}</dt><dd>${number.format(value)}</dd></div>
  `,
    )
    .join("");
}

function renderMetrics(summary: Summary): void {
  const mode = currentMode();
  if (mode === "differences") {
    const comparison = state.differenceUnit === "ginza"
      ? summary.analyses.ginzaDifferences
      : summary.analyses.differences;
    renderMetricItems([
      ["2022–23 文書", comparison.oldDocuments],
      ["2025+ 文書", comparison.newDocuments],
      ["増えた表現", comparison.increased],
      ["減った表現", comparison.decreased],
    ]);
    return;
  }
  if (mode === "phrases" || mode === "ginza") {
    const analysis = summary.analyses[mode];
    renderMetricItems([
      ["解析文書", analysis.documents],
      ["候補表現", analysis.candidates],
      ["ランキング", analysis.stored],
      ["上位の出現", analysis.occurrences],
    ]);
    return;
  }
  renderMetricItems([
    ["リポジトリ", summary.totals.repositories],
    ["文書", summary.totals.documents],
    ["語彙", summary.totals.terms],
    ["出現", summary.totals.occurrences],
  ]);
}

function renderJob(summary: Summary): void {
  const run = summary.lastRun;
  collectorStatus.classList.remove("error");
  collectButton.disabled = summary.job.running;
  collectButton.querySelector("span")!.textContent = summary.job.running
    ? "収集中…"
    : "収集を開始";
  if (summary.job.running) {
    collectorDetails.open = true;
    collectorSummaryStatus.textContent = "収集中";
    collectorStatus.innerHTML = `<span class="status-pulse"></span>収集ジョブを実行中です。完了すると自動でランキングを更新します。`;
  } else if (summary.job.error) {
    collectorSummaryStatus.textContent = "直前の収集でエラー";
    collectorStatus.textContent = `直前のジョブに失敗しました: ${summary.job.error}`;
    collectorStatus.classList.add("error");
  } else if (run) {
    const label =
      run.status === "completed"
        ? "完了"
        : run.status === "partial"
          ? "一部完了"
          : run.status;
    collectorSummaryStatus.textContent = `直近: ${number.format(run.repositories_collected)}リポジトリ`;
    collectorStatus.textContent = `直近の収集: ${label} · ${number.format(run.repositories_collected)}リポジトリ · ${number.format(run.documents_analyzed)}文書を解析`;
    collectorStatus.classList.toggle("error", run.status === "failed");
  } else {
    collectorSummaryStatus.textContent = "必要なときだけ開く";
  }
}

async function loadSummary(): Promise<Summary> {
  const summary = await fetchJson<Summary>("/api/summary");
  latestSummary = summary;
  updateInterface();
  renderJob(summary);
  return summary;
}

function cacheRanking(key: string, snapshot: RankingSnapshot): void {
  rankingCache.delete(key);
  rankingCache.set(key, snapshot);
  if (rankingCache.size > 100) {
    const oldest = rankingCache.keys().next().value;
    if (oldest !== undefined) rankingCache.delete(oldest);
  }
}

function showRanking(snapshot: RankingSnapshot): void {
  resultCount.textContent = snapshot.resultCount;
  ranking.innerHTML = snapshot.html;
  pagination.hidden =
    snapshot.pagination === undefined ||
    snapshot.pagination.total <= snapshot.pagination.limit;
  if (snapshot.pagination) {
    const { offset, limit, total } = snapshot.pagination;
    previousPage.disabled = offset === 0;
    nextPage.disabled = offset + limit >= total;
    pageStatus.textContent = `${number.format(offset + 1)}–${number.format(Math.min(offset + limit, total))} / ${number.format(total)}`;
  }
}

function differenceSnapshot(
  rows: PhraseDifference[],
  total: number,
  offset: number,
  limit: number,
  unit: DifferenceUnit,
): RankingSnapshot {
  const unitLabel = unit === "ginza" ? "文節" : "表現";
  if (!rows.length) {
    return {
      resultCount: total
        ? `${number.format(total)}${unitLabel}中、該当ページは0件`
        : `0${unitLabel}を表示`,
      html: total
        ? `<div class="state-card"><strong>このページには表現がありません</strong><span>前のページへ戻ってください。</span></div>`
        : `<div class="state-card"><strong>${unit === "ginza" ? "GiNZA文節" : "連続表現"}の差分集計がまだありません</strong><span>新旧コーパスの比較処理を実行してください。</span></div>`,
      pagination: { offset, limit, total },
    };
  }
  const changeScores = rows.map((item) => {
    if (item.shareRatio === null || item.shareRatio === 0)
      return Number.POSITIVE_INFINITY;
    return Math.abs(Math.log2(item.shareRatio));
  });
  const finiteMax = Math.max(...changeScores.filter(Number.isFinite), 1);
  return {
    resultCount: `${number.format(offset + 1)}–${number.format(offset + rows.length)} / ${number.format(total)}${unitLabel}`,
    html: rows
      .map((item, index) => {
        const score = changeScores[index] ?? finiteMax;
        const bar =
          ((Number.isFinite(score) ? score : finiteMax) / finiteMax) * 100;
        return `
        <button class="rank-row" type="button" ${item.phraseId ? `data-key="${item.phraseId}" data-mode="${unit}"` : ""}>
          <span class="rank-term">
            <span class="rank-number">${String(item.rank).padStart(2, "0")}</span>
            <span class="term-stack"><strong>${escapeHtml(item.display)}</strong><i style="--bar:${Math.max(2, bar)}%"></i></span>
          </span>
          <span><em class="pos-tag">${item.tokenCount}${unit === "ginza" ? "形態素" : "トークン"}</em></span>
          <span class="numeric">${number.format(item.oldOccurrences)}</span>
          <span class="numeric">${number.format(item.newOccurrences)}</span>
          <span class="numeric primary-value difference-value">
            <strong>${formatShareRatio(item.shareRatio)}</strong>
            <small>${item.deltaOccurrences > 0 ? "+" : ""}${number.format(item.deltaOccurrences)}回</small>
          </span>
        </button>
      `;
      })
      .join(""),
    pagination: { offset, limit, total },
  };
}

function termsSnapshot(
  rows: Array<Term | Phrase>,
  mode: Exclude<RankingMode, "differences">,
): RankingSnapshot {
  const isPhrase = mode !== "terms";
  const isGinza = mode === "ginza";
  const unit = isPhrase ? "表現" : "語";
  if (!rows.length) {
    return {
      resultCount: `0${unit}を表示`,
      html: `<div class="state-card"><strong>該当する${isPhrase ? "表現" : "語彙"}がありません</strong><span>検索条件を変えるか、コーパスを追加してください。</span></div>`,
    };
  }
  const metric = (item: Term | Phrase): number => item[state.sort];
  const max = Math.max(...rows.map(metric), 1);
  return {
    resultCount: `${number.format(rows.length)}${unit}を表示`,
    html: rows
      .map((item, index) => {
        const key = isPhrase
          ? String((item as Phrase).id)
          : encodeURIComponent((item as Term).termKey);
        const meta = isPhrase
          ? `${(item as Phrase).tokenCount}${isGinza ? "形態素" : "トークン"}`
          : (item as Term).pos;
        return `
        <button class="rank-row" type="button" data-key="${key}" data-mode="${mode}">
          <span class="rank-term">
            <span class="rank-number">${String(index + 1).padStart(2, "0")}</span>
            <span class="term-stack"><strong>${escapeHtml(item.display)}</strong><i style="--bar:${Math.max(2, (metric(item) / max) * 100)}%"></i></span>
          </span>
          <span><em class="pos-tag">${escapeHtml(meta)}</em></span>
          <span class="numeric ${state.sort === "occurrences" ? "primary-value" : ""}">${number.format(item.occurrences)}</span>
          <span class="numeric ${state.sort === "documents" ? "primary-value" : ""}">${number.format(item.documents)}</span>
          <span class="numeric ${state.sort === "repositories" ? "primary-value" : ""}">${number.format(item.repositories)}</span>
        </button>
      `;
      })
      .join(""),
  };
}

async function loadTerms(): Promise<void> {
  const mode = currentMode();
  const isPhrase = mode === "phrases";
  const isGinza = mode === "ginza";
  const isDifference = mode === "differences";
  const differenceUnit = state.differenceUnit;
  const loadingLabel = isDifference
    ? differenceUnit === "ginza"
      ? "GiNZA文節の年代差分"
      : "連続表現の年代差分"
    : isGinza
      ? "GiNZA文節"
      : isPhrase
        ? "連続表現"
        : "語彙";
  const params = new URLSearchParams({
    pos: state.pos,
    q: state.query,
    sort: state.sort,
    limit: "100",
  });
  const differenceParams = new URLSearchParams({
    unit: differenceUnit,
    direction: state.direction,
    q: state.query,
    limit: String(DIFFERENCE_PAGE_SIZE),
    offset: String(state.differenceOffset),
  });
  const url = isDifference
    ? `/api/phrase-differences?${differenceParams}`
    : isGinza
      ? `/api/ginza-phrases?${params}`
      : isPhrase
        ? `/api/phrases?${params}`
        : `/api/terms?${params}`;
  const requestId = ++rankingRequest;
  const cached = rankingCache.get(url);
  if (cached) {
    ranking.removeAttribute("aria-busy");
    showRanking(cached);
    return;
  }

  ranking.setAttribute("aria-busy", "true");
  const loadingTimer = window.setTimeout(() => {
    if (requestId === rankingRequest) {
      ranking.innerHTML = `<div class="state-card"><span class="spinner"></span>${loadingLabel}を読み込んでいます</div>`;
    }
  }, 150);

  try {
    let snapshot: RankingSnapshot;
    if (isDifference) {
      const response = await fetchJson<{
        rows: PhraseDifference[];
        total: number;
        offset: number;
        limit: number;
      }>(url);
      snapshot = differenceSnapshot(
        response.rows,
        response.total,
        response.offset,
        response.limit,
        differenceUnit,
      );
    } else {
      const response =
        isPhrase || isGinza
          ? await fetchJson<{ rows: Phrase[] }>(url)
          : await fetchJson<{ rows: Term[] }>(url);
      const contentMode = isGinza ? "ginza" : isPhrase ? "phrases" : "terms";
      snapshot = termsSnapshot(response.rows, contentMode);
    }
    cacheRanking(url, snapshot);
    if (requestId === rankingRequest) {
      showRanking(snapshot);
    }
  } catch (error) {
    if (requestId === rankingRequest) {
      ranking.innerHTML = `<div class="state-card error"><strong>ランキングを読み込めませんでした</strong><span>${escapeHtml(String(error))}</span></div>`;
    }
  } finally {
    window.clearTimeout(loadingTimer);
    if (requestId === rankingRequest) ranking.removeAttribute("aria-busy");
  }
}

function highlightSnippet(snippet: string, display: string): string {
  const escaped = escapeHtml(snippet);
  const needle = escapeHtml(display).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return escaped.replace(
    new RegExp(needle, "gi"),
    (match) => `<mark>${match}</mark>`,
  );
}

async function openTerm(
  key: string,
  mode: "terms" | "phrases" | "ginza",
): Promise<void> {
  drawerBackdrop.hidden = false;
  drawer.setAttribute("aria-hidden", "false");
  drawer.classList.add("open");
  drawerContent.innerHTML = `<div class="drawer-loading"><span class="spinner"></span>用例を取得中</div>`;
  try {
    const phraseMode = mode === "phrases";
    const ginzaMode = mode === "ginza";
    const detail =
      phraseMode || ginzaMode
        ? await fetchJson<PhraseDetail>(
            `/api/${ginzaMode ? "ginza-phrases" : "phrases"}/${encodeURIComponent(key)}`,
          )
        : await fetchJson<TermDetail>(`/api/terms/${encodeURIComponent(key)}`);
    const primary =
      phraseMode || ginzaMode
        ? (detail as PhraseDetail).summary
        : (detail as TermDetail).summary[0]!;
    const contexts = detail.contexts;
    const meta =
      phraseMode || ginzaMode
        ? `${(primary as Phrase).tokenCount}${ginzaMode ? "形態素" : "トークン"}`
        : (primary as Term).pos;
    drawerContent.innerHTML = `
      <h2 id="drawer-title">${escapeHtml(primary.display)}</h2>
      <div class="drawer-meta">
        <span>${escapeHtml(meta)}</span>
        <span>${number.format(primary.repositories)}リポジトリ</span>
        <span>${number.format(primary.occurrences)}回</span>
      </div>
      <div class="contexts">
        ${contexts
          .map(
            (context) => `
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
        `,
          )
          .join("")}
      </div>
    `;
  } catch (error) {
    drawerContent.innerHTML = `<div class="state-card error"><strong>用例を取得できませんでした</strong><span>${escapeHtml(String(error))}</span></div>`;
  }
}

function closeDrawer(): void {
  drawer.classList.remove("open");
  drawer.setAttribute("aria-hidden", "true");
  window.setTimeout(() => {
    drawerBackdrop.hidden = true;
  }, 180);
}

const sortLabels: Record<RankingSort, string> = {
  repositories: "リポジトリ普及度",
  documents: "文書数",
  occurrences: "出現回数",
};

function updateInterface(): void {
  const mode = currentMode();
  const isPhrase = mode === "phrases";
  const isGinza = mode === "ginza";
  const isDifference = mode === "differences";

  setActive(viewControls, "view", state.view);
  setActive(unitControls, "unit", state.unit);
  setActive(sortControls, "sort", state.sort);
  setActive(differenceControls, "direction", state.direction);
  setActive(differenceUnitControls, "differenceUnit", state.differenceUnit);

  unitControlBlock.hidden = isDifference;
  differenceUnitControlBlock.hidden = !isDifference;
  sortMenu.hidden = isDifference;
  if (isDifference) sortMenu.open = false;
  posFilter.hidden = mode !== "terms";
  differenceFilter.hidden = !isDifference;
  // Drives the mobile column layout: the comparison view has to keep both
  // occurrence columns, which the ranking views can afford to drop.
  workbench.classList.toggle("is-differences", isDifference);

  sortLabel.textContent = sortLabels[state.sort];
  scopeLabel.textContent = isDifference ? "比較期間" : "対象期間";
  scopeValue.textContent = isDifference ? "2022–2023 → 2025+" : "2025年以降";

  rankingLabel.textContent = isDifference
    ? state.direction === "increased"
      ? `順位・増えた${state.differenceUnit === "ginza" ? "文節" : "連続表現"}`
      : `順位・減った${state.differenceUnit === "ginza" ? "文節" : "連続表現"}`
    : isGinza
      ? "順位・文節"
      : isPhrase
        ? "順位・連続表現"
        : "順位・単語";
  metaLabel.textContent = isGinza || (isDifference && state.differenceUnit === "ginza")
    ? "構成"
    : isPhrase || isDifference
      ? "長さ"
      : "品詞";
  thirdLabel.textContent = isDifference ? "2022–23 出現" : "出現";
  fourthLabel.textContent = isDifference ? "2025+ 出現" : "文書";
  fifthLabel.textContent = isDifference ? "構成比倍率・出現差" : "リポジトリ";
  // Narrow screens keep only the column being sorted by, so the header has to
  // know which one that is — the rows already carry .primary-value.
  thirdLabel.classList.toggle("is-sorted", state.sort === "occurrences");
  fourthLabel.classList.toggle("is-sorted", state.sort === "documents");
  fifthLabel.classList.toggle("is-sorted", state.sort === "repositories");

  searchInput.placeholder = isDifference
    ? `${state.differenceUnit === "ginza" ? "GiNZA文節" : "連続表現"}の年代差分を検索`
    : isGinza
      ? "文節を検索"
      : isPhrase
        ? "連続表現を検索"
        : "単語を検索";
  searchInput.setAttribute("aria-label", searchInput.placeholder);

  if (latestSummary) renderMetrics(latestSummary);
}

let searchTimer: number | undefined;
searchInput.addEventListener("input", () => {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(() => {
    state.query = searchInput.value.trim();
    void loadTerms();
  }, 180);
});

posControls.addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>(
    "button[data-pos]",
  );
  if (!button || button.dataset.pos === undefined) return;
  state.pos = button.dataset.pos;
  setActive(posControls, "pos", state.pos);
  void loadTerms();
});

differenceControls.addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>(
    "button[data-direction]",
  );
  if (
    button?.dataset.direction !== "increased" &&
    button?.dataset.direction !== "decreased"
  )
    return;
  state.direction = button.dataset.direction;
  state.differenceOffset = 0;
  updateInterface();
  void loadTerms();
});

differenceUnitControls.addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>(
    "button[data-difference-unit]",
  );
  if (
    button?.dataset.differenceUnit !== "phrases" &&
    button?.dataset.differenceUnit !== "ginza"
  )
    return;
  state.differenceUnit = button.dataset.differenceUnit;
  state.differenceOffset = 0;
  updateInterface();
  void loadTerms();
});

viewControls.addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>(
    "button[data-view]",
  );
  if (
    button?.dataset.view !== "ranking" &&
    button?.dataset.view !== "differences"
  )
    return;
  state.view = button.dataset.view;
  state.differenceOffset = 0;
  updateInterface();
  void loadTerms();
});

unitControls.addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>(
    "button[data-unit]",
  );
  if (
    !button ||
    !["terms", "phrases", "ginza"].includes(button.dataset.unit ?? "")
  )
    return;
  state.unit = button.dataset.unit as RankingUnit;
  state.view = "ranking";
  state.differenceOffset = 0;
  updateInterface();
  void loadTerms();
});

sortControls.addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLButtonElement>(
    "button[data-sort]",
  );
  if (
    !button ||
    !["repositories", "documents", "occurrences"].includes(
      button.dataset.sort ?? "",
    )
  )
    return;
  state.sort = button.dataset.sort as RankingSort;
  sortMenu.open = false;
  updateInterface();
  void loadTerms();
});

previousPage.addEventListener("click", () => {
  state.differenceOffset = Math.max(
    0,
    state.differenceOffset - DIFFERENCE_PAGE_SIZE,
  );
  void loadTerms();
});

nextPage.addEventListener("click", () => {
  state.differenceOffset += DIFFERENCE_PAGE_SIZE;
  void loadTerms();
});

ranking.addEventListener("click", (event) => {
  const row = (event.target as HTMLElement).closest<HTMLButtonElement>(
    "button[data-key]",
  );
  if (
    row?.dataset.key &&
    (row.dataset.mode === "terms" ||
      row.dataset.mode === "phrases" ||
      row.dataset.mode === "ginza")
  ) {
    void openTerm(decodeURIComponent(row.dataset.key), row.dataset.mode);
  }
});

collectForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  collectorStatus.classList.remove("error");
  collectButton.disabled = true;
  collectButton.querySelector("span")!.textContent = "開始中…";
  try {
    const maxRepos = Number(
      document.querySelector<HTMLInputElement>("#collect-limit")!.value,
    );
    const since =
      document.querySelector<HTMLInputElement>("#collect-since")!.value;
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
    else {
      rankingCache.clear();
      await loadTerms();
    }
  }, 2500);
}

drawerClose.addEventListener("click", closeDrawer);
drawerBackdrop.addEventListener("click", closeDrawer);
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    searchInput.focus();
  }
  if (event.key === "Escape") {
    sortMenu.open = false;
    closeDrawer();
  }
});

updateInterface();
void Promise.all([loadSummary(), loadTerms()]).then(([summary]) => {
  if (summary.job.running) pollJob();
});
