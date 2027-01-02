import { fetchJsonWithRetry, uploadWithRetry, warmUpHealth } from "./modules/api.js";
import { initTheme } from "./modules/theme.js";
import {
  badgeClassForFormat,
  createSvgIcon,
  formatBytes,
  getExt,
  renderHistoryItems,
  renderLimitCards,
  renderManifestView,
  renderMatrixRows,
  renderModeOptions,
  triggerBlobDownload,
} from "./modules/ui.js";
import {
  assessLocalSupport,
  detectLocalCapabilities,
  revokeAllTrackedObjectUrls,
  runLocalJob,
} from "./modules/local-processor.js";
import { initEditStudio } from "./modules/edit-studio.js";
import { extractManifestFromZip } from "./modules/zip.js";

const APP_CONFIG = window.APP_CONFIG || {};
const API_BASE_URL = String(APP_CONFIG.API_BASE_URL || "")
  .trim()
  .replace(/\/+$/, "");
const MAX_HISTORY_ITEMS = 10;
const UNREACHABLE_MESSAGE = "Service unreachable right now. Please try again in a moment.";

let runtimeLimits = {
  maxFileSizeMb: Number(APP_CONFIG.MAX_FILE_SIZE_MB) || 15,
  maxBatchFiles: Number(APP_CONFIG.MAX_BATCH_FILES) || 5,
  maxBatchTotalMb: 50,
  maxPdfPages: 30,
  maxImagePixels: 25000000,
};
let runtimeFeatures = { ocr: true, libreoffice: true, pdf2docx: true };
let matrixRows = [];
let modeCatalog = [];
let mergeWarnings = {};
let matrixFilter = "all";
let matrixSearch = "";

let activeNav = "single";
let mode = "single";
let conversionMode = "standard";
let qualityBounds = { min: 10, max: 100, default: 85 };
let maxDimBounds = { min: 100, max: 4096 };
let qualityDirty = false;
let ocrLanguages = [{ id: "eng", label: "English" }];
let ocrLang = "eng";
let targetFormat = "pdf";
let selectedFiles = [];
let activeJob = null;
let recentHistory = [];
let lastManifest = null;
let nextFileId = 1;
let processingTarget = "server";
const localCaps = detectLocalCapabilities();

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
const editToolsView = document.getElementById("editToolsView");
const appShell = document.querySelector(".app-shell");
const moreTargetSelect = document.getElementById("moreTargetSelect");
const matrixSearchInput = document.getElementById("matrixSearchInput");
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
const conversionModeSelect = document.getElementById("conversionModeSelect");
const modeHint = document.getElementById("modeHint");
const pdfPasswordRow = document.getElementById("pdfPasswordRow");
const pdfPasswordInput = document.getElementById("pdfPasswordInput");
const togglePasswordBtn = document.getElementById("togglePasswordBtn");
const pageRangeRow = document.getElementById("pageRangeRow");
const pageRangeInput = document.getElementById("pageRangeInput");
const imageQualityRow = document.getElementById("imageQualityRow");
const imageQualityInput = document.getElementById("imageQualityInput");
const imageQualityValue = document.getElementById("imageQualityValue");
const outputNameInput = document.getElementById("outputNameInput");
const ocrLangRow = document.getElementById("ocrLangRow");
const ocrLangSelect = document.getElementById("ocrLangSelect");
const stripMetadataRow = document.getElementById("stripMetadataRow");
const stripMetadataInput = document.getElementById("stripMetadataInput");
const maxDimRow = document.getElementById("maxDimRow");
const maxDimInput = document.getElementById("maxDimInput");
const rotateRow = document.getElementById("rotateRow");
const rotateSelect = document.getElementById("rotateSelect");
const mergeToggle = document.getElementById("mergeToggle");
const retryBtn = document.getElementById("retryBtn");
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
const procServerBtn = document.getElementById("procServerBtn");
const procLocalBtn = document.getElementById("procLocalBtn");
const localBadge = document.getElementById("localBadge");
const localCapHint = document.getElementById("localCapHint");
const localSwitchConfirm = document.getElementById("localSwitchConfirm");
const localSwitchMsg = document.getElementById("localSwitchMsg");
const confirmSwitchServerBtn = document.getElementById("confirmSwitchServerBtn");
const cancelSwitchServerBtn = document.getElementById("cancelSwitchServerBtn");
const localSplitRow = document.getElementById("localSplitRow");
const localSplitToggle = document.getElementById("localSplitToggle");
const localSplitOptions = document.getElementById("localSplitOptions");
const localSplitMode = document.getElementById("localSplitMode");
const localSplitRange = document.getElementById("localSplitRange");
const localSplitEvery = document.getElementById("localSplitEvery");

function setStatus(message, type = "") {
  statusEl.textContent = message;
  statusEl.className = `status-banner ${type}`.trim();
}

function setHealthState(state, label) {
  healthPill.className = `health-pill ${state}`;
  healthText.textContent = label;
}

function hideRetry() {
  retryBtn.classList.add("hidden");
}

function hideLocalSwitchConfirm() {
  if (localSwitchConfirm) localSwitchConfirm.classList.add("hidden");
}

function showLocalSwitchConfirm(reason) {
  if (!localSwitchConfirm || !localSwitchMsg) return;
  localSwitchMsg.textContent = `${reason} Switch to server processing (uploads your file to the API)?`;
  localSwitchConfirm.classList.remove("hidden");
}

function syncProcessingTargetUi() {
  const isLocal = processingTarget === "local";
  if (procServerBtn) {
    procServerBtn.classList.toggle("active", !isLocal);
    procServerBtn.setAttribute("aria-pressed", String(!isLocal));
  }
  if (procLocalBtn) {
    procLocalBtn.classList.toggle("active", isLocal);
    procLocalBtn.setAttribute("aria-pressed", String(isLocal));
  }
  if (localBadge) localBadge.classList.toggle("hidden", !isLocal);
  if (localCapHint) {
    if (isLocal) {
      const capsList = [
        localCaps.webpEncode ? "WebP" : null,
        localCaps.worker ? "Worker" : "MainThread",
        localCaps.pdfLocal ? "PDF-lib" : null,
      ]
        .filter(Boolean)
        .join(" · ");
      localCapHint.textContent = `PNG/JPEG/WebP · PDF merge/split/rotate (${capsList})`;
      localCapHint.classList.remove("hidden");
    } else {
      localCapHint.classList.add("hidden");
    }
  }
  if (!isLocal) {
    hideLocalSwitchConfirm();
  }
  syncLocalSplitRow();
}

function syncLocalSplitRow() {
  if (!localSplitRow) return;
  const canSplit =
    processingTarget === "local" &&
    mode === "single" &&
    selectedFiles.length === 1 &&
    getExt(selectedFiles[0].file.name) === "pdf" &&
    targetFormat === "pdf";
  localSplitRow.classList.toggle("hidden", !canSplit);
  if (!canSplit && localSplitToggle) {
    localSplitToggle.checked = false;
  }
  const showOpts = canSplit && Boolean(localSplitToggle?.checked);
  if (localSplitOptions) localSplitOptions.classList.toggle("hidden", !showOpts);
  const sMode = localSplitMode ? localSplitMode.value : "each";
  if (localSplitRange) localSplitRange.classList.toggle("hidden", !showOpts || sMode !== "range");
  if (localSplitEvery) localSplitEvery.classList.toggle("hidden", !showOpts || sMode !== "every_n");
}

function setProcessingTarget(next) {
  processingTarget = next === "local" ? "local" : "server";
  hideLocalSwitchConfirm();
  syncProcessingTargetUi();
  renderFiles();
}

async function runLocalConversion() {
  const effectiveMode =
    mode === "single" && localSplitToggle?.checked && targetFormat === "pdf" ? "split" : mode;
  const assessment = assessLocalSupport({
    files: selectedFiles.map((item) => item.file),
    mode: effectiveMode,
    targetFormat,
    rotate: Number(rotateSelect.value || 0),
    capabilities: localCaps,
  });

  if (!assessment.supported) {
    showLocalSwitchConfirm(assessment.reason);
    setStatus("Local mode cannot handle this conversion. Confirm to switch to server.", "error");
    return;
  }

  hideLocalSwitchConfirm();
  hideRetry();
  clearRuntimeWarnings();

  selectedFiles.forEach((item) => {
    item.progress = 0;
    item.state = "converting";
    item.statusText = "Preparing locally…";
  });
  cancelBtn.classList.remove("hidden");
  setStatus("Processing locally in your browser — no files are uploaded.");

  const job = runLocalJob({
    task: assessment.task,
    files: selectedFiles.map((item) => item.file),
    targetFormat,
    quality: Number(imageQualityInput.value || qualityBounds.default),
    maxDim: maxDimInput.value.trim() ? Number(maxDimInput.value.trim()) : null,
    rotate: Number(rotateSelect.value || 0),
    outputName: outputNameInput.value.trim(),
    splitMode: localSplitMode ? localSplitMode.value : "each",
    pageRange: localSplitRange ? localSplitRange.value.trim() : "",
    splitEvery: localSplitEvery ? Number(localSplitEvery.value || 1) : 1,
    onStage: (stage, message) => {
      selectedFiles.forEach((item) => {
        item.progress = 0;
        item.state = "converting";
        item.statusText = message || `${stage}…`;
      });
      setStatus(`${message} (On-device · no upload)`);
      renderFiles();
    },
  });

  activeJob = job;
  renderFiles();
  const res = await job.promise;
  activeJob = null;
  cancelBtn.classList.add("hidden");

  if (res.cancelled) {
    selectedFiles.forEach((item) => {
      item.progress = 0;
      item.state = "ready";
      item.statusText = "Cancelled";
    });
    setStatus("Local conversion cancelled.", "error");
    renderFiles();
    return;
  }

  if (!res.ok) {
    selectedFiles.forEach((item) => {
      item.progress = 0;
      item.state = "error";
      item.statusText = "Local error";
    });
    setStatus(res.errorMessage || "Local processing failed.", "error");
    renderFiles();
    return;
  }

  if (res.manifest) {
    lastManifest = res.manifest;
    if (Array.isArray(res.manifest.items)) {
      renderManifestView(manifestPanel, manifestSummary, manifestItems, res.manifest);
    }
  }
  const warns = Array.isArray(res.warnings) ? res.warnings : [];
  if (warns.length > 0) {
    showRuntimeWarnings(warns, { fallback: false });
  }

  selectedFiles.forEach((item) => {
    item.progress = 100;
    item.state = "done";
    item.statusText = "Done locally";
  });
  triggerBlobDownload(res.blob, res.filename);
  const outFmt = res.filename.toLowerCase().endsWith(".zip") ? "zip" : targetFormat;
  recordHistory(res.filename, res.blob, outFmt, true, "Local · On-device");
  const sizeNote = `${formatBytes(res.blob.size)}`;
  const dimNote = res.meta?.width ? ` · ${res.meta.width}x${res.meta.height} px` : "";
  const pageNote = res.meta?.pageCount ? ` · ${res.meta.pageCount} pg` : "";
  setStatus(
    `Done locally! Downloaded ${res.filename} (${sizeNote}${dimNote}${pageNote}). No upload.`,
    "success"
  );
  renderFiles();
}

function getRuntimeWarningsEl() {
  return document.getElementById("runtimeWarnings");
}

function clearRuntimeWarnings() {
  const el = getRuntimeWarningsEl();
  if (!el) return;
  el.replaceChildren();
  el.classList.add("hidden");
}

function parseConversionWarnings(rawHeader) {
  if (!rawHeader) return [];
  try {
    const parsed = JSON.parse(rawHeader);
    return Array.isArray(parsed) ? parsed.filter((w) => w && typeof w.message === "string") : [];
  } catch {
    return [];
  }
}

function showRuntimeWarnings(warnings, { fallback = false, editable = "" } = {}) {
  const el = getRuntimeWarningsEl();
  if (!el || !warnings.length) {
    clearRuntimeWarnings();
    return;
  }
  el.replaceChildren();
  const heading = document.createElement("strong");
  if (editable === "false" || warnings.some((w) => w.editable === false)) {
    heading.textContent = fallback
      ? "Fallback used — output is not editable text:"
      : "Output notice — image-based (not editable text):";
  } else if (fallback || warnings.some((w) => w.fallback_used)) {
    heading.textContent = "Conversion fallback notice:";
  } else {
    heading.textContent = "Conversion notice:";
  }
  el.appendChild(heading);

  const list = document.createElement("ul");
  list.className = "runtime-warning-list";
  warnings.forEach((warning) => {
    const li = document.createElement("li");
    li.textContent = warning.message;
    list.appendChild(li);
  });
  el.appendChild(list);
  el.classList.remove("hidden");
}

function hasQueuedPdf() {
  return selectedFiles.some((item) => getExt(item.file.name) === "pdf");
}

function clearFieldError(el) {
  if (!el) return;
  el.classList.remove("input-error");
  el.removeAttribute("aria-invalid");
}

function markFieldError(el) {
  if (!el) return;
  el.classList.add("input-error");
  el.setAttribute("aria-invalid", "true");
  el.focus();
}

function clearPasswordInput() {
  pdfPasswordInput.value = "";
  pdfPasswordInput.type = "password";
  clearFieldError(pdfPasswordInput);
  togglePasswordBtn.textContent = "Show";
  togglePasswordBtn.setAttribute("aria-pressed", "false");
}

function clearPageRangeInput() {
  pageRangeInput.value = "";
  clearFieldError(pageRangeInput);
}

function syncPasswordRow() {
  const show = hasQueuedPdf();
  pdfPasswordRow.classList.toggle("hidden", !show);
  if (!show) {
    clearPasswordInput();
  }
  const showPageRange = mode === "single" && show;
  pageRangeRow.classList.toggle("hidden", !showPageRange);
  if (!showPageRange) {
    clearPageRangeInput();
  }
}

function computeAllowedModes() {
  if (!modeCatalog.length) {
    return ["standard"];
  }
  if (!selectedFiles.length) {
    return modeCatalog.map((entry) => entry.id);
  }
  const sources = new Set(selectedFiles.map((item) => getExt(item.file.name)));
  const allowed = new Set(["standard"]);

  if (mode === "merge") {
    if (targetFormat === "png" || targetFormat === "jpeg") {
      allowed.add("fast");
      allowed.add("high_quality");
    } else if (sources.has("pdf") && ["txt", "docx", "pptx"].includes(targetFormat)) {
      allowed.add("ocr");
    }
    return Array.from(allowed);
  }

  sources.forEach((src) => {
    const match = matrixRows.find((r) => r.source === src && r.target === targetFormat);
    if (match && Array.isArray(match.modes)) {
      match.modes.forEach((m) => allowed.add(m));
    }
  });
  return Array.from(allowed);
}

function qualityPresetForMode(activeMode) {
  if (activeMode === "fast") return Math.max(qualityBounds.min, 65);
  if (activeMode === "high_quality") return Math.min(qualityBounds.max, 95);
  return qualityBounds.default;
}

function syncOcrLangRow() {
  const usesOcr = selectedFiles.some((item) => {
    const ext = getExt(item.file.name);
    if (targetFormat === "txt") {
      return ext === "png" || ext === "jpeg" || (ext === "pdf" && conversionMode === "ocr");
    }
    if (targetFormat === "docx") {
      return ext === "pdf" && (conversionMode === "ocr" || conversionMode === "editable");
    }
    return false;
  });
  ocrLangRow.classList.toggle("hidden", !usesOcr);
  ocrLangSelect.replaceChildren();
  ocrLanguages.forEach((lang) => {
    const opt = document.createElement("option");
    opt.value = lang.id;
    opt.textContent = lang.label;
    ocrLangSelect.appendChild(opt);
  });
  if (!ocrLanguages.some((l) => l.id === ocrLang)) {
    ocrLang = "eng";
  }
  ocrLangSelect.value = ocrLang;
}

function syncB8B9Rows() {
  const showStrip = targetFormat === "pdf";
  stripMetadataRow.classList.toggle("hidden", !showStrip);
  if (!showStrip) {
    stripMetadataInput.checked = false;
  }
  rotateRow.classList.toggle("hidden", !showStrip);
  if (!showStrip) {
    rotateSelect.value = "";
  }
  const showMaxDim = ["png", "jpeg", "webp"].includes(targetFormat);
  maxDimRow.classList.toggle("hidden", !showMaxDim);
  if (!showMaxDim) {
    maxDimInput.value = "";
    clearFieldError(maxDimInput);
  } else {
    maxDimInput.min = String(maxDimBounds.min);
    maxDimInput.max = String(maxDimBounds.max);
  }
}

function syncQualityRow() {
  const show = targetFormat === "jpeg" || targetFormat === "webp";
  imageQualityRow.classList.toggle("hidden", !show);
  if (!show) {
    qualityDirty = false;
    return;
  }
  imageQualityInput.min = String(qualityBounds.min);
  imageQualityInput.max = String(qualityBounds.max);
  if (!qualityDirty) {
    const preset = qualityPresetForMode(conversionMode);
    imageQualityInput.value = String(preset);
  }
  imageQualityValue.textContent = `${imageQualityInput.value}%`;
}

function syncModeSelector() {
  const allowedModes = computeAllowedModes();
  conversionMode = renderModeOptions(
    conversionModeSelect,
    modeHint,
    modeCatalog,
    allowedModes,
    conversionMode
  );
  syncQualityRow();
  syncOcrLangRow();
  syncB8B9Rows();
}

function switchNav(nav) {
  activeNav = nav;
  navTabs.forEach((t) => {
    const active = t.dataset.nav === nav;
    t.classList.toggle("active", active);
    t.setAttribute("aria-selected", String(active));
  });

  if (appShell) appShell.classList.toggle("in-edit-mode", nav === "edit");
  if (nav === "single" || nav === "batch" || nav === "merge") {
    mode = nav;
    workspaceView.classList.remove("hidden");
    matrixView.classList.add("hidden");
    limitsView.classList.add("hidden");
    if (editToolsView) editToolsView.classList.add("hidden");
    syncModeUi();
  } else if (nav === "edit") {
    workspaceView.classList.add("hidden");
    matrixView.classList.add("hidden");
    limitsView.classList.add("hidden");
    if (editToolsView) editToolsView.classList.remove("hidden");
  } else if (nav === "matrix") {
    workspaceView.classList.add("hidden");
    matrixView.classList.remove("hidden");
    limitsView.classList.add("hidden");
    if (editToolsView) editToolsView.classList.add("hidden");
    refreshMatrixView();
  } else if (nav === "limits") {
    workspaceView.classList.add("hidden");
    matrixView.classList.add("hidden");
    limitsView.classList.remove("hidden");
    if (editToolsView) editToolsView.classList.add("hidden");
    renderLimitCards(limitsCards, runtimeLimits, runtimeFeatures, {
      routeCount: matrixRows.length,
    });
  }
}

function refreshMatrixView() {
  renderMatrixRows(
    matrixBody,
    matrixRows,
    matrixFilter,
    (pickedTarget) => {
      setTargetFormat(pickedTarget);
      switchNav("single");
    },
    matrixSearch
  );
}

function setTargetFormat(fmt) {
  targetFormat = fmt;
  hideRetry();
  targetPills.forEach((btn) => {
    const active = btn.dataset.target === fmt;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-checked", String(active));
  });
  filterChips.forEach((chip) => {
    chip.classList.toggle("active", chip.dataset.fmt === fmt);
  });
  if (moreTargetSelect) {
    const isQuickPill = Array.from(targetPills).some((b) => b.dataset.target === fmt);
    moreTargetSelect.value = isQuickPill ? "" : fmt;
  }
  renderFiles();
}

function syncModeUi() {
  hideRetry();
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
    workspaceSubtitle.textContent =
      "Convert one document or image across PNG, JPEG, PDF, DOCX, PPTX, and TXT.";
    dropzoneHint.textContent = `or click to upload (PDF, DOCX, PPTX, TXT, PNG, JPEG — Max ${runtimeLimits.maxFileSizeMb} MB per file)`;
  }

  renderFiles();
}

function updateLossyWarning() {
  if (!selectedFiles.length) {
    lossyWarning.classList.add("hidden");
    return;
  }

  if (!matrixRows.length) {
    lossyWarning.textContent =
      "Fidelity notices are unavailable until backend metadata loads from /formats.";
    lossyWarning.classList.remove("hidden");
    return;
  }

  const sources = new Set(selectedFiles.map((item) => getExt(item.file.name)));
  const notes = [];

  sources.forEach((src) => {
    const match = matrixRows.find((r) => r.source === src && r.target === targetFormat);
    if (!match) return;
    if (match.warning) {
      const detail = match.engine ? `${match.warning} (${match.engine})` : match.warning;
      if (!notes.includes(detail)) {
        notes.push(detail);
      }
    }
  });

  if (mode === "merge" && mergeWarnings[targetFormat]) {
    const mergeNote = mergeWarnings[targetFormat];
    if (!notes.includes(mergeNote)) {
      notes.push(mergeNote);
    }
  }

  if (notes.length) {
    lossyWarning.textContent = `Note: ${notes.join(" ")}`;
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

function renderFiles() {
  fileListEl.replaceChildren();
  emptyQueueState.classList.toggle("hidden", selectedFiles.length > 0);
  clearQueueBtn.disabled = Boolean(activeJob) || selectedFiles.length === 0;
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
    st.className =
      `file-status-text ${item.state === "done" ? "ok" : item.state === "error" ? "error" : ""}`.trim();
    st.textContent = item.statusText || "Ready";
    info.appendChild(st);
    li.appendChild(info);

    const routePill = document.createElement("span");
    routePill.className = "file-route-pill";
    routePill.textContent = `${ext.toUpperCase()} → ${targetFormat.toUpperCase()}`;
    li.appendChild(routePill);

    const actions = document.createElement("div");
    actions.className = "file-actions";

    if (mode !== "single" && selectedFiles.length > 1) {
      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "icon-btn";
      upBtn.disabled = Boolean(activeJob) || index === 0;
      upBtn.setAttribute("aria-label", `Move ${item.file.name} up`);
      upBtn.appendChild(createSvgIcon("arrow-up"));
      upBtn.addEventListener("click", () => {
        if (index <= 0) return;
        [selectedFiles[index - 1], selectedFiles[index]] = [
          selectedFiles[index],
          selectedFiles[index - 1],
        ];
        hideRetry();
        renderFiles();
      });
      actions.appendChild(upBtn);

      const downBtn = document.createElement("button");
      downBtn.type = "button";
      downBtn.className = "icon-btn";
      downBtn.disabled = Boolean(activeJob) || index === selectedFiles.length - 1;
      downBtn.setAttribute("aria-label", `Move ${item.file.name} down`);
      downBtn.appendChild(createSvgIcon("arrow-down"));
      downBtn.addEventListener("click", () => {
        if (index >= selectedFiles.length - 1) return;
        [selectedFiles[index], selectedFiles[index + 1]] = [
          selectedFiles[index + 1],
          selectedFiles[index],
        ];
        hideRetry();
        renderFiles();
      });
      actions.appendChild(downBtn);
    }

    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "icon-btn danger";
    removeBtn.disabled = Boolean(activeJob);
    removeBtn.setAttribute("aria-label", `Remove ${item.file.name}`);
    removeBtn.appendChild(createSvgIcon("trash"));
    removeBtn.addEventListener("click", () => {
      selectedFiles.splice(index, 1);
      hideRetry();
      renderFiles();
    });
    actions.appendChild(removeBtn);
    li.appendChild(actions);

    fileListEl.appendChild(li);
  });

  const minFiles = mode === "merge" ? 2 : 1;
  convertBtn.disabled =
    Boolean(activeJob) ||
    (processingTarget === "server" && !API_BASE_URL) ||
    selectedFiles.length < minFiles;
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

  syncModeSelector();
  syncPasswordRow();
  syncLocalSplitRow();
  updateBudgetWidget();
  updateLossyWarning();
}

function addFiles(incoming) {
  if (activeJob) return;
  setStatus("");
  hideRetry();
  const maxSingleBytes = runtimeLimits.maxFileSizeMb * 1024 * 1024;
  const maxTotalBytes = runtimeLimits.maxBatchTotalMb * 1024 * 1024;
  const files = Array.from(incoming);

  for (const file of files) {
    if (file.size === 0) {
      setStatus(`"${file.name}" is empty (0 bytes).`, "error");
      continue;
    }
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
      const nextTotal = selectedFiles.reduce((sum, item) => sum + item.file.size, 0) + file.size;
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
  renderHistoryItems(recentList, emptyRecentState, clearHistoryBtn, recentHistory);
}

function updateRateLimitFromHeaders(headers) {
  if (headers.rateLimitLimit && headers.rateLimitRemaining) {
    rateLimitBadge.textContent = `${headers.rateLimitRemaining}/${headers.rateLimitLimit}`;
    rateLimitText.textContent = `${headers.rateLimitRemaining} of ${headers.rateLimitLimit} requests left in current window`;
  }
}

async function checkBackendHealth() {
  if (!API_BASE_URL) {
    setHealthState("down", "No API URL");
    setStatus("API URL is missing in config.js. Service unreachable until configured.", "error");
    renderFiles();
    return false;
  }

  setHealthState("checking", "Checking…");
  const ok = await warmUpHealth(`${API_BASE_URL}/health`, {
    maxAttempts: 3,
    timeoutMs: 15000,
    baseDelayMs: 1500,
    onAttempt: (attempt, max) => {
      setHealthState("checking", attempt === 1 ? "Checking…" : `Waking ${attempt}/${max}…`);
    },
  });

  if (ok) {
    setHealthState("ready", "Ready");
    if (!activeJob && statusEl.textContent === UNREACHABLE_MESSAGE) {
      setStatus("");
    }
    return true;
  }

  setHealthState("down", "Unreachable");
  if (!activeJob) {
    setStatus(UNREACHABLE_MESSAGE, "error");
  }
  return false;
}

async function fetchFormatsMetadata() {
  if (!API_BASE_URL) return;
  const data = await fetchJsonWithRetry(`${API_BASE_URL}/formats`, {
    maxAttempts: 2,
    timeoutMs: 12000,
    baseDelayMs: 1000,
  });
  if (!data) return;

  if (Array.isArray(data.matrix)) {
    matrixRows = data.matrix;
  }
  if (Array.isArray(data.modes)) {
    modeCatalog = data.modes;
  }
  if (data.merge_warnings && typeof data.merge_warnings === "object") {
    mergeWarnings = data.merge_warnings;
  }
  if (Array.isArray(data.ocr_languages) && data.ocr_languages.length) {
    ocrLanguages = data.ocr_languages;
  }
  if (data.image_max_dim && typeof data.image_max_dim === "object") {
    maxDimBounds = {
      min: Number(data.image_max_dim.min) || 100,
      max: Number(data.image_max_dim.max) || 4096,
    };
  }
  if (data.image_quality && typeof data.image_quality === "object") {
    qualityBounds = {
      min: Number(data.image_quality.min) || 10,
      max: Number(data.image_quality.max) || 100,
      default: Number(data.image_quality.default) || 85,
    };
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
  if (Array.isArray(data.formats) && moreTargetSelect) {
    const quickSet = new Set(Array.from(targetPills).map((b) => b.dataset.target));
    const prev = moreTargetSelect.value;
    moreTargetSelect.replaceChildren();
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "More…";
    moreTargetSelect.appendChild(placeholder);
    data.formats
      .filter((f) => !quickSet.has(f))
      .forEach((f) => {
        const opt = document.createElement("option");
        opt.value = f;
        opt.textContent = f === "ico" ? "ICO (Favicon)" : f.toUpperCase();
        moreTargetSelect.appendChild(opt);
      });
    moreTargetSelect.value = prev && !quickSet.has(prev) ? prev : "";
  }
  if (data.features && typeof data.features === "object") {
    runtimeFeatures = {
      ocr: Boolean(data.features.ocr),
      libreoffice: Boolean(data.features.libreoffice),
      pdf2docx: Boolean(data.features.pdf2docx),
      imageEdit: Boolean(data.features.image_edit),
      queueMode: String(data.features.queue_mode || "off"),
    };
  }
  syncModeUi();
  if (activeNav === "matrix") refreshMatrixView();
  if (activeNav === "limits")
    renderLimitCards(limitsCards, runtimeLimits, runtimeFeatures, {
      routeCount: matrixRows.length,
    });
}

async function runConversion() {
  if (processingTarget === "local") {
    if (activeJob || !selectedFiles.length) return;
    await runLocalConversion();
    return;
  }
  if (!API_BASE_URL) {
    setStatus("API URL is missing in config.js. Service unreachable until configured.", "error");
    return;
  }
  if (activeJob || !selectedFiles.length) return;

  hideRetry();
  clearRuntimeWarnings();
  clearFieldError(pdfPasswordInput);
  clearFieldError(pageRangeInput);
  clearFieldError(maxDimInput);
  clearFieldError(outputNameInput);

  const rawPageRange = pageRangeInput.value.trim();
  if (mode === "single" && hasQueuedPdf() && rawPageRange) {
    const pageRangeRe = /^[1-9]\d*(?:\s*-\s*[1-9]\d*)?(?:\s*,\s*[1-9]\d*(?:\s*-\s*[1-9]\d*)?)*$/;
    const pageTokens = rawPageRange.split(",");
    if (pageTokens.length > 50) {
      markFieldError(pageRangeInput);
      setStatus("Page range exceeds maximum segments (50).", "error");
      return;
    }
    const hasReversedRange =
      pageRangeRe.test(rawPageRange) &&
      rawPageRange.split(",").some((part) => {
        const bounds = part.split("-").map((n) => Number(n.trim()));
        return bounds.length === 2 && bounds[0] > bounds[1];
      });
    if (!pageRangeRe.test(rawPageRange) || hasReversedRange) {
      markFieldError(pageRangeInput);
      setStatus(
        hasReversedRange
          ? "Page range start must not exceed end."
          : 'Invalid page range. Use 1-based pages or ranges like "1-3, 5".',
        "error"
      );
      return;
    }
  }

  const rawOutputName = outputNameInput.value.trim();
  if (rawOutputName && !/[A-Za-z0-9]/.test(rawOutputName)) {
    markFieldError(outputNameInput);
    setStatus("Custom output name must contain at least one letter or number (A–Z, 0–9).", "error");
    return;
  }

  const rawMaxDim = maxDimInput.value.trim();
  if (["png", "jpeg", "webp"].includes(targetFormat) && rawMaxDim) {
    const dimVal = Number(rawMaxDim);
    if (!/^\d+$/.test(rawMaxDim) || dimVal < maxDimBounds.min || dimVal > maxDimBounds.max) {
      markFieldError(maxDimInput);
      setStatus(
        `Max dimension must be a whole number between ${maxDimBounds.min} and ${maxDimBounds.max} px.`,
        "error"
      );
      return;
    }
  }

  const formData = new FormData();
  formData.append("target_format", targetFormat);
  formData.append("mode", conversionMode);
  if ((targetFormat === "jpeg" || targetFormat === "webp") && qualityDirty) {
    formData.append("quality", imageQualityInput.value);
  }
  if (outputNameInput.value.trim()) {
    formData.append("output_name", outputNameInput.value.trim());
  }
  if (!ocrLangRow.classList.contains("hidden") && ocrLangSelect.value) {
    formData.append("ocr_lang", ocrLangSelect.value);
  }
  if (targetFormat === "pdf" && stripMetadataInput.checked) {
    formData.append("strip_metadata", "true");
  }
  if (targetFormat === "pdf" && rotateSelect.value) {
    formData.append("rotate", rotateSelect.value);
  }
  if (["png", "jpeg", "webp"].includes(targetFormat) && maxDimInput.value.trim()) {
    formData.append("max_dim", maxDimInput.value.trim());
  }
  if (hasQueuedPdf() && pdfPasswordInput.value) {
    formData.append("password", pdfPasswordInput.value);
  }
  if (mode === "single" && hasQueuedPdf() && pageRangeInput.value.trim()) {
    formData.append("page_range", pageRangeInput.value.trim());
  }
  let endpoint = "/convert";
  if (mode === "single") {
    formData.append("file", selectedFiles[0].file);
  } else {
    endpoint = mode === "merge" ? "/merge" : "/convert-batch";
    selectedFiles.forEach((item) => formData.append("files", item.file));
  }

  selectedFiles.forEach((item) => {
    item.progress = 0;
    item.state = "uploading";
    item.statusText = "Uploading 0%";
  });
  cancelBtn.classList.remove("hidden");
  setStatus("Uploading… (first request may take ~40s if the server is waking up)");

  const job = uploadWithRetry(`${API_BASE_URL}${endpoint}`, formData, {
    maxBusyRetries: 2,
    onProgress: (pct) => {
      selectedFiles.forEach((item) => {
        item.progress = pct;
        item.state = pct >= 99 ? "converting" : "uploading";
        item.statusText = pct >= 99 ? "Converting on server…" : `Uploading ${pct}%`;
      });
      renderFiles();
    },
    onRetry: (retryNum, maxRetries, delaySec) => {
      selectedFiles.forEach((item) => {
        item.progress = 0;
        item.state = "converting";
        item.statusText = `Server busy — retrying in ${delaySec}s (${retryNum}/${maxRetries})…`;
      });
      setStatus(
        `Server busy (503). Automatically retrying in ${delaySec}s (${retryNum}/${maxRetries})…`
      );
      renderFiles();
    },
  });
  activeJob = job;
  renderFiles();

  const res = await job.promise;
  activeJob = null;
  cancelBtn.classList.add("hidden");

  if (res.cancelled) {
    selectedFiles.forEach((item) => {
      item.progress = 0;
      item.state = "ready";
      item.statusText = "Cancelled";
    });
    setStatus("Conversion cancelled.", "error");
    renderFiles();
    return;
  }

  if (res.networkError) {
    selectedFiles.forEach((item) => {
      item.progress = 0;
      item.state = "error";
      item.statusText = "Network error";
    });
    retryBtn.classList.remove("hidden");
    setStatus(UNREACHABLE_MESSAGE, "error");
    setHealthState("down", "Unreachable");
    renderFiles();
    return;
  }

  updateRateLimitFromHeaders(res.headers);
  const reqSuffix = res.headers.requestId ? ` (ref: ${res.headers.requestId})` : "";

  if (!res.ok) {
    let errMsg = res.errorMessage;
    if ((res.status === 429 || res.status === 503) && res.headers.retryAfter) {
      errMsg += ` Retry after ${res.headers.retryAfter}s.`;
    }
    selectedFiles.forEach((item) => {
      item.progress = 0;
      item.state = "error";
      item.statusText = "Failed";
    });
    retryBtn.classList.remove("hidden");
    if (res.errorCode === "VALIDATION_ERROR" && /page range|page numbers/i.test(errMsg)) {
      pageRangeRow.classList.remove("hidden");
      markFieldError(pageRangeInput);
    }
    if (res.errorCode === "PDF_PASSWORD_REQUIRED" || res.errorCode === "PDF_PASSWORD_INVALID") {
      pdfPasswordRow.classList.remove("hidden");
      markFieldError(pdfPasswordInput);
    }
    setStatus(`${errMsg}${reqSuffix}`, "error");
    recordHistory(
      selectedFiles[0]?.file.name || "conversion",
      null,
      targetFormat,
      false,
      `HTTP ${res.status}`
    );
    renderFiles();
    return;
  }

  const match = res.headers.contentDisposition.match(/filename="?([^";]+)"?/i);
  const filename = match
    ? match[1]
    : mode === "batch"
      ? `converted_${targetFormat}s.zip`
      : `output.${targetFormat}`;

  let warningCount = 0;
  let fallbackUsed = res.headers.conversionFallback === "true";
  let editableHeader = res.headers.conversionEditable || "";

  if (mode === "batch") {
    const manifest = await extractManifestFromZip(res.blob);
    lastManifest = manifest;
    renderManifestView(manifestPanel, manifestSummary, manifestItems, manifest);
    if (manifest && Array.isArray(manifest.items)) {
      const batchWarnings = [];
      manifest.items.forEach((entry) => {
        if (!Array.isArray(entry.warnings)) return;
        entry.warnings.forEach((w) => {
          if (!w || typeof w.message !== "string") return;
          if (w.fallback_used) fallbackUsed = true;
          if (w.editable === false) editableHeader = "false";
          batchWarnings.push({
            ...w,
            message: `${entry.output_file || entry.input_name || `Item ${entry.index}`}: ${w.message}`,
          });
        });
      });
      warningCount = Number(manifest.warning_count || batchWarnings.length);
      if (batchWarnings.length > 0) {
        showRuntimeWarnings(batchWarnings, {
          fallback: fallbackUsed,
          editable: editableHeader,
        });
      }
    }
  } else {
    const headerWarnings = parseConversionWarnings(res.headers.conversionWarnings);
    warningCount = headerWarnings.length;
    if (headerWarnings.length > 0) {
      showRuntimeWarnings(headerWarnings, {
        fallback: fallbackUsed,
        editable: editableHeader,
      });
    }
  }

  selectedFiles.forEach((item) => {
    item.progress = 100;
    item.state = "done";
    item.statusText = warningCount > 0 ? "Done (with warning)" : "Done";
  });
  triggerBlobDownload(res.blob, filename);
  const outFmt = filename.toLowerCase().endsWith(".zip") ? "zip" : targetFormat;
  const note =
    warningCount > 0
      ? editableHeader === "false"
        ? "Image-based (not editable)"
        : `${warningCount} warning${warningCount === 1 ? "" : "s"}`
      : "Done";
  recordHistory(filename, res.blob, outFmt, true, note);
  clearPasswordInput();
  if (warningCount > 0) {
    setStatus(
      `Done with ${warningCount} warning${warningCount === 1 ? "" : "s"}. Downloaded ${filename}.`,
      "success"
    );
  } else {
    setStatus(`Done! Downloaded ${filename}.`, "success");
  }
  renderFiles();
}

// Event wiring
navTabs.forEach((tab) => {
  tab.addEventListener("click", () => switchNav(tab.dataset.nav));
});

modeCards.forEach((card) => {
  card.addEventListener("click", () => switchNav(card.dataset.mode));
});

targetPills.forEach((btn) => {
  btn.addEventListener("click", () => setTargetFormat(btn.dataset.target));
});
if (moreTargetSelect) {
  moreTargetSelect.addEventListener("change", () => {
    if (moreTargetSelect.value) setTargetFormat(moreTargetSelect.value);
  });
}
if (matrixSearchInput) {
  matrixSearchInput.addEventListener("input", () => {
    matrixSearch = matrixSearchInput.value;
    refreshMatrixView();
  });
}

filterChips.forEach((chip) => {
  chip.addEventListener("click", () => {
    const fmt = chip.dataset.fmt;
    setTargetFormat(fmt);
    if (activeNav === "matrix") {
      matrixFilter = fmt;
      matrixFilterChips.forEach((c) => {
        const isActive = c.dataset.mfilter === fmt;
        c.classList.toggle("active", isActive);
        c.setAttribute("aria-pressed", String(isActive));
      });
      refreshMatrixView();
    }
  });
});

matrixFilterChips.forEach((chip) => {
  chip.addEventListener("click", () => {
    matrixFilter = chip.dataset.mfilter;
    matrixFilterChips.forEach((c) => {
      const isActive = c === chip;
      c.classList.toggle("active", isActive);
      c.setAttribute("aria-pressed", String(isActive));
    });
    refreshMatrixView();
  });
});

conversionModeSelect.addEventListener("change", () => {
  conversionMode = conversionModeSelect.value || "standard";
  qualityDirty = false;
  syncModeSelector();
});

ocrLangSelect.addEventListener("change", () => {
  ocrLang = ocrLangSelect.value || "eng";
});

imageQualityInput.addEventListener("input", () => {
  qualityDirty = true;
  imageQualityValue.textContent = `${imageQualityInput.value}%`;
});

pageRangeInput.addEventListener("input", () => {
  clearFieldError(pageRangeInput);
});

pdfPasswordInput.addEventListener("input", () => {
  clearFieldError(pdfPasswordInput);
});

maxDimInput.addEventListener("input", () => {
  clearFieldError(maxDimInput);
});

outputNameInput.addEventListener("input", () => {
  clearFieldError(outputNameInput);
});

togglePasswordBtn.addEventListener("click", () => {
  const reveal = pdfPasswordInput.type === "password";
  pdfPasswordInput.type = reveal ? "text" : "password";
  togglePasswordBtn.textContent = reveal ? "Hide" : "Show";
  togglePasswordBtn.setAttribute("aria-pressed", String(reveal));
});

mergeToggle.addEventListener("change", () => {
  switchNav(mergeToggle.checked ? "merge" : "batch");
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
  clearPasswordInput();
  clearPageRangeInput();
  clearFieldError(maxDimInput);
  clearFieldError(outputNameInput);
  hideRetry();
  clearRuntimeWarnings();
  hideLocalSwitchConfirm();
  setStatus("");
  renderFiles();
});

clearHistoryBtn.addEventListener("click", () => {
  recentHistory = [];
  renderHistoryItems(recentList, emptyRecentState, clearHistoryBtn, recentHistory);
});

downloadManifestBtn.addEventListener("click", () => {
  if (!lastManifest) return;
  const blob = new Blob([JSON.stringify(lastManifest, null, 2)], {
    type: "application/json",
  });
  triggerBlobDownload(blob, "manifest.json");
});

convertBtn.addEventListener("click", runConversion);
retryBtn.addEventListener("click", runConversion);
cancelBtn.addEventListener("click", () => {
  if (activeJob) {
    activeJob.cancel();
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

if (rateLimitMeta && !API_BASE_URL) {
  rateLimitMeta.textContent = "Configure API_BASE_URL in frontend/config.js to connect.";
}

if (procServerBtn) {
  procServerBtn.addEventListener("click", () => setProcessingTarget("server"));
}
if (procLocalBtn) {
  procLocalBtn.addEventListener("click", () => setProcessingTarget("local"));
}
if (confirmSwitchServerBtn) {
  confirmSwitchServerBtn.addEventListener("click", () => {
    hideLocalSwitchConfirm();
    setProcessingTarget("server");
    runConversion();
  });
}
if (cancelSwitchServerBtn) {
  cancelSwitchServerBtn.addEventListener("click", () => {
    hideLocalSwitchConfirm();
    setStatus("Stayed in Local (Browser) mode. No files were uploaded.");
  });
}
if (localSplitToggle) {
  localSplitToggle.addEventListener("change", syncLocalSplitRow);
}
if (localSplitMode) {
  localSplitMode.addEventListener("change", syncLocalSplitRow);
}
window.addEventListener("beforeunload", () => {
  revokeAllTrackedObjectUrls();
});

// Boot
initTheme(themeLightBtn, themeDarkBtn);
syncProcessingTargetUi();
initEditStudio({
  getApiBaseUrl: () => API_BASE_URL,
  onRecordHistory: recordHistory,
});
syncModeUi();
renderHistoryItems(recentList, emptyRecentState, clearHistoryBtn, recentHistory);
renderLimitCards(limitsCards, runtimeLimits, runtimeFeatures);
checkBackendHealth().then((ok) => {
  if (ok) fetchFormatsMetadata();
});
