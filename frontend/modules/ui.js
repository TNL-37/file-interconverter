const SVG_NS = "http://www.w3.org/2000/svg";

export function getExt(name) {
  const ext = (
    String(name || "")
      .split(".")
      .pop() || ""
  ).toLowerCase();
  const aliases = { jpg: "jpeg", tif: "tiff", markdown: "md", htm: "html" };
  return aliases[ext] || ext;
}

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0.0 MB";
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function badgeClassForFormat(fmt) {
  const known = [
    "pdf",
    "docx",
    "pptx",
    "png",
    "jpeg",
    "webp",
    "avif",
    "bmp",
    "tiff",
    "heic",
    "heif",
    "ico",
    "txt",
    "md",
    "html",
    "xlsx",
    "csv",
    "json",
  ];
  return known.includes(fmt) ? `fmt-${fmt}` : "fmt-txt";
}

function makeSvgEl(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
  return el;
}

export function createSvgIcon(kind) {
  const svg = makeSvgEl("svg", {
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": "2",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
  });

  if (kind === "download") {
    svg.appendChild(makeSvgEl("path", { d: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" }));
    svg.appendChild(makeSvgEl("polyline", { points: "7 10 12 15 17 10" }));
    svg.appendChild(makeSvgEl("line", { x1: "12", y1: "15", x2: "12", y2: "3" }));
  } else if (kind === "arrow-up") {
    svg.appendChild(makeSvgEl("line", { x1: "12", y1: "19", x2: "12", y2: "5" }));
    svg.appendChild(makeSvgEl("polyline", { points: "5 12 12 5 19 12" }));
  } else if (kind === "arrow-down") {
    svg.appendChild(makeSvgEl("line", { x1: "12", y1: "5", x2: "12", y2: "19" }));
    svg.appendChild(makeSvgEl("polyline", { points: "19 12 12 19 5 12" }));
  } else {
    svg.appendChild(makeSvgEl("polyline", { points: "3 6 5 6 21 6" }));
    svg.appendChild(makeSvgEl("path", { d: "M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" }));
    svg.appendChild(makeSvgEl("path", { d: "M10 11v6" }));
    svg.appendChild(makeSvgEl("path", { d: "M14 11v6" }));
    svg.appendChild(makeSvgEl("path", { d: "M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" }));
  }
  return svg;
}

export function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function renderModeOptions(selectEl, hintEl, modeCatalog, allowedModes, activeMode) {
  const catalog =
    Array.isArray(modeCatalog) && modeCatalog.length
      ? modeCatalog
      : [{ id: "standard", label: "Standard", description: "" }];

  const allowedSet = new Set(allowedModes && allowedModes.length ? allowedModes : ["standard"]);
  const nextMode = allowedSet.has(activeMode) ? activeMode : "standard";

  selectEl.replaceChildren();
  catalog.forEach((entry) => {
    const opt = document.createElement("option");
    opt.value = entry.id;
    opt.textContent = entry.label;
    opt.disabled = !allowedSet.has(entry.id);
    selectEl.appendChild(opt);
  });
  selectEl.value = nextMode;
  selectEl.disabled = catalog.length <= 1;

  const activeEntry = catalog.find((entry) => entry.id === nextMode);
  hintEl.textContent = activeEntry && activeEntry.description ? activeEntry.description : "";
  return nextMode;
}

export function renderMatrixRows(
  matrixBody,
  matrixRows,
  matrixFilter,
  onPickTarget,
  searchQuery = ""
) {
  matrixBody.replaceChildren();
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

  const q = String(searchQuery || "")
    .trim()
    .toLowerCase();
  const filtered = matrixRows.filter((r) => {
    const matchChip =
      matrixFilter === "all" || r.source === matrixFilter || r.target === matrixFilter;
    if (!matchChip) return false;
    if (!q) return true;
    return `${r.source} ${r.target} ${r.engine || ""} ${r.warning || ""}`.toLowerCase().includes(q);
  });

  filtered.forEach((row) => {
    const tr = document.createElement("tr");

    const tdPair = document.createElement("td");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "matrix-row-btn";
    btn.textContent = `${row.source.toUpperCase()} → ${row.target.toUpperCase()}`;
    btn.addEventListener("click", () => onPickTarget(row.target));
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

export function renderLimitCards(container, limits, features, extra = {}) {
  container.replaceChildren();
  const cards = [
    ["Max File Size", `${limits.maxFileSizeMb} MB`],
    ["Max Batch / Merge Files", `${limits.maxBatchFiles} files`],
    ["Max Combined Upload", `${limits.maxBatchTotalMb} MB`],
    ["Max PDF Pages", `${limits.maxPdfPages} pages`],
    ["Max Image Pixels", `${(limits.maxImagePixels / 1_000_000).toFixed(0)} MP`],
    ["OCR Engine", features.ocr ? "Enabled" : "Disabled"],
    ["LibreOffice", features.libreoffice ? "Enabled" : "Disabled"],
    ["PDF → DOCX", features.pdf2docx ? "Enabled" : "Disabled"],
    ["Image Studio", features.imageEdit ? "Enabled" : "Local / Off"],
    ["Conversion Routes", extra.routeCount ? `${extra.routeCount} pairs` : "—"],
    [
      "Async Queue",
      features.queueMode && features.queueMode !== "off" ? features.queueMode.toUpperCase() : "Off",
    ],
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
    container.appendChild(div);
  });
}

export function renderHistoryItems(recentList, emptyState, clearBtn, items) {
  recentList.replaceChildren();
  emptyState.classList.toggle("hidden", items.length > 0);
  clearBtn.classList.toggle("hidden", items.length === 0);

  items.forEach((item) => {
    const li = document.createElement("li");
    li.className = "recent-card";

    const badge = document.createElement("div");
    badge.className = `recent-badge ${badgeClassForFormat(item.fmt)}`;
    badge.textContent = String(item.fmt || "zip")
      .toUpperCase()
      .slice(0, 4);
    li.appendChild(badge);

    const meta = document.createElement("div");
    meta.className = "recent-meta";
    const title = document.createElement("strong");
    title.textContent = item.filename;
    const sub = document.createElement("small");
    const noteSuffix = item.note ? ` · ${item.note}` : "";
    sub.textContent = item.ok
      ? `${formatBytes(item.size)}${noteSuffix} · ${item.time}`
      : `${item.note || "Failed"} · ${item.time}`;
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

export function renderManifestView(panel, summaryEl, listEl, manifest) {
  if (!manifest || !Array.isArray(manifest.items)) {
    panel.classList.add("hidden");
    return;
  }
  panel.classList.remove("hidden");
  const warningsTotal = Number(manifest.warning_count || 0);
  const warnSuffix =
    warningsTotal > 0 ? ` · ${warningsTotal} warning${warningsTotal === 1 ? "" : "s"}` : "";
  summaryEl.textContent = `${manifest.succeeded} succeeded · ${manifest.failed} failed${warnSuffix} · ${manifest.total} total → ${String(manifest.target_format || "").toUpperCase()}`;
  listEl.replaceChildren();

  manifest.items.forEach((entry) => {
    const li = document.createElement("li");
    li.className = "manifest-item";

    const top = document.createElement("div");
    top.className = "manifest-item-top";
    const name = document.createElement("span");
    name.className = "manifest-item-name";
    name.textContent = entry.output_file || entry.input_name || `Item ${entry.index}`;

    const badges = document.createElement("div");
    badges.className = "manifest-item-badges";
    const itemWarnings = Array.isArray(entry.warnings) ? entry.warnings : [];
    if (entry.status === "ok" && itemWarnings.length > 0) {
      const warnPill = document.createElement("span");
      warnPill.className = "badge-warn";
      warnPill.textContent = itemWarnings.some((w) => w && w.fallback_used) ? "FALLBACK" : "WARN";
      badges.appendChild(warnPill);
    }
    const pill = document.createElement("span");
    pill.className = entry.status === "ok" ? "badge-ok" : "badge-err";
    pill.textContent = entry.status === "ok" ? "OK" : entry.error_code || "ERROR";
    badges.appendChild(pill);

    top.appendChild(name);
    top.appendChild(badges);
    li.appendChild(top);

    if (entry.message) {
      const msg = document.createElement("small");
      msg.className = "file-status-text error";
      msg.textContent = entry.message;
      li.appendChild(msg);
    }

    itemWarnings.forEach((warning) => {
      if (!warning || !warning.message) return;
      const wEl = document.createElement("small");
      wEl.className = "manifest-warning";
      const prefix = warning.editable === false ? "Not editable text — " : "";
      wEl.textContent = `${prefix}${warning.message}`;
      li.appendChild(wEl);
    });

    listEl.appendChild(li);
  });
}
