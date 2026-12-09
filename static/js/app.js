/* Email Validator - front-end logic.
 * All user-supplied text is written with textContent, never innerHTML.
 */
(() => {
  "use strict";

  const LIMITS = { files: 50, bytes: 10 * 1024 * 1024 };
  const ALLOWED_EXT = [".txt", ".csv", ".xlsx", ".xlsm"];
  const PAGE_SIZE = 300;

  const $ = (id) => document.getElementById(id);

  const els = {
    paste: $("pasteText"),
    pasteHint: $("pasteHint"),
    fileInput: $("fileInput"),
    dropzone: $("dropzone"),
    fileList: $("fileList"),
    sheet: $("sheetName"),
    dedup: $("dedup"),
    excludeRoles: $("excludeRoles"),
    validate: $("validateBtn"),
    clear: $("clearBtn"),
    error: $("formError"),
    results: $("results"),
    problems: $("problems"),
    rows: $("rows"),
    rowCount: $("rowCount"),
    moreBtn: $("moreBtn"),
    searchBox: $("searchBox"),
    reasonBars: $("reasonBars"),
    overlay: $("overlay"),
    overlayText: $("overlayText"),
    toast: $("toast"),
    dl: {
      validTxt: $("dlValidTxt"),
      validCsv: $("dlValidCsv"),
      excel: $("dlExcel"),
      invalidCsv: $("dlInvalidCsv"),
      invalidTxt: $("dlInvalidTxt"),
      copy: $("copyValid"),
    },
  };

  const state = {
    files: [],          // File objects chosen by the user
    data: null,         // last API response
    filter: "valid",    // valid | invalid | all
    search: "",
    shown: PAGE_SIZE,
  };

  /* ------------------------------------------------------------------ helpers */

  const fmtNumber = (n) => Number(n).toLocaleString();

  function showToast(message) {
    els.toast.textContent = message;
    els.toast.hidden = false;
    clearTimeout(showToast.timer);
    showToast.timer = setTimeout(() => { els.toast.hidden = true; }, 3500);
  }

  function showError(message) {
    els.error.textContent = message;
    els.error.hidden = false;
  }

  function clearError() {
    els.error.hidden = true;
    els.error.textContent = "";
  }

  let busyTimer = null;
  let busySeconds = 0;

  function setBusy(busy, text = "Verifying DNS MX & cleaning email list…") {
    clearInterval(busyTimer);
    els.validate.disabled = busy;
    if (busy) {
      busySeconds = 0;
      els.overlayText.textContent = text;
      els.overlay.hidden = false;
      busyTimer = setInterval(() => {
        busySeconds++;
        els.overlayText.textContent = `${text} (${busySeconds}s)`;
      }, 1000);
    } else {
      els.overlay.hidden = true;
    }
  }

  function extOf(name) {
    const i = name.lastIndexOf(".");
    return i === -1 ? "" : name.slice(i).toLowerCase();
  }

  function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  /** Counts addresses in the pasted text, for the live hint. */
  function countPasted(text) {
    return text.split(/[\s,;|]+/).filter((t) => t.includes("@")).length;
  }

  function updatePasteHint() {
    const n = countPasted(els.paste.value);
    els.pasteHint.textContent = n
      ? `About ${fmtNumber(n)} address${n === 1 ? "" : "es"} detected.`
      : "No addresses detected yet.";
  }

  /* ------------------------------------------------------------------ files */

  function addFiles(list) {
    for (const file of Array.from(list)) {
      if (!ALLOWED_EXT.includes(extOf(file.name))) {
        showToast(`${file.name}: unsupported file type.`);
        continue;
      }
      if (file.size > LIMITS.bytes) {
        showToast(`${file.name}: larger than 10 MB.`);
        continue;
      }
      if (state.files.length >= LIMITS.files) {
        showToast(`You can add up to ${LIMITS.files} files per run.`);
        break;
      }
      const duplicate = state.files.some((f) => f.name === file.name && f.size === file.size);
      if (!duplicate) state.files.push(file);
    }
    renderFiles();
  }

  function renderFiles() {
    els.fileList.replaceChildren();
    state.files.forEach((file, index) => {
      const li = document.createElement("li");

      const name = document.createElement("span");
      name.className = "file-name";
      name.textContent = file.name;

      const size = document.createElement("span");
      size.className = "file-size";
      size.textContent = formatBytes(file.size);

      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "file-remove";
      remove.setAttribute("aria-label", `Remove ${file.name}`);
      remove.textContent = "✕";
      remove.addEventListener("click", () => {
        state.files.splice(index, 1);
        renderFiles();
      });

      li.append(name, size, remove);
      els.fileList.append(li);
    });
  }

  function setupDropzone() {
    const zone = els.dropzone;
    ["dragenter", "dragover"].forEach((evt) =>
      zone.addEventListener(evt, (e) => {
        e.preventDefault();
        zone.classList.add("dragover");
      })
    );
    ["dragleave", "drop"].forEach((evt) =>
      zone.addEventListener(evt, (e) => {
        e.preventDefault();
        zone.classList.remove("dragover");
      })
    );
    zone.addEventListener("drop", (e) => addFiles(e.dataTransfer.files));

    // The <label> opens the file picker on click; make Enter/Space work too.
    zone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        els.fileInput.click();
      }
    });

    els.fileInput.addEventListener("change", () => {
      addFiles(els.fileInput.files);
      els.fileInput.value = ""; // allow picking the same file again later
    });
  }

  /* ------------------------------------------------------------------ validate */

  async function validate() {
    clearError();
    const text = els.paste.value;

    if (!text.trim() && state.files.length === 0) {
      showError("Paste some emails or add a file first.");
      return;
    }

    const form = new FormData();
    form.append("text", text);
    form.append("dedup", String(els.dedup.checked));
    form.append("exclude_roles", String(els.excludeRoles.checked));
    form.append("sheet", els.sheet ? els.sheet.value.trim() : "");
    state.files.forEach((file) => form.append("files", file, file.name));

    setBusy(true);
    try {
      const response = await fetch("/api/validate", { method: "POST", body: form });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(describeError(payload, response.status));
      }
      state.data = payload;
      state.filter = "all";
      state.search = "";
      els.searchBox.value = "";
      setFilterButtons("all");
      showResults();
      els.results.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) {
      const offline = err instanceof TypeError;
      showError(offline ? "Could not reach the server. Is it still running?" : err.message);
    } finally {
      setBusy(false);
    }
  }

  function describeError(payload, status) {
    if (typeof payload.detail === "string") return payload.detail;
    if (Array.isArray(payload.detail)) {
      return payload.detail.map((d) => d.msg).join(" ");
    }
    return `Request failed (HTTP ${status}).`;
  }

  /* ------------------------------------------------------------------ render */

  function showResults() {
    const { summary, problems } = state.data;
    els.results.hidden = false;

    const validPct = summary.total ? ((summary.valid / summary.total) * 100).toFixed(1) : "0.0";
    if ($("statTotal")) $("statTotal").textContent = fmtNumber(summary.total);
    if ($("statValid")) $("statValid").textContent = fmtNumber(summary.valid);
    if ($("statValidPct")) $("statValidPct").textContent = `(${validPct}%)`;
    if ($("statInvalid")) $("statInvalid").textContent = fmtNumber(summary.invalid);
    if ($("statDup")) $("statDup").textContent = fmtNumber(summary.duplicates);

    if ($("summaryTotal")) $("summaryTotal").textContent = fmtNumber(summary.total);
    if ($("summaryValid")) $("summaryValid").textContent = fmtNumber(summary.valid);
    if ($("summaryValidPct")) $("summaryValidPct").textContent = `(${validPct}%)`;
    if ($("summaryInvalid")) $("summaryInvalid").textContent = fmtNumber(summary.invalid);
    if ($("summaryDup")) $("summaryDup").textContent = fmtNumber(summary.duplicates);

    if ($("dlValidCount")) $("dlValidCount").textContent = `${fmtNumber(summary.valid)} emails`;
    if ($("dlInvalidCount")) $("dlInvalidCount").textContent = `${fmtNumber(summary.invalid)} emails`;
    if ($("navQuickValidCount")) $("navQuickValidCount").textContent = fmtNumber(summary.valid);
    if ($("tabValidCount")) $("tabValidCount").textContent = fmtNumber(summary.valid);
    if ($("tabInvalidCount")) $("tabInvalidCount").textContent = fmtNumber(summary.invalid);
    if ($("tabAllCount")) $("tabAllCount").textContent = fmtNumber(summary.total);

    if ($("dlStatusNote")) $("dlStatusNote").textContent = "Ready for download";

    els.problems.replaceChildren();
    if (problems && problems.length) {
      const title = document.createElement("strong");
      title.textContent = "Some files could not be used:";
      const list = document.createElement("ul");
      problems.forEach((p) => {
        const li = document.createElement("li");
        li.textContent = p;
        list.append(li);
      });
      els.problems.append(title, list);
      els.problems.hidden = false;
    } else {
      els.problems.hidden = true;
    }

    renderReasons(summary);
    state.filter = summary.valid > 0 ? "valid" : "all";
    setFilterButtons(state.filter);
    state.shown = PAGE_SIZE;
    renderTable();
    setInputPaneCollapsed(true);
    setSidebarActive("navResults");
    setTimeout(() => {
      const target = $("resultsTableCard") || els.results;
      if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 100);
  }

  function renderReasons(summary) {
    els.reasonBars.replaceChildren();
    const removed = Object.entries(summary.reasons).filter(
      ([reason]) => !reason.startsWith("Valid")
    );

    if (!removed.length) {
      const note = document.createElement("p");
      note.className = "empty-note";
      note.textContent = "Nothing was removed. Every address passed the checks.";
      els.reasonBars.append(note);
      return;
    }

    const max = Math.max(...removed.map(([, count]) => count));
    for (const [reason, count] of removed) {
      const row = document.createElement("div");
      row.className = "bar-row";

      const label = document.createElement("span");
      label.textContent = reason;

      const track = document.createElement("div");
      track.className = "bar-track";
      const fill = document.createElement("div");
      fill.className = "bar-fill";
      fill.style.width = `${Math.max(2, (count / max) * 100)}%`;
      track.append(fill);

      const value = document.createElement("span");
      value.className = "bar-count";
      value.textContent = fmtNumber(count);

      row.append(label, track, value);
      els.reasonBars.append(row);
    }
  }

  function filteredRows() {
    const { results } = state.data;
    const q = state.search.trim().toLowerCase();
    return results.filter((r) => {
      if (state.filter === "valid" && !r.is_valid) return false;
      if (state.filter === "invalid" && r.is_valid) return false;
      if (!q) return true;
      return [r.email, r.original, r.status, r.reason, r.source]
        .some((field) => String(field ?? "").toLowerCase().includes(q));
    });
  }

  function renderTable() {
    const rows = filteredRows();
    const visible = rows.slice(0, state.shown);
    els.rows.replaceChildren();

    if (!visible.length) {
      const tr = document.createElement("tr");
      tr.className = "empty-row";
      const td = document.createElement("td");
      td.colSpan = 4;
      td.textContent = "No rows match this filter.";
      tr.append(td);
      els.rows.append(tr);
    }

    for (const r of visible) {
      const tr = document.createElement("tr");

      const email = document.createElement("td");
      email.className = "email";
      email.textContent = r.email || r.original || "(empty)";

      const result = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = `badge ${r.is_valid ? "valid" : "invalid"}`;
      badge.textContent = r.is_valid ? "Valid" : "Removed";
      result.append(badge);

      const reason = document.createElement("td");
      reason.textContent = r.reason;

      const source = document.createElement("td");
      source.className = "muted";
      source.textContent = r.source;

      tr.append(email, result, reason, source);
      els.rows.append(tr);
    }

    els.rowCount.textContent = `Showing ${fmtNumber(visible.length)} of ${fmtNumber(rows.length)} rows`;
    els.moreBtn.hidden = visible.length >= rows.length;
  }

  function setFilterButtons(active) {
    document.querySelectorAll(".seg[data-filter]").forEach((btn) => {
      const isActive = btn.dataset.filter === active;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", String(isActive));
    });
  }

  /* ------------------------------------------------------------------ downloads */

  function download(filename, blob) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  /** CSV cell escaping, plus a leading quote for values that spreadsheets would run as formulas. */
  function csvCell(value) {
    let s = String(value ?? "");
    if (/^[=+\-@]/.test(s)) s = `'${s}`;
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  }

  function toCsv(headers, rows) {
    const lines = [headers, ...rows].map((cols) => cols.map(csvCell).join(","));
    return "\uFEFF" + lines.join("\r\n") + "\r\n"; // BOM keeps accents right in Excel
  }

  function validRows() {
    return state.data.results.filter((r) => r.is_valid);
  }

  function invalidRows() {
    return state.data.results.filter((r) => !r.is_valid);
  }

  function requireData() {
    if (!state.data) {
      showToast("Run a validation first.");
      return false;
    }
    return true;
  }

  function nothingTo(kind) {
    showToast(`There are no ${kind} addresses to download.`);
  }

  async function downloadExcel() {
    if (!requireData()) return;
    setBusy(true, "Building Excel report…");
    try {
      const response = await fetch("/api/export/xlsx", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ results: state.data.results }),
      });
      if (!response.ok) throw new Error(`Export failed (HTTP ${response.status}).`);
      download("email_validation_report.xlsx", await response.blob());
    } catch (err) {
      showToast(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function copyValid() {
    if (!requireData()) return;
    const list = validRows().map((r) => r.email).join("\n");
    if (!list) return nothingTo("valid");
    try {
      await navigator.clipboard.writeText(list);
      showToast(`Copied ${fmtNumber(validRows().length)} valid addresses.`);
    } catch {
      // Fallback for browsers or pages without clipboard permission
      const area = document.createElement("textarea");
      area.value = list;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.append(area);
      area.select();
      document.execCommand("copy");
      area.remove();
      showToast(`Copied ${fmtNumber(validRows().length)} valid addresses.`);
    }
    const copyBtn = els.dl.copy;
    if (copyBtn) {
      const orig = copyBtn.textContent;
      copyBtn.textContent = "✓ Copied!";
      setTimeout(() => { copyBtn.textContent = orig; }, 1800);
    }
  }

  function setupDownloads() {
    els.dl.validTxt.addEventListener("click", () => {
      if (!requireData()) return;
      const rows = validRows();
      if (!rows.length) return nothingTo("valid");
      download("valid_emails.txt", new Blob([rows.map((r) => r.email).join("\n") + "\n"], { type: "text/plain" }));
    });

    els.dl.validCsv.addEventListener("click", () => {
      if (!requireData()) return;
      const rows = validRows();
      if (!rows.length) return nothingTo("valid");
      const body = rows.map((r) => [r.email, r.reason, r.source]);
      download("valid_emails.csv", new Blob([toCsv(["email", "reason", "source"], body)], { type: "text/csv" }));
    });

    els.dl.invalidCsv.addEventListener("click", () => {
      if (!requireData()) return;
      const rows = invalidRows();
      if (!rows.length) return nothingTo("removed");
      const body = rows.map((r) => [r.original, r.email, r.reason, r.status, r.source]);
      download("removed_emails.csv", new Blob([toCsv(["original", "email", "reason", "status", "source"], body)], { type: "text/csv" }));
    });

    els.dl.invalidTxt.addEventListener("click", () => {
      if (!requireData()) return;
      const rows = invalidRows();
      if (!rows.length) return nothingTo("removed");
      download("removed_emails.txt", new Blob([rows.map((r) => r.original).join("\n") + "\n"], { type: "text/plain" }));
    });

    els.dl.excel.addEventListener("click", downloadExcel);
    els.dl.copy.addEventListener("click", copyValid);

    const quickCsv = $("dlQuickCsv");
    if (quickCsv) quickCsv.addEventListener("click", () => downloadCsv("valid"));
    const quickExcel = $("dlQuickExcel");
    if (quickExcel) quickExcel.addEventListener("click", downloadExcel);
  }

  function setupExportDropdown() {
    const trigger = $("navExportTrigger");
    const menu = $("navExportMenu");
    const dropdown = $("navExportDropdown");
    if (!trigger || !menu) return;

    function toggleMenu(show) {
      const isExpanded = show !== undefined ? show : menu.hidden;
      menu.hidden = !isExpanded;
      trigger.setAttribute("aria-expanded", String(isExpanded));
    }

    trigger.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleMenu();
    });

    document.addEventListener("click", (e) => {
      if (dropdown && !dropdown.contains(e.target)) {
        toggleMenu(false);
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !menu.hidden) {
        toggleMenu(false);
        trigger.focus();
      }
    });
  }

  /* ------------------------------------------------------------------ wiring */

  function setup() {
    els.paste.addEventListener("input", updatePasteHint);
    els.paste.addEventListener("keydown", (e) => {
      if (e.ctrlKey && e.key === "Enter") validate();
    });
    els.validate.addEventListener("click", validate);
    els.clear.addEventListener("click", () => {
      els.paste.value = "";
      state.files = [];
      state.data = null;
      renderFiles();
      updatePasteHint();
      clearError();
      els.results.hidden = false;
      if (els.sheet) els.sheet.value = "";
      els.dedup.checked = true;
      els.excludeRoles.checked = false;
      if ($("statTotal")) $("statTotal").textContent = "0";
      if ($("statValid")) $("statValid").textContent = "0";
      if ($("statValidPct")) $("statValidPct").textContent = "(0%)";
      if ($("statInvalid")) $("statInvalid").textContent = "0";
      if ($("statDup")) $("statDup").textContent = "0";
      if ($("summaryTotal")) $("summaryTotal").textContent = "0";
      if ($("summaryValid")) $("summaryValid").textContent = "0";
      if ($("summaryValidPct")) $("summaryValidPct").textContent = "(0%)";
      if ($("summaryInvalid")) $("summaryInvalid").textContent = "0";
      if ($("summaryDup")) $("summaryDup").textContent = "0";
      if ($("dlValidCount")) $("dlValidCount").textContent = "0 emails";
      if ($("dlInvalidCount")) $("dlInvalidCount").textContent = "0 emails";
      if ($("tabValidCount")) $("tabValidCount").textContent = "0";
      if ($("tabInvalidCount")) $("tabInvalidCount").textContent = "0";
      if ($("tabAllCount")) $("tabAllCount").textContent = "0";
      if ($("navQuickValidCount")) $("navQuickValidCount").textContent = "0";
      if ($("dlStatusNote")) $("dlStatusNote").textContent = "Live ready";
      if (els.reasonBars) {
        els.reasonBars.innerHTML = '<p class="empty-note">Run validation on the left to see category distribution.</p>';
      }
      if (els.rows) {
        els.rows.innerHTML = '<tr class="empty-row"><td colspan="4" class="empty-cell">No validation results yet. Choose files or paste email addresses, then click Validate.</td></tr>';
      }
      if (els.rowCount) els.rowCount.textContent = "Showing 0 of 0 rows";
      if (els.moreBtn) els.moreBtn.hidden = true;
      setInputPaneCollapsed(false);
      setSidebarActive("navValidate");
    });

    document.querySelectorAll(".seg[data-filter]").forEach((btn) =>
      btn.addEventListener("click", () => {
        state.filter = btn.dataset.filter;
        state.shown = PAGE_SIZE;
        setFilterButtons(state.filter);
        renderTable();
      })
    );

    let searchTimer;
    els.searchBox.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.search = els.searchBox.value;
        state.shown = PAGE_SIZE;
        renderTable();
      }, 150);
    });

    els.moreBtn.addEventListener("click", () => {
      state.shown += PAGE_SIZE;
      renderTable();
    });

    setupDropzone();
    setupDownloads();
    setupExportDropdown();
    updatePasteHint();
    renderFiles();

    // Check MongoDB Atlas status & populate Database Dashboard
    refreshDatabaseStatus();

    // Sample list loader
    const sampleBtn = $("sampleBtn");
    if (sampleBtn) {
      sampleBtn.addEventListener("click", () => {
        els.paste.value = [
          "aarav.sharma@google.com",
          "priya.patel@microsoft.com",
          "john.doe@apple.com",
          "sales@company.com",
          "support@startup.io",
          "invalid-syntax@@example",
          "user@dead-domain-that-does-not-exist-999.xyz",
          "throwaway@mailinator.com",
          "aarav.sharma@google.com"
        ].join("\n");
        updatePasteHint();
        showToast("Demo sample loaded. Click Validate & clean!");
      });
    }

    setupWelcomeModal();
    setupSidebarAndSplitPane();
  }

  function setInputPaneCollapsed(collapsed) {
    const pane = $("inputPane");
    const toggleBtn = $("togglePaneBtn");
    const toggleText = $("togglePaneText");
    if (!pane) return;

    if (collapsed) {
      pane.classList.add("collapsed");
      if (toggleText) toggleText.textContent = "Expand Input";
      if (toggleBtn) toggleBtn.setAttribute("title", "Expand panel");
    } else {
      pane.classList.remove("collapsed");
      if (toggleText) toggleText.textContent = "Collapse Input";
      if (toggleBtn) toggleBtn.setAttribute("title", "Collapse panel");
    }
  }

  function toggleInputPane() {
    const pane = $("inputPane");
    if (!pane) return;
    setInputPaneCollapsed(!pane.classList.contains("collapsed"));
  }

  function setSidebarActive(btnId) {
    document.querySelectorAll(".sidebar-nav-item").forEach((b) => {
      b.classList.toggle("active", b.id === btnId);
    });
  }

  function switchSidebarPaneView(view) {
    const paneInput = $("paneViewInput");
    const paneDownloads = $("paneViewDownloads");

    if (view === "downloads") {
      if (paneInput) paneInput.hidden = true;
      if (paneDownloads) paneDownloads.hidden = false;
      setInputPaneCollapsed(false);
      setSidebarActive("navDownloads");
    } else {
      if (paneInput) paneInput.hidden = false;
      if (paneDownloads) paneDownloads.hidden = true;
      setInputPaneCollapsed(false);
      setSidebarActive("navValidate");
    }
  }

  function setupSidebarAndSplitPane() {
    const toggleBtn = $("togglePaneBtn");
    if (toggleBtn) toggleBtn.addEventListener("click", toggleInputPane);

    const closeBtn = $("closePaneBtn");
    if (closeBtn) closeBtn.addEventListener("click", () => setInputPaneCollapsed(true));

    const closeDownloadsBtn = $("closeDownloadsPaneBtn");
    if (closeDownloadsBtn) closeDownloadsBtn.addEventListener("click", () => setInputPaneCollapsed(true));

    const navValidate = $("navValidate");
    if (navValidate) {
      navValidate.addEventListener("click", () => {
        switchSidebarPaneView("input");
        if (els.paste) els.paste.focus();
      });
    }

    const navResults = $("navResults");
    if (navResults) {
      navResults.addEventListener("click", () => {
        setSidebarActive("navResults");
        const tableCard = $("resultsTableCard") || els.results;
        if (tableCard) tableCard.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    }

    const navDownloads = $("navDownloads");
    if (navDownloads) {
      navDownloads.addEventListener("click", () => {
        switchSidebarPaneView("downloads");
      });
    }

    const navSettings = $("navSettings");
    if (navSettings) {
      navSettings.addEventListener("click", () => {
        const settingsModal = $("settingsModalOverlay");
        if (settingsModal) settingsModal.classList.remove("hidden");
      });
    }
  }

  function bindModal(overlayId, closeIds, openIds = []) {
    const overlay = $(overlayId);
    if (!overlay) return;

    const closeModal = () => overlay.classList.add("hidden");
    const openModal = () => overlay.classList.remove("hidden");

    closeIds.forEach((id) => {
      const btn = $(id);
      if (btn) btn.addEventListener("click", closeModal);
    });
    openIds.forEach((id) => {
      const btn = $(id);
      if (btn) btn.addEventListener("click", openModal);
    });

    overlay.addEventListener("click", (e) => {
      if (e.target === overlay) closeModal();
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !overlay.classList.contains("hidden")) {
        closeModal();
      }
    });
  }

  const dbState = {
    collection: "valid",
    search: "",
    page: 1,
    limit: 25,
    pages: 1,
    total: 0,
    editingId: null,
  };

  function showDbError(message) {
    const errEl = $("dbCrudError");
    if (!errEl) return;
    errEl.textContent = message;
    errEl.hidden = false;
  }

  function clearDbError() {
    const errEl = $("dbCrudError");
    if (!errEl) return;
    errEl.hidden = true;
    errEl.textContent = "";
  }

  function refreshDatabaseStatus() {
    const badge = $("dbStatusBadge");
    const label = $("dbStatusLabel");
    const validCountEl = $("dbValidCollectionCount");
    const invalidCountEl = $("dbInvalidCollectionCount");

    fetch("/api/db/status")
      .then((r) => r.json())
      .then((data) => {
        if (badge) {
          badge.classList.toggle("connected", Boolean(data.connected));
          badge.title = data.connected
            ? `Connected to MongoDB Atlas (${data.database || "Active"}) — Click to open Database Dashboard`
            : data.message || "Database disconnected — Click for details";
        }
        if (label) {
          label.textContent = data.connected
            ? `DB: ${data.database || "email_validator_db"}`
            : "DB: Offline";
        }
        const collections = data.collections || {};
        if (validCountEl) validCountEl.textContent = fmtNumber(collections.validated_mail ?? 0);
        if (invalidCountEl) invalidCountEl.textContent = fmtNumber(collections.invalid_mail ?? 0);
      })
      .catch(() => {
        if (badge) badge.classList.remove("connected");
        if (label) label.textContent = "DB: Offline";
      });
  }

  function loadDbRecords() {
    const tbody = $("dbCrudRows");
    const pageInfo = $("dbPaginationInfo");
    const prevBtn = $("dbPrevPageBtn");
    const nextBtn = $("dbNextPageBtn");
    if (!tbody) return;

    clearDbError();
    const params = new URLSearchParams({
      collection: dbState.collection,
      search: dbState.search,
      page: String(dbState.page),
      limit: String(dbState.limit),
    });

    fetch(`/api/db/records?${params.toString()}`)
      .then((r) => r.json())
      .then((data) => {
        const items = data.items || [];
        dbState.total = data.total ?? 0;
        dbState.pages = Math.max(1, data.pages ?? 1);
        if (dbState.page > dbState.pages) dbState.page = dbState.pages;

        if (pageInfo) {
          pageInfo.textContent = `Page ${fmtNumber(dbState.page)} of ${fmtNumber(dbState.pages)} (${fmtNumber(dbState.total)} records)`;
        }
        if (prevBtn) prevBtn.disabled = dbState.page <= 1;
        if (nextBtn) nextBtn.disabled = dbState.page >= dbState.pages;

        tbody.replaceChildren();
        if (!items.length) {
          const tr = document.createElement("tr");
          tr.className = "empty-row";
          const td = document.createElement("td");
          td.colSpan = 4;
          td.className = "empty-cell";
          td.textContent = data.connected === false
            ? "Database is not connected."
            : "No records match this query.";
          tr.append(td);
          tbody.append(tr);
          return;
        }

        items.forEach((item) => {
          const tr = document.createElement("tr");
          if (dbState.editingId === item.id) {
            renderDbEditRow(tr, item);
          } else {
            renderDbReadRow(tr, item);
          }
          tbody.append(tr);
        });
      })
      .catch(() => {
        showDbError("Could not load database records.");
      });
  }

  function renderDbReadRow(tr, item) {
    const emailTd = document.createElement("td");
    emailTd.className = "email";
    emailTd.textContent = item.email || item.original || "(empty)";

    const reasonTd = document.createElement("td");
    reasonTd.textContent = item.reason || "-";

    const sourceTd = document.createElement("td");
    sourceTd.className = "muted";
    sourceTd.textContent = item.source || "-";

    const actionsTd = document.createElement("td");
    const actionsWrap = document.createElement("div");
    actionsWrap.className = "db-row-actions";

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "btn btn-xs btn-outline";
    editBtn.textContent = "Edit";
    editBtn.addEventListener("click", () => {
      dbState.editingId = item.id;
      loadDbRecords();
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-xs btn-outline-brick";
    delBtn.textContent = "Delete";
    delBtn.addEventListener("click", () => handleDbDeleteRecord(item));

    actionsWrap.append(editBtn, delBtn);
    actionsTd.append(actionsWrap);
    tr.append(emailTd, reasonTd, sourceTd, actionsTd);
  }

  function renderDbEditRow(tr, item) {
    const emailTd = document.createElement("td");
    const emailInput = document.createElement("input");
    emailInput.type = "email";
    emailInput.className = "input-sm";
    emailInput.value = item.email || "";

    const colSelect = document.createElement("select");
    colSelect.className = "input-sm";
    colSelect.style.marginTop = "4px";
    [
      { val: "valid", label: "Valid (validated_mail)" },
      { val: "invalid", label: "Removed (invalid_mail)" },
    ].forEach((opt) => {
      const o = document.createElement("option");
      o.value = opt.val;
      o.textContent = opt.label;
      if (opt.val === dbState.collection) o.selected = true;
      colSelect.append(o);
    });
    emailTd.append(emailInput, colSelect);

    const reasonTd = document.createElement("td");
    const reasonInput = document.createElement("input");
    reasonInput.type = "text";
    reasonInput.className = "input-sm";
    reasonInput.value = item.reason || "";
    reasonTd.append(reasonInput);

    const sourceTd = document.createElement("td");
    const sourceInput = document.createElement("input");
    sourceInput.type = "text";
    sourceInput.className = "input-sm";
    sourceInput.value = item.source || "";
    sourceTd.append(sourceInput);

    const actionsTd = document.createElement("td");
    const actionsWrap = document.createElement("div");
    actionsWrap.className = "db-row-actions";

    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.className = "btn btn-xs btn-primary";
    saveBtn.textContent = "Save";
    saveBtn.addEventListener("click", async () => {
      clearDbError();
      saveBtn.disabled = true;
      try {
        const res = await fetch(`/api/db/records/${dbState.collection}/${encodeURIComponent(item.id)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            email: emailInput.value.trim(),
            reason: reasonInput.value.trim(),
            source: sourceInput.value.trim(),
            target_collection: colSelect.value,
          }),
        });
        const payload = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(describeError(payload, res.status));
        dbState.editingId = null;
        showToast("Database record updated.");
        refreshDatabaseStatus();
        loadDbRecords();
      } catch (err) {
        showDbError(err.message);
        saveBtn.disabled = false;
      }
    });

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "btn btn-xs btn-secondary";
    cancelBtn.textContent = "Cancel";
    cancelBtn.addEventListener("click", () => {
      dbState.editingId = null;
      loadDbRecords();
    });

    actionsWrap.append(saveBtn, cancelBtn);
    actionsTd.append(actionsWrap);
    tr.append(emailTd, reasonTd, sourceTd, actionsTd);
  }

  async function handleDbDeleteRecord(item) {
    if (!window.confirm(`Delete "${item.email || item.original}" from MongoDB?`)) return;
    clearDbError();
    try {
      const res = await fetch(`/api/db/records/${dbState.collection}/${encodeURIComponent(item.id)}`, {
        method: "DELETE",
      });
      const payload = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(describeError(payload, res.status));
      showToast("Record deleted from database.");
      refreshDatabaseStatus();
      loadDbRecords();
    } catch (err) {
      showDbError(err.message);
    }
  }

  async function handleDbExport(format) {
    const scope = $("dbExportScope")?.value || "valid";
    const search = $("dbRecordSearch")?.value?.trim() || "";
    const params = new URLSearchParams({ collection: scope, format, search });
    clearDbError();
    try {
      showToast(`Preparing database ${format.toUpperCase()} export…`);
      const res = await fetch(`/api/db/export?${params.toString()}`);
      if (!res.ok) {
        const payload = await res.json().catch(() => ({}));
        throw new Error(describeError(payload, res.status));
      }
      const blob = await res.blob();
      download(`db_${scope}_emails.${format}`, blob);
    } catch (err) {
      showDbError(err.message);
    }
  }

  function refreshDatabaseHistory() {
    const tbody = $("dbHistoryRows");
    if (!tbody) return;

    fetch("/api/history?limit=10")
      .then((r) => r.json())
      .then((items) => {
        tbody.replaceChildren();
        if (!Array.isArray(items) || !items.length) {
          const tr = document.createElement("tr");
          tr.className = "empty-row";
          const td = document.createElement("td");
          td.colSpan = 6;
          td.className = "empty-cell";
          td.textContent = "No persisted validation history found.";
          tr.append(td);
          tbody.append(tr);
          return;
        }

        items.forEach((item) => {
          const tr = document.createElement("tr");
          const s = item.summary || {};

          const timeTd = document.createElement("td");
          timeTd.className = "muted";
          const created = item.created_at ? new Date(item.created_at) : null;
          timeTd.textContent = created && !Number.isNaN(created.getTime())
            ? created.toLocaleString()
            : "-";

          const totalTd = document.createElement("td");
          totalTd.className = "tabular-num";
          totalTd.textContent = fmtNumber(s.total ?? item.entry_count ?? 0);

          const validTd = document.createElement("td");
          validTd.className = "tabular-num text-forest";
          validTd.textContent = fmtNumber(s.valid ?? 0);

          const invalidTd = document.createElement("td");
          invalidTd.className = "tabular-num text-brick";
          invalidTd.textContent = fmtNumber(s.invalid ?? 0);

          const dupTd = document.createElement("td");
          dupTd.className = "tabular-num text-amber";
          dupTd.textContent = fmtNumber(s.duplicates ?? 0);

          const actionTd = document.createElement("td");
          const wrap = document.createElement("div");
          wrap.className = "db-row-actions";
          if (item.id) {
            const delBtn = document.createElement("button");
            delBtn.type = "button";
            delBtn.className = "btn btn-xs btn-outline-brick";
            delBtn.textContent = "Delete";
            delBtn.addEventListener("click", async () => {
              if (!window.confirm("Delete this history entry?")) return;
              const res = await fetch(`/api/db/history/${encodeURIComponent(item.id)}`, { method: "DELETE" });
              if (res.ok) {
                showToast("History record deleted.");
                refreshDatabaseHistory();
              }
            });
            wrap.append(delBtn);
          }
          actionTd.append(wrap);

          tr.append(timeTd, totalTd, validTd, invalidTd, dupTd, actionTd);
          tbody.append(tr);
        });
      })
      .catch(() => {
        tbody.replaceChildren();
        const tr = document.createElement("tr");
        tr.className = "empty-row";
        const td = document.createElement("td");
        td.colSpan = 6;
        td.className = "empty-cell";
        td.textContent = "Could not load validation history.";
        tr.append(td);
        tbody.append(tr);
      });
  }

  function setupDbDashboardControls() {
    const dbBadge = $("dbStatusBadge");
    const refreshAll = () => {
      refreshDatabaseStatus();
      loadDbRecords();
      refreshDatabaseHistory();
    };

    if (dbBadge) dbBadge.addEventListener("click", refreshAll);
    if ($("dbModalRefreshBtn")) $("dbModalRefreshBtn").addEventListener("click", refreshAll);

    // Download buttons
    if ($("dbDlCsvBtn")) $("dbDlCsvBtn").addEventListener("click", () => handleDbExport("csv"));
    if ($("dbDlTxtBtn")) $("dbDlTxtBtn").addEventListener("click", () => handleDbExport("txt"));
    if ($("dbDlExcelBtn")) $("dbDlExcelBtn").addEventListener("click", () => handleDbExport("xlsx"));

    // View tabs (Browse & CRUD vs History)
    document.querySelectorAll(".seg[data-dbview]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const view = btn.dataset.dbview;
        document.querySelectorAll(".seg[data-dbview]").forEach((b) => {
          const active = b.dataset.dbview === view;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", String(active));
        });
        if ($("dbPanelRecords")) $("dbPanelRecords").hidden = view !== "records";
        if ($("dbPanelHistory")) $("dbPanelHistory").hidden = view !== "history";
      });
    });

    // Collection tabs (Validated vs Removed)
    document.querySelectorAll(".seg[data-dbcol]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const col = btn.dataset.dbcol;
        dbState.collection = col;
        dbState.page = 1;
        dbState.editingId = null;
        document.querySelectorAll(".seg[data-dbcol]").forEach((b) =>
          b.classList.toggle("active", b.dataset.dbcol === col)
        );
        if ($("dbExportScope")) $("dbExportScope").value = col;
        loadDbRecords();
      });
    });

    // Search input
    let dbSearchTimer;
    if ($("dbRecordSearch")) {
      $("dbRecordSearch").addEventListener("input", (e) => {
        clearTimeout(dbSearchTimer);
        dbSearchTimer = setTimeout(() => {
          dbState.search = e.target.value;
          dbState.page = 1;
          dbState.editingId = null;
          loadDbRecords();
        }, 200);
      });
    }

    // Pagination
    if ($("dbPrevPageBtn")) {
      $("dbPrevPageBtn").addEventListener("click", () => {
        if (dbState.page > 1) {
          dbState.page -= 1;
          dbState.editingId = null;
          loadDbRecords();
        }
      });
    }
    if ($("dbNextPageBtn")) {
      $("dbNextPageBtn").addEventListener("click", () => {
        if (dbState.page < dbState.pages) {
          dbState.page += 1;
          dbState.editingId = null;
          loadDbRecords();
        }
      });
    }

    // Create / Add record form
    const addForm = $("dbAddForm");
    if ($("dbShowAddBtn") && addForm) {
      $("dbShowAddBtn").addEventListener("click", () => {
        clearDbError();
        addForm.hidden = !addForm.hidden;
        if (!addForm.hidden) {
          if ($("dbAddCollection")) $("dbAddCollection").value = dbState.collection;
          if ($("dbAddEmail")) $("dbAddEmail").focus();
        }
      });
    }
    if ($("dbAddCancelBtn") && addForm) {
      $("dbAddCancelBtn").addEventListener("click", () => {
        addForm.reset();
        addForm.hidden = true;
        clearDbError();
      });
    }
    if (addForm) {
      addForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        clearDbError();
        const email = $("dbAddEmail")?.value?.trim() || "";
        const reason = $("dbAddReason")?.value?.trim() || "";
        const source = $("dbAddSource")?.value?.trim() || "Manual Entry";
        const collection = $("dbAddCollection")?.value || dbState.collection;
        const submitBtn = $("dbAddSubmitBtn");
        if (submitBtn) submitBtn.disabled = true;

        try {
          const res = await fetch("/api/db/records", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ collection, email, reason, source }),
          });
          const payload = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(describeError(payload, res.status));
          addForm.reset();
          addForm.hidden = true;
          showToast(`Added ${email} to database.`);
          if (collection !== dbState.collection) {
            dbState.collection = collection;
            document.querySelectorAll(".seg[data-dbcol]").forEach((b) =>
              b.classList.toggle("active", b.dataset.dbcol === collection)
            );
          }
          dbState.page = 1;
          refreshDatabaseStatus();
          loadDbRecords();
        } catch (err) {
          showDbError(err.message);
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    }
  }

  function setupWelcomeModal() {
    bindModal("welcomeModalOverlay", ["modalCloseX", "modalConfirmBtn"], ["infoModalBtn"]);
    bindModal("settingsModalOverlay", ["settingsModalCloseX", "settingsModalConfirmBtn"]);
    bindModal("dbDashboardModalOverlay", ["dbModalCloseX", "dbModalConfirmBtn"], ["dbStatusBadge"]);
    setupDbDashboardControls();
  }

  setup();
})();
