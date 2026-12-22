const PUB_COLORS = {
  "제이펍": "var(--pub-jpub)",
  "인사이트": "var(--pub-insight)",
  "한빛미디어": "var(--pub-hanbit)",
  "한빛아카데미": "var(--pub-academy)",
  "길벗": "var(--pub-gilbut)",
  "위키북스": "var(--pub-wikibooks)",
  "프리렉": "var(--pub-freelec)",
  "에이콘출판": "var(--pub-acorn)",
  "이지스퍼블리싱": "var(--pub-easys)",
  "책만": "var(--pub-chaekman)",
};

const PERIOD_OPTIONS = ["전체", "최근 30일", "2026", "2025", "2024", "2023", "2022"];
const PAGE_BATCH_SIZE = 60;
const MS_PER_DAY = 86_400_000;

const state = {
  books: [],
  publishers: [],
  updatedAt: "",
  period: "전체",
  publisher: "전체",
  query: "",
  view: "grid",
  visibleLimit: PAGE_BATCH_SIZE,
};

const elHeader = document.getElementById("site-header");
const elSummary = document.getElementById("archive-summary");
const elSearch = document.getElementById("archive-search");
const elPeriodFilters = document.getElementById("period-filters");
const elPublisherFilters = document.getElementById("publisher-filters");
const elResultMeta = document.getElementById("result-meta");
const elResultCount = document.getElementById("result-count");
const elResetFilters = document.getElementById("reset-filters");
const elGrid = document.getElementById("book-grid");
const elList = document.getElementById("book-list");
const elLoadMoreWrap = document.getElementById("load-more-wrap");
const elLoadMoreBtn = document.getElementById("load-more-btn");
const elEmpty = document.getElementById("empty-state");
const elError = document.getElementById("error-state");
const elFooterUpdated = document.getElementById("footer-updated");
const elThemeToggle = document.getElementById("theme-toggle");
const viewButtons = Array.from(document.querySelectorAll(".view-btn"));
const colorSchemeMeta = document.querySelector('meta[name="color-scheme"]');

function formatNumber(n) {
  return Number(n || 0).toLocaleString("ko-KR");
}

function getPubColor(publisher) {
  return PUB_COLORS[publisher] || "var(--ink-primary)";
}

function isWithinRecent30Days(book, cutoffIso) {
  const dateStr = book.sort_date || book.discovered_at || "";
  if (!dateStr) return false;
  return dateStr >= cutoffIso;
}

function getRecentCutoffIso() {
  const now = new Date();
  const cutoff = new Date(now.getTime() - 30 * MS_PER_DAY);
  const y = cutoff.getFullYear();
  const m = String(cutoff.getMonth() + 1).padStart(2, "0");
  const d = String(cutoff.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function matchesPeriodAndQuery(book, period, queryLower, cutoffIso) {
  if (period === "최근 30일") {
    if (!isWithinRecent30Days(book, cutoffIso)) return false;
  } else if (period !== "전체") {
    if (String(book.year || "") !== period) return false;
  }

  if (queryLower) {
    const titleHit = (book.title || "").toLowerCase().includes(queryLower);
    const pubHit = (book.publisher || "").toLowerCase().includes(queryLower);
    if (!titleHit && !pubHit) return false;
  }
  return true;
}

function createFallbackCover(book) {
  const fallback = document.createElement("div");
  fallback.className = "cover-fallback";
  fallback.style.setProperty("--dot-color", getPubColor(book.publisher));

  const pub = document.createElement("span");
  pub.className = "cover-fallback-pub";
  pub.textContent = book.publisher;

  const title = document.createElement("span");
  title.className = "cover-fallback-title";
  title.textContent = book.title;

  const date = document.createElement("span");
  date.className = "cover-fallback-date";
  date.textContent = book.published || "";

  fallback.append(pub, title, date);
  return fallback;
}

function createBookCard(book, index) {
  const link = document.createElement("a");
  link.className = "book-card";
  link.href = book.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";

  const frame = document.createElement("div");
  frame.className = "cover-frame";

  if (book.cover_url) {
    const img = document.createElement("img");
    img.className = "cover-img";
    img.src = book.cover_url;
    img.alt = `${book.title} 표지`;
    img.decoding = "async";
    img.referrerPolicy = "no-referrer";
    // First 5 above-the-fold covers load eagerly; off-screen covers lazy-load
    if (index >= 5) {
      img.loading = "lazy";
    }
    img.addEventListener("error", () => {
      img.replaceWith(createFallbackCover(book));
    }, { once: true });
    frame.appendChild(img);
  } else {
    frame.appendChild(createFallbackCover(book));
  }

  const meta = document.createElement("div");
  meta.className = "card-meta";

  const titleEl = document.createElement("h2");
  titleEl.className = "card-title";
  titleEl.textContent = book.title;

  const sub = document.createElement("div");
  sub.className = "card-sub";

  const pubWrap = document.createElement("span");
  pubWrap.className = "card-pub";

  const dot = document.createElement("span");
  dot.className = "pub-dot";
  dot.style.setProperty("--dot-color", getPubColor(book.publisher));
  dot.setAttribute("aria-hidden", "true");

  const pubName = document.createElement("span");
  pubName.textContent = book.publisher;

  pubWrap.append(dot, pubName);
  sub.appendChild(pubWrap);

  if (book.published) {
    const dateEl = document.createElement("span");
    dateEl.className = "card-date";
    dateEl.textContent = book.published;
    sub.appendChild(dateEl);
  }

  meta.append(titleEl, sub);
  link.append(frame, meta);
  return link;
}

function createExternalArrowSvg() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.5");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("row-arrow");

  const p1 = document.createElementNS(ns, "path");
  p1.setAttribute("d", "M6 3h7v7");
  const p2 = document.createElementNS(ns, "path");
  p2.setAttribute("d", "M13 3L3.5 12.5");
  svg.append(p1, p2);
  return svg;
}

function createBookRow(book) {
  const li = document.createElement("li");
  li.className = "book-row";

  const link = document.createElement("a");
  link.className = "book-row-link";
  link.href = book.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";

  const main = document.createElement("div");
  main.className = "row-main";

  const dot = document.createElement("span");
  dot.className = "pub-dot";
  dot.style.setProperty("--dot-color", getPubColor(book.publisher));
  dot.setAttribute("aria-hidden", "true");

  const title = document.createElement("span");
  title.className = "row-title";
  title.textContent = book.title;
  main.append(dot, title);

  const side = document.createElement("div");
  side.className = "row-side";

  const pub = document.createElement("span");
  pub.className = "row-pub";
  pub.textContent = book.publisher;

  const date = document.createElement("span");
  date.className = "row-date";
  date.textContent = book.published || "";

  side.append(pub, date, createExternalArrowSvg());
  link.append(main, side);
  li.appendChild(link);
  return li;
}

function renderPeriodTabs() {
  const frag = document.createDocumentFragment();
  for (const period of PERIOD_OPTIONS) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "period-tab";
    btn.setAttribute("role", "radio");
    btn.setAttribute("aria-checked", state.period === period ? "true" : "false");
    btn.dataset.period = period;
    btn.textContent = period;
    btn.addEventListener("click", () => {
      if (state.period === period) return;
      state.period = period;
      state.visibleLimit = PAGE_BATCH_SIZE;
      render();
    });
    frag.appendChild(btn);
  }
  elPeriodFilters.replaceChildren(frag);
}

function renderPublisherBar(countsByPub, baseTotal) {
  const frag = document.createDocumentFragment();

  const allBtn = document.createElement("button");
  allBtn.type = "button";
  allBtn.className = "pub-pill";
  allBtn.setAttribute("role", "radio");
  allBtn.setAttribute("aria-checked", state.publisher === "전체" ? "true" : "false");
  const allLabel = document.createElement("span");
  allLabel.textContent = "전체 출판사";
  const allCount = document.createElement("span");
  allCount.className = "pub-count";
  allCount.textContent = formatNumber(baseTotal);
  allBtn.append(allLabel, allCount);
  allBtn.addEventListener("click", () => {
    if (state.publisher === "전체") return;
    state.publisher = "전체";
    state.visibleLimit = PAGE_BATCH_SIZE;
    render();
  });
  frag.appendChild(allBtn);

  for (const pub of state.publishers) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pub-pill";
    btn.setAttribute("role", "radio");
    btn.setAttribute("aria-checked", state.publisher === pub ? "true" : "false");

    const dot = document.createElement("span");
    dot.className = "pub-dot";
    dot.style.setProperty("--dot-color", getPubColor(pub));
    dot.setAttribute("aria-hidden", "true");

    const name = document.createElement("span");
    name.textContent = pub;

    const count = document.createElement("span");
    count.className = "pub-count";
    count.textContent = formatNumber(countsByPub.get(pub) || 0);

    btn.append(dot, name, count);
    btn.addEventListener("click", () => {
      if (state.publisher === pub) return;
      state.publisher = pub;
      state.visibleLimit = PAGE_BATCH_SIZE;
      render();
    });
    frag.appendChild(btn);
  }
  elPublisherFilters.replaceChildren(frag);
}

function updateSummary() {
  const years = state.books.map((b) => b.year).filter((y) => typeof y === "number");
  const minYear = years.length ? Math.min(...years) : 2022;
  const maxYear = years.length ? Math.max(...years) : 2026;
  const rangeLabel = minYear === maxYear ? `${minYear}` : `${minYear}–${maxYear}`;
  elSummary.textContent = `${rangeLabel} · ${state.publishers.length}개 출판사 · ${formatNumber(state.books.length)}권`;

  if (state.updatedAt) {
    const datePart = state.updatedAt.slice(0, 10).replace(/-/g, ".");
    elFooterUpdated.textContent = `마지막 갱신 ${datePart}`;
  }
}

function render() {
  const cutoffIso = getRecentCutoffIso();
  const queryLower = state.query.trim().toLowerCase();

  // Compute counts across period + search so publisher chips stay informative
  const periodMatched = state.books.filter((b) =>
    matchesPeriodAndQuery(b, state.period, queryLower, cutoffIso)
  );
  const countsByPub = new Map();
  for (const b of periodMatched) {
    countsByPub.set(b.publisher, (countsByPub.get(b.publisher) || 0) + 1);
  }

  renderPeriodTabs();
  renderPublisherBar(countsByPub, periodMatched.length);

  const filtered =
    state.publisher === "전체"
      ? periodMatched
      : periodMatched.filter((b) => b.publisher === state.publisher);

  const hasActiveFilter =
    state.period !== "전체" || state.publisher !== "전체" || queryLower.length > 0;

  elResultMeta.hidden = state.books.length === 0;
  elResultCount.textContent = hasActiveFilter
    ? `필터 결과 ${formatNumber(filtered.length)}권 / 전체 ${formatNumber(state.books.length)}권`
    : `전체 ${formatNumber(filtered.length)}권 (최신순)`;
  elResetFilters.hidden = !hasActiveFilter;

  const visible = filtered.slice(0, state.visibleLimit);
  const remaining = filtered.length - visible.length;

  elEmpty.hidden = filtered.length > 0;
  elGrid.hidden = state.view !== "grid" || filtered.length === 0;
  elList.hidden = state.view !== "list" || filtered.length === 0;

  if (state.view === "grid") {
    const frag = document.createDocumentFragment();
    visible.forEach((book, idx) => frag.appendChild(createBookCard(book, idx)));
    elGrid.replaceChildren(frag);
  } else {
    const frag = document.createDocumentFragment();
    visible.forEach((book) => frag.appendChild(createBookRow(book)));
    elList.replaceChildren(frag);
  }

  elLoadMoreWrap.hidden = remaining <= 0;
  if (remaining > 0) {
    const nextBatch = Math.min(remaining, PAGE_BATCH_SIZE);
    elLoadMoreBtn.textContent = `더 보기 (${formatNumber(nextBatch)}권 / 남은 ${formatNumber(remaining)}권)`;
  }

  for (const btn of viewButtons) {
    btn.setAttribute("aria-pressed", btn.dataset.view === state.view ? "true" : "false");
  }
}

/* Two-state color-scheme toggle per modern-web-guidance (dark-mode-toggle) */
function getSystemScheme() {
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function getRenderedScheme() {
  const content = colorSchemeMeta.content;
  if (content === "light" || content === "dark") return content;
  return getSystemScheme();
}

function applySchemeOverride(override) {
  colorSchemeMeta.content = override || "light dark";
  try {
    if (override) {
      localStorage.setItem("color-scheme", override);
    } else {
      localStorage.removeItem("color-scheme");
    }
  } catch (_) {}
}

elThemeToggle.addEventListener("click", () => {
  const target = getRenderedScheme() === "dark" ? "light" : "dark";
  const nextOverride = target === getSystemScheme() ? null : target;
  applySchemeOverride(nextOverride);
});

window.addEventListener("storage", (e) => {
  if (e.key === "color-scheme") {
    const val = e.newValue;
    colorSchemeMeta.content = val === "light" || val === "dark" ? val : "light dark";
  }
});

/* Scrolled header separation */
window.addEventListener(
  "scroll",
  () => {
    elHeader.classList.toggle("is-scrolled", window.scrollY > 4);
  },
  { passive: true }
);

/* Search, view switcher, load more, reset */
elSearch.addEventListener("input", (e) => {
  state.query = e.target.value;
  state.visibleLimit = PAGE_BATCH_SIZE;
  render();
});

document.addEventListener("keydown", (e) => {
  if (e.key === "/" && document.activeElement !== elSearch && !e.ctrlKey && !e.metaKey) {
    e.preventDefault();
    elSearch.focus();
  } else if (e.key === "Escape" && document.activeElement === elSearch && elSearch.value) {
    elSearch.value = "";
    state.query = "";
    state.visibleLimit = PAGE_BATCH_SIZE;
    render();
  }
});

for (const btn of viewButtons) {
  btn.addEventListener("click", () => {
    if (state.view === btn.dataset.view) return;
    state.view = btn.dataset.view;
    render();
  });
}

elLoadMoreBtn.addEventListener("click", () => {
  state.visibleLimit += PAGE_BATCH_SIZE;
  render();
});

elResetFilters.addEventListener("click", () => {
  state.period = "전체";
  state.publisher = "전체";
  state.query = "";
  state.visibleLimit = PAGE_BATCH_SIZE;
  elSearch.value = "";
  render();
});

async function init() {
  try {
    const resp = await fetch("./data/books.json", { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    state.books = Array.isArray(data.books) ? data.books : [];
    state.publishers = Array.isArray(data.publishers) ? data.publishers : [];
    state.updatedAt = typeof data.updated_at === "string" ? data.updated_at : "";
    elError.hidden = true;
    updateSummary();
    render();
  } catch (err) {
    console.error("Failed to load archive data:", err);
    elSummary.textContent = "데이터 로딩 실패";
    elError.hidden = false;
  }
}

init();
