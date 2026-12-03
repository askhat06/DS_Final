// JWT kept in localStorage; the role comes from the token payload (sub, role, exp).
const KEY = "jol.session";

function decode(token) {
  try {
    const part = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(part));
  } catch {
    return null;
  }
}

export function currentUser() {
  const saved = JSON.parse(localStorage.getItem(KEY) ?? "null");
  if (!saved) return null;
  const claims = decode(saved.token);
  if (!claims || claims.exp * 1000 < Date.now()) {
    localStorage.removeItem(KEY);
    return null;
  }
  return { id: Number(claims.sub), role: claims.role, email: saved.email };
}

export const getToken = () => (currentUser() ? JSON.parse(localStorage.getItem(KEY)).token : null);
export const isAdmin = () => currentUser()?.role === "ADMIN";

export function saveSession(token, email) {
  localStorage.setItem(KEY, JSON.stringify({ token, email }));
  window.dispatchEvent(new Event("session-changed"));
}

export function logout() {
  localStorage.removeItem(KEY);
  window.dispatchEvent(new Event("session-changed"));
}
