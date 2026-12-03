import { api } from "../api.js";
import { saveSession } from "../auth.js";
import { errorBox, field, h, onSubmit, toast } from "../ui.js";

function credentialsForm(submitLabel, passwordHint) {
  const box = errorBox();
  const form = h("form", { class: "panel narrow" },
    field("Эл. почта", h("input", { name: "email", type: "email", required: true, autocomplete: "email" })),
    field("Пароль", h("input", { name: "password", type: "password", required: true, minlength: passwordHint ? 8 : null,
      autocomplete: passwordHint ? "new-password" : "current-password" }), passwordHint),
    box,
    h("button", { type: "submit", class: "btn primary" }, submitLabel));
  return { form, box };
}

// After sign-in go back to where the user came from (#/login?next=#/trip/...), same app only.
function nextHash(path) {
  const next = new URLSearchParams(path?.split("?")[1] ?? "").get("next");
  return next && next.startsWith("#/") ? next : "#/";
}

async function login(email, password) {
  const { access_token } = await api.post("/auth/login", { email, password });
  saveSession(access_token, email.toLowerCase());
}

export function renderLogin(view, path) {
  const { form, box } = credentialsForm("Войти");
  onSubmit(form, box, async (fd) => {
    await login(fd.get("email"), fd.get("password"));
    toast("Вы вошли.");
    location.hash = nextHash(path);
  });
  view.append(
    h("h1", {}, "Вход"),
    form,
    h("p", { class: "aside" }, "Нет аккаунта? ", h("a", { href: `#/register${path?.includes("?") ? `?${path.split("?")[1]}` : ""}` }, "Зарегистрируйтесь")));
}

export function renderRegister(view, path) {
  const { form, box } = credentialsForm("Создать аккаунт", "Не меньше 8 символов");
  onSubmit(form, box, async (fd) => {
    await api.post("/auth/register", { email: fd.get("email"), password: fd.get("password") });
    await login(fd.get("email"), fd.get("password"));
    toast("Аккаунт создан, вы вошли.");
    location.hash = nextHash(path);
  });
  view.append(
    h("h1", {}, "Регистрация"),
    form,
    h("p", { class: "aside" }, "Уже есть аккаунт? ", h("a", { href: `#/login${path?.includes("?") ? `?${path.split("?")[1]}` : ""}` }, "Войдите")));
}
