// Single source of truth for frontend runtime configuration.
// TODO: Confirm which Render backend URL is live before deploying
// (e.g., https://file-interconverter-api.onrender.com vs ...-api-v2.onrender.com).
window.APP_CONFIG = {
  API_BASE_URL: "https://file-interconverter-api.onrender.com",
  MAX_FILE_SIZE_MB: 15,
  MAX_BATCH_FILES: 5,
};
