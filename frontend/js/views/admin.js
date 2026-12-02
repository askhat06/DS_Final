// FR-2/FR-3 admin screens: #/admin/stations, #/admin/routes, #/admin/trips.
import { api } from "../api.js";
import { currentUser, isAdmin } from "../auth.js";
import { errorBox, field, h, onSubmit, tenge, toast } from "../ui.js";

const SECTIONS = [
  ["stations", "Станции"],
  ["routes", "Маршруты"],
];

function tabs(active) {
  return h("nav", { class: "tabs", "aria-label": "Разделы управления" },
    SECTIONS.map(([key, label]) =>
      h("a", { href: `#/admin/${key}`, "aria-current": key === active ? "page" : null }, label)));
}

function table(headers, rows, empty) {
  if (!rows.length) return h("p", { class: "empty" }, empty);
  return h("div", { class: "table-wrap" },
    h("table", {},
      h("thead", {}, h("tr", {}, headers.map((t) => h("th", { scope: "col" }, t)))),
      h("tbody", {}, rows)));
}

// ---- stations ---------------------------------------------------------------

async function stationsSection(body) {
  const stations = await api.get("/admin/stations");

  const rowFor = (s) => {
    const tr = h("tr", {},
      h("td", {}, s.name),
      h("td", {}, s.city),
      h("td", { class: "actions" },
        h("button", { class: "btn small", onclick: () => tr.replaceWith(editRow(s)) }, "Изменить"),
        h("button", { class: "btn small danger", onclick: () => remove(s) }, "Удалить")));
    return tr;
  };

  const editRow = (s) => {
    const name = h("input", { value: s.name, required: true, "aria-label": "Название" });
    const city = h("input", { value: s.city, required: true, "aria-label": "Город" });
    const tr = h("tr", { class: "editing" },
      h("td", {}, name), h("td", {}, city),
      h("td", { class: "actions" },
        h("button", { class: "btn small primary", onclick: async () => {
          try {
            const saved = await api.put(`/admin/stations/${s.id}`, { name: name.value.trim(), city: city.value.trim() });
            tr.replaceWith(rowFor(saved));
            toast("Станция сохранена.");
          } catch (err) { toast(err.message, "error"); }
        } }, "Сохранить"),
        h("button", { class: "btn small", onclick: () => tr.replaceWith(rowFor(s)) }, "Отмена")));
    return tr;
  };

  const remove = async (s) => {
    if (!confirm(`Удалить станцию «${s.name}»?`)) return;
    try {
      await api.del(`/admin/stations/${s.id}`);
      toast("Станция удалена.");
      render("stations");
    } catch (err) { toast(err.message, "error"); }
  };

  const box = errorBox();
  const form = h("form", { class: "panel inline-form" },
    field("Название", h("input", { name: "name", required: true, maxlength: 100, placeholder: "Например, Sairan" })),
    field("Город", h("input", { name: "city", required: true, maxlength: 100, placeholder: "Например, Almaty" })),
    h("button", { type: "submit", class: "btn primary" }, "Добавить станцию"),
    box);
  onSubmit(form, box, async (fd) => {
    await api.post("/admin/stations", { name: fd.get("name").trim(), city: fd.get("city").trim() });
    toast("Станция добавлена.");
    render("stations");
  });

  body.append(
    h("h2", {}, "Новая станция"), form,
    h("h2", {}, `Станции (${stations.length})`),
    table(["Название", "Город", ""], stations.map(rowFor), "Станций пока нет. Добавьте первую."));
}

// ---- routes -----------------------------------------------------------------

function stopRow(stations, first) {
  const select = h("select", { name: "station", required: true, "aria-label": "Станция" },
    h("option", { value: "" }, "Станция"),
    stations.map((s) => h("option", { value: s.id }, `${s.name} (${s.city})`)));
  const price = h("input", { name: "price", type: "number", min: 0, step: "0.01", required: true,
    value: first ? 0 : "", disabled: first, "aria-label": "Цена участка, ₸" });
  const minutes = h("input", { name: "minutes", type: "number", min: 0, step: 1, required: true,
    value: first ? 0 : "", disabled: first, "aria-label": "Минут от начала" });
  const row = h("li", { class: "stop-row" }, select, price, minutes,
    first ? h("span") : h("button", { type: "button", class: "btn small", "aria-label": "Убрать остановку",
      onclick: () => row.remove() }, "Убрать"));
  return row;
}

async function routesSection(body) {
  const [routes, stations] = await Promise.all([api.get("/admin/routes"), api.get("/admin/stations")]);
  const byId = Object.fromEntries(stations.map((s) => [s.id, s]));

  const stops = h("ol", { class: "stops" }, stopRow(stations, true), stopRow(stations, false));
  const box = errorBox();
  const form = h("form", { class: "panel route-form" },
    h("div", { class: "inline-form" },
      field("Код", h("input", { name: "code", required: true, maxlength: 20, placeholder: "ALA-AST" })),
      field("Название", h("input", { name: "name", required: true, maxlength: 200, placeholder: "Almaty – Astana" }))),
    h("div", { class: "stop-head", "aria-hidden": "true" },
      h("span", {}, "Остановка по порядку"), h("span", {}, "Цена участка до неё, ₸"), h("span", {}, "Минут от начала"), h("span")),
    stops,
    h("button", { type: "button", class: "btn small", onclick: () => stops.append(stopRow(stations, false)) },
      "Добавить остановку"),
    box,
    h("button", { type: "submit", class: "btn primary" }, "Создать маршрут"));
  onSubmit(form, box, async (fd) => {
    const payload = {
      code: fd.get("code").trim(),
      name: fd.get("name").trim(),
      stops: [...stops.children].map((li, i) => ({
        station_id: Number(li.querySelector("[name=station]").value),
        segment_price: i === 0 ? "0" : li.querySelector("[name=price]").value,
        minutes_from_start: i === 0 ? 0 : Number(li.querySelector("[name=minutes]").value),
      })),
    };
    await api.post("/admin/routes", payload);
    toast("Маршрут создан.");
    render("routes");
  });

  const remove = async (r) => {
    if (!confirm(`Удалить маршрут ${r.code}?`)) return;
    try {
      await api.del(`/admin/routes/${r.id}`);
      toast("Маршрут удалён.");
      render("routes");
    } catch (err) { toast(err.message, "error"); }
  };

  const rows = routes.map((r) => {
    const total = r.stops.reduce((sum, s) => sum + Number(s.segment_price), 0);
    const path = r.stops.map((s) => byId[s.station_id]?.city ?? `#${s.station_id}`).join(" – ");
    return h("tr", {},
      h("td", {}, h("strong", {}, r.code)),
      h("td", {}, r.name, h("div", { class: "muted" }, path)),
      h("td", { class: "num" }, tenge(total)),
      h("td", { class: "actions" }, h("button", { class: "btn small danger", onclick: () => remove(r) }, "Удалить")));
  });

  body.append(
    h("h2", {}, "Новый маршрут"),
    h("p", { class: "aside" },
      "Остановки идут в порядке движения. Цена указывается за участок, который заканчивается на этой остановке; билет стоит сумму участков между посадкой и высадкой."),
    form,
    h("h2", {}, `Маршруты (${routes.length})`),
    table(["Код", "Маршрут", "Вся поездка", ""], rows, "Маршрутов пока нет."));
}

// ---- entry ------------------------------------------------------------------

const RENDERERS = { stations: stationsSection, routes: routesSection };
let view;

async function render(section) {
  const body = h("div", { class: "admin-body" });
  view.replaceChildren(h("h1", {}, "Управление"), tabs(section), body);
  try {
    await RENDERERS[section](body);
  } catch (err) {
    body.append(h("p", { class: "form-error" }, err.message));
  }
}

export function renderAdmin(target, path) {
  view = target;
  if (!isAdmin()) {
    view.append(h("h1", {}, "Управление"),
      h("p", { class: "aside" }, currentUser()
        ? "Этот раздел доступен только администратору."
        : h("span", {}, "Войдите как администратор: ", h("a", { href: "#/login" }, "вход"), ".")));
    return;
  }
  const section = path.split("?")[0].split("/")[2];
  render(RENDERERS[section] ? section : "stations");
}
