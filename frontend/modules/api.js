const MAX_RETRY_AFTER_MS = 15000;

export function parseErrorMessage(rawText, status) {
  let message = `Request failed (${status})`;
  try {
    const parsed = JSON.parse(rawText);
    if (parsed && parsed.error) {
      message = typeof parsed.error === "string" ? parsed.error : parsed.error.message || message;
    }
  } catch {
    // Non-JSON response body
  }
  return message;
}

export function parseErrorCode(rawText) {
  try {
    const parsed = JSON.parse(rawText);
    if (parsed && parsed.error && typeof parsed.error === "object" && parsed.error.code) {
      return String(parsed.error.code);
    }
  } catch {
    // Non-JSON response body
  }
  return "";
}

export function parseRetryAfterMs(headerValue, fallbackMs = 2000) {
  if (!headerValue) return Math.min(MAX_RETRY_AFTER_MS, fallbackMs);
  const seconds = Number(String(headerValue).trim());
  if (Number.isFinite(seconds) && seconds >= 0) {
    return Math.min(MAX_RETRY_AFTER_MS, Math.max(250, Math.round(seconds * 1000)));
  }
  const dateMs = Date.parse(headerValue);
  if (Number.isFinite(dateMs)) {
    return Math.min(MAX_RETRY_AFTER_MS, Math.max(250, dateMs - Date.now()));
  }
  return Math.min(MAX_RETRY_AFTER_MS, fallbackMs);
}

export function waitMs(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal && signal.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = setTimeout(() => {
      if (signal) signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    }
    if (signal) signal.addEventListener("abort", onAbort, { once: true });
  });
}

export async function warmUpHealth(
  healthUrl,
  { maxAttempts = 3, timeoutMs = 15000, baseDelayMs = 1500, onAttempt } = {}
) {
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    if (onAttempt) onAttempt(attempt, maxAttempts);
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(healthUrl, {
        method: "GET",
        cache: "no-store",
        signal: controller.signal,
      });
      if (response.ok) {
        const payload = await response.json();
        if (payload && payload.status === "ok") {
          return true;
        }
      }
    } catch {
      // Transient failure or cold-start timeout; retry below if attempts remain.
    } finally {
      clearTimeout(timeoutId);
    }

    if (attempt < maxAttempts) {
      const backoff = Math.min(8000, baseDelayMs * 2 ** (attempt - 1));
      await waitMs(backoff);
    }
  }
  return false;
}

export async function fetchJsonWithRetry(
  url,
  { maxAttempts = 3, timeoutMs = 12000, baseDelayMs = 1000 } = {}
) {
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const resp = await fetch(url, { cache: "no-store", signal: controller.signal });
      if (resp.ok) {
        return await resp.json();
      }
      if (resp.status >= 400 && resp.status < 500 && resp.status !== 429) {
        return null;
      }
    } catch {
      // Retry transient network errors below.
    } finally {
      clearTimeout(timeoutId);
    }

    if (attempt < maxAttempts) {
      await waitMs(baseDelayMs * 2 ** (attempt - 1));
    }
  }
  return null;
}

function sendXhrOnce(url, formData, { onProgress, onCreateXhr }) {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    if (onCreateXhr) onCreateXhr(xhr);
    xhr.open("POST", url, true);
    xhr.responseType = "blob";

    xhr.upload.addEventListener("progress", (evt) => {
      if (!evt.lengthComputable || !onProgress) return;
      onProgress(Math.min(99, Math.round((evt.loaded / evt.total) * 100)));
    });

    xhr.addEventListener("load", () => {
      resolve({ kind: "load", xhr });
    });
    xhr.addEventListener("error", () => {
      resolve({ kind: "error", xhr });
    });
    xhr.addEventListener("abort", () => {
      resolve({ kind: "abort", xhr });
    });

    xhr.send(formData);
  });
}

export function uploadWithRetry(url, formData, { maxBusyRetries = 2, onProgress, onRetry } = {}) {
  let cancelled = false;
  let currentXhr = null;
  let waitController = null;

  function cancel() {
    cancelled = true;
    if (waitController) {
      waitController.abort();
      waitController = null;
    }
    if (currentXhr) {
      currentXhr.abort();
      currentXhr = null;
    }
  }

  const promise = (async () => {
    for (let attempt = 0; attempt <= maxBusyRetries; attempt += 1) {
      if (cancelled) return { cancelled: true };

      const result = await sendXhrOnce(url, formData, {
        onProgress,
        onCreateXhr: (xhr) => {
          currentXhr = xhr;
        },
      });
      currentXhr = null;

      if (cancelled || result.kind === "abort") {
        return { cancelled: true };
      }
      if (result.kind === "error") {
        return { ok: false, networkError: true };
      }

      const { xhr } = result;
      const headers = {
        contentDisposition: xhr.getResponseHeader("Content-Disposition") || "",
        requestId: xhr.getResponseHeader("X-Request-ID") || "",
        retryAfter: xhr.getResponseHeader("Retry-After") || "",
        rateLimitLimit: xhr.getResponseHeader("X-RateLimit-Limit") || "",
        rateLimitRemaining: xhr.getResponseHeader("X-RateLimit-Remaining") || "",
        conversionWarnings: xhr.getResponseHeader("X-Conversion-Warnings") || "",
        conversionFallback: xhr.getResponseHeader("X-Conversion-Fallback") || "",
        conversionEditable: xhr.getResponseHeader("X-Conversion-Editable") || "",
      };

      if (xhr.status === 503 && attempt < maxBusyRetries) {
        const delayMs = parseRetryAfterMs(headers.retryAfter, 2000 * (attempt + 1));
        if (onRetry) {
          onRetry(attempt + 1, maxBusyRetries, Math.ceil(delayMs / 1000));
        }
        waitController = new AbortController();
        try {
          await waitMs(delayMs, waitController.signal);
        } catch {
          return { cancelled: true };
        } finally {
          waitController = null;
        }
        continue;
      }

      if (xhr.status < 200 || xhr.status >= 300) {
        const rawText = await xhr.response.text();
        return {
          ok: false,
          status: xhr.status,
          errorCode: parseErrorCode(rawText),
          errorMessage: parseErrorMessage(rawText, xhr.status),
          headers,
        };
      }

      return {
        ok: true,
        status: xhr.status,
        blob: xhr.response,
        headers,
      };
    }

    return { ok: false, networkError: true };
  })();

  return { cancel, promise };
}
