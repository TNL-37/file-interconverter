import { buildStoredZipBlob } from "./local-zip.js";

export const LOCAL_LIMITS = {
  maxFileSizeBytes: 25 * 1024 * 1024,
  maxTotalBytes: 50 * 1024 * 1024,
  maxBatchFiles: 10,
  maxImagePixels: 25_000_000,
  maxPdfPages: 100,
};

const LOCAL_IMAGE_EXTS = new Set(["png", "jpeg", "webp"]);
const activeObjectUrls = new Set();

export function createTrackedObjectUrl(blob) {
  const url = URL.createObjectURL(blob);
  activeObjectUrls.add(url);
  return url;
}

export function revokeTrackedObjectUrl(url) {
  if (!url) return;
  if (activeObjectUrls.has(url)) {
    activeObjectUrls.delete(url);
  }
  try {
    URL.revokeObjectURL(url);
  } catch {
    // Ignore already-revoked URLs.
  }
}

export function revokeAllTrackedObjectUrls() {
  activeObjectUrls.forEach((url) => {
    try {
      URL.revokeObjectURL(url);
    } catch {
      // Ignore cleanup errors.
    }
  });
  activeObjectUrls.clear();
}

export function detectLocalCapabilities() {
  const hasWorker = typeof Worker === "function";
  const hasOffscreenCanvas = typeof OffscreenCanvas === "function";
  const hasImageBitmap = typeof createImageBitmap === "function";
  let hasWebpEncode;
  try {
    const probe = document.createElement("canvas");
    probe.width = 2;
    probe.height = 2;
    const dataUrl = probe.toDataURL("image/webp");
    hasWebpEncode = dataUrl.startsWith("data:image/webp");
    probe.width = 0;
    probe.height = 0;
  } catch {
    hasWebpEncode = false;
  }
  return {
    worker: hasWorker,
    offscreenCanvas: hasOffscreenCanvas,
    imageBitmap: hasImageBitmap,
    webpEncode: hasWebpEncode,
    pdfLocal: hasWorker,
    imageLocal: hasOffscreenCanvas || typeof document !== "undefined",
  };
}

function normalizedExt(name) {
  const ext = (
    String(name || "")
      .split(".")
      .pop() || ""
  ).toLowerCase();
  return ext === "jpg" ? "jpeg" : ext;
}

export function assessLocalSupport({ files, mode, targetFormat, rotate, capabilities }) {
  const caps = capabilities || detectLocalCapabilities();
  if (!files || !files.length) {
    return { supported: false, reason: "Select a file first." };
  }
  if (files.length > LOCAL_LIMITS.maxBatchFiles) {
    return {
      supported: false,
      reason: `Local mode supports up to ${LOCAL_LIMITS.maxBatchFiles} files at once.`,
    };
  }
  let totalBytes = 0;
  for (const file of files) {
    if (file.size > LOCAL_LIMITS.maxFileSizeBytes) {
      return {
        supported: false,
        reason: `Local mode limit is ${LOCAL_LIMITS.maxFileSizeBytes / (1024 * 1024)} MB per file.`,
      };
    }
    totalBytes += file.size;
  }
  if (totalBytes > LOCAL_LIMITS.maxTotalBytes) {
    return {
      supported: false,
      reason: `Local mode combined limit is ${LOCAL_LIMITS.maxTotalBytes / (1024 * 1024)} MB.`,
    };
  }

  const exts = files.map((f) => normalizedExt(f.name));
  if (mode === "merge") {
    if (targetFormat === "pdf" && exts.every((e) => e === "pdf") && caps.pdfLocal) {
      return { supported: true, task: "pdf-merge", reason: "Merges PDFs directly in browser." };
    }
    return {
      supported: false,
      reason: "Browser merge supports PDF-to-PDF only. Switch to server for cross-format merging.",
    };
  }

  if (mode === "split") {
    if (exts.length === 1 && exts[0] === "pdf" && caps.pdfLocal) {
      return { supported: true, task: "pdf-split", reason: "Splits PDF directly in browser." };
    }
    return { supported: false, reason: "Local splitting supports a single PDF file." };
  }

  if (mode === "single") {
    const src = exts[0];
    if (src === "pdf" && targetFormat === "pdf" && rotate && caps.pdfLocal) {
      return { supported: true, task: "pdf-rotate", reason: "Rotates PDF directly in browser." };
    }
    if (LOCAL_IMAGE_EXTS.has(src) && LOCAL_IMAGE_EXTS.has(targetFormat)) {
      if (targetFormat === "webp" && !caps.webpEncode) {
        return {
          supported: false,
          reason: "This browser cannot encode WebP locally. Switch to server processing.",
        };
      }
      return {
        supported: true,
        task: "convert-image",
        reason: "Converts, resizes, and compresses images directly in browser.",
      };
    }
    return {
      supported: false,
      reason: `${src.toUpperCase()} → ${targetFormat.toUpperCase()} requires server engines (LibreOffice, OCR, or Python codecs).`,
    };
  }

  // Batch mode: support homogeneous image batches locally
  if (
    mode === "batch" &&
    LOCAL_IMAGE_EXTS.has(targetFormat) &&
    exts.every((e) => LOCAL_IMAGE_EXTS.has(e))
  ) {
    if (targetFormat === "webp" && !caps.webpEncode) {
      return {
        supported: false,
        reason: "This browser cannot encode WebP locally. Switch to server processing.",
      };
    }
    return {
      supported: true,
      task: "batch-images",
      reason: "Converts PNG/JPEG/WebP batches locally into a ZIP.",
    };
  }

  return {
    supported: false,
    reason: "This operation requires server-side conversion engines.",
  };
}

async function convertImageOnMainThread({ file, targetFormat, quality, maxDim }) {
  const url = createTrackedObjectUrl(file);
  const canvas = document.createElement("canvas");
  try {
    const img = await new Promise((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error("Could not decode image locally."));
      el.src = url;
    });
    const origW = img.naturalWidth || img.width;
    const origH = img.naturalHeight || img.height;
    if (origW * origH > LOCAL_LIMITS.maxImagePixels) {
      throw new Error("Image exceeds the local pixel budget.");
    }
    let outW = origW;
    let outH = origH;
    if (maxDim && Math.max(origW, origH) > maxDim) {
      const ratio = maxDim / Math.max(origW, origH);
      outW = Math.max(1, Math.round(origW * ratio));
      outH = Math.max(1, Math.round(origH * ratio));
    }
    canvas.width = outW;
    canvas.height = outH;
    const ctx = canvas.getContext("2d");
    if (targetFormat === "jpeg") {
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, outW, outH);
    }
    ctx.drawImage(img, 0, 0, outW, outH);
    const mime =
      targetFormat === "jpeg" ? "image/jpeg" : targetFormat === "webp" ? "image/webp" : "image/png";
    const q =
      targetFormat === "png"
        ? undefined
        : Math.max(0.1, Math.min(1, (Number(quality) || 85) / 100));
    const blob = await new Promise((resolve, reject) => {
      canvas.toBlob(
        (b) => (b ? resolve(b) : reject(new Error("Local image encode failed."))),
        mime,
        q
      );
    });
    const stem = String(file.name || "output").replace(/\.[^.]+$/, "");
    return {
      blob,
      filename: `${stem}.${targetFormat}`,
      mimeType: mime,
      width: outW,
      height: outH,
      origWidth: origW,
      origHeight: origH,
      warnings:
        targetFormat === "jpeg"
          ? [
              {
                code: "LOCAL_JPEG_LOSSY",
                message: "JPEG compression is lossy and flattens transparency onto white.",
                severity: "warning",
                fallback_used: false,
              },
            ]
          : [],
      local: true,
    };
  } finally {
    canvas.width = 0;
    canvas.height = 0;
    revokeTrackedObjectUrl(url);
  }
}

export function runLocalJob({
  task,
  files,
  targetFormat,
  quality = 85,
  maxDim = null,
  rotate = 0,
  outputName = "",
  splitMode = "each",
  pageRange = "",
  splitEvery = 1,
  onStage,
}) {
  let cancelled = false;
  let activeWorker = null;
  let reqSeq = 1;

  function cancel() {
    cancelled = true;
    if (activeWorker) {
      activeWorker.terminate();
      activeWorker = null;
    }
  }

  function execWorker(workerTask, payload, transfer = []) {
    return new Promise((resolve, reject) => {
      if (cancelled) {
        reject(new Error("CANCELLED"));
        return;
      }
      const id = reqSeq;
      reqSeq += 1;
      const worker = new Worker("./workers/local-worker.js");
      activeWorker = worker;

      const cleanup = () => {
        if (activeWorker === worker) activeWorker = null;
        worker.terminate();
      };

      worker.addEventListener("message", (evt) => {
        const msg = evt.data || {};
        if (msg.id !== id) return;
        if (msg.type === "progress") {
          if (onStage) onStage(msg.stage || "converting", msg.message || "Processing locally...");
          return;
        }
        cleanup();
        if (msg.type === "error") {
          reject(new Error(msg.error || "Local processing failed."));
          return;
        }
        resolve(msg.result);
      });

      worker.addEventListener("error", (err) => {
        cleanup();
        reject(new Error(err.message || "Web Worker error during local processing."));
      });

      worker.postMessage({ id, task: workerTask, payload }, transfer);
    });
  }

  const promise = (async () => {
    try {
      if (onStage) onStage("validating", "Validating files locally (no upload)...");
      if (cancelled) return { cancelled: true };

      if (task === "convert-image") {
        const file = files[0];
        if (onStage) onStage("converting", "Converting image in browser worker...");
        try {
          const buf = await file.arrayBuffer();
          const res = await execWorker(
            "convert-image",
            {
              bytes: buf,
              mimeType: file.type,
              fileName: file.name,
              targetFormat,
              quality,
              maxDim,
              maxPixels: LOCAL_LIMITS.maxImagePixels,
            },
            [buf]
          );
          if (cancelled) return { cancelled: true };
          const blob = new Blob([res.bytes], { type: res.mimeType });
          const outName = outputName
            ? `${outputName.replace(/\.[^.]+$/, "")}.${targetFormat}`
            : res.filename;
          return {
            ok: true,
            blob,
            filename: outName,
            warnings: res.warnings || [],
            meta: {
              origWidth: res.origWidth,
              origHeight: res.origHeight,
              width: res.width,
              height: res.height,
            },
            local: true,
          };
        } catch (err) {
          if (cancelled || err.message === "CANCELLED") return { cancelled: true };
          if (err.message === "OFFSCREEN_UNSUPPORTED") {
            const fallback = await convertImageOnMainThread({
              file,
              targetFormat,
              quality,
              maxDim,
            });
            return {
              ok: true,
              blob: fallback.blob,
              filename: outputName
                ? `${outputName.replace(/\.[^.]+$/, "")}.${targetFormat}`
                : fallback.filename,
              warnings: fallback.warnings,
              meta: {
                origWidth: fallback.origWidth,
                origHeight: fallback.origHeight,
                width: fallback.width,
                height: fallback.height,
              },
              local: true,
            };
          }
          throw err;
        }
      }

      if (task === "batch-images") {
        const zipEntries = [];
        const manifestItems = [];
        for (let i = 0; i < files.length; i += 1) {
          if (cancelled) return { cancelled: true };
          const file = files[i];
          if (onStage) {
            onStage("converting", `Converting image ${i + 1} of ${files.length} locally...`);
          }
          try {
            const buf = await file.arrayBuffer();
            const res = await execWorker(
              "convert-image",
              {
                bytes: buf,
                mimeType: file.type,
                fileName: file.name,
                targetFormat,
                quality,
                maxDim,
                maxPixels: LOCAL_LIMITS.maxImagePixels,
              },
              [buf]
            );
            zipEntries.push({ name: res.filename, bytes: new Uint8Array(res.bytes) });
            manifestItems.push({
              index: i + 1,
              input_name: file.name,
              source_format: normalizedExt(file.name),
              output_file: res.filename,
              status: "ok",
              error_code: null,
              message: null,
              warnings: res.warnings || [],
            });
          } catch (err) {
            if (cancelled || err.message === "CANCELLED") return { cancelled: true };
            manifestItems.push({
              index: i + 1,
              input_name: file.name,
              source_format: normalizedExt(file.name),
              output_file: null,
              status: "error",
              error_code: "LOCAL_FAILED",
              message: err.message || "Local image conversion failed.",
              warnings: [],
            });
          }
        }
        if (onStage) onStage("packaging", "Packaging local ZIP archive...");
        const succeeded = manifestItems.filter((it) => it.status === "ok").length;
        const failed = manifestItems.length - succeeded;
        const manifest = {
          target_format: targetFormat,
          total: manifestItems.length,
          succeeded,
          failed,
          warning_count: manifestItems.reduce((acc, it) => acc + (it.warnings?.length || 0), 0),
          items: manifestItems,
          local: true,
        };
        zipEntries.push({
          name: "manifest.json",
          bytes: new TextEncoder().encode(JSON.stringify(manifest, null, 2)),
        });
        const zipBlob = buildStoredZipBlob(zipEntries);
        const zipName = outputName
          ? `${outputName.replace(/\.zip$/i, "")}.zip`
          : `local_${targetFormat}s.zip`;
        return { ok: true, blob: zipBlob, filename: zipName, manifest, warnings: [], local: true };
      }

      if (task === "pdf-merge") {
        if (onStage) onStage("converting", "Loading local PDF engine & merging...");
        const loaded = [];
        const transfers = [];
        for (const f of files) {
          const buf = await f.arrayBuffer();
          loaded.push({ name: f.name, bytes: buf });
          transfers.push(buf);
        }
        const res = await execWorker(
          "pdf-merge",
          { files: loaded, maxPages: LOCAL_LIMITS.maxPdfPages, outputName },
          transfers
        );
        if (cancelled) return { cancelled: true };
        return {
          ok: true,
          blob: new Blob([res.bytes], { type: "application/pdf" }),
          filename: res.filename,
          warnings: res.warnings || [],
          meta: { pageCount: res.pageCount },
          local: true,
        };
      }

      if (task === "pdf-rotate") {
        if (onStage) onStage("converting", "Rotating PDF locally...");
        const buf = await files[0].arrayBuffer();
        const res = await execWorker(
          "pdf-rotate",
          {
            bytes: buf,
            fileName: files[0].name,
            rotate,
            maxPages: LOCAL_LIMITS.maxPdfPages,
            outputName,
          },
          [buf]
        );
        if (cancelled) return { cancelled: true };
        return {
          ok: true,
          blob: new Blob([res.bytes], { type: "application/pdf" }),
          filename: res.filename,
          warnings: res.warnings || [],
          meta: { pageCount: res.pageCount },
          local: true,
        };
      }

      if (task === "pdf-split") {
        if (onStage) onStage("converting", "Splitting PDF locally...");
        const buf = await files[0].arrayBuffer();
        const res = await execWorker(
          "pdf-split",
          {
            bytes: buf,
            fileName: files[0].name,
            splitMode,
            pageRange,
            splitEvery,
            maxPages: LOCAL_LIMITS.maxPdfPages,
          },
          [buf]
        );
        if (cancelled) return { cancelled: true };
        if (onStage) onStage("packaging", "Packaging split PDFs into ZIP...");
        const manifest = {
          mode: res.splitMode,
          total_source_pages: res.totalSourcePages,
          part_count: res.parts.length,
          local: true,
          parts: res.parts.map((p, idx) => ({
            part: idx + 1,
            filename: p.filename,
            pages: p.pages,
            page_count: p.pageCount,
            size_bytes: p.bytes.byteLength,
          })),
        };
        const entries = res.parts.map((p) => ({
          name: p.filename,
          bytes: new Uint8Array(p.bytes),
        }));
        entries.push({
          name: "manifest.json",
          bytes: new TextEncoder().encode(JSON.stringify(manifest, null, 2)),
        });
        const zipBlob = buildStoredZipBlob(entries);
        const baseStem = String(outputName || files[0].name || "split").replace(/\.[^.]+$/, "");
        return {
          ok: true,
          blob: zipBlob,
          filename: `${baseStem}_split.zip`,
          manifest,
          warnings: [],
          meta: { pageCount: res.totalSourcePages, partCount: res.parts.length },
          local: true,
        };
      }

      throw new Error(`Unsupported local task: ${task}`);
    } catch (err) {
      if (cancelled || (err && err.message === "CANCELLED")) {
        return { cancelled: true };
      }
      return { ok: false, errorMessage: err && err.message ? err.message : String(err) };
    }
  })();

  return { cancel, promise };
}
