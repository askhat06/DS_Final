// Hash router: #/ search, #/login, #/register, #/admin/{stations,routes,trips}.
import { currentUser, isAdmin, logout } from "./auth.js";
import { h } from "./ui.js";
import { renderLogin, renderRegister } from "./views/auth.js";

const routes = {
  "/login": renderLogin,
  "/register": renderRegister,
};

function renderNav() {
  const user = currentUser();
  const path = location.hash.slice(1) || "/";
  const link = (href, text) =>
    h("a", { href: `#${href}`, "aria-current": path === href || (href !== "/" && path.startsWith(href)) ? "page" : null }, text);

  const items = [link("/", "Поиск рейсов")];
  if (isAdmin()) items.push(link("/admin", "Управление"));
  if (user) {
    items.push(h("span", { class: "who" }, user.email ?? "вы вошли"),
      h("button", { class: "linklike", onclick: () => { logout(); location.hash = "#/"; } }, "Выйти"));
  } else {
    items.push(link("/login", "Войти"));
  }
  document.getElementById("nav").replaceChildren(...items);
}

function render() {
  const path = location.hash.slice(1) || "/";
  const view = document.getElementById("view");
  view.replaceChildren();
  const match = routes[path] ?? routes[Object.keys(routes).find((r) => r !== "/" && path.startsWith(`${r}/`))];
  (match ?? routes["/"] ?? (() => {}))(view, path);
  renderNav();
  view.focus({ preventScroll: true });
}

window.addEventListener("hashchange", render);
window.addEventListener("session-changed", renderNav);
render();
