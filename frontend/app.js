const APP_CONFIG = window.APP_CONFIG || {};
const API_BASE_URL = String(APP_CONFIG.API_BASE_URL || "").trim().replace(/\/+$/, "");
const HEALTH_TIMEOUT_MS = 45000;
const THEME_STORAGE_KEY = "fi-theme";
const MAX_HISTORY_ITEMS = 10;
const UNREACHABLE_MESSAGE =
  "Service unreachable right now. Please try again in a moment.";

let runtimeLimits = {
  maxFileSizeMb: Number(APP_CONFIG.MAX_FILE_SIZE_MB) || 15,
  maxBatchFiles: Number(APP_CONFIG.MAX_BATCH_FILES) || 5,
  maxBatchTotalMb: 50,
  maxPdfPages: 30,
  maxImagePixels: 25000000,
};
let runtimeFeatures = { ocr: true, libreoffice: true, pdf2docx: true };
let matrixRows = [];
let matrixFilter = "all";

let activeNav = "single";
let mode = "single";
let targetFormat = "pdf";
let selectedFiles = [];
let activeXhr = null;
let recentHistory = [];
let lastManifest = null;
let nextFileId = 1;

// DOM references
const navTabs = document.querySelectorAll(".nav-tab");
const modeCards = document.querySelectorAll(".mode-card");
const filterChips = document.querySelectorAll("#filterChips .fmt-chip");
const matrixFilterChips = document.querySelectorAll(".matrix-filter-chip");
const targetPills = document.querySelectorAll("#targetFormatPills .pill-btn");
const healthPill = document.getElementById("healthPill");
const healthText = document.getElementById("healthText");
const themeLightBtn = document.getElementById("themeLightBtn");
const themeDarkBtn = document.getElementById("themeDarkBtn");

const workspaceView = document.getElementById("workspaceView");
const matrixView = document.getElementById("matrixView");
const limitsView = document.getElementById("limitsView");
const workspaceTitle = document.getElementById("workspaceTitle");
const workspaceSubtitle = document.getElementById("workspaceSubtitle");
const clearQueueBtn = document.getElementById("clearQueueBtn");

const dropzone = document.getElementById("dropzone");
const fileInput = document.getElementById("fileInput");
const dropzoneHint = document.getElementById("dropzoneHint");
const queueMeta = document.getElementById("queueMeta");
const fileListEl = document.getElementById("fileList");
const emptyQueueState = document.getElementById("emptyQueueState");
const lossyWarning = document.getElementById("lossyWarning");
const statusEl = document.getElementById("status");
const mergeToggle = document.getElementById("mergeToggle");
const convertBtn = document.getElementById("convertBtn");
const convertBtnLabel = document.getElementById("convertBtnLabel");
const fileCountBadge = document.getElementById("fileCountBadge");
const cancelBtn = document.getElementById("cancelBtn");

const budgetCapLabel = document.getElementById("budgetCapLabel");
const budgetUsedText = document.getElementById("budgetUsedText");
const budgetTotalText = document.getElementById("budgetTotalText");
const budgetBar = document.getElementById("budgetBar");
const budgetCountText = document.getElementById("budgetCountText");
const rateLimitBadge = document.getElementById("rateLimitBadge");
const rateLimitText = document.getElementById("rateLimitText");
const rateLimitMeta = document.getElementById("rateLimitMeta");

const matrixBody = document.getElementById("matrixBody");
const limitsCards = document.getElementById("limitsCards");
const refreshMetaBtn = document.getElementById("refreshMetaBtn");

const recentList = document.getElementById("recentList");
const emptyRecentState = document.getElementById("emptyRecentState");
const clearHistoryBtn = document.getElementById("clearHistoryBtn");
const manifestPanel = document.getElementById("manifestPanel");
const manifestSummary = document.getElementById("manifestSummary");
const manifestItems = document.getElementById("manifestItems");
const downloadManifestBtn = document.getElementById("downloadManifestBtn");

// --- Theme Management ---
function applyTheme(theme) {
  const normalized = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = normalized;
  themeLightBtn.classList.toggle("active", normalized === "light");
  themeLightBtn.setAttribute("aria-pressed", String(normalized === "light"));
  themeDarkBtn.classList.toggle("active", normalized === "dark");
  themeDarkBtn.setAttribute("aria-pressed", String(normalized === "dark"));
  try {
    localStorage.setItem(THEME_STORAGE_KEY, normalized);
  } catch {
    // Storage may be unavailable in strict private browsing modes.
  }
}

function initTheme() {
  let saved = null;
  try {
    saved = localStorage.getItem(THEME_STORAGE_KEY);
  } catch {
    saved = null;
  }
  if (saved === "light" || saved === "dark") {
    applyTheme(saved);
    return;
  }
  const prefersLight =
    window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
  applyTheme(prefersLight ? "light" : "dark");
}

themeLightBtn.addEventListener("click", () => applyTheme("light"));
themeDarkBtn.addEventListener("click", () => applyTheme("dark"));

// --- Helpers ---
function getExt(name) {
  const ext = (String(name || "").split(".").pop() || "").toLowerCase();
  return ext === "jpg" ? "jpeg" : ext;
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0.0 MB";
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function setStatus(message, type = "") {
  statusEl.textContent = message;
  statusEl.className = `status-banner ${type}`.trim();
}

function setHealthState(state, label) {
  healthPill.className = `health-pill ${state}`;
  healthText.textContent = label;
}

function badgeClassForFormat(fmt) {
  const known = ["pdf", "docx", "pptx", "png", "jpeg", "txt"];
  return known.includes(fmt) ? `fmt-${fmt}` : "fmt-txt";
}

function createSvgIcon(kind) {
  const svg = document.createElement("span");
  if (kind === "download") {
    svg.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
  } else {
    svg.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';
  }
  return svg.firstChild;
}

// --- Pure-JS ZIP manifest.json Reader (No External Dependencies) ---
async function extractManifestFromZip(blob) {
  try {
    const bytes = new Uint8Array(await blob.arrayBuffer());
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    let eocdOffset = -1;
    const minSearch = Math.max(0, bytes.length - 65558);
    for (let i = bytes.length - 22; i >= minSearch; i -= 1) {
      if (view.getUint32(i, true) === 0x06054b50) {
        eocdOffset = i;
        break;
      }
    }
    if (eocdOffset === -1) return null;

    const totalEntries = view.getUint16(eocdOffset + 10, true);
    const cdOffset = view.getUint32(eocdOffset + 16, true);
    const decoder = new TextDecoder("utf-8");

    let pos = cdOffset;
    for (let i = 0; i < totalEntries && pos + 46 <= bytes.length; i += 1) {
      if (view.getUint32(pos, true) !== 0x02014b50) break;
      const method = view.getUint16(pos + 10, true);
      const compSize = view.getUint32(pos + 20, true);
      const nameLen = view.getUint16(pos + 28, true);
      const extraLen = view.getUint16(pos + 30, true);
      const commentLen = view.getUint16(pos + 32, true);
      const localOffset = view.getUint32(pos + 42, true);
      const name = decoder.decode(bytes.subarray(pos + 46, pos + 46 + nameLen));
      pos += 46 + nameLen + extraLen + commentLen;

      if (name !== "manifest.json") continue;
      if (localOffset + 30 > bytes.length || view.getUint32(localOffset, true) !== 0x04034b50) {
        return null;
      }
      const lhNameLen = view.getUint16(localOffset + 26, true);
      const lhExtraLen = view.getUint16(localOffset + 28, true);
      const dataStart = localOffset + 30 + lhNameLen + lhExtraLen;
      const compSlice = bytes.subarray(dataStart, dataStart + compSize);

      if (method === 0) {
        return JSON.parse(decoder.decode(compSlice));
      }
      if (method === 8 && typeof DecompressionStream === "function") {
        const stream = new Blob([compSlice])
          .stream()
          .pipeThrough(new DecompressionStream("deflate-raw"));
        const text = await new Response(stream).text();
        return JSON.parse(text);
      }
      return null;
    }
    return null;
  } catch {
    return null;
  }
}

// --- Navigation & Mode Sync ---
function switchNav(nav) {
  activeNav = nav;
  navTabs.forEach((t) => {
    const active = t.dataset.nav === nav;
    t.classList.toggle("active", active);
    t.setAttribute("aria-selected", String(active));
  });

  if (nav === "single" || nav === "batch" || nav === "merge") {
    mode = nav;
    workspaceView.classList.remove("hidden");
    matrixView.classList.add("hidden");
    limitsView.classList.add("hidden");
    syncModeUi();
  } else if (nav === "matrix") {
    workspaceView.classList.add("hidden");
    matrixView.classList.remove("hidden");
    limitsView.classList.add("hidden");
    renderMatrix();
  } else if (nav === "limits") {
    workspaceView.classList.add("hidden");
    matrixView.classList.add("hidden");
    limitsView.classList.remove("hidden");
    renderLimits();
  }
}

function setTargetFormat(fmt) {
  targetFormat = fmt;
  targetPills.forEach((btn) => {
    const active = btn.dataset.target === fmt;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-checked", String(active));
  });
  filterChips.forEach((chip) => {
    chip.classList.toggle("active", chip.dataset.fmt === fmt);
  });
  renderFiles();
}

function syncModeUi() {
  modeCards.forEach((card) => {
    const active = card.dataset.mode === mode;
    card.classList.toggle("active", active);
    card.setAttribute("aria-pressed", String(active));
  });
  fileInput.multiple = mode !== "single";
  mergeToggle.checked = mode === "merge";

  if (mode === "single" && selectedFiles.length > 1) {
    selectedFiles = selectedFiles.slice(0, 1);
  }

  if (mode === "merge") {
    workspaceTitle.textContent = "Cross-Format Merge Workspace";
    workspaceSubtitle.textContent = `Combine 2–${runtimeLimits.maxBatchFiles} files across formats into a single output.`;
    dropzoneHint.textContent = `or click to upload 2–${runtimeLimits.maxBatchFiles} files (Max ${runtimeLimits.maxFileSizeMb} MB each, ${runtimeLimits.maxBatchTotalMb} MB total)`;
  } else if (mode === "batch") {
    workspaceTitle.textContent = "Batch Conversion Workspace";
    workspaceSubtitle.textContent = `Convert up to ${runtimeLimits.maxBatchFiles} files into one ZIP archive with manifest.json.`;
    dropzoneHint.textContent = `or click to upload up to ${runtimeLimits.maxBatchFiles} files (Max ${runtimeLimits.maxFileSizeMb} MB each, ${runtimeLimits.maxBatchTotalMb} MB total)`;
  } else {
    workspaceTitle.textContent = "Single File Workspace";
    workspaceSubtitle.textContent = "Convert one document or image across PNG, JPEG, PDF, DOCX, PPTX, and TXT.";
    dropzoneHint.textContent = `or click to upload (PDF, DOCX, PPTX, TXT, PNG, JPEG — Max ${runtimeLimits.maxFileSizeMb} MB per file)`;
  }

  renderFiles();
}

function updateLossyWarning() {
  if (!selectedFiles.length) {
    lossyWarning.classList.add("hidden");
    return;
  }

  const sources = new Set(selectedFiles.map((item) => getExt(item.file.name)));
  const warnings = [];

  if (matrixRows.length) {
    sources.forEach((src) => {
      const match = matrixRows.find((r) => r.source === src && r.target === targetFormat);
      if (match && match.warning && !warnings.includes(match.warning)) {
        warnings.push(match.warning);
      }
    });
  } else {
    if (sources.has("pdf") && targetFormat === "pptx") {
      warnings.push("PDF → PPTX renders each page as an image slide (not editable text).");
    } else if (
      (sources.has("docx") && targetFormat === "pptx") ||
      (sources.has("pptx") && targetFormat === "docx")
    ) {
      warnings.push("DOCX ↔ PPTX transfers extracted text only; layout and embedded images are dropped.");
    } else if (targetFormat === "txt" && (sources.has("png") || sources.has("jpeg"))) {
      warnings.push("Image → TXT uses English OCR (Tesseract); accuracy depends on image clarity.");
    }
  }

  if (mode === "merge" && ["txt", "docx", "pptx"].includes(targetFormat)) {
    warnings.push("Cross-format merge into TXT/DOCX/PPTX combines extracted text. Choose PDF to preserve visual layouts.");
  }

  if (warnings.length) {
    lossyWarning.textContent = `Note: ${warnings.join(" ")}`;
    lossyWarning.classList.remove("hidden");
  } else {
    lossyWarning.classList.add("hidden");
  }
}

function updateBudgetWidget() {
  const totalBytes = selectedFiles.reduce((acc, item) => acc + item.file.size, 0);
  const capMb = mode === "single" ? runtimeLimits.maxFileSizeMb : runtimeLimits.maxBatchTotalMb;
  const capBytes = capMb * 1024 * 1024;
  const pct = Math.min(100, capBytes > 0 ? (totalBytes / capBytes) * 100 : 0);

  budgetCapLabel.textContent = mode === "single" ? "Single" : mode === "batch" ? "Batch" : "Merge";
  budgetUsedText.textContent = `${(totalBytes / (1024 * 1024)).toFixed(2)} MB`;
  budgetTotalText.textContent = `/ ${capMb.toFixed(1)} MB`;
  budgetBar.style.width = `${pct.toFixed(1)}%`;
  budgetBar.className = `progress-fill ${pct > 95 ? "danger" : pct > 75 ? "warn" : ""}`.trim();

  const maxCount = mode === "single" ? 1 : runtimeLimits.maxBatchFiles;
  budgetCountText.textContent = `${selectedFiles.length} of ${maxCount} file${maxCount === 1 ? "" : "s"} queued`;
}

// --- Queue Rendering ---
function renderFiles() {
  fileListEl.innerHTML = "";
  emptyQueueState.classList.toggle("hidden", selectedFiles.length > 0);
  clearQueueBtn.disabled = Boolean(activeXhr) || selectedFiles.length === 0;
  queueMeta.textContent = selectedFiles.length
    ? `${selectedFiles.length} file${selectedFiles.length === 1 ? "" : "s"} ready → ${targetFormat.toUpperCase()}`
    : "No files queued";

  selectedFiles.forEach((item, index) => {
    const ext = getExt(item.file.name);
    const li = document.createElement("li");
    li.className = "file-card";

    const badge = document.createElement("div");
    badge.className = `file-badge ${badgeClassForFormat(ext)}`;
    badge.textContent = ext.toUpperCase().slice(0, 4);
    li.appendChild(badge);

    const info = document.createElement("div");
    info.className = "file-info";

    const nameRow = document.createElement("div");
    nameRow.className = "file-name-row";
    const nameEl = document.createElement("span");
    nameEl.className = "file-name";
    nameEl.textContent = item.file.name;
    const sizeEl = document.createElement("span");
    sizeEl.className = "file-size";
    sizeEl.textContent = formatBytes(item.file.size);
    nameRow.appendChild(nameEl);
    nameRow.appendChild(sizeEl);
    info.appendChild(nameRow);

    const track = document.createElement("div");
    track.className = "progress-track";
    const fill = document.createElement("div");
    fill.className = `progress-fill ${item.state === "converting" ? "indeterminate" : ""}`.trim();
    fill.style.width = item.state === "done" ? "100%" : `${item.progress || 0}%`;
    track.appendChild(fill);
    info.appendChild(track);

    const st = document.createElement("span");
    st.className = `file-status-text ${item.state === "done" ? "ok" : item.state === "error" ? "error" : ""}`.trim();
    st.textContent = item.statusText || "Ready";
    info.appendChild(st);
    li.appendChild(info);

    const routePill = document.createElement("span");
    routePill.className = "file-route-pill";
    routePill.textContent = `${ext.toUpperCase()} → ${targetFormat.toUpperCase()}`;
    li.appendChild(routePill);

    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "icon-btn danger";
    removeBtn.disabled = Boolean(activeXhr);
    removeBtn.setAttribute("aria-label", `Remove ${item.file.name}`);
    removeBtn.appendChild(createSvgIcon("trash"));
    removeBtn.addEventListener("click", () => {
      selectedFiles.splice(index, 1);
      renderFiles();
    });
    li.appendChild(removeBtn);

    fileListEl.appendChild(li);
  });

  const minFiles = mode === "merge" ? 2 : 1;
  convertBtn.disabled = Boolean(activeXhr) || !API_BASE_URL || selectedFiles.length < minFiles;
  convertBtnLabel.textContent =
    mode === "merge"
      ? "Merge & Download"
      : mode === "batch"
      ? "Convert Batch (ZIP)"
      : "Convert & Download";

  if (selectedFiles.length > 0) {
    fileCountBadge.textContent = `${selectedFiles.length} file${selectedFiles.length === 1 ? "" : "s"}`;
    fileCountBadge.classList.remove("hidden");
  } else {
    fileCountBadge.classList.add("hidden");
  }

  updateBudgetWidget();
  updateLossyWarning();
}

function addFiles(incoming) {
  if (activeXhr) return;
  setStatus("");
  const maxSingleBytes = runtimeLimits.maxFileSizeMb * 1024 * 1024;
  const maxTotalBytes = runtimeLimits.maxBatchTotalMb * 1024 * 1024;
  const files = Array.from(incoming);

  for (const file of files) {
    if (file.size > maxSingleBytes) {
      setStatus(`"${file.name}" exceeds the ${runtimeLimits.maxFileSizeMb} MB limit.`, "error");
      continue;
    }
    const entry = {
      id: nextFileId++,
      file,
      progress: 0,
      state: "ready",
      statusText: "Ready",
    };
    if (mode === "single") {
      selectedFiles = [entry];
    } else {
      if (selectedFiles.length >= runtimeLimits.maxBatchFiles) {
        setStatus(`Maximum ${runtimeLimits.maxBatchFiles} files allowed.`, "error");
        break;
      }
      const nextTotal =
        selectedFiles.reduce((sum, item) => sum + item.file.size, 0) + file.size;
      if (nextTotal > maxTotalBytes) {
        setStatus(
          `Adding "${file.name}" exceeds the ${runtimeLimits.maxBatchTotalMb} MB combined limit.`,
          "error"
        );
        break;
      }
      selectedFiles.push(entry);
    }
  }
  renderFiles();
}

// --- Matrix & Limits Views ---
function renderMatrix() {
  matrixBody.innerHTML = "";
  if (!matrixRows.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 4;
    td.className = "muted-cell";
    td.textContent = "Matrix unavailable right now. Check backend connection and retry.";
    tr.appendChild(td);
    matrixBody.appendChild(tr);
    return;
  }

  const filtered =
    matrixFilter === "all"
      ? matrixRows
      : matrixRows.filter((r) => r.source === matrixFilter || r.target === matrixFilter);

  filtered.forEach((row) => {
    const tr = document.createElement("tr");

    const tdPair = document.createElement("td");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "matrix-row-btn";
    btn.textContent = `${row.source.toUpperCase()} → ${row.target.toUpperCase()}`;
    btn.addEventListener("click", () => {
      setTargetFormat(row.target);
      switchNav("single");
    });
    tdPair.appendChild(btn);
    tr.appendChild(tdPair);

    const tdEngine = document.createElement("td");
    tdEngine.textContent = row.engine;
    tr.appendChild(tdEngine);

    const tdFidelity = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = row.lossy ? "badge-lossy" : "badge-ok";
    badge.textContent = row.lossy ? "Lossy" : "Lossless";
    tdFidelity.appendChild(badge);
    tr.appendChild(tdFidelity);

    const tdNote = document.createElement("td");
    tdNote.textContent = row.warning || "Preserves layout/content where supported.";
    tr.appendChild(tdNote);

    matrixBody.appendChild(tr);
  });
}

function renderLimits() {
  limitsCards.innerHTML = "";
  const cards = [
    ["Max File Size", `${runtimeLimits.maxFileSizeMb} MB`],
    ["Max Batch / Merge Files", `${runtimeLimits.maxBatchFiles} files`],
    ["Max Combined Upload", `${runtimeLimits.maxBatchTotalMb} MB`],
    ["Max PDF Pages", `${runtimeLimits.maxPdfPages} pages`],
    ["Max Image Pixels", `${(runtimeLimits.maxImagePixels / 1_000_000).toFixed(0)} MP`],
    ["OCR Engine", runtimeFeatures.ocr ? "Enabled" : "Disabled"],
    ["LibreOffice", runtimeFeatures.libreoffice ? "Enabled" : "Disabled"],
    ["PDF → DOCX", runtimeFeatures.pdf2docx ? "Enabled" : "Disabled"],
  ];

  cards.forEach(([label, value]) => {
    const div = document.createElement("div");
    div.className = "limit-card";
    const sm = document.createElement("small");
    sm.textContent = label;
    const st = document.createElement("strong");
    st.textContent = value;
    div.appendChild(sm);
    div.appendChild(st);
    limitsCards.appendChild(div);
  });
}

// --- Recent Activity & Manifest Rendering ---
function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function recordHistory(filename, blob, fmt, ok, note) {
  recentHistory.unshift({
    filename,
    blob,
    fmt,
    size: blob ? blob.size : 0,
    ok,
    note,
    time: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
  });
  if (recentHistory.length > MAX_HISTORY_ITEMS) {
    recentHistory.length = MAX_HISTORY_ITEMS;
  }
  renderHistory();
}

function renderHistory() {
  recentList.innerHTML = "";
  emptyRecentState.classList.toggle("hidden", recentHistory.length > 0);
  clearHistoryBtn.classList.toggle("hidden", recentHistory.length === 0);

  recentHistory.forEach((item) => {
    const li = document.createElement("li");
    li.className = "recent-card";

    const badge = document.createElement("div");
    badge.className = `recent-badge ${badgeClassForFormat(item.fmt)}`;
    badge.textContent = String(item.fmt || "zip").toUpperCase().slice(0, 4);
    li.appendChild(badge);

    const meta = document.createElement("div");
    meta.className = "recent-meta";
    const title = document.createElement("strong");
    title.textContent = item.filename;
    const sub = document.createElement("small");
    sub.textContent = item.ok
      ? `${formatBytes(item.size)} · ${item.time}`
      : `${item.note} · ${item.time}`;
    meta.appendChild(title);
    meta.appendChild(sub);
    li.appendChild(meta);

    if (item.ok && item.blob) {
      const dl = document.createElement("button");
      dl.type = "button";
      dl.className = "icon-btn";
      dl.setAttribute("aria-label", `Download ${item.filename}`);
      dl.appendChild(createSvgIcon("download"));
      dl.addEventListener("click", () => triggerBlobDownload(item.blob, item.filename));
      li.appendChild(dl);
    }

    recentList.appendChild(li);
  });
}

function renderManifest(manifest) {
  lastManifest = manifest;
  if (!manifest || !Array.isArray(manifest.items)) {
    manifestPanel.classList.add("hidden");
    return;
  }
  manifestPanel.classList.remove("hidden");
  manifestSummary.textContent = `${manifest.succeeded} succeeded · ${manifest.failed} failed · ${manifest.total} total → ${String(manifest.target_format || "").toUpperCase()}`;
  manifestItems.innerHTML = "";

  manifest.items.forEach((entry) => {
    const li = document.createElement("li");
    li.className = "manifest-item";

    const top = document.createElement("div");
    top.className = "manifest-item-top";
    const name = document.createElement("span");
    name.className = "manifest-item-name";
    name.textContent = entry.output_file || entry.input_name || `Item ${entry.index}`;
    const pill = document.createElement("span");
    pill.className = entry.status === "ok" ? "badge-ok" : "badge-err";
    pill.textContent = entry.status === "ok" ? "OK" : entry.error_code || "ERROR";
    top.appendChild(name);
    top.appendChild(pill);
    li.appendChild(top);

    if (entry.message) {
      const msg = document.createElement("small");
      msg.className = "file-status-text error";
      msg.textContent = entry.message;
      li.appendChild(msg);
    }
    manifestItems.appendChild(li);
  });
}

// --- Backend Health & Formats Metadata ---
async function checkBackendHealth() {
  if (!API_BASE_URL) {
    setHealthState("down", "No API URL");
    setStatus(
      "API URL is missing in config.js. Service unreachable until configured.",
      "error"
    );
    renderFiles();
    return false;
  }

  setHealthState("checking", "Checking…");
  const healthController = new AbortController();
  const timeoutId = setTimeout(() => healthController.abort(), HEALTH_TIMEOUT_MS);

  try {
    const response = await fetch(`${API_BASE_URL}/health`, {
      method: "GET",
      cache: "no-store",
      signal: healthController.signal,
    });
    if (!response.ok) throw new Error("Health check failed");
    const payload = await response.json();
    if (!payload || payload.status !== "ok") throw new Error("Unexpected payload");

    setHealthState("ready", "Ready");
    if (!activeXhr && statusEl.textContent === UNREACHABLE_MESSAGE) {
      setStatus("");
    }
    return true;
  } catch {
    setHealthState("down", "Unreachable");
    if (!activeXhr) {
      setStatus(UNREACHABLE_MESSAGE, "error");
    }
    return false;
  } finally {
    clearTimeout(timeoutId);
  }
}

async function fetchFormatsMetadata() {
  if (!API_BASE_URL) return;
  try {
    const resp = await fetch(`${API_BASE_URL}/formats`, { cache: "no-store" });
    if (!resp.ok) return;
    const data = await resp.json();
    if (Array.isArray(data.matrix)) {
      matrixRows = data.matrix;
    }
    if (data.limits && typeof data.limits === "object") {
      runtimeLimits = {
        maxFileSizeMb: Number(data.limits.max_file_size_mb) || runtimeLimits.maxFileSizeMb,
        maxBatchFiles: Number(data.limits.max_batch_files) || runtimeLimits.maxBatchFiles,
        maxBatchTotalMb: Number(data.limits.max_batch_total_mb) || runtimeLimits.maxBatchTotalMb,
        maxPdfPages: Number(data.limits.max_pdf_pages) || runtimeLimits.maxPdfPages,
        maxImagePixels: Number(data.limits.max_image_pixels) || runtimeLimits.maxImagePixels,
      };
    }
    if (data.features && typeof data.features === "object") {
      runtimeFeatures = {
        ocr: Boolean(data.features.ocr),
        libreoffice: Boolean(data.features.libreoffice),
        pdf2docx: Boolean(data.features.pdf2docx),
      };
    }
    syncModeUi();
    if (activeNav === "matrix") renderMatrix();
    if (activeNav === "limits") renderLimits();
  } catch {
    // Keep graceful fallback limits when /formats cannot be reached.
  }
}

function updateRateLimitFromHeaders(xhr) {
  const limit = xhr.getResponseHeader("X-RateLimit-Limit");
  const remaining = xhr.getResponseHeader("X-RateLimit-Remaining");
  if (limit && remaining) {
    rateLimitBadge.textContent = `${remaining}/${limit}`;
    rateLimitText.textContent = `${remaining} of ${limit} requests left in current window`;
  }
}

// --- Upload & Convert with Real Progress (XHR) ---
function runConversion() {
  if (!API_BASE_URL) {
    setStatus(
      "API URL is missing in config.js. Service unreachable until configured.",
      "error"
    );
    return;
  }

  const formData = new FormData();
  formData.append("target_format", targetFormat);
  let endpoint = "/convert";
  if (mode === "single") {
    formData.append("file", selectedFiles[0].file);
  } else {
    endpoint = mode === "merge" ? "/merge" : "/convert-batch";
    selectedFiles.forEach((item) => formData.append("files", item.file));
  }

  const xhr = new XMLHttpRequest();
  activeXhr = xhr;
  xhr.open("POST", `${API_BASE_URL}${endpoint}`, true);
  xhr.responseType = "blob";

  selectedFiles.forEach((item) => {
    item.progress = 0;
    item.state = "uploading";
    item.statusText = "Uploading 0%";
  });
  cancelBtn.classList.remove("hidden");
  setStatus("Uploading… (first request may take ~40s if the server is waking up)");
  renderFiles();

  xhr.upload.addEventListener("progress", (evt) => {
    if (!evt.lengthComputable) return;
    const pct = Math.min(99, Math.round((evt.loaded / evt.total) * 100));
    selectedFiles.forEach((item) => {
      item.progress = pct;
      item.state = pct >= 99 ? "converting" : "uploading";
      item.statusText = pct >= 99 ? "Converting on server…" : `Uploading ${pct}%`;
    });
    renderFiles();
  });

  xhr.addEventListener("load", async () => {
    activeXhr = null;
    cancelBtn.classList.add("hidden");
    updateRateLimitFromHeaders(xhr);

    const requestId = xhr.getResponseHeader("X-Request-ID");
    const reqSuffix = requestId ? ` (ref: ${requestId})` : "";

    if (xhr.status < 200 || xhr.status >= 300) {
      let errMsg = `Request failed (${xhr.status})`;
      try {
        const text = await xhr.response.text();
        const parsed = JSON.parse(text);
        if (parsed && parsed.error) {
          errMsg =
            typeof parsed.error === "string"
              ? parsed.error
              : parsed.error.message || errMsg;
        }
      } catch {
        // Non-JSON error body
      }
      if (xhr.status === 429 || xhr.status === 503) {
        const retryAfter = xhr.getResponseHeader("Retry-After");
        if (retryAfter) {
          errMsg += ` Retry after ${retryAfter}s.`;
        }
      }
      selectedFiles.forEach((item) => {
        item.progress = 0;
        item.state = "error";
        item.statusText = "Failed";
      });
      setStatus(`${errMsg}${reqSuffix}`, "error");
      recordHistory(
        selectedFiles[0]?.file.name || "conversion",
        null,
        targetFormat,
        false,
        `HTTP ${xhr.status}`
      );
      renderFiles();
      return;
    }

    const blob = xhr.response;
    const disposition = xhr.getResponseHeader("Content-Disposition") || "";
    const match = disposition.match(/filename="?([^";]+)"?/i);
    const filename = match
      ? match[1]
      : mode === "batch"
      ? `converted_${targetFormat}s.zip`
      : `output.${targetFormat}`;

    if (mode === "batch") {
      const manifest = await extractManifestFromZip(blob);
      renderManifest(manifest);
    }

    selectedFiles.forEach((item) => {
      item.progress = 100;
      item.state = "done";
      item.statusText = "Done";
    });
    triggerBlobDownload(blob, filename);
    const outFmt = filename.toLowerCase().endsWith(".zip") ? "zip" : targetFormat;
    recordHistory(filename, blob, outFmt, true, "Done");
    setStatus(`Done! Downloaded ${filename}.`, "success");
    renderFiles();
  });

  xhr.addEventListener("error", () => {
    activeXhr = null;
    cancelBtn.classList.add("hidden");
    selectedFiles.forEach((item) => {
      item.progress = 0;
      item.state = "error";
      item.statusText = "Network error";
    });
    setStatus(UNREACHABLE_MESSAGE, "error");
    setHealthState("down", "Unreachable");
    renderFiles();
  });

  xhr.addEventListener("abort", () => {
    activeXhr = null;
    cancelBtn.classList.add("hidden");
    selectedFiles.forEach((item) => {
      item.progress = 0;
      item.state = "ready";
      item.statusText = "Cancelled";
    });
    setStatus("Conversion cancelled.", "error");
    renderFiles();
  });

  xhr.send(formData);
}

// --- Event Wiring ---
navTabs.forEach((tab) => {
  tab.addEventListener("click", () => switchNav(tab.dataset.nav));
});

modeCards.forEach((card) => {
  card.addEventListener("click", () => switchNav(card.dataset.mode));
});

targetPills.forEach((btn) => {
  btn.addEventListener("click", () => setTargetFormat(btn.dataset.target));
});

filterChips.forEach((chip) => {
  chip.addEventListener("click", () => {
    const fmt = chip.dataset.fmt;
    setTargetFormat(fmt);
    if (activeNav === "matrix") {
      matrixFilter = fmt;
      matrixFilterChips.forEach((c) =>
        c.classList.toggle("active", c.dataset.mfilter === fmt)
      );
      renderMatrix();
    }
  });
});

matrixFilterChips.forEach((chip) => {
  chip.addEventListener("click", () => {
    matrixFilter = chip.dataset.mfilter;
    matrixFilterChips.forEach((c) => c.classList.toggle("active", c === chip));
    renderMatrix();
  });
});

mergeToggle.addEventListener("change", () => {
  if (mergeToggle.checked) {
    switchNav("merge");
  } else {
    switchNav("batch");
  }
});

dropzone.addEventListener("click", () => fileInput.click());
dropzone.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    fileInput.click();
  }
});
dropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropzone.classList.add("dragover");
});
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("dragover");
  addFiles(e.dataTransfer.files);
});

fileInput.addEventListener("change", (e) => {
  addFiles(e.target.files);
  fileInput.value = "";
});

clearQueueBtn.addEventListener("click", () => {
  selectedFiles = [];
  setStatus("");
  renderFiles();
});

clearHistoryBtn.addEventListener("click", () => {
  recentHistory = [];
  renderHistory();
});

downloadManifestBtn.addEventListener("click", () => {
  if (!lastManifest) return;
  const blob = new Blob([JSON.stringify(lastManifest, null, 2)], {
    type: "application/json",
  });
  triggerBlobDownload(blob, "manifest.json");
});

convertBtn.addEventListener("click", runConversion);
cancelBtn.addEventListener("click", () => {
  if (activeXhr) {
    activeXhr.abort();
  }
});

healthPill.addEventListener("click", async () => {
  const ok = await checkBackendHealth();
  if (ok) fetchFormatsMetadata();
});

refreshMetaBtn.addEventListener("click", async () => {
  const ok = await checkBackendHealth();
  if (ok) await fetchFormatsMetadata();
});

// Keep rateLimitMeta subtle note clear if headers have not arrived yet
if (rateLimitMeta && !API_BASE_URL) {
  rateLimitMeta.textContent = "Configure API_BASE_URL in frontend/config.js to connect.";
}

// --- Boot ---
initTheme();
syncModeUi();
renderHistory();
renderLimits();
checkBackendHealth().then((ok) => {
  if (ok) fetchFormatsMetadata();
});