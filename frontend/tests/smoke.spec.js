import { expect, test } from "@playwright/test";
import zlib from "node:zlib";
import { PDFDocument } from "pdf-lib";

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Expose-Headers":
    "Content-Disposition, X-Request-ID, Retry-After, X-RateLimit-Limit, X-RateLimit-Remaining, X-Original-Size, X-Compressed-Size, X-Size-Reduction-Pct, X-Conversion-Warnings, X-Output-Dimensions",
};

function makeStoredZipWithManifest(manifestObj) {
  const nameBytes = Buffer.from("manifest.json", "utf-8");
  const dataBytes = Buffer.from(JSON.stringify(manifestObj), "utf-8");

  const lfh = Buffer.alloc(30);
  lfh.writeUInt32LE(0x04034b50, 0);
  lfh.writeUInt16LE(20, 4);
  lfh.writeUInt32LE(dataBytes.length, 18);
  lfh.writeUInt32LE(dataBytes.length, 22);
  lfh.writeUInt16LE(nameBytes.length, 26);

  const cdh = Buffer.alloc(46);
  cdh.writeUInt32LE(0x02014b50, 0);
  cdh.writeUInt16LE(20, 4);
  cdh.writeUInt16LE(20, 6);
  cdh.writeUInt32LE(dataBytes.length, 20);
  cdh.writeUInt32LE(dataBytes.length, 24);
  cdh.writeUInt16LE(nameBytes.length, 28);
  cdh.writeUInt32LE(0, 42);

  const cdOffset = lfh.length + nameBytes.length + dataBytes.length;
  const cdSize = cdh.length + nameBytes.length;

  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(1, 8);
  eocd.writeUInt16LE(1, 10);
  eocd.writeUInt32LE(cdSize, 12);
  eocd.writeUInt32LE(cdOffset, 16);

  return Buffer.concat([lfh, nameBytes, dataBytes, cdh, nameBytes, eocd]);
}

async function mockBaseEndpoints(page, { healthAttemptsBeforeOk = 1 } = {}) {
  let healthCalls = 0;
  await page.route("**/health", async (route) => {
    healthCalls += 1;
    if (healthCalls < healthAttemptsBeforeOk) {
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        headers: CORS_HEADERS,
        body: JSON.stringify({ error: { code: "SERVICE_BUSY", message: "Starting up" } }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      headers: CORS_HEADERS,
      body: JSON.stringify({ status: "ok" }),
    });
  });

  await page.route("**/formats", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      headers: CORS_HEADERS,
      body: JSON.stringify({
        matrix: [
          {
            source: "txt",
            target: "pdf",
            engine: "reportlab",
            lossy: false,
            warning: null,
            modes: ["standard"],
          },
          {
            source: "pdf",
            target: "pptx",
            engine: "pypdfium2 + python-pptx",
            lossy: true,
            warning: "Server notice: PDF slides are rasterized.",
            modes: ["standard", "fast", "high_quality"],
          },
        ],
        modes: [
          { id: "standard", label: "Standard", description: "Balanced default." },
          { id: "ocr", label: "Force OCR", description: "Force Tesseract OCR." },
          { id: "high_quality", label: "High Quality", description: "Higher DPI output." },
          { id: "fast", label: "Fast", description: "Faster lower DPI." },
        ],
        merge_warnings: {
          txt: "Server merge notice for TXT output.",
          docx: "Server merge notice for DOCX output.",
          pptx: "Server merge notice for PPTX output.",
        },
        limits: {
          max_file_size_mb: 15,
          max_batch_files: 5,
          max_batch_total_mb: 50,
          max_pdf_pages: 30,
          max_image_pixels: 25000000,
        },
        image_quality: { min: 10, max: 100, default: 85 },
        image_max_dim: { min: 100, max: 4096 },
        ocr_languages: [
          { id: "eng", label: "English" },
          { id: "hin", label: "Hindi" },
          { id: "eng+hin", label: "English + Hindi" },
        ],
        features: {
          ocr: true,
          libreoffice: true,
          pdf2docx: true,
          page_range: true,
          jpeg_quality: true,
        },
      }),
    });
  });
}

test("vercel.json CSP enforces zero violations during interactive flows", async ({ page }) => {
  const violations = [];
  await page.addInitScript(() => {
    window.__cspViolations = [];
    document.addEventListener("securitypolicyviolation", (event) => {
      window.__cspViolations.push(`${event.violatedDirective}:${event.blockedURI}`);
    });
  });
  await mockBaseEndpoints(page);
  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");

  await page.locator("#themeLightBtn").click();
  await page.setInputFiles("#fileInput", {
    name: "csp-check.txt",
    mimeType: "text/plain",
    buffer: Buffer.alloc(512 * 1024, "a"),
  });
  await expect(page.locator("#budgetCountText")).toHaveText("1 of 1 file queued");
  await expect(page.locator("#fileList li")).toHaveCount(1);
  await expect(page.locator("#budgetCountText")).toContainText("1 of 1");
  await expect(page.locator("#fileList li")).toHaveCount(1);
  await expect(page.locator("#budgetBar")).toBeAttached();
  await page.locator('.nav-tab[data-nav="matrix"]').click();
  await expect(page.locator("#matrixBody tr")).toHaveCount(2);

  violations.push(...(await page.evaluate(() => window.__cspViolations || [])));
  expect(violations).toEqual([]);
});

test("warm-up health retry, theme persistence, and formats matrix", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));

  await mockBaseEndpoints(page, { healthAttemptsBeforeOk: 2 });
  await page.goto("/");

  await expect(page.locator("#healthText")).toHaveText("Ready", { timeout: 10000 });

  await page.locator("#themeLightBtn").click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");

  await page.locator('.nav-tab[data-nav="matrix"]').click();
  await expect(page.locator("#matrixBody tr")).toHaveCount(2);
  await expect(page.locator("#matrixBody")).toContainText("TXT → PDF");
  expect(errors).toEqual([]);
});

test("convert auto-retries 503 SERVICE_BUSY and updates recent history", async ({ page }) => {
  await mockBaseEndpoints(page);
  let convertCalls = 0;
  await page.route("**/convert", async (route) => {
    convertCalls += 1;
    if (convertCalls === 1) {
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        headers: { ...CORS_HEADERS, "Retry-After": "1", "X-Request-ID": "req-busy-1" },
        body: JSON.stringify({ error: { code: "SERVICE_BUSY", message: "Busy" } }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/pdf",
      headers: {
        ...CORS_HEADERS,
        "Content-Disposition": 'attachment; filename="note.pdf"',
        "X-Request-ID": "req-ok-2",
        "X-RateLimit-Limit": "20",
        "X-RateLimit-Remaining": "19",
      },
      body: Buffer.from("%PDF-1.4\n%%EOF"),
    });
  });

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");

  await page.setInputFiles("#fileInput", {
    name: "note.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("Hello smoke test"),
  });
  await page.locator("#convertBtn").click();

  await expect(page.locator("#status")).toContainText("Downloaded note.pdf", { timeout: 10000 });
  await expect(page.locator("#recentList li")).toHaveCount(1);
  await expect(page.locator("#rateLimitBadge")).toHaveText("19/20");
  expect(convertCalls).toBe(2);
});

test("error envelope reveals Retry button and batch parses manifest.json", async ({ page }) => {
  await mockBaseEndpoints(page);
  await page.route("**/convert", async (route) => {
    await route.fulfill({
      status: 400,
      contentType: "application/json",
      headers: { ...CORS_HEADERS, "X-Request-ID": "req-err-99" },
      body: JSON.stringify({
        error: { code: "CONTENT_MISMATCH", message: "Uploaded file is not a valid PDF." },
      }),
    });
  });

  const manifestZip = makeStoredZipWithManifest({
    target_format: "pdf",
    total: 2,
    succeeded: 1,
    failed: 1,
    items: [
      { index: 1, input_name: "a.txt", output_file: "a.pdf", status: "ok", error_code: null },
      {
        index: 2,
        input_name: "bad.pdf",
        output_file: null,
        status: "error",
        error_code: "CONTENT_MISMATCH",
        message: "Not a valid PDF.",
      },
    ],
  });
  await page.route("**/convert-batch", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/zip",
      headers: {
        ...CORS_HEADERS,
        "Content-Disposition": 'attachment; filename="converted_pdfs.zip"',
      },
      body: manifestZip,
    });
  });

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");

  await page.setInputFiles("#fileInput", {
    name: "fake.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("nope"),
  });
  await page.locator("#convertBtn").click();
  await expect(page.locator("#status")).toContainText("req-err-99");
  await expect(page.locator("#retryBtn")).toBeVisible();

  await page.locator('.nav-tab[data-nav="batch"]').click();
  await page.setInputFiles("#fileInput", [
    { name: "a.txt", mimeType: "text/plain", buffer: Buffer.from("ok") },
    { name: "bad.pdf", mimeType: "application/pdf", buffer: Buffer.from("bad") },
  ]);
  await page.locator("#convertBtn").click();

  await expect(page.locator("#manifestPanel")).toBeVisible({ timeout: 10000 });
  await expect(page.locator("#manifestSummary")).toContainText("1 succeeded · 1 failed");
  await expect(page.locator("#manifestItems li")).toHaveCount(2);
});

test("conversion mode selector and fidelity notices come from /formats", async ({ page }) => {
  await mockBaseEndpoints(page);
  let capturedBody = "";
  await page.route("**/convert", async (route) => {
    capturedBody = (route.request().postDataBuffer() || Buffer.alloc(0)).toString("latin1");
    await route.fulfill({
      status: 200,
      contentType: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
      headers: {
        ...CORS_HEADERS,
        "Content-Disposition": 'attachment; filename="slides.pptx"',
      },
      body: Buffer.from("PK\x03\x04fake"),
    });
  });

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");
  await expect(page.locator("#conversionModeSelect option")).toHaveCount(4);

  await page.locator('#targetFormatPills .pill-btn[data-target="pptx"]').click();
  await page.setInputFiles("#fileInput", {
    name: "deck.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n%%EOF"),
  });

  await expect(page.locator("#lossyWarning")).toContainText(
    "Server notice: PDF slides are rasterized."
  );
  await expect(page.locator("#lossyWarning")).toContainText("pypdfium2 + python-pptx");
  await expect(page.locator('#conversionModeSelect option[value="ocr"]')).toBeDisabled();
  await expect(page.locator('#conversionModeSelect option[value="high_quality"]')).toBeEnabled();

  await page.locator("#conversionModeSelect").selectOption("high_quality");
  await page.locator("#convertBtn").click();
  await expect(page.locator("#status")).toContainText("Downloaded slides.pptx");
  expect(capturedBody).toContain('name="mode"');
  expect(capturedBody).toContain("high_quality");

  await page.locator('.nav-tab[data-nav="merge"]').click();
  await page.locator('#targetFormatPills .pill-btn[data-target="txt"]').click();
  await page.setInputFiles("#fileInput", [
    { name: "a.txt", mimeType: "text/plain", buffer: Buffer.from("one") },
    { name: "b.txt", mimeType: "text/plain", buffer: Buffer.from("two") },
  ]);
  await expect(page.locator("#lossyWarning")).toContainText("Server merge notice for TXT output.");
});

test("password-protected PDF flow prompts, toggles visibility, retries with password, and clears", async ({
  page,
}) => {
  await mockBaseEndpoints(page);
  let calls = 0;
  let secondBody = "";
  await page.route("**/convert", async (route) => {
    calls += 1;
    if (calls === 1) {
      await route.fulfill({
        status: 400,
        contentType: "application/json",
        headers: { ...CORS_HEADERS, "X-Request-ID": "req-pw-1" },
        body: JSON.stringify({
          error: {
            code: "PDF_PASSWORD_REQUIRED",
            message: "This PDF is password-protected.",
          },
        }),
      });
      return;
    }
    secondBody = (route.request().postDataBuffer() || Buffer.alloc(0)).toString("latin1");
    await route.fulfill({
      status: 200,
      contentType: "text/plain; charset=utf-8",
      headers: {
        ...CORS_HEADERS,
        "Content-Disposition": 'attachment; filename="locked.txt"',
      },
      body: Buffer.from("Unlocked text"),
    });
  });

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");
  await expect(page.locator("#pdfPasswordRow")).toBeHidden();

  await page.setInputFiles("#fileInput", {
    name: "plain.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("no password needed"),
  });
  await expect(page.locator("#pdfPasswordRow")).toBeHidden();

  await page.setInputFiles("#fileInput", {
    name: "locked.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n%%EOF"),
  });
  await expect(page.locator("#pdfPasswordRow")).toBeVisible();

  await page.locator("#convertBtn").click();
  await expect(page.locator("#status")).toContainText("password-protected");
  await expect(page.locator("#pdfPasswordInput")).toBeFocused();
  await expect(page.locator("#pdfPasswordInput")).toHaveClass(/input-error/);

  await page.locator("#pdfPasswordInput").fill("my-pdf-pass");
  await page.locator("#togglePasswordBtn").click();
  await expect(page.locator("#pdfPasswordInput")).toHaveAttribute("type", "text");
  await page.locator("#togglePasswordBtn").click();
  await expect(page.locator("#pdfPasswordInput")).toHaveAttribute("type", "password");

  await page.locator("#retryBtn").click();
  await expect(page.locator("#status")).toContainText("Downloaded locked.txt");
  expect(secondBody).toContain('name="password"');
  expect(secondBody).toContain("my-pdf-pass");
  await expect(page.locator("#pdfPasswordInput")).toHaveValue("");
});

test("PDF page range selector shows only for single PDF and sends page_range", async ({ page }) => {
  await mockBaseEndpoints(page);
  let capturedBody = "";
  await page.route("**/convert", async (route) => {
    capturedBody = (route.request().postDataBuffer() || Buffer.alloc(0)).toString("latin1");
    await route.fulfill({
      status: 200,
      contentType: "application/pdf",
      headers: {
        ...CORS_HEADERS,
        "Content-Disposition": 'attachment; filename="sliced.pdf"',
      },
      body: Buffer.from("%PDF-1.4\n%%EOF"),
    });
  });

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");
  await expect(page.locator("#pageRangeRow")).toBeHidden();

  await page.setInputFiles("#fileInput", {
    name: "book.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n%%EOF"),
  });
  await expect(page.locator("#pageRangeRow")).toBeVisible();
  await page.locator("#pageRangeInput").fill("1-3, 5");
  await page.locator("#convertBtn").click();
  await expect(page.locator("#status")).toContainText("Downloaded sliced.pdf");
  expect(capturedBody).toContain('name="page_range"');
  expect(capturedBody).toContain("1-3, 5");

  await page.locator('.nav-tab[data-nav="batch"]').click();
  await expect(page.locator("#pageRangeRow")).toBeHidden();
});

test("JPEG quality slider sends quality and merge queue buttons reorder uploads", async ({
  page,
}) => {
  await mockBaseEndpoints(page);
  let convertBody = "";
  let mergeBody = "";

  await page.route("**/convert", async (route) => {
    convertBody = (route.request().postDataBuffer() || Buffer.alloc(0)).toString("latin1");
    await route.fulfill({
      status: 200,
      contentType: "image/jpeg",
      headers: {
        ...CORS_HEADERS,
        "Content-Disposition": 'attachment; filename="photo.jpeg"',
      },
      body: Buffer.from([0xff, 0xd8, 0xff, 0xd9]),
    });
  });

  await page.route("**/merge", async (route) => {
    mergeBody = (route.request().postDataBuffer() || Buffer.alloc(0)).toString("latin1");
    await route.fulfill({
      status: 200,
      contentType: "application/pdf",
      headers: {
        ...CORS_HEADERS,
        "Content-Disposition": 'attachment; filename="merged.pdf"',
      },
      body: Buffer.from("%PDF-1.4\n%%EOF"),
    });
  });

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");
  await expect(page.locator("#imageQualityRow")).toBeHidden();

  await page.locator('#targetFormatPills .pill-btn[data-target="jpeg"]').click();
  await expect(page.locator("#imageQualityRow")).toBeVisible();
  await page.locator("#imageQualityInput").fill("60");
  await expect(page.locator("#imageQualityValue")).toHaveText("60%");

  await page.setInputFiles("#fileInput", {
    name: "sample.png",
    mimeType: "image/png",
    buffer: Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
  });
  await page.locator("#convertBtn").click();
  await expect(page.locator("#status")).toContainText("Downloaded photo.jpeg");
  expect(convertBody).toContain('name="quality"');
  expect(convertBody).toContain("60");

  await page.locator('.nav-tab[data-nav="merge"]').click();
  await page.locator('#targetFormatPills .pill-btn[data-target="pdf"]').click();
  await expect(page.locator("#imageQualityRow")).toBeHidden();
  await page.setInputFiles("#fileInput", [
    { name: "first.txt", mimeType: "text/plain", buffer: Buffer.from("one") },
    { name: "second.txt", mimeType: "text/plain", buffer: Buffer.from("two") },
  ]);
  await page.getByRole("button", { name: "Move first.txt down" }).click();
  await page.locator("#convertBtn").click();
  await expect(page.locator("#status")).toContainText("Downloaded merged.pdf");
  const idxSecond = mergeBody.indexOf("second.txt");
  const idxFirst = mergeBody.indexOf("first.txt");
  expect(idxSecond).toBeGreaterThan(-1);
  expect(idxFirst).toBeGreaterThan(idxSecond);
});

test("custom output filename and OCR language selector send form fields", async ({ page }) => {
  await mockBaseEndpoints(page);
  let capturedBody = "";
  await page.route("**/convert", async (route) => {
    capturedBody = (route.request().postDataBuffer() || Buffer.alloc(0)).toString("latin1");
    await route.fulfill({
      status: 200,
      contentType: "text/plain; charset=utf-8",
      headers: {
        ...CORS_HEADERS,
        "Content-Disposition": 'attachment; filename="Hindi_Note.txt"',
      },
      body: Buffer.from("Recognized"),
    });
  });

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");
  await expect(page.locator("#ocrLangRow")).toBeHidden();

  await page.locator('#targetFormatPills .pill-btn[data-target="txt"]').click();
  await page.setInputFiles("#fileInput", {
    name: "scan.png",
    mimeType: "image/png",
    buffer: Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
  });
  await expect(page.locator("#ocrLangRow")).toBeVisible();
  await page.locator("#ocrLangSelect").selectOption("hin");
  await page.locator("#outputNameInput").fill("Hindi Note");
  await page.locator("#convertBtn").click();
  await expect(page.locator("#status")).toContainText("Downloaded Hindi_Note.txt");
  expect(capturedBody).toContain('name="output_name"');
  expect(capturedBody).toContain("Hindi Note");
  expect(capturedBody).toContain('name="ocr_lang"');
  expect(capturedBody).toContain("hin");
});

test("strip PDF metadata and image max dimension controls send form fields", async ({ page }) => {
  await mockBaseEndpoints(page);
  const bodies = [];
  await page.route("**/convert", async (route) => {
    bodies.push((route.request().postDataBuffer() || Buffer.alloc(0)).toString("latin1"));
    await route.fulfill({
      status: 200,
      contentType: bodies.length === 1 ? "application/pdf" : "image/jpeg",
      headers: {
        ...CORS_HEADERS,
        "Content-Disposition":
          bodies.length === 1
            ? 'attachment; filename="clean.pdf"'
            : 'attachment; filename="resized.jpeg"',
      },
      body:
        bodies.length === 1
          ? Buffer.from("%PDF-1.4\n%%EOF")
          : Buffer.from([0xff, 0xd8, 0xff, 0xd9]),
    });
  });

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");

  await page.locator('#targetFormatPills .pill-btn[data-target="pdf"]').click();
  await expect(page.locator("#stripMetadataRow")).toBeVisible();
  await expect(page.locator("#maxDimRow")).toBeHidden();
  await page.locator("#stripMetadataInput").check();
  await expect(page.locator("#rotateRow")).toBeVisible();
  await page.locator("#rotateSelect").selectOption("90");
  await page.setInputFiles("#fileInput", {
    name: "doc.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n%%EOF"),
  });
  await page.locator("#convertBtn").click();
  await expect(page.locator("#status")).toContainText("Downloaded clean.pdf");
  expect(bodies[0]).toContain('name="strip_metadata"');
  expect(bodies[0]).toContain('name="rotate"');
  expect(bodies[0]).toContain("90");
  expect(bodies[0]).toContain("true");

  await page.locator('#targetFormatPills .pill-btn[data-target="jpeg"]').click();
  await expect(page.locator("#stripMetadataRow")).toBeHidden();
  await expect(page.locator("#maxDimRow")).toBeVisible();
  await page.locator("#maxDimInput").fill("640");
  await page.setInputFiles("#fileInput", {
    name: "pic.png",
    mimeType: "image/png",
    buffer: Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
  });
  await page.locator("#convertBtn").click();
  await expect(page.locator("#status")).toContainText("Downloaded resized.jpeg");
  expect(bodies[1]).toContain('name="max_dim"');
  expect(bodies[1]).toContain("640");
});

test("pre-flight validation blocks bad inputs and syncs ARIA state before upload", async ({
  page,
}) => {
  await mockBaseEndpoints(page);
  let convertCalls = 0;
  await page.route("**/convert", async (route) => {
    convertCalls += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/pdf",
      headers: CORS_HEADERS,
      body: Buffer.from("%PDF-1.4\n%%EOF"),
    });
  });

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");

  // C13: matrix filter chips expose aria-pressed
  await page.locator('.nav-tab[data-nav="matrix"]').click();
  const allChip = page.locator('.matrix-filter-chip[data-mfilter="all"]');
  const pdfChip = page.locator('.matrix-filter-chip[data-mfilter="pdf"]');
  await expect(allChip).toHaveAttribute("aria-pressed", "true");
  await expect(pdfChip).toHaveAttribute("aria-pressed", "false");
  await pdfChip.click();
  await expect(pdfChip).toHaveAttribute("aria-pressed", "true");
  await expect(allChip).toHaveAttribute("aria-pressed", "false");
  await page.locator('.nav-tab[data-nav="single"]').click();

  // C14: 0-byte empty file rejected before queueing
  await page.setInputFiles("#fileInput", {
    name: "empty.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.alloc(0),
  });
  await expect(page.locator("#status")).toContainText("empty (0 bytes)");
  await expect(page.locator("#convertBtn")).toBeDisabled();

  // Queue valid PDF and verify page_range + output_name pre-flight rejection
  await page.setInputFiles("#fileInput", {
    name: "sample.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n%%EOF"),
  });
  await page.locator("#pageRangeInput").fill("abc");
  await page.locator("#convertBtn").click();
  await expect(page.locator("#pageRangeInput")).toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#status")).toContainText("Invalid page range");
  expect(convertCalls).toBe(0);

  await page.locator("#pageRangeInput").fill("5-2");
  await page.locator("#convertBtn").click();
  await expect(page.locator("#pageRangeInput")).toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#status")).toContainText("start must not exceed end");
  expect(convertCalls).toBe(0);

  await page.locator("#pageRangeInput").fill("");
  await expect(page.locator("#pageRangeInput")).not.toHaveAttribute("aria-invalid", "true");
  await page.locator("#outputNameInput").fill("!!!");
  await page.locator("#convertBtn").click();
  await expect(page.locator("#outputNameInput")).toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#status")).toContainText("letter or number");
  expect(convertCalls).toBe(0);

  // Switch to JPEG and verify max_dim pre-flight rejection
  await page.locator("#outputNameInput").fill("");
  await page.locator('#targetFormatPills .pill-btn[data-target="jpeg"]').click();
  await page.locator("#maxDimInput").fill("50");
  await page.locator("#convertBtn").click();
  await expect(page.locator("#maxDimInput")).toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#status")).toContainText("100 and 4096");
  expect(convertCalls).toBe(0);
});

test("surfaces PDF fallback warning header and batch manifest warnings", async ({ page }) => {
  await page.route("**/health", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ status: "ok" }),
    })
  );
  await page.route("**/formats", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        formats: ["pdf", "docx", "txt"],
        matrix: [
          {
            source: "pdf",
            target: "docx",
            engine: "pdf2docx",
            lossy: true,
            warning: "Complex layouts may differ.",
            modes: ["standard", "auto", "editable", "layout", "ocr"],
          },
        ],
        modes: [
          { id: "standard", label: "Standard", description: "Balanced default." },
          { id: "auto", label: "Auto", description: "Structured with fallback." },
          { id: "editable", label: "Editable Document", description: "Editable text priority." },
          { id: "layout", label: "Preserve Layout", description: "Image-only pages." },
          { id: "ocr", label: "Force OCR", description: "OCR extraction." },
        ],
        image_quality: { min: 10, max: 100, default: 85 },
        image_max_dim: { min: 100, max: 4096 },
        ocr_languages: [
          { id: "eng", label: "English" },
          { id: "hin", label: "Hindi" },
        ],
        merge_warnings: {},
        limits: {
          max_file_size_bytes: 15 * 1024 * 1024,
          max_file_size_mb: 15,
          max_pdf_pages: 30,
          max_batch_files: 5,
          max_batch_total_bytes: 50 * 1024 * 1024,
          max_batch_total_mb: 50,
          max_image_pixels: 25000000,
        },
        features: { ocr: true, libreoffice: true, pdf2docx: true },
      }),
    })
  );

  const fallbackWarning = [
    {
      code: "PDF_DOCX_IMAGE_FALLBACK",
      message:
        "Structured PDF-to-DOCX conversion failed; output contains rasterized page images, not editable text.",
      severity: "warning",
      editable: false,
      fallback_used: true,
    },
  ];
  await page.route("**/convert", (route) =>
    route.fulfill({
      status: 200,
      headers: {
        "access-control-expose-headers":
          "Content-Disposition, X-Request-ID, X-Conversion-Warnings, X-Conversion-Fallback, X-Conversion-Editable",
        "content-disposition": 'attachment; filename="scan.docx"',
        "x-conversion-warnings": JSON.stringify(fallbackWarning),
        "x-conversion-fallback": "true",
        "x-conversion-editable": "false",
      },
      contentType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      body: Buffer.from("PK\x03\x04fake-docx"),
    })
  );

  const warnBatchZip = makeStoredZipWithManifest({
    target_format: "docx",
    total: 1,
    succeeded: 1,
    failed: 0,
    warning_count: 1,
    items: [
      {
        index: 1,
        input_name: "scan.pdf",
        source_format: "pdf",
        output_file: "scan.docx",
        status: "ok",
        error_code: null,
        message: null,
        warnings: fallbackWarning,
      },
    ],
  });
  await page.route("**/convert-batch", (route) =>
    route.fulfill({
      status: 200,
      headers: {
        "access-control-expose-headers": "Content-Disposition",
        "content-disposition": 'attachment; filename="converted_docxs.zip"',
      },
      contentType: "application/zip",
      body: warnBatchZip,
    })
  );

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready", { timeout: 10000 });
  await page.locator('#targetFormatPills .pill-btn[data-target="docx"]').click();
  await page.locator("#fileInput").setInputFiles({
    name: "scan.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n%%EOF"),
  });
  await page.locator("#convertBtn").click();

  await expect(page.locator("#runtimeWarnings")).toBeVisible({ timeout: 10000 });
  await expect(page.locator("#runtimeWarnings")).toContainText("not editable text");
  await expect(page.locator("#runtimeWarnings")).toContainText("rasterized page images");

  await page.locator('.nav-tab[data-nav="batch"]').click();
  await page.locator("#fileInput").setInputFiles({
    name: "scan.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n%%EOF"),
  });
  await page.locator("#convertBtn").click();

  await expect(page.locator("#manifestPanel")).toBeVisible({ timeout: 10000 });
  await expect(page.locator("#manifestSummary")).toContainText("1 warning");
  await expect(page.locator("#manifestItems")).toContainText("FALLBACK");
  await expect(page.locator("#manifestItems")).toContainText("Not editable text");
});

test("local browser processing converts PNG to JPEG/WebP, merges, splits, and rotates PDFs with zero uploads", async ({
  page,
}) => {
  await mockBaseEndpoints(page);
  const uploadHits = [];
  const cspViolations = [];
  page.on("securitypolicyviolation", (e) => cspViolations.push(e));
  page.on("request", (req) => {
    const url = req.url();
    if (req.method() === "POST" && /\/(convert|convert-batch|merge|pdf\/|jobs\/)/.test(url)) {
      uploadHits.push(url);
    }
  });

  // Synthesize a genuine 120x80 RGBA PNG (via node:zlib) and 2 valid PDFs locally in Node
  const makeValidPng = (width, height) => {
    const crc32 = (buf) => {
      let crc = 0xffffffff;
      for (let i = 0; i < buf.length; i += 1) {
        crc ^= buf[i];
        for (let b = 0; b < 8; b += 1) {
          crc = (crc & 1) !== 0 ? 0xedb88320 ^ (crc >>> 1) : crc >>> 1;
        }
      }
      return (crc ^ 0xffffffff) >>> 0;
    };
    const chunk = (type, data) => {
      const len = Buffer.alloc(4);
      len.writeUInt32BE(data.length, 0);
      const t = Buffer.from(type, "ascii");
      const crc = Buffer.alloc(4);
      crc.writeUInt32BE(crc32(Buffer.concat([t, data])), 0);
      return Buffer.concat([len, t, data, crc]);
    };
    const ihdr = Buffer.alloc(13);
    ihdr.writeUInt32BE(width, 0);
    ihdr.writeUInt32BE(height, 4);
    ihdr[8] = 8; // bit depth
    ihdr[9] = 6; // RGBA
    const rowLen = 1 + width * 4;
    const raw = Buffer.alloc(rowLen * height);
    for (let y = 0; y < height; y += 1) {
      const rowOff = y * rowLen;
      raw[rowOff] = 0; // filter: None
      for (let x = 0; x < width; x += 1) {
        const px = rowOff + 1 + x * 4;
        raw[px] = 30;
        raw[px + 1] = 140;
        raw[px + 2] = 220;
        raw[px + 3] = 180;
      }
    }
    return Buffer.concat([
      Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
      chunk("IHDR", ihdr),
      chunk("IDAT", zlib.deflateSync(raw)),
      chunk("IEND", Buffer.alloc(0)),
    ]);
  };
  const tinyPng = makeValidPng(120, 80);
  const makePdf = async (pages) => {
    const doc = await PDFDocument.create();
    for (let i = 0; i < pages; i += 1) doc.addPage([200, 200]);
    return Buffer.from(await doc.save());
  };
  const pdf1 = await makePdf(1);
  const pdf2 = await makePdf(2);

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready", { timeout: 10000 });

  // Switch to Local (Browser) mode
  await page.locator("#procLocalBtn").click();
  await expect(page.locator("#localBadge")).toBeVisible();
  await expect(page.locator("#localBadge")).toContainText("No upload");

  // 1. PNG -> JPEG local conversion with resize
  const dl1 = page.waitForEvent("download");
  await page.locator('#targetFormatPills .pill-btn[data-target="jpeg"]').click();
  await page.locator("#fileInput").setInputFiles({
    name: "pixel.png",
    mimeType: "image/png",
    buffer: tinyPng,
  });
  await page.locator("#convertBtn").click();
  const d1 = await dl1;
  expect(d1.suggestedFilename()).toBe("pixel.jpeg");
  await expect(page.locator("#status")).toContainText("Done locally");
  await expect(page.locator("#recentList")).toContainText("Local");

  // 1b. PNG -> WebP local conversion with resize (120x80 -> 100x67)
  await page.locator('#targetFormatPills .pill-btn[data-target="webp"]').click();
  await page.locator("#maxDimInput").fill("100");
  const dlWebp = page.waitForEvent("download");
  await page.locator("#convertBtn").click();
  const dWebp = await dlWebp;
  expect(dWebp.suggestedFilename()).toBe("pixel.webp");
  await expect(page.locator("#status")).toContainText("100x67 px");

  // 2. Local PDF merge (2 PDFs -> 3 pages)
  await page.locator("#clearQueueBtn").click();
  await page.locator('.nav-tab[data-nav="merge"]').click();
  await page.locator('#targetFormatPills .pill-btn[data-target="pdf"]').click();
  await page.locator("#fileInput").setInputFiles([
    { name: "one.pdf", mimeType: "application/pdf", buffer: pdf1 },
    { name: "two.pdf", mimeType: "application/pdf", buffer: pdf2 },
  ]);
  await expect(page.locator("#fileList li")).toHaveCount(2);
  const dlMerge = page.waitForEvent("download");
  await page.locator("#convertBtn").click();
  const dMerge = await dlMerge;
  expect(dMerge.suggestedFilename()).toBe("merged.pdf");
  await expect(page.locator("#status")).toContainText("3 pg");

  // 3. Local PDF split (2-page PDF -> ZIP)
  await page.locator('.nav-tab[data-nav="single"]').click();
  await page.locator('#targetFormatPills .pill-btn[data-target="pdf"]').click();
  await page.locator("#fileInput").setInputFiles({
    name: "book.pdf",
    mimeType: "application/pdf",
    buffer: pdf2,
  });
  await expect(page.locator("#localSplitRow")).toBeVisible();
  await page.locator("#localSplitToggle").check();
  const dlSplit = page.waitForEvent("download");
  await page.locator("#convertBtn").click();
  const dSplit = await dlSplit;
  expect(dSplit.suggestedFilename()).toBe("book_split.zip");

  // 4. Local PDF rotate (90 degrees)
  await page.locator("#localSplitToggle").uncheck();
  await page.locator("#rotateSelect").selectOption("90");
  const dlRot = page.waitForEvent("download");
  await page.locator("#convertBtn").click();
  const dRot = await dlRot;
  expect(dRot.suggestedFilename()).toBe("book.pdf");

  // 5. Unsupported local route prompts explicit confirmation before uploading
  await page.locator('#targetFormatPills .pill-btn[data-target="docx"]').click();
  await page.locator("#fileInput").setInputFiles({
    name: "note.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("hello"),
  });
  await page.locator("#convertBtn").click();
  await expect(page.locator("#localSwitchConfirm")).toBeVisible();
  expect(uploadHits).toEqual([]);
  await page.locator("#cancelSwitchServerBtn").click();
  await expect(page.locator("#localSwitchConfirm")).toBeHidden();
  expect(uploadHits).toEqual([]);
  expect(cspViolations).toEqual([]);
});

test("edit tools studio crops, resizes, rotates locally and runs pdf tools cleanly", async ({
  page,
}) => {
  await mockBaseEndpoints(page);
  const cspViolations = [];
  page.on("securitypolicyviolation", (e) => cspViolations.push(e));
  let imageUploads = 0;
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().includes("/image/edit")) imageUploads += 1;
  });

  await page.route("**/pdf/compress", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/pdf",
      headers: {
        ...CORS_HEADERS,
        "X-Original-Size": "1000",
        "X-Compressed-Size": "450",
        "X-Size-Reduction-Pct": "55",
      },
      body: Buffer.from("%PDF-1.4\n%%EOF"),
    });
  });

  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");

  await page.locator('.nav-tab[data-nav="edit"]').click();
  await expect(page.locator("#workspaceView")).toBeHidden();
  await expect(page.locator("#editToolsView")).toBeVisible();

  const makePng = (w, h) => {
    const crc32 = (buf) => {
      let crc = 0xffffffff;
      for (let i = 0; i < buf.length; i += 1) {
        crc ^= buf[i];
        for (let b = 0; b < 8; b += 1) {
          crc = (crc & 1) !== 0 ? 0xedb88320 ^ (crc >>> 1) : crc >>> 1;
        }
      }
      return (crc ^ 0xffffffff) >>> 0;
    };
    const chunk = (type, data) => {
      const len = Buffer.alloc(4);
      len.writeUInt32BE(data.length, 0);
      const t = Buffer.from(type, "ascii");
      const c = Buffer.alloc(4);
      c.writeUInt32BE(crc32(Buffer.concat([t, data])), 0);
      return Buffer.concat([len, t, data, c]);
    };
    const ihdr = Buffer.alloc(13);
    ihdr.writeUInt32BE(w, 0);
    ihdr.writeUInt32BE(h, 4);
    ihdr[8] = 8;
    ihdr[9] = 6;
    const rowLen = 1 + w * 4;
    const raw = Buffer.alloc(rowLen * h);
    for (let y = 0; y < h; y += 1) {
      for (let x = 0; x < w; x += 1) {
        const px = y * rowLen + 1 + x * 4;
        raw[px] = 40;
        raw[px + 1] = 150;
        raw[px + 2] = 230;
        raw[px + 3] = 255;
      }
    }
    return Buffer.concat([
      Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
      chunk("IHDR", ihdr),
      chunk("IDAT", zlib.deflateSync(raw)),
      chunk("IEND", Buffer.alloc(0)),
    ]);
  };

  await page.locator("#studioImgInput").setInputFiles({
    name: "banner.png",
    mimeType: "image/png",
    buffer: makePng(160, 80),
  });
  await expect(page.locator("#studioImgWorkspace")).toBeVisible();
  await page.locator("#studioRotRightBtn").click();
  await page.locator('.studio-crop-preset[data-crop-preset="1:1"]').click();
  await page.locator("#studioWidthInput").fill("64");
  await page.locator("#studioGrayToggle").check();
  await page.locator("#studioImgFormat").selectOption("jpeg");
  const dlImg = page.waitForEvent("download");
  await page.locator("#studioImgApplyBtn").click();
  const dImg = await dlImg;
  expect(dImg.suggestedFilename()).toBe("banner.jpeg");
  await expect(page.locator("#studioImgResultMeta")).toContainText("64×64 px");
  expect(imageUploads).toBe(0);

  await page.locator('.studio-subtab[data-studio-tab="pdf"]').click();
  await page.locator("#studioPdfInput").setInputFiles({
    name: "deck.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4\n%%EOF"),
  });
  const dlPdf = page.waitForEvent("download");
  await page.locator("#studioPdfCompressBtn").click();
  const dPdf = await dlPdf;
  expect(dPdf.suggestedFilename()).toBe("deck_compressed.pdf");
  await expect(page.locator("#studioPdfStatus")).toContainText("-55%");

  await page.locator('.nav-tab[data-nav="single"]').click();
  await page.locator("#moreTargetSelect").selectOption("ico");
  await expect(page.locator("#queueMeta")).toContainText("No files queued");
  await page.locator('.nav-tab[data-nav="matrix"]').click();
  await page.locator("#matrixSearchInput").fill("rasterized");
  await expect(page.locator("#matrixBody tr")).toHaveCount(1);
  expect(cspViolations).toEqual([]);
});

test("mobile 390x844 layout avoids horizontal overflow and scrolls smoothly", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockBaseEndpoints(page);
  await page.goto("/");
  await expect(page.locator("#healthText")).toHaveText("Ready");

  const checkNoOverflow = async (tabName) => {
    await page.locator(`.nav-tab[data-nav="${tabName}"]`).click();
    const metrics = await page.evaluate(() => ({
      scrollW: document.documentElement.scrollWidth,
      clientW: document.documentElement.clientWidth,
      bodyTouchAction: getComputedStyle(document.body).touchAction,
    }));
    expect(metrics.scrollW).toBeLessThanOrEqual(metrics.clientW + 1);
    expect(metrics.bodyTouchAction).not.toBe("none");
  };

  await checkNoOverflow("single");
  await checkNoOverflow("edit");
  await checkNoOverflow("matrix");
  await checkNoOverflow("limits");
});
