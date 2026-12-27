/**
 * IT Book Archive 프론트엔드 로직 (정적 GitHub Pages 단일 스크립트)
 *
 * - 데이터: `./data/books.json` 초기 로드 + 모달 오픈 시 `./data/details/{year}.json` 지연 로드
 * - URL 동기화: `?year=&pub=&q=&sort=&view=` (기본값은 쿼리에서 생략)
 * - 주요 불변식:
 *   1) 최신순(`sort === "latest"`)은 `YYYY.MM` / `YYYY.00` 그룹 키로 정렬해 월별 구분선·점프 바 중복 방지
 *   2) DOM은 XSS 방지를 위해 `innerHTML` 없이 createElement / textContent만 사용
 *   3) 미리보기 링크는 `aladin_id` 기준 알라딘 뷰어 단독 사용 (`wletslookViewer.aspx?ItemId=...`)
 *   4) 모달/확대창 닫힘 전환 중 재오픈·재클릭 경합 방지를 위해 타이머와 `is-open` 클래스를 함께 관리
 */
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
  months: [],
  monthCounts: new Map(),
  activeMonth: "",
  activeBookIndex: -1,
  publishers: [],
  tags: [],
  subtags: {},
  periods: ["전체"],
  period: "전체",
  publisher: "전체",
  tag: "전체",
  subtag: "전체",
  expandedTag: "",
  query: "",
  sort: "latest",
  view: "grid",
};

const elHeader = document.getElementById("site-header");
const elBrandHome = document.getElementById("brand-home");
const elMainScroll = document.getElementById("main-scroll");
const elSearch = document.getElementById("archive-search");
const elSortSelect = document.getElementById("sort-select");
const elPeriodFilters = document.getElementById("period-filters");
const elPublisherFilters = document.getElementById("publisher-filters");
const elTagFilters = document.getElementById("tag-filters");
const elSubtagMobileSection = document.getElementById("subtag-mobile-section");
const elSubtagFiltersMobile = document.getElementById("subtag-filters-mobile");
const elClearPeriod = document.getElementById("clear-period");
const elClearTag = document.getElementById("clear-tag");
const elClearPublisher = document.getElementById("clear-publisher");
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
const elMonthJump = document.getElementById("month-jump");
const elMonthJumpToggle = document.getElementById("month-jump-toggle");
const elMonthJumpCurrent = document.getElementById("month-jump-current");
const elMonthJumpList = document.getElementById("month-jump-list");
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
  const tag = params.get("tag");
  if (tag && state.tags.includes(tag)) {
    state.tag = tag;
    state.expandedTag = tag;
  }
  const sub = params.get("sub");
  if (
    sub &&
    state.tag !== "전체" &&
    Array.isArray(state.subtags[state.tag]) &&
    state.subtags[state.tag].includes(sub)
  ) {
    state.subtag = sub;
  }
  const q = params.get("q");
  if (q) {
    state.query = q;
    elSearch.value = q;
  }
  const sort = params.get("sort");
  if (sort === "latest" || sort === "title" || sort === "publisher") {
    state.sort = sort;
    elSortSelect.value = sort;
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
  if (state.tag !== "전체") params.set("tag", state.tag);
  if (state.tag !== "전체" && state.subtag !== "전체") params.set("sub", state.subtag);
  const trimmedQ = state.query.trim();
  if (trimmedQ) params.set("q", trimmedQ);
  if (state.sort !== "latest") params.set("sort", state.sort);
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

function createBookCard(book, index) {
  const card = document.createElement("article");
  card.className = "book-card";

  const mainBtn = document.createElement("button");
  mainBtn.type = "button";
  mainBtn.className = "book-card-main";
  mainBtn.setAttribute("aria-label", `${book.title} 상세 정보 보기`);
  mainBtn.addEventListener("click", () => openBookModal(book, mainBtn));

  const frame = document.createElement("div");
  frame.className = "cover-frame";

  const stage = document.createElement("div");
  stage.className = "cover-stage";

  const tilt = document.createElement("div");
  tilt.className = "cover-tilt";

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
      tilt.classList.toggle("is-portrait", ratio < 0.76);
      tilt.classList.toggle("is-wide", ratio >= 0.76);
    };
    img.addEventListener("load", fitCover, { once: true });
    img.addEventListener("error", () => {
      tilt.classList.remove("is-portrait", "is-wide");
      tilt.classList.add("is-fallback");
      img.replaceWith(createFallbackCover(book));
    }, { once: true });
    if (img.complete && img.naturalWidth) {
      fitCover();
    }
    tilt.appendChild(img);
  } else {
    tilt.classList.add("is-fallback");
    tilt.appendChild(createFallbackCover(book));
  }

  const holo = document.createElement("span");
  holo.className = "cover-holo";
  holo.setAttribute("aria-hidden", "true");

  const glare = document.createElement("span");
  glare.className = "cover-glare";
  glare.setAttribute("aria-hidden", "true");

  tilt.append(holo, glare);
  stage.appendChild(tilt);
  frame.appendChild(stage);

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
  mainBtn.append(frame, meta);
  card.appendChild(mainBtn);
  return card;
}

function createBookRow(book) {
  const li = document.createElement("li");
  li.className = "book-row";

  const rowBtn = document.createElement("button");
  rowBtn.type = "button";
  rowBtn.className = "book-row-link";
  rowBtn.setAttribute("aria-label", `${book.title} 상세 정보 보기`);
  rowBtn.addEventListener("click", () => openBookModal(book, rowBtn));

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
  rowBtn.append(main, side);
  li.appendChild(rowBtn);
  return li;
}

function renderPeriodTabs() {
  const frag = document.createDocumentFragment();
  for (const period of state.periods) {
    if (period === "전체") continue;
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
    name.className = "facet-item-label";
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

function renderTagBar() {
  const frag = document.createDocumentFragment();

  for (const tag of state.tags) {
    const subs = Array.isArray(state.subtags[tag]) ? state.subtags[tag] : [];
    const isExpanded = state.expandedTag === tag && subs.length > 0;
    const group = document.createElement("div");
    group.className = "tag-group";
    group.dataset.tag = tag;
    if (isExpanded) {
      group.classList.add("is-expanded");
    }

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = subs.length > 0 ? "tag-pill tag-pill--parent" : "tag-pill";
    btn.setAttribute("role", "radio");
    btn.dataset.tag = tag;
    btn.setAttribute("aria-checked", state.tag === tag ? "true" : "false");
    if (subs.length > 0) {
      btn.setAttribute("aria-expanded", isExpanded ? "true" : "false");
    }

    const labelSpan = document.createElement("span");
    labelSpan.className = "facet-item-label";
    labelSpan.textContent = tag;
    btn.appendChild(labelSpan);

    if (subs.length > 0) {
      const chevron = document.createElement("span");
      chevron.className = "tag-chevron";
      chevron.setAttribute("aria-hidden", "true");
      btn.appendChild(chevron);
    }

    btn.addEventListener("click", () => {
      if (state.tag === tag) {
        if (state.subtag !== "전체") {
          state.subtag = "전체";
          state.expandedTag = subs.length > 0 ? tag : "";
          render();
          scrollToTopInstant();
          return;
        }
        if (subs.length > 0) {
          state.expandedTag = state.expandedTag === tag ? "" : tag;
          syncFilterButtons();
        }
        return;
      }
      state.tag = tag;
      state.subtag = "전체";
      state.expandedTag = subs.length > 0 ? tag : "";
      render();
      scrollToTopInstant();
    });
    group.appendChild(btn);

    if (subs.length > 0) {
      const collapse = document.createElement("div");
      collapse.className = "subtag-collapse";
      collapse.inert = !isExpanded;

      const collapseInner = document.createElement("div");
      collapseInner.className = "subtag-collapse-inner";

      const subList = document.createElement("div");
      subList.className = "subtag-list";
      subList.setAttribute("role", "radiogroup");
      subList.setAttribute("aria-label", `${tag} 세부 주제`);

      for (const sub of subs) {
        const subBtn = document.createElement("button");
        subBtn.type = "button";
        subBtn.className = "subtag-pill";
        subBtn.setAttribute("role", "radio");
        subBtn.dataset.tag = tag;
        subBtn.dataset.subtag = sub;
        subBtn.setAttribute(
          "aria-checked",
          state.tag === tag && state.subtag === sub ? "true" : "false"
        );
        const subLabel = document.createElement("span");
        subLabel.className = "facet-item-label";
        subLabel.textContent = sub;
        subBtn.appendChild(subLabel);
        subBtn.addEventListener("click", () => {
          if (state.tag === tag && state.subtag === sub) return;
          state.tag = tag;
          state.subtag = sub;
          state.expandedTag = tag;
          render();
          scrollToTopInstant();
        });
        subList.appendChild(subBtn);
      }
      collapseInner.appendChild(subList);
      collapse.appendChild(collapseInner);
      group.appendChild(collapse);
    }

    frag.appendChild(group);
  }
  elTagFilters.replaceChildren(frag);
}

function renderMobileSubtagBar() {
  if (!elSubtagMobileSection || !elSubtagFiltersMobile) return;
  const subs =
    state.tag !== "전체" && Array.isArray(state.subtags[state.tag])
      ? state.subtags[state.tag]
      : [];
  if (subs.length === 0) {
    elSubtagFiltersMobile.replaceChildren();
    elSubtagMobileSection.hidden = true;
    return;
  }

  const frag = document.createDocumentFragment();
  for (const sub of ["전체", ...subs]) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "subtag-mobile-pill";
    btn.setAttribute("role", "radio");
    btn.dataset.subtag = sub;
    btn.setAttribute("aria-checked", state.subtag === sub ? "true" : "false");
    btn.textContent = sub;
    btn.addEventListener("click", () => {
      if (state.subtag === sub) return;
      state.subtag = sub;
      render();
      scrollToTopInstant();
    });
    frag.appendChild(btn);
  }
  elSubtagFiltersMobile.replaceChildren(frag);
  elSubtagMobileSection.hidden = false;
}

function syncFilterButtons() {
  for (const btn of elPeriodFilters.querySelectorAll(".period-tab")) {
    btn.setAttribute("aria-checked", btn.dataset.period === state.period ? "true" : "false");
  }
  for (const btn of elPublisherFilters.querySelectorAll(".pub-pill")) {
    btn.setAttribute("aria-checked", btn.dataset.publisher === state.publisher ? "true" : "false");
  }
  for (const btn of elTagFilters.querySelectorAll(".tag-pill")) {
    const isActive = btn.dataset.tag === state.tag;
    btn.setAttribute("aria-checked", isActive ? "true" : "false");
    btn.classList.toggle(
      "is-sub-active",
      isActive && btn.classList.contains("tag-pill--parent") && state.subtag !== "전체"
    );
    if (btn.hasAttribute("aria-expanded")) {
      btn.setAttribute("aria-expanded", btn.dataset.tag === state.expandedTag ? "true" : "false");
    }
  }
  for (const grp of elTagFilters.querySelectorAll(".tag-group")) {
    const isExpanded = grp.dataset.tag === state.expandedTag;
    grp.classList.toggle("is-expanded", isExpanded);
    const collapse = grp.querySelector(".subtag-collapse");
    if (collapse) {
      collapse.inert = !isExpanded;
    }
  }
  for (const btn of elTagFilters.querySelectorAll(".subtag-pill")) {
    btn.setAttribute(
      "aria-checked",
      btn.dataset.tag === state.tag && btn.dataset.subtag === state.subtag ? "true" : "false"
    );
  }
  if (elClearPeriod) elClearPeriod.hidden = state.period === "전체";
  if (elClearTag) elClearTag.hidden = state.tag === "전체";
  if (elClearPublisher) elClearPublisher.hidden = state.publisher === "전체";
  renderMobileSubtagBar();
}

function createMonthDivider(group, isList) {
  const el = document.createElement(isList ? "li" : "div");
  el.className = isList ? "list-month-divider" : "month-divider";
  el.dataset.month = group;

  const label = document.createElement("span");
  label.className = "month-label";
  label.textContent = group;

  const count = state.monthCounts.get(group) || 0;
  const countEl = document.createElement("span");
  countEl.className = "month-count";
  countEl.textContent = `${formatNumber(count)}권`;

  if (isList) {
    el.setAttribute("aria-hidden", "true");
    el.append(label, countEl);
  } else {
    const rule = document.createElement("span");
    rule.className = "month-rule";
    rule.setAttribute("aria-hidden", "true");
    el.append(label, rule, countEl);
  }
  return el;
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
  const showMonths = state.sort === "latest";

  if (state.view === "grid") {
    batch.forEach((book, i) => {
      if (showMonths) {
        const group = getBookMonthGroup(book);
        if (group && group !== prevGroup) {
          frag.appendChild(createMonthDivider(group, false));
          prevGroup = group;
        }
      }
      frag.appendChild(createBookCard(book, start + i));
    });
    elGrid.appendChild(frag);
  } else {
    batch.forEach((book) => {
      if (showMonths) {
        const group = getBookMonthGroup(book);
        if (group && group !== prevGroup) {
          frag.appendChild(createMonthDivider(group, true));
          prevGroup = group;
        }
      }
      frag.appendChild(createBookRow(book));
    });
    elList.appendChild(frag);
  }

  state.renderedCount = end;
  state.lastGroup = prevGroup;
  elSentinel.hidden = end >= state.filtered.length;
}

function syncMonthJumpFade() {
  if (!elMonthJumpList || elMonthJump.hidden) return;
  const overflow = elMonthJumpList.scrollHeight - elMonthJumpList.clientHeight;
  if (overflow <= 2) {
    elMonthJumpList.classList.remove("has-fade-top", "has-fade-bottom");
    return;
  }
  const top = elMonthJumpList.scrollTop;
  elMonthJumpList.classList.toggle("has-fade-top", top > 2);
  elMonthJumpList.classList.toggle("has-fade-bottom", top < overflow - 2);
}

function renderMonthJump() {
  if (state.sort !== "latest" || state.months.length < 2) {
    elMonthJump.hidden = true;
    elMonthJump.classList.remove("is-open");
    elMonthJumpToggle.setAttribute("aria-expanded", "false");
    elMonthJumpList.replaceChildren();
    elMonthJumpList.classList.remove("has-fade-top", "has-fade-bottom");
    state.activeMonth = "";
    return;
  }

  const frag = document.createDocumentFragment();
  for (const month of state.months) {
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "month-jump-btn";
    btn.dataset.month = month;
    btn.textContent = month;
    btn.setAttribute("aria-current", month === state.activeMonth ? "true" : "false");
    btn.addEventListener("click", () => jumpToMonth(month));
    li.appendChild(btn);
    frag.appendChild(li);
  }

  elMonthJumpList.replaceChildren(frag);
  state.activeMonth = "";
  setActiveJumpMonth(state.months[0]);
  elMonthJump.hidden = false;
  requestAnimationFrame(syncMonthJumpFade);
}

function setActiveJumpMonth(month) {
  if (!month || month === state.activeMonth) return;
  state.activeMonth = month;
  elMonthJumpCurrent.textContent = month;
  for (const btn of elMonthJumpList.querySelectorAll(".month-jump-btn")) {
    btn.setAttribute("aria-current", btn.dataset.month === month ? "true" : "false");
  }
}

function jumpToMonth(month) {
  const container = state.view === "grid" ? elGrid : elList;
  const selector = `[data-month="${CSS.escape(month)}"]`;
  let target = container.querySelector(selector);
  while (!target && state.renderedCount < state.filtered.length) {
    appendNextBatch();
    target = container.querySelector(selector);
  }

  elMonthJump.classList.remove("is-open");
  elMonthJumpToggle.setAttribute("aria-expanded", "false");
  if (!target) return;

  setActiveJumpMonth(month);
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const behavior = reduceMotion ? "auto" : "smooth";

  if (window.matchMedia("(min-width: 901px)").matches) {
    const topOffset =
      target.getBoundingClientRect().top - elMainScroll.getBoundingClientRect().top + elMainScroll.scrollTop - 16;
    elMainScroll.scrollTo({ top: Math.max(0, topOffset), behavior });
  } else {
    const headerHeight = elHeader.getBoundingClientRect().height;
    const topOffset = target.getBoundingClientRect().top + window.scrollY - headerHeight - 12;
    window.scrollTo({ top: Math.max(0, topOffset), behavior });
  }
}

function updateActiveMonthFromScroll() {
  if (elMonthJump.hidden || state.sort !== "latest") return;
  const container = state.view === "grid" ? elGrid : elList;
  const dividers = container.querySelectorAll("[data-month]");
  if (!dividers.length) return;

  const isSplitScroll = window.matchMedia("(min-width: 901px)").matches;
  const threshold = isSplitScroll
    ? elMainScroll.getBoundingClientRect().top + 96
    : elHeader.getBoundingClientRect().bottom + 48;

  let current = dividers[0].dataset.month;
  for (const el of dividers) {
    if (el.getBoundingClientRect().top <= threshold) {
      current = el.dataset.month;
    } else {
      break;
    }
  }
  setActiveJumpMonth(current);
}

function getBookMonthSortKey(book) {
  if (book.published) return book.published;
  return book.year ? `${book.year}.00` : "";
}

function sortBooks(list) {
  if (state.sort === "title") {
    return [...list].sort((a, b) => (a.title || "").localeCompare(b.title || "", "ko"));
  }
  if (state.sort === "publisher") {
    return [...list].sort((a, b) => {
      const pubDiff = (a.publisher || "").localeCompare(b.publisher || "", "ko");
      if (pubDiff !== 0) return pubDiff;
      const dateDiff = (b.sort_date || "").localeCompare(a.sort_date || "");
      if (dateDiff !== 0) return dateDiff;
      const discDiff = (b.discovered_at || "").localeCompare(a.discovered_at || "");
      if (discDiff !== 0) return discDiff;
      return (a.title || "").localeCompare(b.title || "", "ko");
    });
  }
  return [...list].sort((a, b) => {
    const groupDiff = getBookMonthSortKey(b).localeCompare(getBookMonthSortKey(a));
    if (groupDiff !== 0) return groupDiff;
    const dateDiff = (b.sort_date || "").localeCompare(a.sort_date || "");
    if (dateDiff !== 0) return dateDiff;
    const discDiff = (b.discovered_at || "").localeCompare(a.discovered_at || "");
    if (discDiff !== 0) return discDiff;
    return (a.title || "").localeCompare(b.title || "", "ko");
  });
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

  const pubFiltered =
    state.publisher === "전체"
      ? periodMatched
      : periodMatched.filter((b) => b.publisher === state.publisher);

  const tagFiltered =
    state.tag === "전체"
      ? pubFiltered
      : pubFiltered.filter((b) => Array.isArray(b.tags) && b.tags.includes(state.tag));

  const subFiltered =
    state.tag === "전체" || state.subtag === "전체"
      ? tagFiltered
      : tagFiltered.filter((b) => b.sub_tag === state.subtag);

  const filtered = sortBooks(subFiltered);

  const monthCounts = new Map();
  const months = [];
  if (state.sort === "latest") {
    for (const b of filtered) {
      const group = getBookMonthGroup(b);
      if (!group) continue;
      if (!monthCounts.has(group)) {
        monthCounts.set(group, 0);
        months.push(group);
      }
      monthCounts.set(group, monthCounts.get(group) + 1);
    }
  }
  state.monthCounts = monthCounts;
  state.months = months;

  const hasActiveFilter =
    state.period !== "전체" ||
    state.publisher !== "전체" ||
    state.tag !== "전체" ||
    state.subtag !== "전체" ||
    queryLower.length > 0 ||
    state.sort !== "latest";

  elResultMeta.hidden = !hasActiveFilter;
  elResultCount.textContent = `${formatNumber(filtered.length)}권`;

  state.filtered = filtered;
  state.renderedCount = 0;
  state.lastGroup = "";
  state.activeBookIndex = -1;

  elEmpty.hidden = filtered.length > 0;
  elGrid.hidden = state.view !== "grid" || filtered.length === 0;
  elList.hidden = state.view !== "list" || filtered.length === 0;

  resetActiveTilt();
  elGrid.replaceChildren();
  elList.replaceChildren();
  appendNextBatch();
  renderMonthJump();

  for (const btn of viewButtons) {
    btn.setAttribute("aria-pressed", btn.dataset.view === state.view ? "true" : "false");
  }
}

/* Delegated 3D holographic cover tilt (Option 2: ±7.5° tilt + glare + subtle holo sheen) */
const TILT_MAX_DEG = 7.5;
let activeTiltCard = null;
let activeTiltEl = null;
let tiltRaf = 0;
let latestTiltEvent = null;

function resetActiveTilt() {
  if (tiltRaf) {
    cancelAnimationFrame(tiltRaf);
    tiltRaf = 0;
  }
  latestTiltEvent = null;
  if (activeTiltCard) {
    activeTiltCard.classList.remove("is-tilting");
  }
  if (activeTiltEl) {
    activeTiltEl.style.removeProperty("--rx");
    activeTiltEl.style.removeProperty("--ry");
    activeTiltEl.style.removeProperty("--gx");
    activeTiltEl.style.removeProperty("--gy");
    activeTiltEl.style.removeProperty("--hx");
    activeTiltEl.style.removeProperty("--hy");
    activeTiltEl.style.removeProperty("--sx");
    activeTiltEl.style.removeProperty("--sy");
  }
  activeTiltCard = null;
  activeTiltEl = null;
}

function updateTilt() {
  tiltRaf = 0;
  if (!latestTiltEvent || !activeTiltEl) return;
  const rect = activeTiltEl.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const px = Math.min(1, Math.max(0, (latestTiltEvent.clientX - rect.left) / rect.width));
  const py = Math.min(1, Math.max(0, (latestTiltEvent.clientY - rect.top) / rect.height));
  const rx = (0.5 - py) * 2 * TILT_MAX_DEG;
  const ry = (px - 0.5) * 2 * TILT_MAX_DEG;
  const sx = (0.5 - px) * 14;
  const sy = 5 + (0.5 - py) * 8;
  const hx = 20 + px * 60;
  const hy = 20 + py * 60;

  activeTiltEl.style.setProperty("--rx", `${rx.toFixed(2)}deg`);
  activeTiltEl.style.setProperty("--ry", `${ry.toFixed(2)}deg`);
  activeTiltEl.style.setProperty("--gx", `${(px * 100).toFixed(1)}%`);
  activeTiltEl.style.setProperty("--gy", `${(py * 100).toFixed(1)}%`);
  activeTiltEl.style.setProperty("--hx", `${hx.toFixed(1)}%`);
  activeTiltEl.style.setProperty("--hy", `${hy.toFixed(1)}%`);
  activeTiltEl.style.setProperty("--sx", `${sx.toFixed(1)}px`);
  activeTiltEl.style.setProperty("--sy", `${sy.toFixed(1)}px`);
}

elGrid.addEventListener("pointermove", (e) => {
  if (e.pointerType === "touch") return;
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const card = e.target.closest(".book-card");
  if (!card || !elGrid.contains(card)) {
    resetActiveTilt();
    return;
  }
  if (card !== activeTiltCard) {
    resetActiveTilt();
    activeTiltCard = card;
    activeTiltEl = card.querySelector(".cover-tilt");
    if (!activeTiltEl) {
      activeTiltCard = null;
      return;
    }
    activeTiltCard.classList.add("is-tilting");
  }
  latestTiltEvent = e;
  if (!tiltRaf) {
    tiltRaf = requestAnimationFrame(updateTilt);
  }
});

elGrid.addEventListener("pointerleave", resetActiveTilt);
elGrid.addEventListener("pointercancel", resetActiveTilt);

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

let scrollRaf = 0;

function handleScroll() {
  const y = getScrollY();
  elHeader.classList.toggle("is-scrolled", y > 4);
  elScrollTop.classList.toggle("is-visible", y > 500);
  if (!scrollRaf) {
    scrollRaf = requestAnimationFrame(() => {
      scrollRaf = 0;
      updateActiveMonthFromScroll();
    });
  }
}

window.addEventListener("scroll", handleScroll, { passive: true });
elMainScroll.addEventListener("scroll", handleScroll, { passive: true });

elMonthJumpList.addEventListener("scroll", syncMonthJumpFade, { passive: true });
window.addEventListener("resize", syncMonthJumpFade, { passive: true });

elMonthJumpToggle.addEventListener("click", () => {
  const nextOpen = !elMonthJump.classList.contains("is-open");
  elMonthJump.classList.toggle("is-open", nextOpen);
  elMonthJumpToggle.setAttribute("aria-expanded", nextOpen ? "true" : "false");
});

document.addEventListener("click", (e) => {
  if (elMonthJump.classList.contains("is-open") && !elMonthJump.contains(e.target)) {
    elMonthJump.classList.remove("is-open");
    elMonthJumpToggle.setAttribute("aria-expanded", "false");
  }
});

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

elSortSelect.addEventListener("change", () => {
  state.sort = elSortSelect.value;
  render();
  scrollToTopInstant();
});

/* Book Detail Modal & Lazy Year Details Loader */
const elModal = document.getElementById("book-modal");
const elModalClose = document.getElementById("modal-close");
const elModalPrev = document.getElementById("modal-prev");
const elModalNext = document.getElementById("modal-next");
const elModalHero = elModal.querySelector(".modal-hero");
const elModalDialog = elModal.querySelector(".modal-dialog");
const elModalScroll = elModal.querySelector(".modal-scroll");
const elModalBody = elModal.querySelector(".modal-body");

function syncModalScrollShadow() {
  if (!elModalHero || !elModalScroll) return;
  elModalHero.classList.toggle("is-scrolled", elModalScroll.scrollTop > 4);
}

if (elModalScroll) {
  elModalScroll.addEventListener("scroll", syncModalScrollShadow, { passive: true });
}
const elModalCover = document.getElementById("modal-cover");
const elModalPub = document.getElementById("modal-pub");
const elModalTitle = document.getElementById("modal-title");
const elModalAuthors = document.getElementById("modal-authors");
const elModalTags = document.getElementById("modal-tags");
const elModalMeta = document.getElementById("modal-meta");
const elModalLoading = document.getElementById("modal-loading");
const elModalDescSection = document.getElementById("modal-desc-section");
const elModalDesc = document.getElementById("modal-desc");
const elModalAuthorBioSection = document.getElementById("modal-author-bio-section");
const elModalAuthorBioDetails = document.getElementById("modal-author-bio-details");
const elModalAuthorBio = document.getElementById("modal-author-bio");
const elModalTocSection = document.getElementById("modal-toc-section");
const elModalTocDetails = document.getElementById("modal-toc-details");
const elModalToc = document.getElementById("modal-toc");

const detailsAnimations = new WeakMap();

function resetDetailsAnimation(detailsEl) {
  if (!detailsEl) return;
  const active = detailsAnimations.get(detailsEl);
  if (active) {
    active.cardAnim?.cancel();
    active.contentAnim?.cancel();
    detailsAnimations.delete(detailsEl);
  }
  detailsEl.classList.remove("is-closing");
  detailsEl.style.height = "";
  detailsEl.style.overflow = "";
}

function getDetailsClosedHeight(detailsEl, summary) {
  const styles = getComputedStyle(detailsEl);
  return (
    summary.offsetHeight +
    parseFloat(styles.paddingTop) +
    parseFloat(styles.paddingBottom) +
    parseFloat(styles.borderTopWidth) +
    parseFloat(styles.borderBottomWidth)
  );
}

function getDetailsVisibleCap() {
  let hostH = window.innerHeight;
  if (elModalScroll && getComputedStyle(elModalScroll).overflowY !== "visible") {
    hostH = elModalScroll.clientHeight;
  } else if (elModalDialog) {
    hostH = elModalDialog.clientHeight;
  }
  return Math.max(hostH + 40, 460);
}

function bindDetailsAccordion(detailsEl) {
  if (!detailsEl) return;
  const summary = detailsEl.querySelector("summary");
  if (!summary) return;

  summary.addEventListener("click", (e) => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    e.preventDefault();

    const shouldClose = detailsEl.open && !detailsEl.classList.contains("is-closing");
    const currentH = detailsEl.getBoundingClientRect().height;

    const prev = detailsAnimations.get(detailsEl);
    if (prev) {
      prev.cardAnim?.cancel();
      prev.contentAnim?.cancel();
      detailsAnimations.delete(detailsEl);
    }
    detailsEl.classList.remove("is-closing");

    const closedH = getDetailsClosedHeight(detailsEl, summary);
    const contentEl = detailsEl.querySelector(".modal-toc-text");
    const easing = "cubic-bezier(0.32, 0.72, 0, 1)";

    if (shouldClose) {
      const startH = Math.min(currentH, closedH + getDetailsVisibleCap());
      const endH = closedH;
      const delta = Math.max(0, startH - endH);
      const duration = Math.round(Math.min(340, Math.max(220, 180 + delta * 0.32)));

      detailsEl.classList.add("is-closing");
      detailsEl.style.overflow = "hidden";
      detailsEl.style.height = `${startH}px`;

      const cardAnim = detailsEl.animate(
        { height: [`${startH}px`, `${endH}px`] },
        { duration, easing }
      );
      const contentAnim = contentEl
        ? contentEl.animate(
            { transform: ["translateY(0px)", "translateY(-6px)"] },
            { duration, easing }
          )
        : null;
      detailsAnimations.set(detailsEl, { cardAnim, contentAnim });
      cardAnim.addEventListener("finish", () => {
        detailsEl.open = false;
        detailsEl.classList.remove("is-closing");
        detailsEl.style.height = "";
        detailsEl.style.overflow = "";
        detailsAnimations.delete(detailsEl);
      });
    } else {
      detailsEl.open = true;
      detailsEl.style.height = "";
      const fullOpenH = detailsEl.offsetHeight;
      const endH = Math.min(fullOpenH, closedH + getDetailsVisibleCap());
      const startH = Math.min(currentH, endH);
      const delta = Math.max(0, endH - startH);
      const duration = Math.round(Math.min(380, Math.max(240, 200 + delta * 0.35)));

      detailsEl.style.overflow = "hidden";
      detailsEl.style.height = `${startH}px`;

      const cardAnim = detailsEl.animate(
        { height: [`${startH}px`, `${endH}px`] },
        { duration, easing }
      );
      const contentAnim = contentEl
        ? contentEl.animate(
            { transform: ["translateY(-8px)", "translateY(0px)"] },
            { duration, easing }
          )
        : null;
      detailsAnimations.set(detailsEl, { cardAnim, contentAnim });
      cardAnim.addEventListener("finish", () => {
        detailsEl.style.height = "";
        detailsEl.style.overflow = "";
        detailsAnimations.delete(detailsEl);
      });
    }
  });
}

bindDetailsAccordion(elModalAuthorBioDetails);
bindDetailsAccordion(elModalTocDetails);
const elModalNoDetail = document.getElementById("modal-no-detail");
const elModalStores = document.getElementById("modal-stores");
const elLightbox = document.getElementById("cover-lightbox");
const elLightboxClose = document.getElementById("lightbox-close");
const elLightboxImg = document.getElementById("lightbox-img");

const yearDetailsCache = new Map();
let modalRequestToken = 0;
let lastFocusedElement = null;
let lastLightboxTrigger = null;
let modalCloseTimer = 0;
let lightboxCloseTimer = 0;

function getBookYearBucket(book) {
  if (typeof book.year === "number" && book.year >= 1990 && book.year <= 2035) {
    return String(book.year);
  }
  const prefix = String(book.published || "").slice(0, 4);
  return /^\d{4}$/.test(prefix) ? prefix : "unknown";
}

function fetchYearDetails(yearBucket) {
  if (yearDetailsCache.has(yearBucket)) {
    return yearDetailsCache.get(yearBucket);
  }
  const promise = fetch(`./data/details/${yearBucket}.json`, { cache: "no-cache" })
    .then((resp) => (resp.ok ? resp.json() : null))
    .then((data) => (data && typeof data.details === "object" && data.details ? data.details : {}))
    .catch(() => ({}));
  yearDetailsCache.set(yearBucket, promise);
  return promise;
}

function formatPrice(price) {
  const num = Number(price);
  if (!Number.isFinite(num) || num <= 0) return "";
  return `${num.toLocaleString("ko-KR")}원`;
}

function renderModalMeta(book, detail) {
  const rows = [];
  const pubDate = (detail && detail.published_date) || book.published || "";
  if (pubDate) rows.push({ label: "출간일", value: pubDate });
  if (detail && detail.price) {
    const formatted = formatPrice(detail.price);
    if (formatted) rows.push({ label: "정가", value: formatted });
  }
  if (detail && detail.pages) {
    rows.push({ label: "쪽수", value: `${formatNumber(detail.pages)}쪽` });
  }
  if (detail && (detail.size || detail.weight)) {
    const dims = [detail.size, detail.weight].filter(Boolean).join(" · ");
    rows.push({ label: "크기/무게", value: dims });
  }
  if (detail && detail.isbn13) {
    rows.push({ label: "ISBN", value: detail.isbn13 });
  }
  if (detail && detail.original_title) {
    rows.push({ label: "원서명", value: detail.original_title, wide: true });
  }
  if (detail && detail.has_ebook) {
    rows.push({
      label: "eBook",
      value: "출간됨",
      href: detail.ebook_url || "",
      accent: "ebook",
    });
  }
  if (detail && detail.edition_note) {
    rows.push({ label: "개정", value: detail.edition_note, wide: true, accent: "edition" });
  }

  elModalMeta.replaceChildren();
  if (rows.length === 0) {
    elModalMeta.hidden = true;
    return;
  }

  for (const row of rows) {
    const item = document.createElement("div");
    item.className = "modal-meta-item";
    if (row.wide) item.classList.add("modal-meta-item--wide");
    if (row.accent) item.classList.add(`modal-meta-item--${row.accent}`);

    const dt = document.createElement("dt");
    dt.textContent = row.label;

    const dd = document.createElement("dd");
    if (row.href) {
      const a = document.createElement("a");
      a.className = "modal-meta-link";
      a.href = row.href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = row.value;
      dd.appendChild(a);
    } else {
      dd.textContent = row.value;
    }

    item.append(dt, dd);
    elModalMeta.appendChild(item);
  }
  elModalMeta.hidden = false;
}

const STORE_FAVICON_API = ["https:", "", "www.google.com", "s2", "favicons"].join("/");

function getStoreRootDomain(url) {
  try {
    const host = new URL(url).hostname;
    if (host.endsWith("kyobobook.co.kr")) return "kyobobook.co.kr";
    if (host.endsWith("yes24.com")) return "yes24.com";
    if (host.endsWith("aladin.co.kr")) return "aladin.co.kr";
    return host;
  } catch (_) {
    return "";
  }
}

function createModalPreviewLink(book) {
  const previewLink = document.createElement("a");
  previewLink.className = "modal-store-btn modal-preview-btn";
  previewLink.href = `https://www.aladin.co.kr/shop/book/wletslookViewer.aspx?ItemId=${encodeURIComponent(book.aladin_id)}`;
  previewLink.target = "_blank";
  previewLink.rel = "noopener noreferrer";
  previewLink.setAttribute("aria-label", `${book.title} 미리보기`);

  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("class", "modal-preview-icon");
  svg.setAttribute("viewBox", "0 0 20 20");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.7");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  const p1 = document.createElementNS(svgNS, "path");
  p1.setAttribute("d", "M2.5 4.5h4.5a3 3 0 0 1 3 3v8.5a2.25 2.25 0 0 0-2.25-2.25H2.5z");
  const p2 = document.createElementNS(svgNS, "path");
  p2.setAttribute("d", "M17.5 4.5H13a3 3 0 0 0-3 3v8.5a2.25 2.25 0 0 1 2.25-2.25h5.25z");
  svg.append(p1, p2);

  const previewLabel = document.createElement("span");
  previewLabel.textContent = "미리보기";
  previewLink.append(svg, previewLabel);
  return previewLink;
}

function renderModalStores(book) {
  const stores = getBookstoreLinks(book);
  const frag = document.createDocumentFragment();

  for (const store of stores) {
    const a = document.createElement("a");
    a.className = "modal-store-btn";
    a.href = store.url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.setAttribute("aria-label", `${book.title} ${store.name}에서 보기`);

    const domain = getStoreRootDomain(store.url);
    if (domain) {
      const icon = document.createElement("img");
      icon.className = "modal-store-icon";
      icon.width = 16;
      icon.height = 16;
      icon.alt = "";
      icon.setAttribute("aria-hidden", "true");
      icon.decoding = "async";
      icon.referrerPolicy = "no-referrer";
      icon.src = `${STORE_FAVICON_API}?domain=${encodeURIComponent(domain)}&sz=64`;
      icon.addEventListener("error", () => {
        if (!icon.dataset.fallbackTried) {
          icon.dataset.fallbackTried = "1";
          icon.src = `https://www.${domain}/favicon.ico`;
        } else {
          icon.remove();
        }
      });
      a.appendChild(icon);
    }

    const label = document.createElement("span");
    label.textContent = store.name;
    a.appendChild(label);

    frag.appendChild(a);
  }
  if (book.aladin_id) {
    frag.appendChild(createModalPreviewLink(book));
  }
  elModalStores.replaceChildren(frag);
}

function openCoverLightbox(src, alt, triggerEl) {
  if (!src) return;
  clearTimeout(lightboxCloseTimer);
  lastLightboxTrigger = triggerEl || document.activeElement;
  elLightboxImg.src = src;
  elLightboxImg.alt = alt || "";
  elLightbox.hidden = false;
  requestAnimationFrame(() => {
    elLightbox.classList.add("is-open");
  });
  elLightboxClose.focus();
}

function closeCoverLightbox() {
  if (elLightbox.hidden) return;
  clearTimeout(lightboxCloseTimer);
  elLightbox.classList.remove("is-open");
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const finish = () => {
    elLightbox.hidden = true;
    elLightboxImg.removeAttribute("src");
    if (lastLightboxTrigger && typeof lastLightboxTrigger.focus === "function") {
      lastLightboxTrigger.focus();
    }
    lastLightboxTrigger = null;
  };
  if (reduceMotion) {
    finish();
  } else {
    lightboxCloseTimer = setTimeout(finish, 180);
  }
}

function closeBookModal() {
  if (elModal.hidden) return;
  if (!elLightbox.hidden || elLightbox.classList.contains("is-open")) {
    clearTimeout(lightboxCloseTimer);
    elLightbox.hidden = true;
    elLightbox.classList.remove("is-open");
    elLightboxImg.removeAttribute("src");
    lastLightboxTrigger = null;
  }
  clearTimeout(modalCloseTimer);
  modalRequestToken += 1;
  state.activeBookIndex = -1;
  elModal.classList.remove("is-open");
  document.body.classList.remove("modal-open");
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const finish = () => {
    elModal.hidden = true;
    if (lastFocusedElement && typeof lastFocusedElement.focus === "function") {
      lastFocusedElement.focus();
    }
    lastFocusedElement = null;
  };
  if (reduceMotion) {
    finish();
  } else {
    modalCloseTimer = setTimeout(finish, 200);
  }
}

function syncModalNavButtons() {
  const idx = state.activeBookIndex;
  const total = state.filtered.length;
  elModalPrev.disabled = idx <= 0;
  elModalNext.disabled = idx < 0 || idx >= total - 1;
}

function playModalNavMotion(delta) {
  if (!delta) return;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduceMotion) return;
  const cls = delta > 0 ? "is-nav-next" : "is-nav-prev";
  for (const el of [elModalHero, elModalBody]) {
    if (!el) continue;
    el.classList.remove("is-nav-next", "is-nav-prev");
    void el.offsetWidth;
    el.classList.add(cls);
  }
}

function navigateModal(delta) {
  if (elModal.hidden || !elLightbox.hidden) return;
  const nextIdx = state.activeBookIndex + delta;
  if (nextIdx < 0 || nextIdx >= state.filtered.length) return;
  openBookModal(state.filtered[nextIdx], lastFocusedElement, true);
  playModalNavMotion(delta);
}

/* Shared text-structuring helpers (single source of truth for description, bio, and TOC) */
const PUA_CHAR_RE = /[\uE000-\uF8FF]/;
const LIST_SPACED_RE = /^([\uE000-\uF8FF●○■□◆◇◈▶▷►▸★☆✓✔☑•‣▪▫◎⊙▣∙˙ㆍ\-·*?※])\s+(\S.*)$/;
const LIST_NOSPACE_RE = /^([\uE000-\uF8FF●○■□◆◇◈▶▷►▸★☆✓✔☑•‣▪▫◎⊙∙˙ㆍ\-·*])(\S.*)$/;
const BRACKET_HEAD_RE = /^(?:\[([^\[\]]{2,28})\]|【([^【】]{2,28})】)$/;
const DESC_UNDER_BULLET_RE = /^_+\s*(\S.*)$/;
const STAR_SUBHEAD_RE = /^★\s*([^★]{2,40}?)(?:\s*★)?$/;
const BULLET_KEY_PIPE_RE = /^([^|]{2,28}?)\s+\|\s+(\S.+)$/;
const NOTE_SYMBOLS = new Set(["※", "*"]);
const TEXT_URL_RE = /(https?:\/\/[^\s,)>\]」』]+|(?:www\.)?(?:youtube\.com|youtu\.be|instagram\.com|threads\.com|threads\.net|blog\.naver\.com|brunch\.co\.kr|github\.com|gitlab\.com|inflearn\.com|linkedin\.com|facebook\.com|medium\.com|tistory\.com|velog\.io|notion\.so|notion\.site|x\.com|twitter\.com)\/[^\s,)>\]」』]+)/gi;

function normalizeMarker(sym) {
  if (sym === "?" || sym === "_" || PUA_CHAR_RE.test(sym)) return "•";
  return sym;
}

function matchBracketHeading(line) {
  const m = line.match(BRACKET_HEAD_RE);
  if (!m) return "";
  return (m[1] || m[2] || "").trim();
}

function parseBulletCandidates(lines) {
  // 공백 없는 기호(-ICT, *경기도교육청 등)는 연속 2줄 이상 같은 기호로 시작할 때만 목록으로 승격
  const raw = lines.map((line) => {
    const trimmed = line.trim();
    if (!trimmed) return null;
    const spaced = trimmed.match(LIST_SPACED_RE);
    if (spaced) {
      return { symbol: spaced[1], text: spaced[2].trim(), spaced: true };
    }
    const under = trimmed.match(DESC_UNDER_BULLET_RE);
    if (under) {
      return { symbol: "_", text: under[1].trim(), spaced: true };
    }
    const nospace = trimmed.match(LIST_NOSPACE_RE);
    if (nospace) {
      return { symbol: nospace[1], text: nospace[2].trim(), spaced: false };
    }
    return null;
  });

  const nonEmptyIdx = [];
  for (let i = 0; i < lines.length; i += 1) {
    if (lines[i].trim()) nonEmptyIdx.push(i);
  }

  return raw.map((cand, idx) => {
    if (!cand) return null;
    if (cand.spaced) return cand;
    const pos = nonEmptyIdx.indexOf(idx);
    const prev = pos > 0 ? raw[nonEmptyIdx[pos - 1]] : null;
    const next = pos >= 0 && pos < nonEmptyIdx.length - 1 ? raw[nonEmptyIdx[pos + 1]] : null;
    const samePrev = Boolean(prev && prev.symbol === cand.symbol);
    const sameNext = Boolean(next && next.symbol === cand.symbol);
    return samePrev || sameNext ? cand : null;
  });
}

function appendTextWithLinks(parent, text) {
  const src = String(text || "");
  TEXT_URL_RE.lastIndex = 0;
  let lastIndex = 0;
  let match;

  while ((match = TEXT_URL_RE.exec(src)) !== null) {
    const start = match.index;
    if (start > 0 && /[@\w]/.test(src[start - 1])) {
      continue;
    }

    let display = match[0];
    const trimmed = display
      .replace(/(?:입니다|이다|이며|이고)?[.,;!?]+$/, "")
      .replace(/(?:입니다|이다)$/, "");
    const suffix = display.slice(trimmed.length);
    display = trimmed;

    if (!display) continue;

    if (start > lastIndex) {
      parent.appendChild(document.createTextNode(src.slice(lastIndex, start)));
    }

    const href = /^https?:\/\//i.test(display) ? display : `https://${display}`;
    const a = document.createElement("a");
    a.className = "bio-link";
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.textContent = display;
    parent.appendChild(a);

    if (suffix) {
      parent.appendChild(document.createTextNode(suffix));
    }
    lastIndex = match.index + match[0].length;
  }

  if (lastIndex < src.length) {
    parent.appendChild(document.createTextNode(src.slice(lastIndex)));
  }
}

function createBulletItem(markerChar, text, extraClass) {
  const li = document.createElement("li");
  li.className = extraClass ? `desc-bullet-item ${extraClass}` : "desc-bullet-item";

  const marker = document.createElement("span");
  marker.className = "desc-bullet-marker";
  marker.setAttribute("aria-hidden", "true");
  marker.textContent = normalizeMarker(markerChar);

  const body = document.createElement("span");
  body.className = "desc-bullet-text";
  const keyPipe = String(text || "").match(BULLET_KEY_PIPE_RE);
  if (keyPipe) {
    const keyEl = document.createElement("strong");
    keyEl.className = "desc-bullet-key";
    keyEl.textContent = keyPipe[1].trim();
    const sepEl = document.createElement("span");
    sepEl.className = "desc-bullet-sep";
    sepEl.setAttribute("aria-hidden", "true");
    sepEl.textContent = " — ";
    body.append(keyEl, sepEl);
    appendTextWithLinks(body, keyPipe[2].trim());
  } else {
    appendTextWithLinks(body, text);
  }

  li.append(marker, body);
  return li;
}

function renderModalDescription(rawDesc) {
  const container = document.createElement("div");
  container.className = "desc-blocks";

  const lines = String(rawDesc || "").split(/\r?\n/);
  const bullets = parseBulletCandidates(lines);
  let currentList = null;
  let hasContent = false;

  const closeList = () => {
    currentList = null;
  };

  for (let i = 0; i < lines.length; i += 1) {
    const trimmed = lines[i].trim();
    if (!trimmed) continue;

    const cand = bullets[i];
    if (cand && NOTE_SYMBOLS.has(cand.symbol) && cand.spaced) {
      closeList();
      const note = document.createElement("p");
      note.className = "desc-note";

      const marker = document.createElement("span");
      marker.className = "desc-note-marker";
      marker.setAttribute("aria-hidden", "true");
      marker.textContent = cand.symbol;

      const body = document.createElement("span");
      body.className = "desc-bullet-text";
      appendTextWithLinks(body, cand.text);

      note.append(marker, body);
      container.appendChild(note);
      hasContent = true;
      continue;
    }

    const starMatch = trimmed.match(STAR_SUBHEAD_RE);
    if (starMatch) {
      const starHeading = starMatch[1].trim();
      let nextNonEmpty = -1;
      for (let j = i + 1; j < lines.length; j += 1) {
        if (lines[j].trim()) {
          nextNonEmpty = j;
          break;
        }
      }
      const hasFollowingList =
        nextNonEmpty !== -1 &&
        Boolean(bullets[nextNonEmpty] && bullets[nextNonEmpty].symbol !== "★");
      if (
        !/[.!?다요]$/.test(starHeading) &&
        (trimmed.endsWith("★") || hasFollowingList)
      ) {
        closeList();
        const sub = document.createElement("p");
        sub.className = "desc-subheading";
        sub.textContent = starHeading;
        container.appendChild(sub);
        hasContent = true;
        continue;
      }
    }

    if (cand) {
      if (!currentList) {
        currentList = document.createElement("ul");
        currentList.className = "desc-bullet-list";
        container.appendChild(currentList);
      }
      currentList.appendChild(createBulletItem(cand.symbol, cand.text));
      hasContent = true;
      continue;
    }

    closeList();

    const bracketHead = matchBracketHeading(trimmed);
    if (bracketHead) {
      const sub = document.createElement("p");
      sub.className = "desc-subheading";
      sub.textContent = bracketHead;
      container.appendChild(sub);
      hasContent = true;
      continue;
    }

    const para = document.createElement("p");
    para.className = "desc-para";
    appendTextWithLinks(para, trimmed);
    container.appendChild(para);
    hasContent = true;
  }

  elModalDesc.replaceChildren(container);
  return hasContent;
}

const BIO_RECENT_LINE_RE = /^최근작\s*:/;
const BIO_INLINE_TOGGLE_RE = /\s+(?:접기|더보기|펼쳐보기)\s*$/;
const BIO_ROLE_HEADER_RE = /\((?:지은이|옮긴이|감수|엮은이|그림|글|역)\)\s*$/;
const BIO_SUBHEAD_RE = /^(?:지은\s*책들?|옮긴\s*책들?|대표\s*저서|주요\s*저서|저서|역서|주요\s*경력|주요\s*약력|경력|약력|학력|활동|경력\s*및\s*활동|약력\s*및\s*경력|SNS|연락처|홈페이지|블로그|채널|수상\s*경력|수상|강의\s*경력|현재|현)\s*[:：]?\s*$/i;
const BIO_WORK_LINE_RE = /^《[^》]+》/;

function renderModalAuthorBio(rawBio) {
  const container = document.createElement("div");
  container.className = "bio-list";

  const lines = String(rawBio || "")
    .split(/\r?\n/)
    .map((raw) => raw.trim().replace(BIO_INLINE_TOGGLE_RE, "").trim())
    .filter((cleaned) => {
      if (!cleaned || BIO_RECENT_LINE_RE.test(cleaned)) return false;
      return cleaned !== "접기" && cleaned !== "더보기" && cleaned !== "펼쳐보기";
    });
  const bullets = parseBulletCandidates(lines);

  let hasContent = false;
  let currentGroup = null;
  let currentBulletList = null;
  let currentWorkList = null;

  const ensureGroup = () => {
    if (!currentGroup) {
      currentGroup = document.createElement("div");
      currentGroup.className = "bio-entry";
      container.appendChild(currentGroup);
    }
    return currentGroup;
  };

  const closeLists = () => {
    currentBulletList = null;
    currentWorkList = null;
  };

  for (let i = 0; i < lines.length; i += 1) {
    const cleaned = lines[i];

    if (cleaned.length <= 120 && BIO_ROLE_HEADER_RE.test(cleaned)) {
      closeLists();
      currentGroup = document.createElement("div");
      currentGroup.className = "bio-entry";
      const heading = document.createElement("p");
      heading.className = "bio-author-name";
      heading.textContent = cleaned;
      currentGroup.appendChild(heading);
      container.appendChild(currentGroup);
      hasContent = true;
      continue;
    }

    const bracketHead = matchBracketHeading(cleaned);
    if (BIO_SUBHEAD_RE.test(cleaned) || bracketHead) {
      closeLists();
      const group = ensureGroup();
      const sub = document.createElement("p");
      sub.className = "bio-subheading";
      sub.textContent = bracketHead || cleaned.replace(/\s*[:：]\s*$/, "");
      group.appendChild(sub);
      hasContent = true;
      continue;
    }

    const cand = bullets[i];
    if (cand && cand.symbol !== "※") {
      currentWorkList = null;
      const group = ensureGroup();
      if (!currentBulletList) {
        currentBulletList = document.createElement("ul");
        currentBulletList.className = "desc-bullet-list bio-bullet-list";
        group.appendChild(currentBulletList);
      }
      currentBulletList.appendChild(createBulletItem(cand.symbol, cand.text, "bio-bullet-item"));
      hasContent = true;
      continue;
    }

    if (cleaned.length <= 120 && BIO_WORK_LINE_RE.test(cleaned)) {
      currentBulletList = null;
      const group = ensureGroup();
      if (!currentWorkList) {
        currentWorkList = document.createElement("ul");
        currentWorkList.className = "bio-work-list";
        group.appendChild(currentWorkList);
      }
      const li = document.createElement("li");
      li.className = "bio-work-item";
      appendTextWithLinks(li, cleaned);
      currentWorkList.appendChild(li);
      hasContent = true;
      continue;
    }

    closeLists();
    const group = ensureGroup();
    const para = document.createElement("p");
    para.className = cleaned.startsWith("SNS :") ? "bio-para bio-meta" : "bio-para";
    appendTextWithLinks(para, cleaned);
    group.appendChild(para);
    hasContent = true;
  }

  elModalAuthorBio.replaceChildren(container);
  return hasContent;
}

const TOC_UNDERSCORE_RE = /^(_+)\s*(.*)$/;
const TOC_CARET_EDGE_RE = /^\^{2,}|\^{2,}$/g;
const TOC_SEP_RE = /^[-=_~*·━─═]{3,}$/;
const TOC_ARROW_CHILD_RE = /^[ㄴ┗└├]\s*(\S.*)$/;
const TOC_CHAPTER_GLYPH_RE = /^▣\s*(\S.*)$/;
const TOC_PART_RE = /^(?:제?\s*\d+\s*부(?![가-힣])|PART\s*(?:\d+|[IVXLC]+)\b|[첫둘셋넷다섯여섯일곱여덟아홉열]째\s*마당|\d+\s*주\s*차(?![가-힣])|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.?\s+\S|부록(?:\s*[A-Z0-9가-힣])?|APPENDIX\b)/i;
const TOC_CHAPTER_EXPLICIT_RE = /^(?:CHAPTER\s*\d+\b|Ch\.?\s*\d+\b|제?\s*\d+\s*장(?![가-힣])|\d+\s*강(?![가-힣])|실험\s*\d+\b)/i;
const TOC_SECTION_KEYWORD_RE = /^(?:SECTION|LESSON|UNIT|STEP|DAY)\s*0?\d+/i;
const TOC_SUB3_RE = /^(?:\d+(?:\.\d+){2,}|\d+\s*-\s*\d+\s*-\s*\d+)(?:\.|\s|$)/;
const TOC_SUB2_RE = /^(?:\d+\.\d+(?!\.\d)|\d+\s*-\s*\d+(?!\s*-\s*\d))(?:\.|\s|$)/;
const TOC_NUM_DOT_RE = /^\d+\.(?!\d)\s*\S/;
const TOC_NUM_PIPE_RE = /^\d+\s*\|\s*\S/;
const TOC_LEADING_NUM_RE = /^0?\d{1,2}\s+[^\d\s|.-]/;
const TOC_BACKMATTER_RE = /^(?:찾아보기|색인|INDEX|참고\s*문헌|에필로그|마치며|맺음말|정답(?:\s*및\s*해설)?)\b/i;
const TOC_PAGE_ARABIC_RE = /^(.+?)\s+(\d{1,4})$/;
const TOC_PAGE_ROMAN_RE = /^(.+?)\s+([ivxlc]{1,6})$/;
const TOC_BARE_HEADING_END_RE = /(?:^|\s)(?:PART|CHAPTER|Ch\.?|SECTION|LESSON|UNIT|STEP|DAY|APPENDIX|실험|부록)$/i;

function unwrapTocBrackets(s) {
  return s.length >= 2 && s.startsWith("[") && s.endsWith("]")
    ? s.slice(1, -1).trim()
    : s;
}

function parseTocLines(rawToc) {
  // Pass 1: normalize lines and detect book-level TOC structure
  const entries = [];
  let hasUnderscore = false;
  let hasExplicitChapter = false;
  let hasSubNum = false;

  for (const raw of String(rawToc || "").split(/\r?\n/)) {
    let trimmed = raw.trim().replace(TOC_CARET_EDGE_RE, "").trim();
    if (!trimmed || TOC_SEP_RE.test(trimmed)) continue;

    let underCount = 0;
    const underMatch = trimmed.match(TOC_UNDERSCORE_RE);
    if (underMatch) {
      underCount = underMatch[1].length;
      trimmed = underMatch[2].trim().replace(TOC_CARET_EDGE_RE, "").trim();
    }
    if (!trimmed || TOC_SEP_RE.test(trimmed)) continue;

    const probe = unwrapTocBrackets(trimmed);
    if (underCount > 0) {
      hasUnderscore = true;
    } else if (TOC_SUB2_RE.test(trimmed) || TOC_SUB3_RE.test(trimmed)) {
      hasSubNum = true;
    }
    if (TOC_CHAPTER_GLYPH_RE.test(trimmed) || TOC_CHAPTER_EXPLICIT_RE.test(probe)) {
      hasExplicitChapter = true;
    }
    entries.push({ underCount, text: trimmed, probe });
  }

  // Pass 2: assign hierarchical levels (0..3) and roles using context state
  const items = [];
  let inChapter = false;
  let inSection = false;
  let underOffset = 0;

  for (const entry of entries) {
    const { underCount, probe } = entry;
    let { text } = entry;

    if (underCount > 0) {
      if (TOC_PART_RE.test(probe)) {
        items.push({ level: 0, text, role: "part", bulletSymbol: "" });
        inChapter = false;
        inSection = false;
        underOffset = 0;
        continue;
      }
      const chGlyph = text.match(TOC_CHAPTER_GLYPH_RE);
      if (chGlyph || TOC_CHAPTER_EXPLICIT_RE.test(probe)) {
        if (chGlyph) text = chGlyph[1].trim();
        items.push({ level: 0, text, role: "chapter", bulletSymbol: "" });
        inChapter = true;
        inSection = false;
        underOffset = 0;
        continue;
      }
      if (TOC_SUB3_RE.test(text)) {
        items.push({ level: 2, text, role: "plain", bulletSymbol: "" });
        inSection = true;
        continue;
      }
      if (TOC_SUB2_RE.test(text)) {
        items.push({ level: 1, text, role: "plain", bulletSymbol: "" });
        inSection = true;
        underOffset = 1;
        continue;
      }

      const rawLvl = underCount <= 2 ? 1 : underCount <= 4 ? 2 : 3;
      const arrowChild = text.match(TOC_ARROW_CHILD_RE);
      const bulletMatch = text.match(LIST_SPACED_RE);
      let bulletSymbol = "";
      if (arrowChild) {
        text = arrowChild[1].trim();
      } else if (bulletMatch && !NOTE_SYMBOLS.has(bulletMatch[1])) {
        bulletSymbol = bulletMatch[1];
        text = bulletMatch[2].trim();
      }
      items.push({
        level: Math.min(3, rawLvl + underOffset),
        text,
        role: "plain",
        bulletSymbol,
      });
      continue;
    }

    const chapterGlyph = text.match(TOC_CHAPTER_GLYPH_RE);
    if (chapterGlyph) {
      items.push({ level: 0, text: chapterGlyph[1].trim(), role: "chapter", bulletSymbol: "" });
      inChapter = true;
      inSection = false;
      underOffset = 0;
      continue;
    }

    const arrowChild = text.match(TOC_ARROW_CHILD_RE);
    if (arrowChild) {
      items.push({
        level: inSection ? 2 : 1,
        text: arrowChild[1].trim(),
        role: "plain",
        bulletSymbol: "",
      });
      continue;
    }

    const bulletMatch = text.match(LIST_SPACED_RE);
    if (bulletMatch && !NOTE_SYMBOLS.has(bulletMatch[1])) {
      items.push({
        level: inSection ? 2 : 1,
        text: bulletMatch[2].trim(),
        role: "plain",
        bulletSymbol: bulletMatch[1],
      });
      continue;
    }

    if (TOC_PART_RE.test(probe)) {
      items.push({ level: 0, text, role: "part", bulletSymbol: "" });
      inChapter = false;
      inSection = false;
      underOffset = 0;
      continue;
    }

    if (TOC_BACKMATTER_RE.test(probe)) {
      items.push({ level: 0, text, role: "plain", bulletSymbol: "" });
      inChapter = false;
      inSection = false;
      underOffset = 0;
      continue;
    }

    if (TOC_CHAPTER_EXPLICIT_RE.test(probe)) {
      items.push({ level: 0, text, role: "chapter", bulletSymbol: "" });
      inChapter = true;
      inSection = false;
      underOffset = 0;
      continue;
    }

    if (TOC_SUB3_RE.test(text)) {
      items.push({ level: 2, text, role: "plain", bulletSymbol: "" });
      inSection = true;
      continue;
    }

    if (TOC_SUB2_RE.test(text)) {
      items.push({ level: 1, text, role: "plain", bulletSymbol: "" });
      inSection = true;
      underOffset = 1;
      continue;
    }

    if (TOC_SECTION_KEYWORD_RE.test(probe)) {
      if (hasExplicitChapter) {
        items.push({ level: 1, text, role: "plain", bulletSymbol: "" });
        inSection = true;
        underOffset = 1;
      } else {
        items.push({ level: 0, text, role: "chapter", bulletSymbol: "" });
        inChapter = true;
        inSection = false;
        underOffset = 0;
      }
      continue;
    }

    if (TOC_NUM_DOT_RE.test(text)) {
      if (inSection) {
        items.push({ level: 2, text, role: "plain", bulletSymbol: "" });
      } else if (!hasExplicitChapter) {
        items.push({ level: 0, text, role: "chapter", bulletSymbol: "" });
        inChapter = true;
        inSection = false;
        underOffset = 0;
      } else if (inChapter) {
        items.push({ level: 1, text, role: "plain", bulletSymbol: "" });
        inSection = true;
        underOffset = 1;
      } else {
        items.push({ level: 0, text, role: "plain", bulletSymbol: "" });
      }
      continue;
    }

    if (TOC_NUM_PIPE_RE.test(text)) {
      if (inSection) {
        items.push({ level: 2, text, role: "plain", bulletSymbol: "" });
      } else if (inChapter) {
        items.push({ level: 1, text, role: "plain", bulletSymbol: "" });
        inSection = true;
      } else {
        items.push({ level: 0, text, role: "chapter", bulletSymbol: "" });
        inChapter = true;
        inSection = false;
        underOffset = 0;
      }
      continue;
    }

    if (TOC_LEADING_NUM_RE.test(text)) {
      if (!hasExplicitChapter && hasSubNum) {
        items.push({ level: 0, text, role: "chapter", bulletSymbol: "" });
        inChapter = true;
        inSection = false;
        underOffset = 0;
      } else if (inSection) {
        items.push({ level: 2, text, role: "plain", bulletSymbol: "" });
      } else if (inChapter) {
        items.push({ level: 1, text, role: "plain", bulletSymbol: "" });
      } else {
        items.push({ level: 0, text, role: "plain", bulletSymbol: "" });
      }
      continue;
    }

    const fallbackLevel = !hasUnderscore ? (inSection ? 2 : inChapter ? 1 : 0) : 0;
    items.push({ level: fallbackLevel, text, role: "plain", bulletSymbol: "" });
  }

  // Pass 3: split trailing page numbers when the book's TOC has monotonic page numbers
  const pageNums = [];
  for (const it of items) {
    const m = it.text.match(TOC_PAGE_ARABIC_RE);
    if (m && !TOC_BARE_HEADING_END_RE.test(m[1].trim())) {
      pageNums.push(Number(m[2]));
    }
  }
  const incCount = pageNums.reduce(
    (acc, n, idx) => (idx > 0 && n >= pageNums[idx - 1] ? acc + 1 : acc),
    0
  );
  const hasPageNumbers =
    pageNums.length >= 6 &&
    pageNums.length / Math.max(items.length, 1) >= 0.4 &&
    incCount / Math.max(pageNums.length - 1, 1) >= 0.8;

  let seenArabicPage = false;
  let lastArabicPage = 0;
  for (const it of items) {
    it.page = "";
    if (!hasPageNumbers) continue;

    const arabicMatch = it.text.match(TOC_PAGE_ARABIC_RE);
    if (arabicMatch) {
      const left = arabicMatch[1].trim();
      const num = Number(arabicMatch[2]);
      if (
        left &&
        !TOC_BARE_HEADING_END_RE.test(left) &&
        (!seenArabicPage || num >= lastArabicPage - 5)
      ) {
        it.text = left;
        it.page = String(num);
        seenArabicPage = true;
        if (num > lastArabicPage) lastArabicPage = num;
        continue;
      }
    }

    if (!seenArabicPage) {
      const romanMatch = it.text.match(TOC_PAGE_ROMAN_RE);
      if (romanMatch) {
        const left = romanMatch[1].trim();
        if (left && !TOC_BARE_HEADING_END_RE.test(left)) {
          it.text = left;
          it.page = romanMatch[2];
        }
      }
    }
  }

  return items;
}

function appendTocPagedContent(container, text, page) {
  const titleSpan = document.createElement("span");
  titleSpan.className = "toc-item-title";
  titleSpan.textContent = text;

  const leaderSpan = document.createElement("span");
  leaderSpan.className = "toc-item-leader";
  leaderSpan.setAttribute("aria-hidden", "true");

  const pageSpan = document.createElement("span");
  pageSpan.className = "toc-item-page";
  pageSpan.textContent = page;

  container.append(titleSpan, leaderSpan, pageSpan);
}

function renderModalToc(rawToc) {
  const list = document.createElement("ul");
  list.className = "toc-list";

  for (const item of parseTocLines(rawToc)) {
    const li = document.createElement("li");
    if (item.bulletSymbol) {
      li.className = `toc-item toc-item--l${item.level} toc-item--bullet`;
      if (item.page) li.classList.add("toc-item--paged");
      const marker = document.createElement("span");
      marker.className = "desc-bullet-marker";
      marker.setAttribute("aria-hidden", "true");
      marker.textContent = normalizeMarker(item.bulletSymbol);
      const body = document.createElement("span");
      body.className = "desc-bullet-text";
      if (item.page) {
        appendTocPagedContent(body, item.text, item.page);
      } else {
        body.textContent = item.text;
      }
      li.append(marker, body);
    } else {
      li.className = `toc-item toc-item--l${item.level}`;
      if (item.role === "part") {
        li.classList.add("toc-item--part");
      } else if (item.role === "chapter") {
        li.classList.add("toc-item--chapter");
      }
      if (item.page) {
        li.classList.add("toc-item--paged");
        appendTocPagedContent(li, item.text, item.page);
      } else {
        li.textContent = item.text;
      }
    }
    list.appendChild(li);
  }

  elModalToc.replaceChildren(list);
}

async function openBookModal(book, triggerEl, isNav = false) {
  resetActiveTilt();
  const token = ++modalRequestToken;
  clearTimeout(modalCloseTimer);
  if (!isNav) {
    lastFocusedElement = triggerEl || document.activeElement;
  }
  state.activeBookIndex = state.filtered.indexOf(book);
  syncModalNavButtons();

  // 표지 렌더링 (클릭 시 확대 보기)
  elModalCover.replaceChildren();
  if (book.cover_url) {
    const coverBtn = document.createElement("button");
    coverBtn.type = "button";
    coverBtn.className = "modal-cover-btn";
    coverBtn.setAttribute("aria-label", `${book.title} 표지 크게 보기`);
    coverBtn.addEventListener("click", () => {
      openCoverLightbox(book.cover_url, `${book.title} 표지`, coverBtn);
    });

    const img = document.createElement("img");
    img.className = "modal-cover-img";
    img.src = book.cover_url;
    img.alt = `${book.title} 표지`;
    img.referrerPolicy = "no-referrer";
    img.addEventListener("error", () => {
      coverBtn.replaceWith(createFallbackCover(book));
    }, { once: true });
    coverBtn.appendChild(img);
    elModalCover.appendChild(coverBtn);
  } else {
    elModalCover.appendChild(createFallbackCover(book));
  }

  // 출판사 배지
  elModalPub.replaceChildren();
  const dot = document.createElement("span");
  dot.className = "pub-dot";
  dot.style.setProperty("--dot-color", getPubColor(book.publisher));
  dot.setAttribute("aria-hidden", "true");
  const pubText = document.createElement("span");
  pubText.textContent = book.publisher;
  elModalPub.append(dot, pubText);

  // 기본 제목·메타·서점 버튼 즉시 표시
  elModalTitle.textContent = book.title;
  elModalAuthors.textContent = "";
  elModalAuthors.hidden = true;
  elModalTags.replaceChildren();
  if (Array.isArray(book.tags) && book.tags.length > 0) {
    const primaryTag = book.tags[0];
    const subTag = book.sub_tag || "";
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "modal-tag-btn";
    chip.textContent = subTag ? `${primaryTag} · ${subTag}` : primaryTag;
    chip.addEventListener("click", () => {
      state.tag = primaryTag;
      state.subtag = subTag || "전체";
      state.expandedTag = primaryTag;
      closeBookModal();
      render();
      scrollToTopInstant();
    });
    elModalTags.appendChild(chip);
    elModalTags.hidden = false;
  } else {
    elModalTags.hidden = true;
  }
  renderModalMeta(book, null);
  renderModalStores(book);

  elModalDescSection.hidden = true;
  elModalAuthorBioSection.hidden = true;
  elModalTocSection.hidden = true;
  elModalNoDetail.hidden = true;
  elModalLoading.hidden = false;

  const wasClosed = elModal.hidden || !elModal.classList.contains("is-open");
  elModal.hidden = false;
  document.body.classList.add("modal-open");
  if (elModalScroll) elModalScroll.scrollTop = 0;
  syncModalScrollShadow();
  if (wasClosed) {
    requestAnimationFrame(() => {
      elModal.classList.add("is-open");
    });
    if (!isNav) {
      elModalClose.focus();
    }
  }

  const yearBucket = getBookYearBucket(book);
  const yearDetails = await fetchYearDetails(yearBucket);
  if (token !== modalRequestToken) return;

  const detail =
    (book.aladin_id && yearDetails[book.aladin_id]) ||
    (book.id && yearDetails[book.id]) ||
    null;

  elModalLoading.hidden = true;

  if (detail && detail.authors) {
    elModalAuthors.textContent = detail.authors;
    elModalAuthors.hidden = false;
  }
  renderModalMeta(book, detail);

  const hasDesc = Boolean(detail && detail.description && renderModalDescription(detail.description));
  const hasAuthorBio = Boolean(detail && detail.author_bio && renderModalAuthorBio(detail.author_bio));
  const hasToc = Boolean(detail && detail.toc);

  if (hasDesc) {
    elModalDescSection.hidden = false;
  }
  if (hasAuthorBio) {
    resetDetailsAnimation(elModalAuthorBioDetails);
    elModalAuthorBioDetails.open = false;
    elModalAuthorBioSection.hidden = false;
  }
  if (hasToc) {
    renderModalToc(detail.toc);
    resetDetailsAnimation(elModalTocDetails);
    elModalTocDetails.open = false;
    elModalTocSection.hidden = false;
  }
  if (!hasDesc && !hasAuthorBio && !hasToc) {
    elModalNoDetail.hidden = false;
  }
}

elModalClose.addEventListener("click", closeBookModal);
elModalPrev.addEventListener("click", () => navigateModal(-1));
elModalNext.addEventListener("click", () => navigateModal(1));
elModal.addEventListener("click", (e) => {
  if (e.target === elModal) {
    closeBookModal();
  }
});
elLightboxClose.addEventListener("click", closeCoverLightbox);
elLightbox.addEventListener("click", closeCoverLightbox);

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !elLightbox.hidden) {
    e.preventDefault();
    closeCoverLightbox();
    return;
  }
  if (!elLightbox.hidden) return;
  if (!elModal.hidden) {
    if (e.key === "Escape") {
      e.preventDefault();
      closeBookModal();
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      navigateModal(-1);
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      navigateModal(1);
    }
    return;
  }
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

function resetFilters(resetView = false) {
  clearTimeout(searchTimer);
  state.period = "전체";
  state.publisher = "전체";
  state.tag = "전체";
  state.subtag = "전체";
  state.expandedTag = "";
  state.query = "";
  state.sort = "latest";
  if (resetView) {
    state.view = "grid";
    elMonthJump.classList.remove("is-open");
    elMonthJumpToggle.setAttribute("aria-expanded", "false");
  }
  elSearch.value = "";
  elSortSelect.value = "latest";
  render();
  if (resetView) scrollToTopInstant();
}

elBrandHome.addEventListener("click", (e) => {
  if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
  e.preventDefault();
  resetFilters(true);
});

elResetFilters.addEventListener("click", () => resetFilters(false));

if (elClearPeriod) {
  elClearPeriod.addEventListener("click", () => {
    if (state.period === "전체") return;
    state.period = "전체";
    render();
    scrollToTopInstant();
  });
}

if (elClearTag) {
  elClearTag.addEventListener("click", () => {
    if (state.tag === "전체" && state.subtag === "전체") return;
    state.tag = "전체";
    state.subtag = "전체";
    state.expandedTag = "";
    render();
    scrollToTopInstant();
  });
}

if (elClearPublisher) {
  elClearPublisher.addEventListener("click", () => {
    if (state.publisher === "전체") return;
    state.publisher = "전체";
    render();
    scrollToTopInstant();
  });
}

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
    state.tags = Array.isArray(data.tags) ? [...data.tags] : [];
    state.subtags =
      data.subtags && typeof data.subtags === "object" ? data.subtags : {};
    readStateFromUrl();
    elError.hidden = true;
    renderPeriodTabs();
    renderPublisherBar();
    renderTagBar();
    render();
  } catch (err) {
    console.error("Failed to load archive data:", err);
    elError.hidden = false;
  }
}

init();
