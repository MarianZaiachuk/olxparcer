const tg = window.Telegram?.WebApp || null;
const initData = tg?.initData || "";

const state = {
  authenticated: false,
  targets: [],
  regions: [],
  priorityRegion: "Івано-Франківськ",
  subscriber: null,
  favoriteIds: new Set(),
  selectedTarget: "",
  regionFilter: "",
  sortMode: "newest",
  searchQuery: "",
  activeTab: "deals",
};

function esc(value) {
  const div = document.createElement("div");
  div.textContent = value == null ? "" : String(value);
  return div.innerHTML;
}

function fmtPrice(val, currency = "UAH") {
  if (val == null) return "Договірна";
  const label = currency === "UAH" || currency === "грн" ? "грн" : currency;
  return `${Number(val).toLocaleString("uk-UA")} ${label}`;
}

function fmtRelativeTime(isoString) {
  if (!isoString) return "";
  const ms = Date.now() - new Date(isoString).getTime();
  if (Number.isNaN(ms) || ms < 0) return "";
  const mins = Math.floor(ms / 60000);
  if (mins < 2) return "щойно";
  if (mins < 60) return `${mins} хв тому`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours} год тому`;
  const days = Math.floor(hours / 24);
  return `${days} дн тому`;
}

function showToast(text) {
  const el = document.getElementById("toast");
  el.textContent = text;
  el.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 2200);
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (initData) headers["X-Telegram-Init-Data"] = initData;
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(path, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `HTTP ${res.status}`);
  }
  return data;
}

function shortTargetLabel(name) {
  const head = name.split("(")[0].split(":").pop().trim();
  return head.length > 22 ? `${head.slice(0, 22)}...` : head;
}

function openExternal(url) {
  if (!url) return;
  if (tg?.openLink) tg.openLink(url);
  else window.open(url, "_blank", "noopener,noreferrer");
}

function syncStatusPill() {
  const pill = document.getElementById("status-pill");
  if (state.authenticated && state.subscriber) {
    pill.textContent = state.subscriber.is_active ? "Активний" : "Пауза";
    pill.className = `pill ${state.subscriber.is_active ? "pill-gain" : "pill-neutral"}`;
  } else {
    pill.textContent = "24/7";
    pill.className = "pill pill-neutral";
  }
}

function switchTab(tabId) {
  state.activeTab = tabId;
  document.querySelectorAll(".tab-panel").forEach((el) => {
    el.classList.toggle("active", el.id === `tab-${tabId}`);
  });
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabId);
  });
  if (tabId === "favorites") loadFavorites();
}

function populateRegionSelects() {
  const optionsHtml = [
    `<option value="">🌐 Уся Україна</option>`,
    ...state.regions.map(
      (reg) => `<option value="${esc(reg)}">${esc(reg)}</option>`
    ),
  ].join("");

  const dealsSelect = document.getElementById("deals-region");
  const fltSelect = document.getElementById("flt-region");
  dealsSelect.innerHTML = optionsHtml;
  fltSelect.innerHTML = optionsHtml;

  dealsSelect.value = state.regionFilter || "";
  fltSelect.value = state.subscriber?.region_filter || "";
}

function renderTargetChips() {
  const root = document.getElementById("target-chips");
  const chips = [
    `<button type="button" class="chip ${state.selectedTarget === "" ? "active" : ""}" data-target="">Усі категорії</button>`,
    ...state.targets.map(
      (name) =>
        `<button type="button" class="chip ${state.selectedTarget === name ? "active" : ""}" data-target="${esc(name)}">${esc(shortTargetLabel(name))}</button>`
    ),
  ];
  root.innerHTML = chips.join("");
  root.querySelectorAll(".chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedTarget = btn.dataset.target || "";
      renderTargetChips();
      loadDeals();
    });
  });
}

function renderDealCard(deal, isFavList = false) {
  const offerId = deal.offer_id || deal.id;
  const saved = isFavList || state.favoriteIds.has(offerId) || deal.is_favorite;
  const thumb = deal.photo_url
    ? `<img src="${esc(deal.photo_url)}" alt="" class="deal-thumb" loading="lazy" />`
    : `<div class="deal-thumb">OLX</div>`;

  const badges = [];
  if (deal.city) {
    badges.push(
      `<span class="pill ${deal.is_local ? "pill-accent" : "pill-neutral"}">${esc(deal.city)}</span>`
    );
  }
  const rel = fmtRelativeTime(deal.first_seen_at || deal.added_at);
  if (rel) {
    badges.push(`<span class="pill pill-neutral">${esc(rel)}</span>`);
  }
  if (deal.is_price_drop && deal.price_drop_percent) {
    badges.push(`<span class="pill pill-gain">Знижка -${deal.price_drop_percent}%</span>`);
  }
  if (deal.discount_pct != null && deal.discount_pct >= 5) {
    badges.push(`<span class="pill pill-gain">Нижче ринку на ${deal.discount_pct}%</span>`);
  }

  let valuationHtml = "";
  if (deal.market_price != null) {
    const modelPrefix = deal.model_label ? `${esc(deal.model_label)} · ` : "";
    const sampleNote = deal.market_sample_count ? ` (${deal.market_sample_count} шт.)` : "";
    const rightText =
      deal.estimated_profit > 0
        ? `Профіт +${fmtPrice(deal.estimated_profit, deal.currency)}`
        : esc(deal.liquidity_label || "");
    valuationHtml = `<div class="deal-valuation">
      <span>${modelPrefix}Ринок${sampleNote}: ~${fmtPrice(deal.market_price, deal.currency)}</span>
      <span>${rightText}</span>
    </div>`;
  } else if (deal.model_label) {
    valuationHtml = `<div class="deal-valuation">
      <span>${esc(deal.model_label)}</span>
      <span>Збір ринку (${deal.market_sample_count || 0}/3)</span>
    </div>`;
  }

  const oldPriceHtml =
    deal.old_price && deal.price && deal.old_price > deal.price
      ? `<span class="deal-old-price tabular">${fmtPrice(deal.old_price, deal.currency)}</span>`
      : "";

  return `
    <article class="deal-card">
      <div class="deal-main">
        ${thumb}
        <div class="deal-body">
          <div class="deal-title">${esc(deal.title)}</div>
          <div class="deal-price-row">
            <span class="deal-price tabular">${fmtPrice(deal.price, deal.currency)}</span>
            ${oldPriceHtml}
          </div>
          <div class="deal-meta">${badges.join("")}</div>
        </div>
      </div>
      ${valuationHtml}
      <div class="deal-actions">
        <button type="button" class="btn-primary open-olx-btn" data-url="${esc(deal.url)}">Відкрити на OLX</button>
        <button type="button" class="btn-secondary btn-fav ${saved ? "saved" : ""}" data-id="${offerId}">
          ${saved ? "★" : "☆"}
        </button>
      </div>
    </article>
  `;
}

function attachCardEvents(container, isFavList = false) {
  container.querySelectorAll(".open-olx-btn").forEach((btn) => {
    btn.addEventListener("click", () => openExternal(btn.dataset.url));
  });
  container.querySelectorAll(".btn-fav").forEach((btn) => {
    btn.addEventListener("click", () => toggleFavorite(Number(btn.dataset.id), isFavList));
  });
}

async function loadDeals() {
  const listEl = document.getElementById("deals-list");
  const params = new URLSearchParams({ limit: "40", sort: state.sortMode });
  if (state.searchQuery.trim()) params.set("q", state.searchQuery.trim());
  if (state.selectedTarget) params.set("target", state.selectedTarget);
  if (state.regionFilter) params.set("region", state.regionFilter);

  try {
    const data = await apiFetch(`/api/deals?${params.toString()}`);
    if (!data.deals.length) {
      const msg =
        state.sortMode === "best"
          ? "Для вибраних фільтрів поки недостатньо вигідних угод із підтвердженою ринковою ціною. Переключіться на «Найновіші» або розширте регіон."
          : state.sortMode === "drops"
          ? "Свіжих знижень цін у цьому регіоні поки немає. Моніторинг триває."
          : "За вибраними параметрами угод поки немає. Моніторинг автоматично оновлює базу щохвилини.";
      listEl.innerHTML = `<div class="empty-state">${msg}</div>`;
      return;
    }
    listEl.innerHTML = data.deals.map((d) => renderDealCard(d, false)).join("");
    attachCardEvents(listEl, false);
  } catch (err) {
    listEl.innerHTML = `<div class="empty-state">Помилка завантаження: ${esc(err.message)}</div>`;
  }
}

async function loadFavorites() {
  const listEl = document.getElementById("favorites-list");
  if (!state.authenticated) {
    listEl.innerHTML = `<div class="empty-state">Персональне обране синхронізується лише при відкритті Mini App усередині Telegram-бота.</div>`;
    return;
  }
  try {
    const data = await apiFetch("/api/favorites");
    state.favoriteIds = new Set(data.favorites.map((item) => item.offer_id));
    if (!data.favorites.length) {
      listEl.innerHTML = `<div class="empty-state">Ваш список обраного порожній. Натисніть ☆ на будь-якій угоді, щоб зберегти її.</div>`;
      return;
    }
    listEl.innerHTML = data.favorites.map((f) => renderDealCard(f, true)).join("");
    attachCardEvents(listEl, true);
  } catch (err) {
    listEl.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
  }
}

async function toggleFavorite(offerId, refreshFavList = false) {
  if (!state.authenticated) {
    showToast("Відкрийте через Telegram, щоб зберігати обране");
    return;
  }
  const isSaved = state.favoriteIds.has(offerId);
  try {
    if (isSaved) {
      await apiFetch(`/api/favorites/${offerId}`, { method: "DELETE" });
      state.favoriteIds.delete(offerId);
      showToast("Видалено з обраного");
    } else {
      await apiFetch(`/api/favorites/${offerId}`, { method: "POST" });
      state.favoriteIds.add(offerId);
      showToast("Додано в обране");
    }
    tg?.HapticFeedback?.impactOccurred?.("light");
    if (refreshFavList) await loadFavorites();
    else await loadDeals();
  } catch (err) {
    showToast(err.message);
  }
}

async function runAnalytics(query) {
  const targetEl = document.getElementById("analytics-result");
  const clean = (query || "").trim();
  if (clean.length < 2) {
    targetEl.innerHTML = `<div class="empty-state">Введіть щонайменше 2 символи для пошуку статистики.</div>`;
    return;
  }
  try {
    const data = await apiFetch(`/api/stats?q=${encodeURIComponent(clean)}`);
    if (!data.found || !data.stats) {
      targetEl.innerHTML = `<div class="empty-state">За запитом «${esc(clean)}» ще замало пропозицій у базі для статистичної вибірки.</div>`;
      return;
    }
    const s = data.stats;
    targetEl.innerHTML = `
      <div class="analytics-grid">
        <div class="metric-card">
          <div class="metric-label">Медіанна ціна (${s.sample_count} шт.)</div>
          <div class="metric-value tabular">${fmtPrice(s.median_price)}</div>
        </div>
        <div class="metric-card">
          <div class="metric-label">Рекоменд. викуп до</div>
          <div class="metric-value tabular" style="color: var(--gain)">${fmtPrice(s.target_buy_price)}</div>
        </div>
        <div class="metric-card">
          <div class="metric-label">Швидкий перепродаж</div>
          <div class="metric-value tabular">${fmtPrice(s.quick_resale_price)}</div>
        </div>
        <div class="metric-card">
          <div class="metric-label">Потенційний профіт</div>
          <div class="metric-value tabular">+${fmtPrice(s.estimated_profit)}</div>
        </div>
        <div class="metric-card">
          <div class="metric-label">Діапазон цін</div>
          <div class="metric-value tabular" style="font-size: 14px">${Number(s.min_price).toLocaleString("uk-UA")} - ${Number(s.max_price).toLocaleString("uk-UA")} грн</div>
        </div>
        <div class="metric-card">
          <div class="metric-label">Ліквідність</div>
          <div class="metric-value" style="font-size: 14px">${esc(s.liquidity_label || "")}</div>
        </div>
      </div>
    `;
  } catch (err) {
    targetEl.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
  }
}

function renderFilters() {
  const sub = state.subscriber || {
    is_active: true,
    region_filter: null,
    min_discount: 0,
    selected_targets: null,
  };
  document.getElementById("flt-active").checked = Boolean(sub.is_active);
  document.getElementById("flt-region").value = sub.region_filter || "";

  const discVal = Number(sub.min_discount || 0);
  document.querySelectorAll("#flt-discount button").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.disc) === discVal);
  });

  const activeTargets = sub.selected_targets === null ? state.targets : sub.selected_targets;
  const targetsEl = document.getElementById("flt-targets");
  targetsEl.innerHTML = state.targets
    .map((name) => {
      const enabled = activeTargets.includes(name);
      return `<button type="button" class="target-pill ${enabled ? "active" : ""}" data-target="${esc(name)}">${enabled ? "✓ " : ""}${esc(shortTargetLabel(name))}</button>`;
    })
    .join("");

  targetsEl.querySelectorAll(".target-pill").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const name = btn.dataset.target;
      const baseList = sub.selected_targets === null ? [...state.targets] : [...sub.selected_targets];
      const nextList = baseList.includes(name) ? baseList.filter((item) => item !== name) : [...baseList, name];
      await savePreferences({ selected_targets: nextList });
    });
  });
}

async function savePreferences(patch) {
  if (!state.authenticated) {
    showToast("Налаштування доступні всередині Telegram");
    renderFilters();
    return;
  }
  try {
    const res = await apiFetch("/api/preferences", {
      method: "PUT",
      body: JSON.stringify(patch),
    });
    state.subscriber = res.subscriber;
    syncStatusPill();
    renderFilters();
    tg?.HapticFeedback?.selectionChanged?.();
    showToast("Фільтри збережено");
  } catch (err) {
    showToast(err.message);
  }
}

async function bootstrap() {
  if (tg) {
    tg.ready();
    tg.expand();
  }

  try {
    const data = await apiFetch("/api/bootstrap");
    state.authenticated = Boolean(data.authenticated);
    state.targets = data.targets || [];
    state.regions = data.regions || [];
    state.priorityRegion = data.priority_region || "Івано-Франківськ";
    state.subscriber = data.subscriber || null;
    state.favoriteIds = new Set(data.favorite_ids || []);
    if (state.subscriber?.region_filter) {
      state.regionFilter = state.subscriber.region_filter;
    }

    const subTitle = `${data.stats.total_offers} оголошень у базі · ${data.stats.active_subscribers} підписників`;
    document.getElementById("header-subtitle").textContent = subTitle;
    syncStatusPill();
    if (!state.authenticated) {
      document.getElementById("preview-banner").classList.remove("hidden");
    }

    populateRegionSelects();
    renderTargetChips();
    renderFilters();
    await loadDeals();
    await runAnalytics("iphone 14");
  } catch (err) {
    document.getElementById("header-subtitle").textContent = `Помилка з'єднання: ${err.message}`;
  }
}

function bindEvents() {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.querySelectorAll("#deals-sort button").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.sortMode = btn.dataset.sort;
      document.querySelectorAll("#deals-sort button").forEach((b) => {
        b.classList.toggle("active", b.dataset.sort === state.sortMode);
      });
      loadDeals();
    });
  });

  let searchTimer = null;
  document.getElementById("deals-search").addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadDeals, 220);
  });

  document.getElementById("deals-region").addEventListener("change", (e) => {
    state.regionFilter = e.target.value;
    loadDeals();
  });

  document.getElementById("stats-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runAnalytics(document.getElementById("stats-input").value);
  });

  document.querySelectorAll(".quick-model").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("stats-input").value = btn.dataset.model;
      runAnalytics(btn.dataset.model);
    });
  });

  document.getElementById("flt-active").addEventListener("change", (e) => {
    savePreferences({ is_active: e.target.checked });
  });

  document.getElementById("flt-region").addEventListener("change", (e) => {
    const chosen = e.target.value;
    state.regionFilter = chosen;
    document.getElementById("deals-region").value = chosen;
    savePreferences({ region_filter: chosen });
    loadDeals();
  });

  document.querySelectorAll("#flt-discount button").forEach((btn) => {
    btn.addEventListener("click", () => {
      savePreferences({ min_discount: Number(btn.dataset.disc) });
    });
  });

  document.getElementById("flt-reset").addEventListener("click", () => {
    state.regionFilter = "";
    document.getElementById("deals-region").value = "";
    savePreferences({ reset: true });
    loadDeals();
  });
}

bindEvents();
bootstrap();
