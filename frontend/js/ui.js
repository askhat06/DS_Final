// Tiny DOM helpers: no framework, no build step.
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs ?? {})) {
    if (v === false || v == null) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

let toastTimer;
export function toast(message, kind = "ok") {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.dataset.kind = kind;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3500);
}

// Error block under a form; shows field errors from the API when there are any.
export function errorBox() {
  const box = h("div", { class: "form-error", role: "alert", hidden: true });
  box.show = (err) => {
    box.replaceChildren(err.message, ...(err.fields ?? []).map((f) => h("div", { class: "field-error" }, f)));
    box.hidden = false;
  };
  box.clear = () => { box.hidden = true; box.replaceChildren(); };
  return box;
}

export function field(label, input, hint) {
  return h("label", { class: "field" }, h("span", { class: "field-label" }, label), input,
    hint ? h("span", { class: "field-hint" }, hint) : null);
}

// Disables the submit button while the handler runs; errors go to the box.
export function onSubmit(form, box, handler) {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = form.querySelector("button[type=submit]");
    box.clear();
    btn.disabled = true;
    try {
      await handler(new FormData(form));
    } catch (err) {
      box.show(err);
    } finally {
      btn.disabled = false;
    }
  });
}

const money = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
export const tenge = (v) => `${money.format(Number(v))} ₸`;

const TZ = "Asia/Almaty";
export const fmtTime = (iso) => new Date(iso).toLocaleTimeString("ru-RU", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
export const fmtDate = (iso) => new Date(iso).toLocaleDateString("ru-RU", { timeZone: TZ, day: "numeric", month: "long" });
export const fmtDateTime = (iso) => `${fmtDate(iso)}, ${fmtTime(iso)}`;
export function todayAlmaty() {
  return new Date().toLocaleDateString("en-CA", { timeZone: TZ }); // YYYY-MM-DD
}
