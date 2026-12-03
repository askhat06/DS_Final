// FR-4 search: city -> city on a local (Almaty) day. State lives in the URL hash
// (#/?from=Almaty&to=Astana&date=2026-12-05) so results can be shared and reloaded.
import { api, request } from "../api.js";
import { errorBox, fmtDate, fmtTime, h, tenge, todayAlmaty } from "../ui.js";
import { tripKey } from "./booking.js";

let cities = null;

function shiftDay(iso, days) {
  const d = new Date(`${iso}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

function duration(fromIso, toIso) {
  const min = Math.round((new Date(toIso) - new Date(fromIso)) / 60000);
  const hrs = Math.floor(min / 60);
  if (!hrs) return `${min} мин`;
  return min % 60 ? `${hrs} ч ${min % 60} мин` : `${hrs} ч`;
}

function pickSeats(t) {
  sessionStorage.setItem(tripKey(t.trip_id, t.from_station_id, t.to_station_id), JSON.stringify(t));
}

function tripRow(t) {
  const seatsHref = `#/trip/${t.trip_id}?from=${t.from_station_id}&to=${t.to_station_id}`;
  const seats = t.available_seats > 0 ? `свободно мест: ${t.available_seats}` : "мест нет";
  const travel = duration(t.departure_at, t.arrival_at);
  return h("li", { class: "trip" },
    h("div", { class: "trip-end" },
      h("span", { class: "trip-time" }, fmtTime(t.departure_at)),
      h("span", { class: "trip-station" }, t.from_station)),
    h("div", { class: "trip-line", "aria-label": `в пути ${travel}` },
      h("span", { class: "trip-duration" }, travel),
      h("span", { class: "trip-track" })),
    h("div", { class: "trip-end trip-end-arrive" },
      h("span", { class: "trip-time" }, fmtTime(t.arrival_at)),
      h("span", { class: "trip-station" }, t.to_station,
        fmtDate(t.arrival_at) !== fmtDate(t.departure_at) ? `, ${fmtDate(t.arrival_at)}` : "")),
    h("div", { class: "trip-buy" },
      h("span", { class: "trip-price" }, tenge(t.price)),
      h("span", { class: t.available_seats > 0 ? "trip-seats" : "trip-seats none" }, seats),
      h("span", { class: "trip-route" }, `${t.route_code}, ${t.route_name}`),
      t.available_seats > 0
        ? h("a", { class: "btn small primary trip-pick", href: seatsHref, onclick: () => pickSeats(t) }, "Выбрать места")
        : null));
}

function searchForm(q) {
  const list = h("datalist", { id: "cities" }, (cities ?? []).map((c) => h("option", { value: c })));
  const from = h("input", { name: "from", list: "cities", required: true, value: q.from ?? "",
    autocomplete: "off", placeholder: "Город" });
  const to = h("input", { name: "to", list: "cities", required: true, value: q.to ?? "",
    autocomplete: "off", placeholder: "Город" });
  const date = h("input", { name: "date", type: "date", required: true, min: todayAlmaty(),
    value: q.date ?? todayAlmaty() });
  const swap = h("button", {
    type: "button", class: "swap", title: "Поменять местами", "aria-label": "Поменять города местами",
    onclick: () => { [from.value, to.value] = [to.value, from.value]; },
  }, "⇄");

  const form = h("form", { class: "search" },
    h("label", { class: "search-field" }, h("span", {}, "Откуда"), from),
    swap,
    h("label", { class: "search-field" }, h("span", {}, "Куда"), to),
    h("label", { class: "search-field search-date" }, h("span", {}, "Когда"), date),
    h("button", { type: "submit", class: "btn primary search-go" }, "Найти рейсы"),
    list);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const p = new URLSearchParams({ from: from.value.trim(), to: to.value.trim(), date: date.value });
    location.hash = `#/?${p}`;
  });
  return form;
}

async function showResults(box, q) {
  const errors = errorBox();
  const list = h("ol", { class: "trips" });
  const more = h("button", { class: "btn", hidden: true }, "Показать ещё");
  const note = h("p", { class: "cache-note" });
  const go = (d) => { location.hash = `#/?${new URLSearchParams({ ...q, date: d })}`; };

  const dayNav = h("div", { class: "day-nav" },
    h("button", { class: "btn small", disabled: q.date <= todayAlmaty(),
      onclick: () => go(shiftDay(q.date, -1)) }, "‹ Предыдущий день"),
    h("h2", {}, `${q.from} – ${q.to}, ${fmtDate(`${q.date}T12:00:00+05:00`)}`),
    h("button", { class: "btn small", onclick: () => go(shiftDay(q.date, 1)) }, "Следующий день ›"));
  box.replaceChildren(dayNav, errors, list, more, note);

  let page = 1;
  const load = async () => {
    more.disabled = true;
    try {
      const { data, headers } = await request("/trips", { params: { ...q, page } });
      list.append(...data.items.map(tripRow));
      if (data.total === 0) {
        list.replaceWith(h("p", { class: "empty" },
          "На этот день рейсов нет. Посмотрите соседние дни или проверьте названия городов."));
      }
      more.hidden = page * data.page_size >= data.total;
      note.textContent = headers.get("X-Cache") === "HIT"
        ? "Результат из кэша: число свободных мест может отставать на несколько секунд."
        : "";
      page += 1;
    } catch (err) {
      errors.show(err);
    } finally {
      more.disabled = false;
    }
  };
  more.addEventListener("click", load);
  await load();
}

export async function renderSearch(view, path) {
  const q = Object.fromEntries(new URLSearchParams(path.split("?")[1] ?? ""));
  if (cities === null) cities = await api.get("/cities").catch(() => []);
  const results = h("section", { class: "results", "aria-live": "polite" });
  view.append(h("h1", {}, "Куда поедем?"), searchForm(q), results);
  if (q.from && q.to && q.date) await showResults(results, q);
  else if (cities.length) {
    results.append(h("p", { class: "aside" }, `Города в расписании: ${cities.join(", ")}.`));
  }
}
