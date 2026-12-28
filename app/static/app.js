/* app.js — Plain JS client for ShopList (zero frameworks, zero external APIs) */

(() => {
  "use strict";

  const POLL_INTERVAL_MS = 10000;
  const LAST_CART_KEY = "shoplist_last_cart";
  const USER_LABEL_KEY = "shoplist_user_label";

  const state = {
    tab: "list",
    category: "All",
    active: [],
    bought: [],
    staples: [],
    stats: {
      active_count: 0,
      now_count: 0,
      wait_count: 0,
      est_total: 0,
      priced_count: 0,
      unpriced_count: 0,
      is_incomplete: false,
      free_delivery_threshold: 299,
    },
    boughtOpen: false,
    ordersPending: [],
    ordersCompleted: [],
    ordersFilter: "pending",
    topupCart: parseFloat(localStorage.getItem(LAST_CART_KEY) || "") || 0,
    topupThreshold: 299,
    topupData: null,
    topupSelected: new Set(),
    toastTimer: null,
    sheetMode: null, // 'add-item' | 'edit-item' | 'add-staple'
    sheetItemId: null,
    sheetUrgency: "wait",
    pollTimer: null,
    thresholdSaveTimer: null,
    autocompleteTimer: null,
    autocompleteItems: [],
    lastVersion: null,
    lastSyncedAt: null,
    username: "",
    actorLabel: localStorage.getItem(USER_LABEL_KEY) || "",
  };

  // ── DOM Helpers ────────────────────────────────────────────
  const $ = (id) => document.getElementById(id);

  function fmtRupee(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return null;
    const n = Number(val);
    return Number.isInteger(n) ? `₹${n}` : `₹${n.toFixed(2).replace(/\.00$/, "")}`;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getEffectiveActor() {
    return (state.actorLabel || state.username || "").trim();
  }

  function updateActorPill() {
    const lbl = getEffectiveActor();
    $("actor-label").textContent = lbl ? lbl : "Set name";
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    const actor = getEffectiveActor();
    if (actor) headers["X-User-Label"] = actor;
    const res = await fetch(path, Object.assign({}, opts, { headers, credentials: "same-origin" }));
    if (res.status === 401 && path !== "/api/login") {
      showLogin();
      throw new Error("Unauthorized");
    }
    const contentType = res.headers.get("content-type") || "";
    const data = contentType.includes("application/json") ? await res.json() : await res.text();
    if (!res.ok) {
      const msg = (data && data.detail) ? data.detail : `Request failed (${res.status})`;
      throw new Error(msg);
    }
    return data;
  }

  // ── Toast / Undo ───────────────────────────────────────────
  function showToast(message, { actionLabel = null, onAction = null, kind = "ok", duration = 6500 } = {}) {
    const el = $("toast");
    const msgEl = $("toast-msg");
    const btn = $("toast-action");

    clearTimeout(state.toastTimer);
    el.className = "toast" + (kind === "warn" ? " warn" : kind === "err" ? " err" : "");
    msgEl.textContent = message;

    if (actionLabel && typeof onAction === "function") {
      btn.textContent = actionLabel;
      btn.classList.remove("hidden");
      btn.onclick = async () => {
        hideToast();
        await onAction();
      };
    } else {
      btn.classList.add("hidden");
      btn.onclick = null;
    }

    state.toastTimer = setTimeout(hideToast, duration);
  }

  function hideToast() {
    clearTimeout(state.toastTimer);
    $("toast").classList.add("hidden");
  }

  function setSyncIndicator(mode) {
    const dot = $("sync-dot");
    const txt = $("sync-status");
    dot.classList.remove("syncing", "offline");
    if (mode === "syncing") {
      dot.classList.add("syncing");
      txt.textContent = "Syncing…";
    } else if (mode === "offline") {
      dot.classList.add("offline");
      txt.textContent = "Offline";
    } else {
      state.lastSyncedAt = new Date();
      txt.textContent = "Live · Synced";
    }
  }

  // ── Auth Views ─────────────────────────────────────────────
  function showLogin() {
    clearInterval(state.pollTimer);
    $("app-shell").classList.add("hidden");
    $("login-view").classList.remove("hidden");
    $("login-pass").value = "";
    $("login-error").classList.add("hidden");
  }

  function showApp(username) {
    state.username = username || "";
    updateActorPill();
    $("login-view").classList.add("hidden");
    $("app-shell").classList.remove("hidden");
    startPolling();
  }

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("login-error");
    errEl.classList.add("hidden");
    try {
      const data = await api("/api/login", {
        method: "POST",
        body: JSON.stringify({
          username: $("login-user").value.trim(),
          password: $("login-pass").value,
        }),
      });
      showApp(data.username);
      await refreshAll();
    } catch (err) {
      errEl.textContent = err.message || "Login failed";
      errEl.classList.remove("hidden");
    }
  });

  $("btn-logout").addEventListener("click", async () => {
    try {
      await api("/api/logout", { method: "POST" });
    } catch (_) { /* ignore */ }
    showLogin();
  });

  $("btn-set-label").addEventListener("click", () => {
    const current = state.actorLabel || "";
    const entered = prompt("Display name shown on items you add (saved on this device):", current);
    if (entered === null) return;
    const clean = entered.trim().slice(0, 32);
    state.actorLabel = clean;
    if (clean) {
      localStorage.setItem(USER_LABEL_KEY, clean);
      showToast(`New items will show as added by "${clean}"`, { duration: 3500 });
    } else {
      localStorage.removeItem(USER_LABEL_KEY);
      showToast("Reset display name to login account", { duration: 3000 });
    }
    updateActorPill();
  });

  // ── Tab Navigation ─────────────────────────────────────────
  function switchTab(tab) {
    state.tab = tab;
    hideTypeahead();
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    $("view-list").classList.toggle("hidden", tab !== "list");
    $("view-staples").classList.toggle("hidden", tab !== "staples");
    $("view-topup").classList.toggle("hidden", tab !== "topup");
    $("view-orders").classList.toggle("hidden", tab !== "orders");

    if (tab === "staples") loadStaples();
    if (tab === "topup") loadTopup();
    if (tab === "orders") loadOrders();
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  // ── Data Loading & Auto-Sync ───────────────────────────────
  async function loadItems({ quiet = false } = {}) {
    if (!quiet) setSyncIndicator("syncing");
    try {
      const qs = state.category && state.category !== "All"
        ? `?category=${encodeURIComponent(state.category)}`
        : "";
      const data = await api(`/api/items${qs}`);
      state.active = data.active || [];
      state.bought = data.bought || [];
      state.stats = data.stats || state.stats;
      if (typeof data.version === "number") state.lastVersion = data.version;
      if (state.stats.free_delivery_threshold != null && document.activeElement !== $("topup-threshold")) {
        state.topupThreshold = Number(state.stats.free_delivery_threshold);
        $("topup-threshold").value = String(state.topupThreshold);
        updatePresetChips();
      }
      renderList();
      setSyncIndicator("ok");
    } catch (err) {
      if (err.message !== "Unauthorized") setSyncIndicator("offline");
    }
  }

  async function loadStaples() {
    try {
      const data = await api("/api/staples");
      state.staples = data.staples || [];
      renderStaples();
    } catch (_) { /* ignore */ }
  }

  async function loadTopup() {
    try {
      const cartVal = Math.max(0, Number($("topup-cart").value) || 0);
      const targetVal = Math.max(0, Number($("topup-threshold").value) || state.topupThreshold);
      const selectedParam = Array.from(state.topupSelected).join(",");
      const qs = new URLSearchParams({
        cart: String(cartVal),
        threshold: String(targetVal),
      });
      if (selectedParam) qs.set("selected", selectedParam);

      const data = await api(`/api/topup?${qs.toString()}`);
      state.topupData = data;
      state.topupCart = data.cart;
      state.topupThreshold = data.threshold;

      // Drop selected IDs that are no longer on the list
      const validIds = new Set((data.suggestions || []).map((i) => i.id));
      for (const id of Array.from(state.topupSelected)) {
        if (!validIds.has(id)) state.topupSelected.delete(id);
      }
      renderTopup();
    } catch (_) { /* ignore */ }
  }

  async function refreshAll() {
    await Promise.all([loadItems(), loadStaples(), loadOrders()]);
    if (state.tab === "topup") await loadTopup();
  }

  async function checkForRemoteUpdates() {
    if (document.visibilityState !== "visible") return;
    if (state.sheetMode) return; // Don't clobber active edits
    try {
      const res = await api("/api/version");
      if (state.lastVersion !== null && res.version !== state.lastVersion) {
        state.lastVersion = res.version;
        await Promise.all([loadItems({ quiet: true }), loadOrders()]);
        if (state.tab === "staples") await loadStaples();
        if (state.tab === "topup") await loadTopup();
      } else {
        state.lastVersion = res.version;
        setSyncIndicator("ok");
      }
    } catch (err) {
      if (err.message !== "Unauthorized") setSyncIndicator("offline");
    }
  }

  function startPolling() {
    clearInterval(state.pollTimer);
    state.pollTimer = setInterval(checkForRemoteUpdates, POLL_INTERVAL_MS);
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && !$("app-shell").classList.contains("hidden")) {
      checkForRemoteUpdates();
    }
  });

  // ── Render: Main List ──────────────────────────────────────
  function renderPriceTag(val, prefix = "") {
    const formatted = fmtRupee(val);
    if (!formatted) {
      return `<div class="item-price no-price">no price</div>`;
    }
    return `<div class="item-price">${escapeHtml(prefix + formatted)}</div>`;
  }

  function renderItemCard(item, { bought = false } = {}) {
    const isNow = item.urgency === "now" && !bought;
    const cls = ["item-card", isNow ? "now" : "", bought ? "bought" : ""].filter(Boolean).join(" ");
    const metaParts = [];
    if (isNow) metaParts.push(`<span class="pill-tag now">Now</span>`);
    if (item.category) metaParts.push(`<span class="pill-tag">${escapeHtml(item.category)}</span>`);
    if (item.quantity) metaParts.push(`<span>${escapeHtml(item.quantity)}</span>`);
    if (item.added_by) metaParts.push(`<span class="added-by-tag">by ${escapeHtml(item.added_by)}</span>`);

    if (bought) {
      return `
        <div class="${cls}" data-id="${item.id}">
          <div class="item-tap-area" style="cursor:default;">
            <div class="check-ring">✓</div>
            <div class="item-body">
              <div class="item-name">${escapeHtml(item.name)}</div>
              <div class="item-meta">${metaParts.join("")}</div>
            </div>
            ${renderPriceTag(item.approx_price)}
          </div>
          <button class="readd-btn" type="button" data-action="unbuy" data-id="${item.id}">Re-add</button>
        </div>
      `;
    }

    return `
      <div class="${cls}" data-id="${item.id}">
        <button class="item-tap-area" type="button" data-action="buy" data-id="${item.id}" aria-label="Mark ${escapeHtml(item.name)} as bought">
          <div class="check-ring"></div>
          <div class="item-body">
            <div class="item-name">${escapeHtml(item.name)}</div>
            <div class="item-meta">${metaParts.join("")}</div>
          </div>
          ${renderPriceTag(item.approx_price)}
        </button>
        <button class="edit-btn" type="button" data-action="edit" data-id="${item.id}" aria-label="Edit ${escapeHtml(item.name)}">
          <svg viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>
        </button>
      </div>
    `;
  }

  function renderList() {
    const s = state.stats || {};
    $("stat-total").textContent = String(s.active_count ?? 0);
    $("stat-now").textContent = String(s.now_count ?? 0);
    const hasPriced = (s.priced_count ?? 0) > 0;
    $("stat-price").textContent = s.active_count > 0 && !hasPriced
      ? "no price"
      : (fmtRupee(s.est_total ?? 0) || "₹0");

    const incNote = $("list-incomplete-note");
    if (s.is_incomplete && (s.unpriced_count ?? 0) > 0) {
      incNote.textContent = `Estimate incomplete · ${s.unpriced_count} ${s.unpriced_count === 1 ? "item has" : "items have"} no price`;
      incNote.classList.remove("hidden");
    } else {
      incNote.classList.add("hidden");
    }

    const freeHint = $("list-free-hint");
    const target = Number(s.free_delivery_threshold ?? 0);
    if ((s.active_count ?? 0) > 0 && target > 0) {
      const rem = Number(s.remaining_for_free_delivery ?? Math.max(0, target - (s.est_total ?? 0)));
      const est = fmtRupee(s.est_total ?? 0) || "₹0";
      const tgt = fmtRupee(target) || "₹0";
      if (rem > 0) {
        freeHint.className = "list-free-hint";
        freeHint.innerHTML = `<span>Free delivery at ${escapeHtml(tgt)} (${escapeHtml(est)} on list)</span><strong>${escapeHtml(fmtRupee(rem))} more to add</strong>`;
      } else {
        freeHint.className = "list-free-hint reached";
        freeHint.innerHTML = `<span>Free delivery target (${escapeHtml(tgt)}) reached</span><strong>${escapeHtml(est)} on list ✓</strong>`;
      }
      freeHint.classList.remove("hidden");
    } else {
      freeHint.classList.add("hidden");
    }

    const container = $("list-content");
    const nowItems = state.active.filter((i) => i.urgency === "now");
    const waitItems = state.active.filter((i) => i.urgency !== "now");

    let html = "";
    if (!state.active.length) {
      const filterMsg = state.category !== "All" ? ` in ${escapeHtml(state.category)}` : "";
      html = `
        <div class="empty-card">
          <strong>Nothing to buy${filterMsg}</strong>
          <p>Type an item (or several separated by commas) above, or tap Staples for frequent items.</p>
        </div>
      `;
    } else {
      if (nowItems.length) {
        html += `
          <div class="section-head" style="margin-bottom:8px;">
            <span class="section-label urgent">Now · Urgent</span>
            <span class="section-count">${nowItems.length} ${nowItems.length === 1 ? "item" : "items"}</span>
          </div>
          <div class="item-list" style="margin-bottom:12px;">
            ${nowItems.map((i) => renderItemCard(i)).join("")}
          </div>
        `;
      }
      if (waitItems.length) {
        html += `
          <div class="section-head" style="margin-bottom:8px;">
            <span class="section-label">Can Wait</span>
            <span class="section-count">${waitItems.length} ${waitItems.length === 1 ? "item" : "items"}</span>
          </div>
          <div class="item-list">
            ${waitItems.map((i) => renderItemCard(i)).join("")}
          </div>
        `;
      }
    }
    container.innerHTML = html;

    // Show quick order actions whenever there are active items
    $("list-order-bar").classList.toggle("hidden", !state.active.length);

    // Recently bought drawer
    const drawer = $("bought-drawer");
    if (state.bought.length) {
      drawer.classList.remove("hidden");
      $("bought-drawer-label").textContent = `Recently Bought (${state.bought.length})`;
      $("bought-drawer-chevron").textContent = state.boughtOpen ? "Hide ▴" : "Show ▾";
      $("bought-panel").classList.toggle("hidden", !state.boughtOpen);
      $("bought-list").innerHTML = state.bought.map((i) => renderItemCard(i, { bought: true })).join("");
    } else {
      drawer.classList.add("hidden");
      state.boughtOpen = false;
    }
  }

  $("list-content").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const id = Number(btn.dataset.id);
    const item = state.active.find((i) => i.id === id);
    if (!item) return;

    if (btn.dataset.action === "buy") {
      await markBought(item, true);
    } else if (btn.dataset.action === "edit") {
      openSheet("edit-item", item);
    }
  });

  $("bought-list").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-action='unbuy']");
    if (!btn) return;
    const id = Number(btn.dataset.id);
    const item = state.bought.find((i) => i.id === id);
    if (!item) return;
    await markBought(item, false);
  });

  $("btn-toggle-bought").addEventListener("click", () => {
    state.boughtOpen = !state.boughtOpen;
    renderList();
  });

  $("btn-clear-bought").addEventListener("click", async () => {
    if (!confirm("Clear all recently bought items?")) return;
    try {
      await api("/api/items/bought", { method: "DELETE" });
      await loadItems();
      showToast("Cleared bought history");
    } catch (err) {
      showToast(err.message, { kind: "err" });
    }
  });

  async function markBought(item, bought) {
    try {
      await api(`/api/items/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify({ bought }),
      });
      await loadItems({ quiet: true });
      if (bought) {
        showToast(`Marked "${item.name}" as bought`, {
          actionLabel: "Undo",
          onAction: async () => {
            await api(`/api/items/${item.id}`, {
              method: "PATCH",
              body: JSON.stringify({ bought: false }),
            });
            await loadItems({ quiet: true });
          },
        });
      } else {
        showToast(`Re-added "${item.name}" to list`);
      }
      if (state.tab === "staples") loadStaples();
    } catch (err) {
      showToast(err.message, { kind: "err" });
    }
  }

  // Category chips
  $("category-chips").addEventListener("click", (e) => {
    const chip = e.target.closest("[data-cat]");
    if (!chip) return;
    state.category = chip.dataset.cat;
    document.querySelectorAll("#category-chips .chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.cat === state.category);
    });
    loadItems({ quiet: true });
  });

  // ── Quick Add, Multi-Add & Local Offline Autocomplete ──────
  const quickInput = $("quick-input");
  const typeahead = $("typeahead");

  function getTrailingToken(raw) {
    const idx = raw.lastIndexOf(",");
    return idx === -1 ? raw.trim() : raw.slice(idx + 1).trim();
  }

  function removeTrailingToken(raw) {
    const idx = raw.lastIndexOf(",");
    if (idx === -1) return "";
    return raw.slice(0, idx + 1) + " ";
  }

  function hideTypeahead() {
    typeahead.classList.add("hidden");
    typeahead.classList.remove("docked");
    typeahead.style.bottom = "";
  }

  function positionTypeahead() {
    if (typeahead.classList.contains("hidden")) return;
    const vv = window.visualViewport;
    // When mobile software keyboard is open (visualViewport significantly shorter),
    // dock suggestions cleanly right above the keyboard.
    if (vv && window.innerHeight - vv.height > 120 && document.activeElement === quickInput) {
      const keyboardOffset = Math.max(0, window.innerHeight - (vv.height + vv.offsetTop));
      typeahead.classList.add("docked");
      typeahead.style.bottom = `${keyboardOffset + 8}px`;
    } else {
      typeahead.classList.remove("docked");
      typeahead.style.bottom = "";
    }
  }

  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", positionTypeahead);
    window.visualViewport.addEventListener("scroll", positionTypeahead);
  }

  function renderTypeahead(suggestions) {
    state.autocompleteItems = suggestions || [];
    if (!state.autocompleteItems.length) {
      hideTypeahead();
      return;
    }

    typeahead.innerHTML = state.autocompleteItems.map((s, idx) => {
      const badges = [];
      if (s.is_staple) badges.push(`<span class="pill-tag staple">Staple</span>`);
      if (s.on_list) badges.push(`<span class="pill-tag already">Already added</span>`);

      const subParts = [];
      if (s.category) subParts.push(escapeHtml(s.category));
      if (s.quantity) subParts.push(escapeHtml(s.quantity));
      subParts.push(s.approx_price != null ? fmtRupee(s.approx_price) : "no price");
      if (s.matched_alias) subParts.push(`aka ${escapeHtml(s.matched_alias)}`);

      return `
        <button class="typeahead-row" type="button" role="option" data-ac-idx="${idx}">
          <div class="typeahead-main">
            <div class="typeahead-title">${escapeHtml(s.name)} ${badges.join("")}</div>
            <div class="typeahead-sub">${subParts.join(" · ")}</div>
          </div>
          <span class="typeahead-meta ${s.on_list ? "added" : ""}">${s.on_list ? "On list" : "Add +"}</span>
        </button>
      `;
    }).join("");

    typeahead.classList.remove("hidden");
    positionTypeahead();
  }

  async function fetchAutocomplete() {
    const token = getTrailingToken(quickInput.value);
    if (!token) {
      hideTypeahead();
      return;
    }
    try {
      const data = await api(`/api/autocomplete?q=${encodeURIComponent(token)}`);
      // Guard against stale response after user kept typing
      if (getTrailingToken(quickInput.value) !== token) return;
      renderTypeahead(data.suggestions || []);
    } catch (_) {
      hideTypeahead();
    }
  }

  quickInput.addEventListener("input", () => {
    clearTimeout(state.autocompleteTimer);
    state.autocompleteTimer = setTimeout(fetchAutocomplete, 90);
  });

  quickInput.addEventListener("focus", () => {
    if (getTrailingToken(quickInput.value)) fetchAutocomplete();
    setTimeout(positionTypeahead, 120);
  });

  quickInput.addEventListener("blur", () => {
    setTimeout(hideTypeahead, 180);
  });

  // Use pointerdown so tap registers cleanly before input blur on iOS Safari
  typeahead.addEventListener("pointerdown", async (e) => {
    const row = e.target.closest("[data-ac-idx]");
    if (!row) return;
    e.preventDefault();
    const s = state.autocompleteItems[Number(row.dataset.acIdx)];
    if (!s) return;

    quickInput.value = removeTrailingToken(quickInput.value);
    hideTypeahead();

    try {
      const payload = {
        name: s.name,
        category: s.category,
        quantity: s.quantity,
        approx_price: s.approx_price,
        urgency: s.urgency || "wait",
      };
      const data = await api("/api/items", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      await Promise.all([loadItems({ quiet: true }), loadStaples()]);
      if (data.already_exists) {
        showToast(`"${s.name}" is already on your list`, {
          kind: "warn",
          actionLabel: "Edit",
          onAction: () => openSheet("edit-item", data.item),
        });
      } else {
        const priceNote = s.approx_price != null ? ` (${fmtRupee(s.approx_price)})` : " (no price)";
        showToast(`Added "${s.name}"${priceNote}`, {
          actionLabel: "Details",
          onAction: () => openSheet("edit-item", data.item),
          duration: 4500,
        });
      }
    } catch (err) {
      showToast(err.message, { kind: "err" });
    }
  });

  $("quick-add-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const raw = quickInput.value.trim();
    if (!raw) {
      quickInput.focus();
      return;
    }
    hideTypeahead();

    const body = { name: raw };
    if (state.category !== "All") body.category = state.category;

    try {
      const data = await api("/api/items", {
        method: "POST",
        body: JSON.stringify(body),
      });
      quickInput.value = "";
      await Promise.all([loadItems({ quiet: true }), loadStaples()]);

      const added = data.added || (data.already_exists ? [] : [data.item]);
      const dups = data.duplicates || (data.already_exists ? [data.item] : []);

      if (added.length === 1 && dups.length === 0) {
        const it = added[0];
        const priceNote = it.approx_price != null ? ` · ${fmtRupee(it.approx_price)}` : " · no price";
        showToast(`Added "${it.name}"${priceNote}`, {
          actionLabel: "Details",
          onAction: () => openSheet("edit-item", it),
          duration: 5000,
        });
      } else if (added.length === 0 && dups.length > 0) {
        const names = dups.map((d) => d.name).join(", ");
        showToast(`Already added: ${names}`, {
          kind: "warn",
          actionLabel: dups.length === 1 ? "Edit" : null,
          onAction: dups.length === 1 ? () => openSheet("edit-item", dups[0]) : null,
        });
      } else {
        const parts = [`Added ${added.length} ${added.length === 1 ? "item" : "items"}`];
        if (dups.length) parts.push(`${dups.length} already on list (${dups.map((d) => d.name).join(", ")})`);
        showToast(parts.join(" · "), { kind: dups.length ? "warn" : "ok" });
      }
    } catch (err) {
      showToast(err.message, { kind: "err" });
    }
  });

  $("btn-open-add-sheet").addEventListener("click", () => {
    hideTypeahead();
    const draftName = getTrailingToken(quickInput.value);
    openSheet("add-item", {
      name: draftName,
      category: state.category !== "All" ? state.category : "Other",
      urgency: "wait",
    });
  });

  // ── Render: Staples ────────────────────────────────────────
  function renderStaples() {
    const q = ($("staples-search").value || "").trim().toLowerCase();
    const items = q
      ? state.staples.filter((s) => s.name.toLowerCase().includes(q) || s.category.toLowerCase().includes(q))
      : state.staples;

    const wrap = $("staples-content");
    if (!items.length) {
      wrap.innerHTML = `
        <div class="empty-card">
          <strong>${q ? "No matching staples" : "No staples saved yet"}</strong>
          <p>${q ? "Try a different search." : "Tap + New above or save any item as a staple from its edit sheet."}</p>
        </div>
      `;
      return;
    }

    wrap.innerHTML = `
      <div class="staples-grid">
        ${items.map((s) => {
          const price = s.approx_price != null ? fmtRupee(s.approx_price) : "no price";
          return `
            <div class="staple-card ${s.on_list ? "on-list" : ""}">
              <div class="staple-top">
                <div class="staple-name">${escapeHtml(s.name)}</div>
                <button class="staple-del" type="button" data-staple-del="${s.id}" aria-label="Delete ${escapeHtml(s.name)}">×</button>
              </div>
              <div class="staple-bottom">
                <span class="staple-meta">${escapeHtml(price)}${s.quantity ? ` · ${escapeHtml(s.quantity)}` : ""}</span>
                <button class="staple-add-btn" type="button" data-staple-add="${s.id}">
                  ${s.on_list ? "ADDED" : "+"}
                </button>
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `;
  }

  $("staples-search").addEventListener("input", renderStaples);
  $("btn-new-staple").addEventListener("click", () => openSheet("add-staple", {}));

  $("staples-content").addEventListener("click", async (e) => {
    const addBtn = e.target.closest("[data-staple-add]");
    if (addBtn) {
      await addFromStaple(Number(addBtn.dataset.stapleAdd));
      return;
    }
    const delBtn = e.target.closest("[data-staple-del]");
    if (delBtn) {
      const id = Number(delBtn.dataset.stapleDel);
      const staple = state.staples.find((s) => s.id === id);
      if (!staple || !confirm(`Remove "${staple.name}" from Staples?`)) return;
      try {
        await api(`/api/staples/${id}`, { method: "DELETE" });
        await loadStaples();
        showToast(`Removed "${staple.name}" from Staples`);
      } catch (err) {
        showToast(err.message, { kind: "err" });
      }
    }
  });

  async function addFromStaple(id) {
    try {
      const data = await api(`/api/staples/${id}/add`, { method: "POST" });
      await Promise.all([loadItems({ quiet: true }), loadStaples()]);
      if (data.already_exists) {
        showToast(`"${data.item.name}" is already on your list`, { kind: "warn", duration: 3500 });
      } else {
        showToast(`Added "${data.item.name}" from Staples`, { duration: 3500 });
      }
    } catch (err) {
      showToast(err.message, { kind: "err" });
    }
  }

  // ── Render: Top Up (strictly uses calculated API values) ───
  $("topup-cart").value = state.topupCart ? String(state.topupCart) : "";

  function updatePresetChips() {
    const t = Math.round(Number($("topup-threshold").value) || state.topupThreshold);
    document.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.classList.toggle("active", Number(btn.dataset.preset) === t);
    });
  }

  function renderTopup() {
    const d = state.topupData;
    if (!d) return;

    const {
      cart,
      threshold,
      remaining,
      list_priced_total: listPricedTotal,
      all_items_projected_cart: allItemsCart,
      remaining_after_list: remainingAfterList,
      selected_count: selectedCount,
      selected_priced_total: selectedSum,
      selected_unpriced_count: selectedUnpriced,
      projected_cart: projectedCart,
      projected_remaining: projectedRemaining,
      projected_over: projectedOver,
      progress_pct: basePct,
      projected_pct: projPct,
      unpriced_count: unpricedCount,
      is_incomplete: isIncomplete,
      selected_is_incomplete: selectedIsIncomplete,
      suggestions,
    } = d;

    const banner = $("gap-banner");
    const reached = remaining <= 0 || projectedRemaining <= 0;
    banner.classList.toggle("reached", reached);

    if (remaining <= 0) {
      $("gap-caption").textContent = "Free delivery unlocked!";
      $("gap-amount").textContent = "₹0 left";
    } else if (selectedCount > 0 && projectedRemaining <= 0) {
      $("gap-caption").textContent = selectedIsIncomplete
        ? "Priced items unlock free delivery"
        : "Selected items unlock free delivery";
      $("gap-amount").textContent = fmtRupee(projectedCart);
    } else {
      $("gap-caption").textContent = selectedCount > 0 ? "Left after priced items selected" : "Left for free delivery";
      $("gap-amount").textContent = fmtRupee(selectedCount > 0 ? projectedRemaining : remaining);
    }

    const simEl = $("gap-sim");
    const simLbl = $("gap-sim-label");
    const simVal = $("gap-sim-val");
    simVal.classList.remove("warn");
    if (selectedCount > 0) {
      simEl.classList.remove("hidden");
      simLbl.textContent = "With selected:";
      const simTag = selectedIsIncomplete ? " (+ unpriced)" : "";
      simVal.textContent = projectedRemaining <= 0
        ? `${fmtRupee(projectedCart)} ✓ Free${simTag}`
        : `+${fmtRupee(selectedSum)} (${fmtRupee(projectedCart)})${simTag}`;
    } else if (listPricedTotal > 0 && remaining > 0) {
      simEl.classList.remove("hidden");
      simLbl.textContent = `After list (${fmtRupee(listPricedTotal)}):`;
      if (remainingAfterList > 0) {
        simVal.textContent = `${fmtRupee(remainingAfterList)} more to add`;
        simVal.classList.add("warn");
      } else {
        simVal.textContent = `${fmtRupee(allItemsCart)} ✓ Free`;
      }
    } else {
      simEl.classList.add("hidden");
    }

    const denom = threshold > 0 ? threshold : 1;
    const listPct = selectedCount === 0 && listPricedTotal > 0
      ? Math.min(100 - basePct, (listPricedTotal / denom) * 100)
      : 0;
    $("progress-fill").style.width = `${basePct}%`;
    $("progress-list-fill").style.left = `${basePct}%`;
    $("progress-list-fill").style.width = `${listPct.toFixed(1)}%`;
    $("progress-preview").style.left = `${basePct}%`;
    $("progress-preview").style.width = `${projPct}%`;

    $("progress-left").textContent = `Cart ${fmtRupee(cart)} (${Math.round(basePct)}%)`;
    if (selectedCount > 0) {
      $("progress-right").textContent = projectedCart >= threshold
        ? `+${fmtRupee(selectedSum)} → ${fmtRupee(projectedOver)} over`
        : `+${fmtRupee(selectedSum)} → ${fmtRupee(projectedRemaining)} left`;
    } else if (listPricedTotal > 0 && remaining > 0) {
      $("progress-right").textContent = remainingAfterList > 0
        ? `${fmtRupee(threshold)} − ${fmtRupee(allItemsCart)} = ${fmtRupee(remainingAfterList)} to add`
        : `List covers it (${fmtRupee(allItemsCart)})`;
    } else {
      $("progress-right").textContent = "";
    }

    const incNote = $("topup-incomplete-note");
    if (isIncomplete && unpricedCount > 0) {
      const selPart = selectedUnpriced > 0 ? ` (${selectedUnpriced} selected)` : "";
      incNote.textContent = `Estimate incomplete · ${unpricedCount} ${unpricedCount === 1 ? "item has" : "items have"} no price${selPart}`;
      incNote.classList.remove("hidden");
    } else {
      incNote.classList.add("hidden");
    }

    const listEl = $("topup-list");
    if (!suggestions.length) {
      listEl.innerHTML = `
        <div class="empty-card">
          <strong>Your shopping list is empty</strong>
          <p>Add items on the List tab to get smart free-delivery suggestions.</p>
        </div>
      `;
    } else {
      listEl.innerHTML = suggestions.map((item) => {
        const selected = state.topupSelected.has(item.id);
        const isNow = item.urgency === "now";
        const cls = ["item-card", isNow && !selected ? "now" : "", selected ? "selected" : ""].filter(Boolean).join(" ");
        const tags = [];
        if (isNow) tags.push(`<span class="pill-tag now">Now</span>`);
        if (item.best_fit && !isNow && remaining > 0) tags.push(`<span class="pill-tag fit">Best fit</span>`);
        if (item.category) tags.push(`<span class="pill-tag">${escapeHtml(item.category)}</span>`);
        if (item.quantity) tags.push(`<span>${escapeHtml(item.quantity)}</span>`);
        if (item.added_by) tags.push(`<span class="added-by-tag">by ${escapeHtml(item.added_by)}</span>`);

        return `
          <div class="${cls}">
            <button class="item-tap-area" type="button" data-topup-id="${item.id}">
              <div class="check-ring">${selected ? "✓" : ""}</div>
              <div class="item-body">
                <div class="item-name">${escapeHtml(item.name)}</div>
                <div class="item-meta">${tags.join("")}</div>
              </div>
              ${renderPriceTag(item.approx_price, selected ? "+" : "")}
            </button>
          </div>
        `;
      }).join("");
    }

    const actionsBox = $("topup-actions");
    if (selectedCount > 0) {
      actionsBox.classList.remove("hidden");
      $("btn-topup-pending").textContent = `Pending Order (${selectedCount})`;
      $("btn-topup-complete").textContent = `Complete Order (${selectedCount})`;
    } else {
      actionsBox.classList.add("hidden");
    }

    updatePresetChips();
  }

  $("topup-cart").addEventListener("input", () => {
    const val = Math.max(0, Number($("topup-cart").value) || 0);
    localStorage.setItem(LAST_CART_KEY, String(val));
    loadTopup();
  });

  $("topup-threshold").addEventListener("input", () => {
    const val = Number($("topup-threshold").value);
    if (Number.isNaN(val) || val < 0) return;
    state.topupThreshold = val;
    clearTimeout(state.thresholdSaveTimer);
    state.thresholdSaveTimer = setTimeout(async () => {
      try {
        await api("/api/settings", {
          method: "PUT",
          body: JSON.stringify({ free_delivery_threshold: val }),
        });
        state.stats.free_delivery_threshold = val;
        loadTopup();
      } catch (_) { /* ignore */ }
    }, 350);
  });

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const val = Number(btn.dataset.preset);
      $("topup-threshold").value = String(val);
      state.topupThreshold = val;
      try {
        await api("/api/settings", {
          method: "PUT",
          body: JSON.stringify({ free_delivery_threshold: val }),
        });
        state.stats.free_delivery_threshold = val;
      } catch (_) { /* ignore */ }
      loadTopup();
    });
  });

  $("topup-list").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-topup-id]");
    if (!btn) return;
    const id = Number(btn.dataset.topupId);
    if (state.topupSelected.has(id)) {
      state.topupSelected.delete(id);
    } else {
      state.topupSelected.add(id);
    }
    loadTopup();
  });

  $("btn-commit-topup").addEventListener("click", async () => {
    const ids = Array.from(state.topupSelected);
    if (!ids.length) return;
    try {
      await api("/api/items/mark-bought", {
        method: "POST",
        body: JSON.stringify({ ids, bought: true }),
      });
      state.topupSelected.clear();
      await Promise.all([loadItems({ quiet: true }), loadTopup()]);
      showToast(`Marked ${ids.length} item${ids.length === 1 ? "" : "s"} as bought`, {
        actionLabel: "Undo",
        onAction: async () => {
          await api("/api/items/mark-bought", {
            method: "POST",
            body: JSON.stringify({ ids, bought: false }),
          });
          await Promise.all([loadItems({ quiet: true }), loadTopup()]);
        },
      });
    } catch (err) {
      showToast(err.message, { kind: "err" });
    }
  });

  // ── Orders (Pending / Completed Log) ───────────────────────
  function fmtOrderTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
    return d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  }

  async function loadOrders() {
    try {
      const data = await api("/api/orders");
      state.ordersPending = data.pending || [];
      state.ordersCompleted = data.completed || [];
      renderOrders();
    } catch (_) { /* ignore */ }
  }

  function renderOrders() {
    const pCount = state.ordersPending.length;
    const cCount = state.ordersCompleted.length;

    $("orders-stat-pending").textContent = String(pCount);
    $("orders-stat-completed").textContent = String(cCount);
    const latest = state.ordersPending[0] || state.ordersCompleted[0];
    $("orders-stat-last").textContent = latest
      ? (latest.priced_count > 0 ? fmtRupee(latest.total_amount) : "no price")
      : "—";

    const badge = $("orders-nav-badge");
    badge.textContent = String(pCount);
    badge.classList.toggle("hidden", pCount === 0);

    const pBtn = $("orders-tab-pending");
    const cBtn = $("orders-tab-completed");
    pBtn.textContent = `Pending (${pCount})`;
    cBtn.textContent = `Completed (${cCount})`;
    pBtn.classList.toggle("active-now", state.ordersFilter === "pending");
    cBtn.classList.toggle("active-wait", state.ordersFilter === "completed");

    const orders = state.ordersFilter === "pending" ? state.ordersPending : state.ordersCompleted;
    const wrap = $("orders-content");
    if (!orders.length) {
      wrap.innerHTML = `
        <div class="empty-card">
          <strong>No ${state.ordersFilter} orders</strong>
          <p>${state.ordersFilter === "pending"
            ? "Use Save as Pending Order from the List or Top Up tab when you place an order."
            : "Tap Mark Completed on a pending order or Complete Order directly from the list."}</p>
        </div>
      `;
      return;
    }

    wrap.innerHTML = orders.map((o) => {
      const isDone = o.status === "completed";
      const totalLabel = o.priced_count > 0 ? fmtRupee(o.total_amount) : "no price";
      const incText = o.is_incomplete ? ` · ${o.unpriced_count} no price` : "";
      const metaText = isDone
        ? `Completed ${fmtOrderTime(o.completed_at)} by ${escapeHtml(o.completed_by || o.created_by)}`
        : `Created ${fmtOrderTime(o.created_at)} by ${escapeHtml(o.created_by)}`;

      const rowsHtml = (o.items || []).map((it) => {
        const qty = it.quantity ? ` (${escapeHtml(it.quantity)})` : "";
        const priceHtml = it.approx_price != null
          ? `<span class="order-item-price">${escapeHtml(fmtRupee(it.approx_price))}</span>`
          : `<span class="order-item-price no-price">no price</span>`;
        return `<div class="order-item-row"><span>${escapeHtml(it.name)}${qty}</span>${priceHtml}</div>`;
      }).join("");

      const actionsHtml = isDone
        ? `
          <button class="btn-primary" type="button" data-order-readd="${o.id}">Re-add to List</button>
          <button class="btn-secondary" type="button" data-order-reopen="${o.id}">Reopen</button>
          <button class="btn-danger" type="button" data-order-del="${o.id}">Delete</button>
        `
        : `
          <button class="btn-commit" type="button" data-order-complete="${o.id}">Mark Completed</button>
          <button class="btn-danger" type="button" data-order-del="${o.id}">Delete</button>
        `;

      return `
        <div class="order-card ${isDone ? "completed" : ""}">
          <div class="order-head">
            <div>
              <div class="order-title">${escapeHtml(o.title)}</div>
              <div class="order-meta">${metaText}</div>
            </div>
            <div>
              <div class="order-total">${escapeHtml(totalLabel)}</div>
              <div class="order-total-sub">${o.item_count} ${o.item_count === 1 ? "item" : "items"}${escapeHtml(incText)}</div>
            </div>
          </div>
          <div class="order-items-box">${rowsHtml}</div>
          <div class="order-actions">${actionsHtml}</div>
        </div>
      `;
    }).join("");
  }

  async function createOrderFromItems({ itemIds = null, status = "pending" } = {}) {
    const label = status === "completed" ? "Complete Order" : "Save Pending Order";
    const defaultTitle = `Order · ${new Date().toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;
    const title = prompt(`${label} — optional store/note (e.g. Blinkit, Zepto):`, defaultTitle);
    if (title === null) return;

    try {
      const payload = { title: title.trim() || defaultTitle, status, mark_bought: true };
      if (itemIds && itemIds.length) payload.item_ids = itemIds;
      await api("/api/orders", { method: "POST", body: JSON.stringify(payload) });
      state.topupSelected.clear();
      state.ordersFilter = status;
      await Promise.all([loadItems({ quiet: true }), loadOrders()]);
      if (state.tab === "topup") await loadTopup();
      showToast(status === "completed" ? "Order saved to Completed" : "Order saved to Pending", {
        actionLabel: "View",
        onAction: () => switchTab("orders"),
      });
    } catch (err) {
      showToast(err.message, { kind: "err" });
    }
  }

  $("btn-list-save-pending").addEventListener("click", () => {
    const ids = state.active.map((i) => i.id);
    if (!ids.length) return;
    createOrderFromItems({ itemIds: ids, status: "pending" });
  });

  $("btn-list-complete-order").addEventListener("click", () => {
    const ids = state.active.map((i) => i.id);
    if (!ids.length) return;
    createOrderFromItems({ itemIds: ids, status: "completed" });
  });

  $("btn-topup-pending").addEventListener("click", () => {
    const ids = Array.from(state.topupSelected);
    if (!ids.length) return;
    createOrderFromItems({ itemIds: ids, status: "pending" });
  });

  $("btn-topup-complete").addEventListener("click", () => {
    const ids = Array.from(state.topupSelected);
    if (!ids.length) return;
    createOrderFromItems({ itemIds: ids, status: "completed" });
  });

  $("orders-tab-pending").addEventListener("click", () => {
    state.ordersFilter = "pending";
    renderOrders();
  });

  $("orders-tab-completed").addEventListener("click", () => {
    state.ordersFilter = "completed";
    renderOrders();
  });

  $("orders-content").addEventListener("click", async (e) => {
    const doneBtn = e.target.closest("[data-order-complete]");
    if (doneBtn) {
      const id = Number(doneBtn.dataset.orderComplete);
      try {
        await api(`/api/orders/${id}`, { method: "PATCH", body: JSON.stringify({ status: "completed" }) });
        await loadOrders();
        showToast("Order marked completed");
      } catch (err) {
        showToast(err.message, { kind: "err" });
      }
      return;
    }

    const reopenBtn = e.target.closest("[data-order-reopen]");
    if (reopenBtn) {
      const id = Number(reopenBtn.dataset.orderReopen);
      try {
        await api(`/api/orders/${id}`, { method: "PATCH", body: JSON.stringify({ status: "pending" }) });
        await loadOrders();
        showToast("Order moved back to Pending");
      } catch (err) {
        showToast(err.message, { kind: "err" });
      }
      return;
    }

    const readdBtn = e.target.closest("[data-order-readd]");
    if (readdBtn) {
      const id = Number(readdBtn.dataset.orderReadd);
      try {
        const res = await api(`/api/orders/${id}/readd`, { method: "POST" });
        await loadItems({ quiet: true });
        const addedLen = (res.added || []).length;
        const dupLen = (res.duplicates || []).length;
        showToast(`Re-added ${addedLen} item${addedLen === 1 ? "" : "s"}${dupLen ? ` (${dupLen} already on list)` : ""}`, {
          actionLabel: "List",
          onAction: () => switchTab("list"),
        });
      } catch (err) {
        showToast(err.message, { kind: "err" });
      }
      return;
    }

    const delBtn = e.target.closest("[data-order-del]");
    if (delBtn) {
      const id = Number(delBtn.dataset.orderDel);
      if (!confirm("Delete this order record?")) return;
      try {
        await api(`/api/orders/${id}`, { method: "DELETE" });
        await loadOrders();
        showToast("Order deleted");
      } catch (err) {
        showToast(err.message, { kind: "err" });
      }
    }
  });

  // ── Copy List Export ───────────────────────────────────────
  $("btn-copy-list").addEventListener("click", async () => {
    try {
      const text = await api("/api/export");
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      showToast("Copied list to clipboard", { duration: 3000 });
    } catch (_) {
      showToast("Could not copy list", { kind: "err" });
    }
  });

  // ── Bottom Sheet (Add / Edit Item / Add Staple) ────────────
  function setSheetUrgency(val) {
    state.sheetUrgency = val === "now" ? "now" : "wait";
    $("seg-wait").classList.toggle("active-wait", state.sheetUrgency === "wait");
    $("seg-now").classList.toggle("active-now", state.sheetUrgency === "now");
  }

  $("seg-wait").addEventListener("click", () => setSheetUrgency("wait"));
  $("seg-now").addEventListener("click", () => setSheetUrgency("now"));

  function openSheet(mode, data = {}) {
    state.sheetMode = mode;
    state.sheetItemId = data.id || null;

    $("f-name").value = data.name || "";
    $("f-category").value = data.category || "Other";
    $("f-price").value = data.approx_price != null ? String(data.approx_price) : "";
    $("f-qty").value = data.quantity || "";
    $("f-staple").checked = false;
    setSheetUrgency(data.urgency || "wait");

    const isEdit = mode === "edit-item";
    const isStaple = mode === "add-staple";

    $("sheet-title").textContent = isEdit ? "Edit Item" : isStaple ? "New Staple" : "Add Item";
    $("sheet-submit").textContent = isEdit ? "Save Changes" : isStaple ? "Save Staple" : "Add to List";
    $("save-staple-row").classList.toggle("hidden", isEdit || isStaple);
    $("sheet-delete").classList.toggle("hidden", !isEdit);
    $("sheet-save-staple-btn").classList.toggle("hidden", !isEdit);

    $("sheet-backdrop").classList.remove("hidden");
    setTimeout(() => $("f-name").focus(), 60);
  }

  function closeSheet() {
    $("sheet-backdrop").classList.add("hidden");
    state.sheetMode = null;
    state.sheetItemId = null;
  }

  $("sheet-close").addEventListener("click", closeSheet);
  $("sheet-backdrop").addEventListener("click", (e) => {
    if (e.target === $("sheet-backdrop")) closeSheet();
  });

  $("sheet-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      name: $("f-name").value.trim(),
      category: $("f-category").value,
      quantity: $("f-qty").value.trim() || null,
      approx_price: $("f-price").value.trim() === "" ? null : Number($("f-price").value),
      urgency: state.sheetUrgency,
    };
    if (!payload.name) return;

    try {
      if (state.sheetMode === "add-item") {
        payload.save_as_staple = $("f-staple").checked;
        await api("/api/items", { method: "POST", body: JSON.stringify(payload) });
        quickInput.value = "";
        closeSheet();
        await Promise.all([loadItems({ quiet: true }), payload.save_as_staple ? loadStaples() : Promise.resolve()]);
        showToast(`Added "${payload.name}"`);
      } else if (state.sheetMode === "edit-item") {
        await api(`/api/items/${state.sheetItemId}`, { method: "PATCH", body: JSON.stringify(payload) });
        closeSheet();
        await loadItems({ quiet: true });
        if (state.tab === "topup") await loadTopup();
        showToast(`Updated "${payload.name}"`);
      } else if (state.sheetMode === "add-staple") {
        await api("/api/staples", { method: "POST", body: JSON.stringify(payload) });
        closeSheet();
        await loadStaples();
        showToast(`Saved "${payload.name}" to Staples`);
      }
    } catch (err) {
      showToast(err.message, { kind: "err" });
    }
  });

  $("sheet-save-staple-btn").addEventListener("click", async () => {
    const payload = {
      name: $("f-name").value.trim(),
      category: $("f-category").value,
      quantity: $("f-qty").value.trim() || null,
      approx_price: $("f-price").value.trim() === "" ? null : Number($("f-price").value),
      urgency: state.sheetUrgency,
    };
    if (!payload.name) return;
    try {
      await api("/api/staples", { method: "POST", body: JSON.stringify(payload) });
      await loadStaples();
      showToast(`Saved "${payload.name}" to Staples`, { duration: 3500 });
    } catch (err) {
      showToast(err.message, { kind: "err" });
    }
  });

  $("sheet-delete").addEventListener("click", async () => {
    if (!state.sheetItemId) return;
    if (!confirm("Delete this item permanently?")) return;
    try {
      await api(`/api/items/${state.sheetItemId}`, { method: "DELETE" });
      closeSheet();
      await loadItems({ quiet: true });
      if (state.tab === "topup") await loadTopup();
      showToast("Item deleted");
    } catch (err) {
      showToast(err.message, { kind: "err" });
    }
  });

  // ── Boot ───────────────────────────────────────────────────
  async function boot() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
    try {
      const me = await api("/api/me");
      if (!me.authenticated) {
        showLogin();
        return;
      }
      showApp(me.username);
      await refreshAll();
    } catch (_) {
      showLogin();
    }
  }

  boot();
})();
