// Hash router: #/ search, #/login, #/register, #/trip/{id}, #/bookings, #/notifications, #/admin/{stations,routes,trips}.
// Anything after "?" in the hash is view state (e.g. search parameters).
import { currentUser, isAdmin, logout } from "./auth.js";
import { h } from "./ui.js";
import { renderAdmin } from "./views/admin.js";
import { renderLogin, renderRegister } from "./views/auth.js";
import { renderTrip } from "./views/booking.js";
import { renderBookings } from "./views/bookings.js";
import { renderNotifications, stopUnreadPolling, unreadBadge } from "./views/notifications.js";
import { renderSearch } from "./views/search.js";

const routes = {
  "/": renderSearch,
  "/login": renderLogin,
  "/register": renderRegister,
  "/admin": renderAdmin,
  "/trip": renderTrip,
  "/bookings": renderBookings,
  "/notifications": renderNotifications,
};

const currentPath = () => (location.hash.slice(1) || "/").split("?")[0];

function renderNav() {
  const user = currentUser();
  const path = currentPath();
  const active = (href) => path === href || (href !== "/" && path.startsWith(`${href}/`));
  const link = (href, text) => h("a", { href: `#${href}`, "aria-current": active(href) ? "page" : null }, text);

  const items = [link("/", "Поиск рейсов")];
  if (isAdmin()) items.push(link("/admin", "Управление"));
  else if (user) {
    const bell = link("/notifications", "Уведомления");
    bell.append(unreadBadge());
    items.push(link("/bookings", "Мои брони"), bell);
  }
  if (!user || isAdmin()) stopUnreadPolling();
  if (user) {
    items.push(h("span", { class: "who" }, user.email ?? "вы вошли"),
      h("button", { class: "linklike", onclick: () => { logout(); location.hash = "#/"; } }, "Выйти"));
  } else {
    items.push(link("/login", "Войти"));
  }
  document.getElementById("nav").replaceChildren(...items);
}

function render() {
  const full = location.hash.slice(1) || "/";
  const path = currentPath();
  const view = document.getElementById("view");
  view.replaceChildren();
  const prefix = Object.keys(routes).find((r) => r !== "/" && path.startsWith(`${r}/`));
  (routes[path] ?? routes[prefix] ?? routes["/"])(view, full);
  renderNav();
  view.focus({ preventScroll: true });
}

window.addEventListener("hashchange", render);
window.addEventListener("session-changed", renderNav);
window.addEventListener("notifications-changed", renderNav);
render();
