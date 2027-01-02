import { formatBytes, getExt, triggerBlobDownload } from "./ui.js";

const LOCAL_EDIT_OUT_FORMATS = new Set(["png", "jpeg", "webp"]);
const SERVER_ONLY_IMG_FORMATS = new Set(["avif", "bmp", "tiff", "heic", "heif", "ico"]);

function safeStem(name, fallback = "edited") {
  const cleaned = String(name || fallback)
    .trim()
    .replace(/\.[^.]+$/, "")
    .replace(/[\\/:*?"<>|]+/g, "_");
  return cleaned || fallback;
}

function parseJsonWarnings(rawHeader) {
  if (!rawHeader) return [];
  try {
    const parsed = JSON.parse(rawHeader);
    return Array.isArray(parsed) ? parsed.filter((w) => w && typeof w.message === "string") : [];
  } catch {
    return [];
  }
}

function formatErrorMessage(payload, fallback) {
  if (payload && payload.error && typeof payload.error.message === "string") {
    return payload.error.message;
  }
  return fallback;
}

function computeCropBoxForPreset(preset, w, h) {
  if (!w || !h || preset === "full") {
    return { x: 0, y: 0, w, h };
  }
  const ratios = { "1:1": 1, "4:3": 4 / 3, "16:9": 16 / 9, "3:4": 3 / 4 };
  const targetRatio = ratios[preset];
  if (!targetRatio) return { x: 0, y: 0, w, h };
  const curRatio = w / h;
  let cw = w;
  let ch = h;
  if (curRatio > targetRatio) {
    cw = Math.max(1, Math.round(h * targetRatio));
  } else {
    ch = Math.max(1, Math.round(w / targetRatio));
  }
  const cx = Math.floor((w - cw) / 2);
  const cy = Math.floor((h - ch) / 2);
  return { x: cx, y: cy, w: cw, h: ch };
}

export function initEditStudio({ getApiBaseUrl, onRecordHistory }) {
  const view = document.getElementById("editToolsView");
  if (!view) return;

  // Sub-tab switchers (Image Studio vs PDF Tools)
  const subTabs = view.querySelectorAll(".studio-subtab");
  const imagePanel = document.getElementById("studioImagePanel");
  const pdfPanel = document.getElementById("studioPdfPanel");

  function switchSubTab(target) {
    const isPdf = target === "pdf";
    subTabs.forEach((btn) => {
      const active = btn.dataset.studioTab === (isPdf ? "pdf" : "image");
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    imagePanel.classList.toggle("hidden", isPdf);
    pdfPanel.classList.toggle("hidden", !isPdf);
  }

  subTabs.forEach((btn) => {
    btn.addEventListener("click", () => switchSubTab(btn.dataset.studioTab));
  });

  // ---- IMAGE STUDIO STATE & REFS ----
  const imgFileInput = document.getElementById("studioImgInput");
  const imgDrop = document.getElementById("studioImgDrop");
  const imgWorkspace = document.getElementById("studioImgWorkspace");
  const imgCanvas = document.getElementById("studioPreviewCanvas");
  const imgPreviewMeta = document.getElementById("studioPreviewMeta");
  const imgProcSelect = document.getElementById("studioImgEngine");
  const imgRotateLeft = document.getElementById("studioRotLeftBtn");
  const imgRotateRight = document.getElementById("studioRotRightBtn");
  const imgRotate180 = document.getElementById("studioRot180Btn");
  const imgFlipH = document.getElementById("studioFlipHBtn");
  const imgFlipV = document.getElementById("studioFlipVBtn");
  const imgGray = document.getElementById("studioGrayToggle");
  const imgStripMeta = document.getElementById("studioStripMetaToggle");
  const imgResetBtn = document.getElementById("studioResetBtn");
  const imgClearBtn = document.getElementById("studioImgClearBtn");
  const imgWidth = document.getElementById("studioWidthInput");
  const imgHeight = document.getElementById("studioHeightInput");
  const imgLockAspect = document.getElementById("studioLockAspect");
  const sizePresets = view.querySelectorAll(".studio-size-preset");
  const cropPresets = view.querySelectorAll(".studio-crop-preset");
  const cropX = document.getElementById("studioCropX");
  const cropY = document.getElementById("studioCropY");
  const cropW = document.getElementById("studioCropW");
  const cropH = document.getElementById("studioCropH");
  const imgFormat = document.getElementById("studioImgFormat");
  const imgQuality = document.getElementById("studioImgQuality");
  const imgQualityVal = document.getElementById("studioImgQualityVal");
  const imgOutName = document.getElementById("studioImgOutName");
  const imgApplyBtn = document.getElementById("studioImgApplyBtn");
  const imgStatus = document.getElementById("studioImgStatus");
  const imgResultMeta = document.getElementById("studioImgResultMeta");

  let activeFile = null;
  let loadedImg = null;
  let activeObjUrl = null;
  let rotation = 0;
  let flipH = false;
  let flipV = false;
  let cropPreset = "full";
  let lastEditedDimension = "w";

  function setImgStatus(msg, type = "") {
    imgStatus.textContent = msg;
    imgStatus.className = `status-banner ${type}`.trim();
  }

  function revokeActiveImgUrl() {
    if (activeObjUrl) {
      try {
        URL.revokeObjectURL(activeObjUrl);
      } catch {
        // ignore
      }
      activeObjUrl = null;
    }
  }

  function getOrientedSize() {
    if (!loadedImg) return { w: 0, h: 0 };
    const swapped = rotation === 90 || rotation === 270;
    return {
      w: swapped ? loadedImg.naturalHeight : loadedImg.naturalWidth,
      h: swapped ? loadedImg.naturalWidth : loadedImg.naturalHeight,
    };
  }

  function syncCropInputsToPreset(presetName) {
    cropPreset = presetName;
    cropPresets.forEach((btn) => {
      const active = btn.dataset.cropPreset === presetName;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    if (!loadedImg) return;
    const { w, h } = getOrientedSize();
    const box = computeCropBoxForPreset(presetName, w, h);
    cropX.value = String(box.x);
    cropY.value = String(box.y);
    cropW.value = String(box.w);
    cropH.value = String(box.h);
    syncResizeFromCrop(box.w, box.h);
  }

  function readCropBox() {
    const { w, h } = getOrientedSize();
    const x = Math.max(0, Math.min(w - 1, Math.round(Number(cropX.value) || 0)));
    const y = Math.max(0, Math.min(h - 1, Math.round(Number(cropY.value) || 0)));
    const cw = Math.max(1, Math.min(w - x, Math.round(Number(cropW.value) || w)));
    const ch = Math.max(1, Math.min(h - y, Math.round(Number(cropH.value) || h)));
    return { x, y, w: cw, h: ch, isFull: x === 0 && y === 0 && cw === w && ch === h };
  }

  function syncResizeFromCrop(cw, ch) {
    if (!imgLockAspect.checked) return;
    if (lastEditedDimension === "h" && imgHeight.value.trim()) {
      const th = Math.max(1, Math.round(Number(imgHeight.value) || ch));
      imgWidth.value = String(Math.max(1, Math.round((cw / ch) * th)));
    } else if (imgWidth.value.trim()) {
      const tw = Math.max(1, Math.round(Number(imgWidth.value) || cw));
      imgHeight.value = String(Math.max(1, Math.round((ch / cw) * tw)));
    }
  }

  function drawPreview() {
    if (!loadedImg || !imgCanvas) return;
    const ctx = imgCanvas.getContext("2d");
    if (!ctx) return;

    const { w: orientW, h: orientH } = getOrientedSize();
    const maxPreview = 560;
    const scale = Math.min(1, maxPreview / Math.max(orientW, orientH, 1));
    const pw = Math.max(1, Math.round(orientW * scale));
    const ph = Math.max(1, Math.round(orientH * scale));
    imgCanvas.width = pw;
    imgCanvas.height = ph;

    ctx.save();
    ctx.clearRect(0, 0, pw, ph);
    ctx.translate(pw / 2, ph / 2);
    ctx.rotate((rotation * Math.PI) / 180);
    ctx.scale(flipH ? -1 : 1, flipV ? -1 : 1);
    if (imgGray.checked) {
      ctx.filter = "grayscale(100%)";
    }
    const drawW = rotation === 90 || rotation === 270 ? ph : pw;
    const drawH = rotation === 90 || rotation === 270 ? pw : ph;
    ctx.drawImage(loadedImg, -drawW / 2, -drawH / 2, drawW, drawH);
    ctx.restore();

    const box = readCropBox();
    if (!box.isFull) {
      const sx = box.x * scale;
      const sy = box.y * scale;
      const sw = box.w * scale;
      const sh = box.h * scale;
      ctx.save();
      ctx.fillStyle = "rgba(11, 16, 32, 0.58)";
      ctx.fillRect(0, 0, pw, sy);
      ctx.fillRect(0, sy + sh, pw, ph - (sy + sh));
      ctx.fillRect(0, sy, sx, sh);
      ctx.fillRect(sx + sw, sy, pw - (sx + sw), sh);
      ctx.strokeStyle = "#22d3ee";
      ctx.lineWidth = 2;
      ctx.strokeRect(sx + 1, sy + 1, Math.max(1, sw - 2), Math.max(1, sh - 2));
      ctx.restore();
    }

    const outW = imgWidth.value.trim() ? Number(imgWidth.value) : box.w;
    const outH = imgHeight.value.trim() ? Number(imgHeight.value) : box.h;
    imgPreviewMeta.textContent = `${activeFile.name} · Oriented ${orientW}×${orientH} px · Crop ${box.w}×${box.h} · Output ${outW || box.w}×${outH || box.h} px (${formatBytes(activeFile.size)})`;
  }

  function resolveOutputFormat() {
    const picked = imgFormat.value || "keep";
    if (picked !== "keep") return picked;
    const ext = activeFile ? getExt(activeFile.name) : "png";
    return ext === "jpg" ? "jpeg" : ext;
  }

  function resetTransforms() {
    rotation = 0;
    flipH = false;
    flipV = false;
    imgFlipH.setAttribute("aria-pressed", "false");
    imgFlipH.classList.remove("active");
    imgFlipV.setAttribute("aria-pressed", "false");
    imgFlipV.classList.remove("active");
    imgGray.checked = false;
    imgWidth.value = "";
    imgHeight.value = "";
    imgResultMeta.textContent = "";
    imgResultMeta.classList.add("hidden");
    if (loadedImg) {
      syncCropInputsToPreset("full");
      drawPreview();
    }
  }

  async function loadImageFile(file) {
    if (!file) return;
    if (file.size === 0) {
      setImgStatus("Selected image is empty (0 bytes).", "error");
      return;
    }
    const ext = getExt(file.name);
    const valid = ["png", "jpeg", "webp", "avif", "bmp", "tiff", "heic", "heif", "ico"].includes(
      ext
    );
    if (!valid) {
      setImgStatus(
        "Select a supported image file (PNG, JPEG, WebP, AVIF, BMP, TIFF, ICO, HEIC).",
        "error"
      );
      return;
    }

    revokeActiveImgUrl();
    activeFile = file;
    imgResultMeta.classList.add("hidden");
    imgResultMeta.textContent = "";

    const url = URL.createObjectURL(file);
    activeObjUrl = url;
    try {
      const el = await new Promise((resolve, reject) => {
        const image = new Image();
        image.onload = () => resolve(image);
        image.onerror = () => reject(new Error("BROWSER_DECODE_UNSUPPORTED"));
        image.src = url;
      });
      loadedImg = el;
      imgWorkspace.classList.remove("hidden");
      imgApplyBtn.disabled = false;
      imgClearBtn.disabled = false;
      resetTransforms();
      setImgStatus("Image loaded. Adjust crop, resize, rotate, or quality, then Apply & Download.");
    } catch {
      loadedImg = null;
      imgWorkspace.classList.remove("hidden");
      imgApplyBtn.disabled = false;
      imgClearBtn.disabled = false;
      imgCanvas.width = 0;
      imgCanvas.height = 0;
      imgPreviewMeta.textContent = `${file.name} (${formatBytes(file.size)}) · Preview requires browser decoding; use Server API mode to edit this format.`;
      imgProcSelect.value = "server";
      setImgStatus("Browser cannot preview this codec directly; switched to Server API mode.");
    }
  }

  imgDrop.addEventListener("click", () => imgFileInput.click());
  imgDrop.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      imgFileInput.click();
    }
  });
  imgDrop.addEventListener("dragover", (e) => {
    e.preventDefault();
    imgDrop.classList.add("dragover");
  });
  imgDrop.addEventListener("dragleave", () => imgDrop.classList.remove("dragover"));
  imgDrop.addEventListener("drop", (e) => {
    e.preventDefault();
    imgDrop.classList.remove("dragover");
    if (e.dataTransfer.files.length) loadImageFile(e.dataTransfer.files[0]);
  });
  imgFileInput.addEventListener("change", (e) => {
    if (e.target.files.length) loadImageFile(e.target.files[0]);
    imgFileInput.value = "";
  });

  imgRotateLeft.addEventListener("click", () => {
    rotation = (rotation + 270) % 360;
    if (loadedImg) {
      syncCropInputsToPreset(cropPreset);
      drawPreview();
    }
  });
  imgRotateRight.addEventListener("click", () => {
    rotation = (rotation + 90) % 360;
    if (loadedImg) {
      syncCropInputsToPreset(cropPreset);
      drawPreview();
    }
  });
  imgRotate180.addEventListener("click", () => {
    rotation = (rotation + 180) % 360;
    if (loadedImg) {
      syncCropInputsToPreset(cropPreset);
      drawPreview();
    }
  });
  imgFlipH.addEventListener("click", () => {
    flipH = !flipH;
    imgFlipH.classList.toggle("active", flipH);
    imgFlipH.setAttribute("aria-pressed", String(flipH));
    drawPreview();
  });
  imgFlipV.addEventListener("click", () => {
    flipV = !flipV;
    imgFlipV.classList.toggle("active", flipV);
    imgFlipV.setAttribute("aria-pressed", String(flipV));
    drawPreview();
  });
  imgGray.addEventListener("change", drawPreview);
  imgResetBtn.addEventListener("click", resetTransforms);
  imgClearBtn.addEventListener("click", () => {
    revokeActiveImgUrl();
    activeFile = null;
    loadedImg = null;
    imgWorkspace.classList.add("hidden");
    imgApplyBtn.disabled = true;
    imgClearBtn.disabled = true;
    setImgStatus("");
  });

  cropPresets.forEach((btn) => {
    btn.addEventListener("click", () => {
      syncCropInputsToPreset(btn.dataset.cropPreset);
      drawPreview();
    });
  });

  [cropX, cropY, cropW, cropH].forEach((input) => {
    input.addEventListener("input", () => {
      cropPreset = "custom";
      cropPresets.forEach((btn) => {
        btn.classList.remove("active");
        btn.setAttribute("aria-pressed", "false");
      });
      drawPreview();
    });
  });

  imgWidth.addEventListener("input", () => {
    lastEditedDimension = "w";
    if (loadedImg && imgLockAspect.checked && imgWidth.value.trim()) {
      const box = readCropBox();
      const tw = Math.max(1, Math.round(Number(imgWidth.value) || box.w));
      imgHeight.value = String(Math.max(1, Math.round((box.h / box.w) * tw)));
    }
    drawPreview();
  });
  imgHeight.addEventListener("input", () => {
    lastEditedDimension = "h";
    if (loadedImg && imgLockAspect.checked && imgHeight.value.trim()) {
      const box = readCropBox();
      const th = Math.max(1, Math.round(Number(imgHeight.value) || box.h));
      imgWidth.value = String(Math.max(1, Math.round((box.w / box.h) * th)));
    }
    drawPreview();
  });

  sizePresets.forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!loadedImg) return;
      const maxSide = Number(btn.dataset.maxSide);
      const box = readCropBox();
      if (box.w >= box.h) {
        imgWidth.value = String(maxSide);
        imgHeight.value = String(Math.max(1, Math.round((box.h / box.w) * maxSide)));
      } else {
        imgHeight.value = String(maxSide);
        imgWidth.value = String(Math.max(1, Math.round((box.w / box.h) * maxSide)));
      }
      drawPreview();
    });
  });

  imgQuality.addEventListener("input", () => {
    imgQualityVal.textContent = `${imgQuality.value}%`;
  });

  async function applyLocalImageEdit(outExt) {
    if (!loadedImg) {
      throw new Error("This image cannot be decoded in the browser. Switch Engine to Server API.");
    }
    const { w: orientW, h: orientH } = getOrientedSize();
    const orientCanvas = document.createElement("canvas");
    const outCanvas = document.createElement("canvas");
    try {
      orientCanvas.width = orientW;
      orientCanvas.height = orientH;
      const oCtx = orientCanvas.getContext("2d");
      oCtx.translate(orientW / 2, orientH / 2);
      oCtx.rotate((rotation * Math.PI) / 180);
      oCtx.scale(flipH ? -1 : 1, flipV ? -1 : 1);
      if (imgGray.checked) oCtx.filter = "grayscale(100%)";
      oCtx.drawImage(loadedImg, -loadedImg.naturalWidth / 2, -loadedImg.naturalHeight / 2);

      const box = readCropBox();
      const targetW = imgWidth.value.trim()
        ? Math.max(1, Math.round(Number(imgWidth.value)))
        : box.w;
      const targetH = imgHeight.value.trim()
        ? Math.max(1, Math.round(Number(imgHeight.value)))
        : box.h;
      outCanvas.width = targetW;
      outCanvas.height = targetH;
      const ctx = outCanvas.getContext("2d");
      if (outExt === "jpeg") {
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(0, 0, targetW, targetH);
      }
      ctx.drawImage(orientCanvas, box.x, box.y, box.w, box.h, 0, 0, targetW, targetH);

      const mime =
        outExt === "jpeg" ? "image/jpeg" : outExt === "webp" ? "image/webp" : "image/png";
      const q =
        outExt === "png" ? undefined : Math.max(0.1, Math.min(1, Number(imgQuality.value) / 100));
      const blob = await new Promise((resolve, reject) => {
        outCanvas.toBlob(
          (b) => (b ? resolve(b) : reject(new Error("Local image export failed."))),
          mime,
          q
        );
      });
      return {
        blob,
        outExt,
        width: targetW,
        height: targetH,
        origSize: activeFile.size,
        modeLabel: "Local · On-device",
      };
    } finally {
      orientCanvas.width = 0;
      orientCanvas.height = 0;
      outCanvas.width = 0;
      outCanvas.height = 0;
    }
  }

  async function applyServerImageEdit() {
    const apiBase = getApiBaseUrl();
    if (!apiBase) {
      throw new Error(
        "Server API URL is not configured. Use Local (Browser) engine for PNG/JPEG/WebP."
      );
    }
    const fd = new FormData();
    fd.append("file", activeFile);
    fd.append("target_format", imgFormat.value || "keep");
    fd.append("rotate", String(rotation));
    if (flipH) fd.append("flip_h", "true");
    if (flipV) fd.append("flip_v", "true");
    if (imgGray.checked) fd.append("grayscale", "true");
    if (imgStripMeta.checked) fd.append("strip_metadata", "true");
    fd.append("quality", imgQuality.value);
    if (loadedImg) {
      const box = readCropBox();
      if (!box.isFull) {
        fd.append("crop_x", String(box.x));
        fd.append("crop_y", String(box.y));
        fd.append("crop_w", String(box.w));
        fd.append("crop_h", String(box.h));
      }
    }
    if (imgWidth.value.trim()) fd.append("width", imgWidth.value.trim());
    if (imgHeight.value.trim()) fd.append("height", imgHeight.value.trim());
    fd.append("keep_aspect", String(imgLockAspect.checked));
    if (imgOutName.value.trim()) fd.append("output_name", imgOutName.value.trim());

    const res = await fetch(`${apiBase}/image/edit`, { method: "POST", body: fd });
    if (!res.ok) {
      const errJson = await res.json().catch(() => null);
      throw new Error(formatErrorMessage(errJson, `Image edit failed (${res.status}).`));
    }
    const blob = await res.blob();
    const dims = res.headers.get("X-Output-Dimensions") || "";
    const [rw, rh] = dims.split("x").map(Number);
    const outExt = resolveOutputFormat();
    return {
      blob,
      outExt,
      width: rw || 0,
      height: rh || 0,
      origSize: Number(res.headers.get("X-Original-Size")) || activeFile.size,
      modeLabel: "Image Studio (Server)",
    };
  }

  imgApplyBtn.addEventListener("click", async () => {
    if (!activeFile) return;
    imgApplyBtn.disabled = true;
    const outExt = resolveOutputFormat();
    const engineChoice = imgProcSelect.value;
    const forceServer =
      engineChoice === "server" ||
      !loadedImg ||
      SERVER_ONLY_IMG_FORMATS.has(outExt) ||
      !LOCAL_EDIT_OUT_FORMATS.has(outExt);

    setImgStatus(
      forceServer ? "Applying edits on Server API…" : "Applying edits locally (no upload)…"
    );
    try {
      const result = forceServer ? await applyServerImageEdit() : await applyLocalImageEdit(outExt);
      const filename = `${safeStem(imgOutName.value || activeFile.name, "edited")}.${result.outExt}`;
      triggerBlobDownload(result.blob, filename);
      const pct =
        result.blob.size < result.origSize
          ? ` (-${(((result.origSize - result.blob.size) / Math.max(1, result.origSize)) * 100).toFixed(1)}%)`
          : "";
      const dimPart = result.width && result.height ? ` · ${result.width}×${result.height} px` : "";
      imgResultMeta.textContent = `Output: ${formatBytes(result.origSize)} → ${formatBytes(result.blob.size)}${pct}${dimPart}`;
      imgResultMeta.classList.remove("hidden");
      setImgStatus(`Done! Downloaded ${filename}.`, "success");
      if (onRecordHistory) {
        onRecordHistory(filename, result.blob, result.outExt, true, result.modeLabel);
      }
    } catch (err) {
      setImgStatus(err && err.message ? err.message : "Image edit failed.", "error");
    } finally {
      imgApplyBtn.disabled = false;
    }
  });

  // ---- PDF TOOLS (Compress & Split via Server API) ----
  const pdfFileInput = document.getElementById("studioPdfInput");
  const pdfDrop = document.getElementById("studioPdfDrop");
  const pdfFileNameEl = document.getElementById("studioPdfFileName");
  const pdfCompressLevel = document.getElementById("studioPdfLevel");
  const pdfCompressQuality = document.getElementById("studioPdfQuality");
  const pdfCompressBtn = document.getElementById("studioPdfCompressBtn");
  const pdfSplitMode = document.getElementById("studioPdfSplitMode");
  const pdfSplitRange = document.getElementById("studioPdfSplitRange");
  const pdfSplitEvery = document.getElementById("studioPdfSplitEvery");
  const pdfSplitBtn = document.getElementById("studioPdfSplitBtn");
  const pdfStatus = document.getElementById("studioPdfStatus");

  let activePdf = null;

  function setPdfStatus(msg, type = "") {
    pdfStatus.textContent = msg;
    pdfStatus.className = `status-banner ${type}`.trim();
  }

  function setPdfFile(file) {
    if (!file || getExt(file.name) !== "pdf") {
      setPdfStatus("Upload a valid .pdf file for PDF Tools.", "error");
      return;
    }
    activePdf = file;
    pdfFileNameEl.textContent = `${file.name} (${formatBytes(file.size)})`;
    pdfCompressBtn.disabled = false;
    pdfSplitBtn.disabled = false;
    setPdfStatus("PDF ready. Choose Compress or Split below.");
  }

  pdfDrop.addEventListener("click", () => pdfFileInput.click());
  pdfDrop.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      pdfFileInput.click();
    }
  });
  pdfDrop.addEventListener("dragover", (e) => {
    e.preventDefault();
    pdfDrop.classList.add("dragover");
  });
  pdfDrop.addEventListener("dragleave", () => pdfDrop.classList.remove("dragover"));
  pdfDrop.addEventListener("drop", (e) => {
    e.preventDefault();
    pdfDrop.classList.remove("dragover");
    if (e.dataTransfer.files.length) setPdfFile(e.dataTransfer.files[0]);
  });
  pdfFileInput.addEventListener("change", (e) => {
    if (e.target.files.length) setPdfFile(e.target.files[0]);
    pdfFileInput.value = "";
  });

  pdfSplitMode.addEventListener("change", () => {
    const mode = pdfSplitMode.value;
    pdfSplitRange.classList.toggle("hidden", mode !== "range");
    pdfSplitEvery.classList.toggle("hidden", mode !== "every_n");
  });

  pdfCompressBtn.addEventListener("click", async () => {
    const apiBase = getApiBaseUrl();
    if (!activePdf || !apiBase) {
      setPdfStatus("Server API URL is required for PDF compression.", "error");
      return;
    }
    pdfCompressBtn.disabled = true;
    setPdfStatus("Compressing PDF on server…");
    try {
      const fd = new FormData();
      fd.append("file", activePdf);
      fd.append("level", pdfCompressLevel.value);
      if (pdfCompressQuality.value.trim()) {
        fd.append("quality", pdfCompressQuality.value.trim());
      }
      const res = await fetch(`${apiBase}/pdf/compress`, { method: "POST", body: fd });
      if (!res.ok) {
        const errJson = await res.json().catch(() => null);
        throw new Error(formatErrorMessage(errJson, `PDF compression failed (${res.status}).`));
      }
      const blob = await res.blob();
      const origSize = Number(res.headers.get("X-Original-Size")) || activePdf.size;
      const pct = res.headers.get("X-Size-Reduction-Pct") || "0";
      const warnings = parseJsonWarnings(res.headers.get("X-Conversion-Warnings"));
      const name = `${safeStem(activePdf.name, "document")}_compressed.pdf`;
      triggerBlobDownload(blob, name);
      const warnText = warnings.length ? ` (${warnings[0].message})` : "";
      setPdfStatus(
        `Compressed ${formatBytes(origSize)} → ${formatBytes(blob.size)} (-${pct}%).${warnText}`,
        "success"
      );
      if (onRecordHistory) onRecordHistory(name, blob, "pdf", true, `Compressed -${pct}%`);
    } catch (err) {
      setPdfStatus(err && err.message ? err.message : "PDF compression failed.", "error");
    } finally {
      pdfCompressBtn.disabled = false;
    }
  });

  pdfSplitBtn.addEventListener("click", async () => {
    const apiBase = getApiBaseUrl();
    if (!activePdf || !apiBase) {
      setPdfStatus("Server API URL is required for PDF splitting.", "error");
      return;
    }
    pdfSplitBtn.disabled = true;
    setPdfStatus("Splitting PDF on server…");
    try {
      const fd = new FormData();
      fd.append("file", activePdf);
      fd.append("split_mode", pdfSplitMode.value);
      if (pdfSplitMode.value === "range" && pdfSplitRange.value.trim()) {
        fd.append("page_range", pdfSplitRange.value.trim());
      }
      if (pdfSplitMode.value === "every_n") {
        fd.append("split_every", pdfSplitEvery.value || "1");
      }
      const res = await fetch(`${apiBase}/pdf/split`, { method: "POST", body: fd });
      if (!res.ok) {
        const errJson = await res.json().catch(() => null);
        throw new Error(formatErrorMessage(errJson, `PDF split failed (${res.status}).`));
      }
      const blob = await res.blob();
      const name = `${safeStem(activePdf.name, "document")}_split.zip`;
      triggerBlobDownload(blob, name);
      setPdfStatus(`Split complete! Downloaded ${name} (${formatBytes(blob.size)}).`, "success");
      if (onRecordHistory) onRecordHistory(name, blob, "zip", true, "PDF Split");
    } catch (err) {
      setPdfStatus(err && err.message ? err.message : "PDF split failed.", "error");
    } finally {
      pdfSplitBtn.disabled = false;
    }
  });

  window.addEventListener("beforeunload", revokeActiveImgUrl);
}
