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

const PAGE_BATCH_SIZE = 60;

const state = {
  books: [],
  filtered: [],
  renderedCount: 0,
  lastGroup: "",
  publishers: [],
  periods: ["전체"],
  period: "전체",
  publisher: "전체",
  query: "",
  view: "grid",
};

const elHeader = document.getElementById("site-header");
const elMainScroll = document.getElementById("main-scroll");
const elSearch = document.getElementById("archive-search");
const elPeriodFilters = document.getElementById("period-filters");
const elPublisherFilters = document.getElementById("publisher-filters");
const elResultMeta = document.getElementById("result-meta");
const elResultCount = document.getElementById("result-count");
const elResetFilters = document.getElementById("reset-filters");
const elGrid = document.getElementById("book-grid");
const elList = document.getElementById("book-list");
const elSentinel = document.getElementById("scroll-sentinel");
const elEmpty = document.getElementById("empty-state");
const elError = document.getElementById("error-state");
const elThemeToggle = document.getElementById("theme-toggle");
const elScrollTop = document.getElementById("scroll-top");
const viewButtons = Array.from(document.querySelectorAll(".view-btn"));
const colorSchemeMeta = document.querySelector('meta[name="color-scheme"]');

const CHOSUNG = [
  "ㄱ", "ㄲ", "ㄴ", "ㄷ", "ㄸ", "ㄹ", "ㅁ", "ㅂ", "ㅃ", "ㅅ",
  "ㅆ", "ㅇ", "ㅈ", "ㅉ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ",
];
const CHOSUNG_ONLY_RE = /^[ㄱ-ㅎ\s]+$/;

function toChosung(str) {
  let out = "";
  for (let i = 0; i < str.length; i += 1) {
    const code = str.charCodeAt(i);
    if (code >= 0xac00 && code <= 0xd7a3) {
      out += CHOSUNG[Math.floor((code - 0xac00) / 588)];
    } else {
      out += str[i];
    }
  }
  return out;
}

function isChosungQuery(q) {
  return q.length > 0 && CHOSUNG_ONLY_RE.test(q);
}

function getBookMonthGroup(book) {
  return book.published || (book.year ? String(book.year) : "");
}

function readStateFromUrl() {
  const params = new URLSearchParams(window.location.search);
  const year = params.get("year");
  if (year && state.periods.includes(year)) {
    state.period = year;
  }
  const pub = params.get("pub");
  if (pub && state.publishers.includes(pub)) {
    state.publisher = pub;
  }
  const q = params.get("q");
  if (q) {
    state.query = q;
    elSearch.value = q;
  }
  const view = params.get("view");
  if (view === "grid" || view === "list") {
    state.view = view;
  }
}

function syncUrlFromState() {
  const params = new URLSearchParams();
  if (state.period !== "전체") params.set("year", state.period);
  if (state.publisher !== "전체") params.set("pub", state.publisher);
  const trimmedQ = state.query.trim();
  if (trimmedQ) params.set("q", trimmedQ);
  if (state.view !== "grid") params.set("view", state.view);
  const qs = params.toString();
  const nextUrl = qs ? `${window.location.pathname}?${qs}` : window.location.pathname;
  if (`${window.location.pathname}${window.location.search}` !== nextUrl) {
    history.replaceState(null, "", nextUrl);
  }
}

function formatNumber(n) {
  return Number(n || 0).toLocaleString("ko-KR");
}

function getPubColor(publisher) {
  return PUB_COLORS[publisher] || "var(--ink-primary)";
}

function matchesPeriodAndQuery(book, period, queryLower, queryIsCho, queryNoSpace) {
  if (period !== "전체" && String(book.year || "") !== period) {
    return false;
  }

  if (queryLower) {
    if (queryIsCho) {
      return book._titleChoNoSpace.includes(queryNoSpace) || book._pubChoNoSpace.includes(queryNoSpace);
    }
    return book._titleLower.includes(queryLower) || book._pubLower.includes(queryLower);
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

function getBookstoreLinks(book) {
  const query = `${book.title || ""} ${book.publisher || ""}`.trim();
  const encoded = encodeURIComponent(query);
  const isAladinUrl = typeof book.url === "string" && book.url.includes("aladin.co.kr/");
  return [
    {
      label: "교보",
      name: "교보문고",
      url: book.kyobo_id
        ? `https://product.kyobobook.co.kr/detail/${book.kyobo_id}`
        : `https://search.kyobobook.co.kr/search?keyword=${encoded}`,
    },
    {
      label: "예스24",
      name: "예스24",
      url: book.yes24_id
        ? `https://www.yes24.com/Product/Goods/${book.yes24_id}`
        : `https://www.yes24.com/Product/Search?domain=BOOK&query=${encoded}`,
    },
    {
      label: "알라딘",
      name: "알라딘",
      url: book.aladin_id
        ? `https://www.aladin.co.kr/shop/wproduct.aspx?ItemId=${book.aladin_id}`
        : isAladinUrl
          ? book.url
          : `https://www.aladin.co.kr/search/wsearchresult.aspx?SearchTarget=Book&SearchWord=${encoded}`,
    },
  ];
}

function createStoreLinks(book, className) {
  const nav = document.createElement("div");
  nav.className = className;
  nav.setAttribute("aria-label", "서점 바로가기");

  const stores = getBookstoreLinks(book);
  stores.forEach((store, idx) => {
    if (idx > 0) {
      const sep = document.createElement("span");
      sep.className = "store-sep";
      sep.setAttribute("aria-hidden", "true");
      sep.textContent = "·";
      nav.appendChild(sep);
    }
    const a = document.createElement("a");
    a.className = "store-link";
    a.href = store.url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.setAttribute("aria-label", `${book.title} ${store.name}에서 보기`);
    a.textContent = store.label;
    nav.appendChild(a);
  });

  return nav;
}

function createBookCard(book, index) {
  const card = document.createElement("article");
  card.className = "book-card";

  const mainLink = document.createElement("a");
  mainLink.className = "book-card-main";
  mainLink.href = book.url;
  mainLink.target = "_blank";
  mainLink.rel = "noopener noreferrer";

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
    const fitCover = () => {
      if (!img.naturalWidth || !img.naturalHeight) return;
      const ratio = img.naturalWidth / img.naturalHeight;
      img.classList.toggle("is-portrait", ratio < 0.727);
      img.classList.toggle("is-wide", ratio >= 0.727);
    };
    img.addEventListener("load", fitCover, { once: true });
    img.addEventListener("error", () => {
      img.replaceWith(createFallbackCover(book));
    }, { once: true });
    if (img.complete && img.naturalWidth) {
      fitCover();
    }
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
  mainLink.append(frame, meta);
  card.append(mainLink, createStoreLinks(book, "store-links"));
  return card;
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

  side.append(pub, date);
  link.append(main, side);
  li.append(link, createStoreLinks(book, "row-stores"));
  return li;
}

function renderPeriodTabs() {
  const frag = document.createDocumentFragment();
  for (const period of state.periods) {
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
        render();
      scrollToTopInstant();
    });
    frag.appendChild(btn);
  }
  elPeriodFilters.replaceChildren(frag);
}

function renderPublisherBar() {
  const frag = document.createDocumentFragment();

  const allBtn = document.createElement("button");
  allBtn.type = "button";
  allBtn.className = "pub-pill";
  allBtn.setAttribute("role", "radio");
  allBtn.dataset.publisher = "전체";
  allBtn.setAttribute("aria-checked", state.publisher === "전체" ? "true" : "false");
  allBtn.textContent = "전체 출판사";
  allBtn.addEventListener("click", () => {
    if (state.publisher === "전체") return;
    state.publisher = "전체";
    render();
    scrollToTopInstant();
  });
  frag.appendChild(allBtn);

  for (const pub of state.publishers) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pub-pill";
    btn.setAttribute("role", "radio");
    btn.dataset.publisher = pub;
    btn.setAttribute("aria-checked", state.publisher === pub ? "true" : "false");

    const dot = document.createElement("span");
    dot.className = "pub-dot";
    dot.style.setProperty("--dot-color", getPubColor(pub));
    dot.setAttribute("aria-hidden", "true");

    const name = document.createElement("span");
    name.textContent = pub;

    btn.append(dot, name);
    btn.addEventListener("click", () => {
      if (state.publisher === pub) return;
      state.publisher = pub;
        render();
      scrollToTopInstant();
    });
    frag.appendChild(btn);
  }
  elPublisherFilters.replaceChildren(frag);
}

function syncFilterButtons() {
  for (const btn of elPeriodFilters.querySelectorAll(".period-tab")) {
    btn.setAttribute("aria-checked", btn.dataset.period === state.period ? "true" : "false");
  }
  for (const btn of elPublisherFilters.querySelectorAll(".pub-pill")) {
    btn.setAttribute("aria-checked", btn.dataset.publisher === state.publisher ? "true" : "false");
  }
}

function appendNextBatch() {
  const start = state.renderedCount;
  if (start >= state.filtered.length) {
    elSentinel.hidden = true;
    return;
  }

  const end = Math.min(start + PAGE_BATCH_SIZE, state.filtered.length);
  const batch = state.filtered.slice(start, end);
  const frag = document.createDocumentFragment();
  let prevGroup = state.lastGroup;

  if (state.view === "grid") {
    batch.forEach((book, i) => {
      const group = getBookMonthGroup(book);
      if (group && group !== prevGroup) {
        const divider = document.createElement("div");
        divider.className = "month-divider";
        divider.textContent = group;
        frag.appendChild(divider);
        prevGroup = group;
      }
      frag.appendChild(createBookCard(book, start + i));
    });
    elGrid.appendChild(frag);
  } else {
    batch.forEach((book) => {
      const group = getBookMonthGroup(book);
      if (group && group !== prevGroup) {
        const divider = document.createElement("li");
        divider.className = "list-month-divider";
        divider.setAttribute("aria-hidden", "true");
        divider.textContent = group;
        frag.appendChild(divider);
        prevGroup = group;
      }
      frag.appendChild(createBookRow(book));
    });
    elList.appendChild(frag);
  }

  state.renderedCount = end;
  state.lastGroup = prevGroup;
  elSentinel.hidden = end >= state.filtered.length;
}

function render() {
  const queryLower = state.query.trim().toLowerCase();
  const queryIsCho = isChosungQuery(queryLower);
  const queryNoSpace = queryIsCho ? queryLower.replace(/\s+/g, "") : "";

  const periodMatched = state.books.filter((b) =>
    matchesPeriodAndQuery(b, state.period, queryLower, queryIsCho, queryNoSpace)
  );

  syncFilterButtons();
  syncUrlFromState();

  const filtered =
    state.publisher === "전체"
      ? periodMatched
      : periodMatched.filter((b) => b.publisher === state.publisher);

  const hasActiveFilter =
    state.period !== "전체" || state.publisher !== "전체" || queryLower.length > 0;

  elResultMeta.hidden = !hasActiveFilter;
  elResultCount.textContent = `${formatNumber(filtered.length)}권`;

  state.filtered = filtered;
  state.renderedCount = 0;
  state.lastGroup = "";

  elEmpty.hidden = filtered.length > 0;
  elGrid.hidden = state.view !== "grid" || filtered.length === 0;
  elList.hidden = state.view !== "list" || filtered.length === 0;

  elGrid.replaceChildren();
  elList.replaceChildren();
  appendNextBatch();

  for (const btn of viewButtons) {
    btn.setAttribute("aria-pressed", btn.dataset.view === state.view ? "true" : "false");
  }
}

const scrollObserver = new IntersectionObserver(
  (entries) => {
    if (!entries.some((e) => e.isIntersecting)) return;
    if (state.renderedCount >= state.filtered.length) return;
    appendNextBatch();
    if (!elSentinel.hidden) {
      scrollObserver.unobserve(elSentinel);
      scrollObserver.observe(elSentinel);
    }
  },
  { rootMargin: "500px 0px" }
);
scrollObserver.observe(elSentinel);

/* Two-state color-scheme toggle (light mode default) */
function getRenderedScheme() {
  return colorSchemeMeta.content === "dark" ? "dark" : "light";
}

function applyScheme(scheme) {
  const next = scheme === "dark" ? "dark" : "light";
  colorSchemeMeta.content = next;
  try {
    if (next === "dark") {
      localStorage.setItem("color-scheme", "dark");
    } else {
      localStorage.removeItem("color-scheme");
    }
  } catch (_) {}
}

elThemeToggle.addEventListener("click", () => {
  applyScheme(getRenderedScheme() === "dark" ? "light" : "dark");
});

window.addEventListener("storage", (e) => {
  if (e.key === "color-scheme") {
    colorSchemeMeta.content = e.newValue === "dark" ? "dark" : "light";
  }
});

/* Scrolled header separation & scroll-to-top button */
function getScrollY() {
  return Math.max(elMainScroll.scrollTop, window.scrollY);
}

function scrollToTopInstant() {
  if (elMainScroll.scrollTop > 0) {
    elMainScroll.scrollTop = 0;
  }
  if (window.scrollY > 0) {
    window.scrollTo(0, 0);
  }
}

function handleScroll() {
  const y = getScrollY();
  elHeader.classList.toggle("is-scrolled", y > 4);
  elScrollTop.classList.toggle("is-visible", y > 500);
}

window.addEventListener("scroll", handleScroll, { passive: true });
elMainScroll.addEventListener("scroll", handleScroll, { passive: true });

elScrollTop.addEventListener("click", () => {
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const behavior = reduceMotion ? "auto" : "smooth";
  if (elMainScroll.scrollTop > 0) {
    elMainScroll.scrollTo({ top: 0, behavior });
  }
  if (window.scrollY > 0) {
    window.scrollTo({ top: 0, behavior });
  }
});

/* Search, view switcher, load more, reset */
let searchTimer = 0;

elSearch.addEventListener("input", (e) => {
  const nextQuery = e.target.value;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.query = nextQuery;
    render();
  }, 120);
});

document.addEventListener("keydown", (e) => {
  if (e.key === "/" && document.activeElement !== elSearch && !e.ctrlKey && !e.metaKey) {
    e.preventDefault();
    elSearch.focus();
  } else if (e.key === "Escape" && document.activeElement === elSearch && elSearch.value) {
    clearTimeout(searchTimer);
    elSearch.value = "";
    state.query = "";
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

elResetFilters.addEventListener("click", () => {
  clearTimeout(searchTimer);
  state.period = "전체";
  state.publisher = "전체";
  state.query = "";
  elSearch.value = "";
  render();
});

async function init() {
  try {
    const resp = await fetch("./data/books.json", { cache: "no-cache" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    const rawBooks = Array.isArray(data.books) ? data.books : [];
    state.books = rawBooks.map((b) => {
      const titleLower = (b.title || "").toLowerCase();
      const pubLower = (b.publisher || "").toLowerCase();
      return {
        ...b,
        _titleLower: titleLower,
        _pubLower: pubLower,
        _titleChoNoSpace: toChosung(titleLower).replace(/\s+/g, ""),
        _pubChoNoSpace: toChosung(pubLower).replace(/\s+/g, ""),
      };
    });
    const years = Array.from(
      new Set(
        state.books
          .map((b) => b.year)
          .filter((y) => typeof y === "number" && y >= 2022)
      )
    )
      .sort((a, b) => b - a)
      .map(String);
    state.periods = ["전체", ...years];
    state.publishers = Array.isArray(data.publishers)
      ? [...data.publishers].sort((a, b) => a.localeCompare(b, "ko"))
      : [];
    readStateFromUrl();
    elError.hidden = true;
    renderPeriodTabs();
    renderPublisherBar();
    render();
  } catch (err) {
    console.error("Failed to load archive data:", err);
    elError.hidden = false;
  }
}

init();
