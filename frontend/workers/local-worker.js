let pdfLibLoaded = false;

function ensurePdfLib() {
  if (pdfLibLoaded && typeof PDFLib !== "undefined") {
    return PDFLib;
  }
  importScripts("../vendor/pdf-lib.min.js");
  if (typeof PDFLib === "undefined") {
    throw new Error("Local PDF engine failed to initialize.");
  }
  pdfLibLoaded = true;
  return PDFLib;
}

function parseRangeGroups(rawRange, totalPages) {
  const groups = [];
  const rawGroups = String(rawRange || "")
    .split(";")
    .map((g) => g.trim())
    .filter(Boolean);
  if (!rawGroups.length) {
    throw new Error('Provide page ranges like "1-2; 3-4" or "1-3, 5".');
  }
  rawGroups.forEach((grp) => {
    const indices = [];
    const seen = new Set();
    const tokens = grp
      .split(",")
      .map((t) => t.trim())
      .filter(Boolean);
    tokens.forEach((tok) => {
      const m = /^(\d+)(?:\s*-\s*(\d+))?$/.exec(tok);
      if (!m) {
        throw new Error('Invalid page range syntax. Use e.g. "1-3, 5".');
      }
      const start = Number(m[1]);
      const end = m[2] ? Number(m[2]) : start;
      if (start < 1 || end < 1 || start > end || end > totalPages) {
        throw new Error("Page range is out of bounds (1-" + totalPages + ").");
      }
      for (let p = start; p <= end; p += 1) {
        const idx = p - 1;
        if (!seen.has(idx)) {
          seen.add(idx);
          indices.push(idx);
        }
      }
    });
    if (indices.length) groups.push(indices);
  });
  return groups;
}

function formatPartLabel(pages1Based) {
  if (pages1Based.length === 1) return "p" + pages1Based[0];
  let sequential = true;
  for (let i = 1; i < pages1Based.length; i += 1) {
    if (pages1Based[i] !== pages1Based[i - 1] + 1) {
      sequential = false;
      break;
    }
  }
  if (sequential) {
    return "p" + pages1Based[0] + "-" + pages1Based[pages1Based.length - 1];
  }
  return (
    "p" +
    pages1Based[0] +
    "_" +
    pages1Based[pages1Based.length - 1] +
    "_" +
    pages1Based.length +
    "pg"
  );
}

async function handleImageConvert(payload) {
  const { bytes, targetFormat, quality, maxDim, maxPixels, fileName } = payload;
  if (typeof OffscreenCanvas === "undefined" || typeof createImageBitmap === "undefined") {
    throw new Error("OFFSCREEN_UNSUPPORTED");
  }
  const srcMime = payload.mimeType || "application/octet-stream";
  const srcBlob = new Blob([bytes], { type: srcMime });
  let bitmap = null;
  let canvas = null;
  try {
    bitmap = await createImageBitmap(srcBlob);
    const origW = bitmap.width;
    const origH = bitmap.height;
    if (origW * origH > maxPixels) {
      throw new Error("Image exceeds the local pixel budget (" + maxPixels + " px).");
    }

    let outW = origW;
    let outH = origH;
    if (maxDim && Math.max(origW, origH) > maxDim) {
      const ratio = maxDim / Math.max(origW, origH);
      outW = Math.max(1, Math.round(origW * ratio));
      outH = Math.max(1, Math.round(origH * ratio));
    }

    canvas = new OffscreenCanvas(outW, outH);
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      throw new Error("Could not acquire 2D OffscreenCanvas context.");
    }
    if (targetFormat === "jpeg") {
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, outW, outH);
    }
    ctx.drawImage(bitmap, 0, 0, outW, outH);

    const outMime =
      targetFormat === "jpeg" ? "image/jpeg" : targetFormat === "webp" ? "image/webp" : "image/png";
    const opts = { type: outMime };
    if (targetFormat === "jpeg" || targetFormat === "webp") {
      opts.quality = Math.max(0.1, Math.min(1, (Number(quality) || 85) / 100));
    }
    const outBlob = await canvas.convertToBlob(opts);
    if (outBlob.type !== outMime && targetFormat === "webp") {
      throw new Error("WebP encoding is not supported by this browser.");
    }
    const outBuf = await outBlob.arrayBuffer();
    const stem = String(fileName || "output").replace(/\.[^.]+$/, "");
    return {
      result: {
        kind: "single",
        filename: stem + "." + targetFormat,
        mimeType: outMime,
        bytes: outBuf,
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
      },
      transfer: [outBuf],
    };
  } finally {
    if (bitmap && typeof bitmap.close === "function") {
      bitmap.close();
    }
    if (canvas) {
      canvas.width = 0;
      canvas.height = 0;
    }
  }
}

async function handlePdfMerge(payload) {
  const { PDFDocument } = ensurePdfLib();
  const { files, maxPages, outputName } = payload;
  const merged = await PDFDocument.create();
  let totalPages = 0;
  for (let i = 0; i < files.length; i += 1) {
    self.postMessage({
      type: "progress",
      id: payload.id,
      stage: "converting",
      message: "Merging PDF " + (i + 1) + " of " + files.length + " locally...",
    });
    const srcDoc = await PDFDocument.load(files[i].bytes, { ignoreEncryption: false });
    const count = srcDoc.getPageCount();
    totalPages += count;
    if (totalPages > maxPages) {
      throw new Error("Merged PDF exceeds the local " + maxPages + "-page limit.");
    }
    const indices = srcDoc.getPageIndices();
    const copied = await merged.copyPages(srcDoc, indices);
    copied.forEach((p) => merged.addPage(p));
  }
  const outBytes = await merged.save();
  const outBuf = outBytes.buffer.slice(
    outBytes.byteOffset,
    outBytes.byteOffset + outBytes.byteLength
  );
  const safeStem = String(outputName || "merged").replace(/\.pdf$/i, "") || "merged";
  return {
    result: {
      kind: "single",
      filename: safeStem + ".pdf",
      mimeType: "application/pdf",
      bytes: outBuf,
      pageCount: totalPages,
      warnings: [],
    },
    transfer: [outBuf],
  };
}

async function handlePdfRotate(payload) {
  const { PDFDocument, degrees } = ensurePdfLib();
  const { bytes, fileName, rotate, maxPages, outputName } = payload;
  const angle = Number(rotate) || 0;
  const doc = await PDFDocument.load(bytes, { ignoreEncryption: false });
  const count = doc.getPageCount();
  if (count > maxPages) {
    throw new Error("PDF exceeds the local " + maxPages + "-page limit.");
  }
  if (angle !== 0) {
    doc.getPages().forEach((page) => {
      const current = page.getRotation().angle || 0;
      page.setRotation(degrees((current + angle) % 360));
    });
  }
  const outBytes = await doc.save();
  const outBuf = outBytes.buffer.slice(
    outBytes.byteOffset,
    outBytes.byteOffset + outBytes.byteLength
  );
  const baseStem = String(outputName || fileName || "output").replace(/\.[^.]+$/, "");
  return {
    result: {
      kind: "single",
      filename: baseStem + ".pdf",
      mimeType: "application/pdf",
      bytes: outBuf,
      pageCount: count,
      warnings: [],
    },
    transfer: [outBuf],
  };
}

async function handlePdfSplit(payload) {
  const { PDFDocument } = ensurePdfLib();
  const { bytes, fileName, splitMode, pageRange, splitEvery, maxPages } = payload;
  const srcDoc = await PDFDocument.load(bytes, { ignoreEncryption: false });
  const totalPages = srcDoc.getPageCount();
  if (totalPages > maxPages) {
    throw new Error("PDF exceeds the local " + maxPages + "-page limit.");
  }

  let groups = [];
  if (splitMode === "each") {
    for (let i = 0; i < totalPages; i += 1) groups.push([i]);
  } else if (splitMode === "every_n") {
    const step = Number(splitEvery);
    if (!Number.isInteger(step) || step < 1 || step > maxPages) {
      throw new Error("split_every must be an integer between 1 and " + maxPages + ".");
    }
    for (let s = 0; s < totalPages; s += step) {
      const g = [];
      for (let i = s; i < Math.min(totalPages, s + step); i += 1) g.push(i);
      groups.push(g);
    }
  } else if (splitMode === "range") {
    groups = parseRangeGroups(pageRange, totalPages);
  } else {
    throw new Error("Unsupported split mode.");
  }

  const baseStem = String(fileName || "document").replace(/\.pdf$/i, "");
  const parts = [];
  const transfers = [];
  for (let i = 0; i < groups.length; i += 1) {
    const indices = groups[i];
    const partDoc = await PDFDocument.create();
    const copied = await partDoc.copyPages(srcDoc, indices);
    copied.forEach((p) => partDoc.addPage(p));
    const partBytes = await partDoc.save();
    const buf = partBytes.buffer.slice(
      partBytes.byteOffset,
      partBytes.byteOffset + partBytes.byteLength
    );
    const pages1 = indices.map((idx) => idx + 1);
    const partName =
      splitMode === "each"
        ? baseStem + "_page_" + String(pages1[0]).padStart(2, "0") + ".pdf"
        : baseStem +
          "_part_" +
          String(i + 1).padStart(2, "0") +
          "_" +
          formatPartLabel(pages1) +
          ".pdf";
    parts.push({ filename: partName, bytes: buf, pages: pages1, pageCount: pages1.length });
    transfers.push(buf);
  }

  return {
    result: {
      kind: "multi",
      parts,
      totalSourcePages: totalPages,
      splitMode,
      warnings: [],
    },
    transfer: transfers,
  };
}

self.addEventListener("message", async (evt) => {
  const msg = evt.data || {};
  const { id, task, payload } = msg;
  try {
    let outcome;
    if (task === "convert-image") {
      outcome = await handleImageConvert(payload);
    } else if (task === "pdf-merge") {
      outcome = await handlePdfMerge({ ...payload, id });
    } else if (task === "pdf-rotate") {
      outcome = await handlePdfRotate(payload);
    } else if (task === "pdf-split") {
      outcome = await handlePdfSplit(payload);
    } else {
      throw new Error("Unsupported local task: " + task);
    }
    self.postMessage({ type: "done", id, result: outcome.result }, outcome.transfer || []);
  } catch (err) {
    self.postMessage({
      type: "error",
      id,
      error: err && err.message ? err.message : String(err),
    });
  }
});
