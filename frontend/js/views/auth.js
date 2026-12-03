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

async function login(email, password) {
  const { access_token } = await api.post("/auth/login", { email, password });
  saveSession(access_token, email.toLowerCase());
}

export function renderLogin(view) {
  const { form, box } = credentialsForm("Войти");
  onSubmit(form, box, async (fd) => {
    await login(fd.get("email"), fd.get("password"));
    toast("Вы вошли.");
    location.hash = "#/";
  });
  view.append(
    h("h1", {}, "Вход"),
    form,
    h("p", { class: "aside" }, "Нет аккаунта? ", h("a", { href: "#/register" }, "Зарегистрируйтесь")));
}

export function renderRegister(view) {
  const { form, box } = credentialsForm("Создать аккаунт", "Не меньше 8 символов");
  onSubmit(form, box, async (fd) => {
    await api.post("/auth/register", { email: fd.get("email"), password: fd.get("password") });
    await login(fd.get("email"), fd.get("password"));
    toast("Аккаунт создан, вы вошли.");
    location.hash = "#/";
  });
  view.append(
    h("h1", {}, "Регистрация"),
    form,
    h("p", { class: "aside" }, "Уже есть аккаунт? ", h("a", { href: "#/login" }, "Войдите")));
}
