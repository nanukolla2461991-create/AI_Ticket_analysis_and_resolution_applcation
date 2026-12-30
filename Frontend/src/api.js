// ---- Backend address ------------------------------------------------------------------------
// Empty (the default) means the same address as the page: the Vite dev/preview server passes
// /api on to the backend. When the backend is deployed separately (for example on Render), set
// VITE_API_URL to its address, such as https://tickets-backend.onrender.com, before building.
const API_BASE = (import.meta.env.VITE_API_URL || "").trim().replace(/\/+$/, "");

// ---- Sign-in token (only used when the backend has APP_PASSWORD set) -----------------------
// Kept in sessionStorage: it lasts until the browser tab is closed.
const TOKEN_KEY = "ticket-app-token";

function getToken() {
  try {
    return window.sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

function setToken(token) {
  try {
    if (token) window.sessionStorage.setItem(TOKEN_KEY, token);
    else window.sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage blocked: the user will need to sign in again after a reload */
  }
}

// Thrown when the backend says "Please sign in" (no token, wrong token, or expired).
export class AuthRequiredError extends Error {}

async function send(url, options = {}) {
  const token = getToken();
  const headers = { ...(options.headers || {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) };
  let response;
  try {
    response = await fetch(API_BASE + url, { ...options, headers });
  } catch {
    throw new Error(
      API_BASE
        ? `Cannot reach the backend at ${API_BASE}. It may be starting up, or CORS_ORIGINS on the backend may not include this page's address.`
        : "Cannot reach the backend. Is it running on port 8000?",
    );
  }
  if (response.status === 401 && url !== "/api/login") {
    setToken(null);
    throw new AuthRequiredError("Please sign in.");
  }
  return response;
}

async function request(url, options) {
  const response = await send(url, options);
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(body?.detail || `The server returned an error (${response.status}).`);
  }
  return body;
}

export async function login(username, password) {
  const body = await request("/api/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  setToken(body.token || null);
}

export function logout() {
  setToken(null);
}

// Who is signed in: { role: "admin" | "user", sign_in_required }. Everyone is admin when no password is set.
export function getMe() {
  return request("/api/me");
}

// Connection tests for the top bar: both throw an error with the reason when there is no connection.
export async function testBackend() {
  const body = await request("/api/health");
  if (body?.status !== "ok") throw new Error("The address answered, but not as the backend. Check VITE_API_URL.");
}

export async function testDatabase() {
  const body = await request("/api/database/status");
  if (!body?.connected) throw new Error(body?.detail || "The database could not be reached.");
}

// Sends an Excel file to the backend and returns the parsed tickets.
export function readExcel(file, sheet) {
  const form = new FormData();
  form.append("file", file);
  if (sheet) form.append("sheet", sheet);
  return request("/api/excel/read", { method: "POST", body: form });
}

// { mode: "claude" | "gemini" | "demo", model, reason }
export function getAIStatus() {
  return request("/api/ai/status");
}

// Builds the Excel export on the server and returns it as a Blob.
// items: [{ ticket, result | null }]
export async function exportExcel(fileName, sheet, items) {
  const response = await send("/api/excel/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ file_name: fileName, sheet, items }),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail || `Export failed (${response.status}).`);
  }
  return response.blob();
}

// Downloads a file of a reusable component.
export function downloadComponentFile(fileId) {
  return download(`/api/components/files/${fileId}/download`);
}

// The component library: { files, components, approved, code, types, statuses, modules }; the last three hold
// { value, count } to filter by.
export function getComponentStats() {
  return request("/api/components/stats");
}

// filters: { type, status, module }, each may be empty.
// Returns { results: [files], total, mode: "AND" | "OR" | "MEANING", terms, note }.
export function searchComponents({ q, page, size, ...filters }) {
  const chosen = Object.entries(filters).filter(([, value]) => value);
  return request(`/api/components/search?${new URLSearchParams([["q", q], ["page", page], ["size", size], ...chosen])}`);
}

// One file with its component's details, the start of its text and the component's other files.
export function getComponentFile(fileId) {
  return request(`/api/components/files/${fileId}`);
}

// Synchronising the components from where they are kept (source) to the app's tables:
// { available, reason, running, progress: { done, total } | null, last, changes, source, schedule, next_run, history }.
// changes: { new, changed, missing: [{ id, file_name, component }], counts: { ..., unchanged }, bytes }.
// Except for missing, the lists can be shorter than the counts.
export function getComponentSync() {
  return request("/api/components/sync");
}

// Starts it. remove: ids of files that the source no longer has and that should be removed from the app too.
export function startComponentSync(remove) {
  return request("/api/components/sync", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ remove }),
  });
}

// schedule: as for saveSyncSchedule.
export function saveComponentSchedule(schedule) {
  return request("/api/components/sync/schedule", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(schedule),
  });
}

export function downloadComponentZip(componentId) {
  return download(`/api/components/${componentId}/zip`);
}

// The SOP library: every SOP, or those matching the search.
// Returns { sops: [{ id, name, file_name, folder, snippet }], total, synonyms, note }.
export function searchSops(query) {
  return request(query ? `/api/sops?q=${encodeURIComponent(query)}` : "/api/sops");
}

// SOPs with a picture like this one: { matches: [{ id, name, folder, thumbnail, similarity }], note }.
export function searchSopPictures(file) {
  const form = new FormData();
  form.append("file", file);
  return request("/api/sops/pictures/search", { method: "POST", body: form });
}

// One SOP with its text: { id, name, file_name, folder, text }.
export function getSop(sopId) {
  return request(`/api/sops/${sopId}`);
}

// Synchronising the SOP folders to Oracle:
// { available, reason, folders, folder_history, running, last, changes, schedule, next_run, history }.
// folders: [{ id (0 for SOP_DIR until the first change), path, active, found }], or null when they could not be read.
// folder_history: [{ path, action: "ADDED" | "ENABLED" | "DISABLED" | "REMOVED", changed_at }], newest first.
// changes: { new, changed, moved, missing: [{ id, file_name, folder_id (not in missing) }], unreadable: [names], unchanged: count }.
export function getSopSync() {
  return request("/api/sops/sync");
}

// Starts it. remove: ids of SOPs that are no longer in the folder and should be removed from Oracle too.
// folders: ids of the folders to save from; leave it out for all.
export function startSopSync(remove, folders) {
  return request("/api/sops/sync", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ remove, folders }),
  });
}

// schedule: { frequency: "off" | "hourly" | "daily" | "weekly", time: "HH:MM", weekday: 0 (Monday) to 6 }.
export function saveSyncSchedule(schedule) {
  return request("/api/sops/sync/schedule", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(schedule),
  });
}

// path: on the computer that runs the backend.
export function addSopFolder(path) {
  return request("/api/sops/folders", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
}

export function switchSopFolder(folderId, active) {
  return request(`/api/sops/folders/${folderId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ active }),
  });
}

// Takes it off the list; its SOPs stay in Oracle.
export function removeSopFolder(folderId) {
  return request(`/api/sops/folders/${folderId}`, { method: "DELETE" });
}

export function downloadSop(sopId) {
  return download(`/api/sops/${sopId}/download`);
}

async function download(url) {
  const response = await send(url);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail || `Download failed (${response.status}).`);
  }
  return response.blob();
}

// Returns { ticket_id, row, source, model, analysis: {...}, components: [...], components_note, sops: [...], sops_note }.
// conversation (optional): the follow-up chat, to update the solution from it.
export function analyzeTicket(ticket, conversation) {
  return request("/api/ai/analyze", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(conversation?.length ? { ticket, conversation } : { ticket }),
  });
}

// One answer in the follow-up chat about a ticket's solution. Returns { reply, source, model }.
// messages: [{ role: "user" | "assistant", content, images }], ending with the user's message.
export function chatAboutTicket(ticket, analysis, components, messages) {
  return request("/api/ai/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ticket, analysis, components, messages }),
  });
}
