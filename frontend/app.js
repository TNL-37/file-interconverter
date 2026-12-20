const API_BASE_URL = window.API_BASE_URL || "https://file-interconverter-api-v2.onrender.com";
const MAX_FILE_SIZE_BYTES = 15 * 1024 * 1024;
const MAX_BATCH_FILES = 5;

const dropzone = document.getElementById("dropzone");
const fileInput = document.getElementById("fileInput");
const dropzoneHint = document.getElementById("dropzoneHint");
const fileListEl = document.getElementById("fileList");
const targetSelect = document.getElementById("targetFormat");
const lossyWarning = document.getElementById("lossyWarning");
const convertBtn = document.getElementById("convertBtn");
const cancelBtn = document.getElementById("cancelBtn");
const statusEl = document.getElementById("status");
const tabs = document.querySelectorAll(".tab");

let mode = "single";
let selectedFiles = [];
let controller = null;

function setStatus(message, type = "") {
  statusEl.textContent = message;
  statusEl.className = `status ${type}`.trim();
}

function getExt(name) {
  const ext = (name.split(".").pop() || "").toLowerCase();
  return ext === "jpg" ? "jpeg" : ext;
}

function updateLossyWarning() {
  const target = targetSelect.value;
  if (!selectedFiles.length) {
    lossyWarning.classList.add("hidden");
    return;
  }

  const sources = new Set(selectedFiles.map((f) => getExt(f.name)));
  let note = "";

  if (sources.has("pdf") && target === "pptx") {
    note = "Note: PDF → PPTX renders each page as an image on a slide (not editable text boxes).";
  } else if (
    (sources.has("docx") && target === "pptx") ||
    (sources.has("pptx") && target === "docx")
  ) {
    note = "Note: DOCX ↔ PPTX transfers extracted text only; layout and embedded images are not preserved.";
  } else if (target === "txt" && (sources.has("png") || sources.has("jpeg"))) {
    note = "Note: Image → TXT uses English OCR (Tesseract); accuracy depends on image clarity.";
  } else if (mode === "merge" && ["txt", "docx", "pptx"].includes(target)) {
    note = "Note: Cross-format merge into TXT/DOCX/PPTX combines extracted text. Choose PDF to preserve visual layouts.";
  }

  if (note) {
    lossyWarning.textContent = note;
    lossyWarning.classList.remove("hidden");
  } else {
    lossyWarning.classList.add("hidden");
  }
}

function renderFiles() {
  fileListEl.innerHTML = "";
  selectedFiles.forEach((file, index) => {
    const li = document.createElement("li");
    li.className = "file-item";
    const sizeMB = (file.size / (1024 * 1024)).toFixed(2);
    li.innerHTML = `<span>${file.name} (${sizeMB} MB)</span>`;
    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.setAttribute("aria-label", `Remove ${file.name}`);
    removeBtn.textContent = "✕";
    removeBtn.addEventListener("click", () => {
      selectedFiles.splice(index, 1);
      renderFiles();
    });
    li.appendChild(removeBtn);
    fileListEl.appendChild(li);
  });

  const minFiles = mode === "merge" ? 2 : 1;
  convertBtn.disabled = selectedFiles.length < minFiles;
  convertBtn.textContent =
    mode === "merge" ? "Merge Files" : mode === "batch" ? "Convert Batch (ZIP)" : "Convert";
  updateLossyWarning();
}

function addFiles(incoming) {
  setStatus("");
  const files = Array.from(incoming);
  for (const file of files) {
    if (file.size > MAX_FILE_SIZE_BYTES) {
      setStatus(`"${file.name}" exceeds the 15 MB limit.`, "error");
      continue;
    }
    if (mode === "single") {
      selectedFiles = [file];
    } else {
      if (selectedFiles.length >= MAX_BATCH_FILES) {
        setStatus(`Maximum ${MAX_BATCH_FILES} files allowed.`, "error");
        break;
      }
      selectedFiles.push(file);
    }
  }
  renderFiles();
}

tabs.forEach((tab) => {
  tab.addEventListener("click", () => {
    mode = tab.dataset.mode;
    tabs.forEach((t) => {
      const active = t === tab;
      t.classList.toggle("active", active);
      t.setAttribute("aria-selected", String(active));
    });
    fileInput.multiple = mode !== "single";
    if (mode === "single" && selectedFiles.length > 1) {
      selectedFiles = selectedFiles.slice(0, 1);
    }
    dropzoneHint.textContent =
      mode === "merge"
        ? "Select 2–5 files (any supported formats) to merge into one output — Max 15 MB each"
        : mode === "batch"
        ? "Select up to 5 files to convert into a single ZIP — Max 15 MB each"
        : "PDF, DOCX, PPTX, TXT, PNG, JPEG — Max 15 MB per file";
    setStatus("");
    renderFiles();
  });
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

targetSelect.addEventListener("change", updateLossyWarning);

cancelBtn.addEventListener("click", () => {
  if (controller) {
    controller.abort();
  }
});

convertBtn.addEventListener("click", async () => {
  const formData = new FormData();
  const target = targetSelect.value;
  formData.append("target_format", target);

  let endpoint = "/convert";
  if (mode === "single") {
    formData.append("file", selectedFiles[0]);
  } else {
    endpoint = mode === "merge" ? "/merge" : "/convert-batch";
    selectedFiles.forEach((f) => formData.append("files", f));
  }

  controller = new AbortController();
  convertBtn.disabled = true;
  cancelBtn.classList.remove("hidden");
  setStatus("Processing… (first request may take ~40s if the server is waking up)");

  try {
    const response = await fetch(`${API_BASE_URL}${endpoint}`, {
      method: "POST",
      body: formData,
      signal: controller.signal,
    });

    if (!response.ok) {
      let errMsg = `Request failed (${response.status})`;
      try {
        const data = await response.json();
        if (data.error) errMsg = data.error;
      } catch {
        // Non-JSON error body
      }
      throw new Error(errMsg);
    }

    const blob = await response.blob();
    const disposition = response.headers.get("Content-Disposition") || "";
    const match = disposition.match(/filename="?([^";]+)"?/i);
    const filename = match ? match[1] : `output.${target}`;

    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);

    setStatus(`Done! Downloaded ${filename}.`, "success");
  } catch (err) {
    if (err.name === "AbortError") {
      setStatus("Conversion cancelled.", "error");
    } else {
      setStatus(err.message || "Conversion failed.", "error");
    }
  } finally {
    controller = null;
    cancelBtn.classList.add("hidden");
    renderFiles();
  }
});