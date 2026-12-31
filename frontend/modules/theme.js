const THEME_STORAGE_KEY = "fi-theme";

export function applyTheme(theme, lightBtn, darkBtn) {
  const normalized = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = normalized;
  lightBtn.classList.toggle("active", normalized === "light");
  lightBtn.setAttribute("aria-pressed", String(normalized === "light"));
  darkBtn.classList.toggle("active", normalized === "dark");
  darkBtn.setAttribute("aria-pressed", String(normalized === "dark"));
  try {
    localStorage.setItem(THEME_STORAGE_KEY, normalized);
  } catch {
    // Storage may be unavailable in strict private browsing modes.
  }
}

export function initTheme(lightBtn, darkBtn) {
  let saved;
  try {
    saved = localStorage.getItem(THEME_STORAGE_KEY);
  } catch {
    saved = null;
  }
  if (saved === "light" || saved === "dark") {
    applyTheme(saved, lightBtn, darkBtn);
  } else {
    const prefersLight =
      window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
    applyTheme(prefersLight ? "light" : "dark", lightBtn, darkBtn);
  }
  lightBtn.addEventListener("click", () => applyTheme("light", lightBtn, darkBtn));
  darkBtn.addEventListener("click", () => applyTheme("dark", lightBtn, darkBtn));
}
