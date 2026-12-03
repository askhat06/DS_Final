// FR-5/FR-6 screen: seat map for one segment of a trip, then a 10-minute hold.
// #/trip/{tripId}?from={stationId}&to={stationId}
import { request } from "../api.js";
import { currentUser, isAdmin } from "../auth.js";
import { errorBox, fmtDate, fmtTime, h, tenge, toast } from "../ui.js";
import { paymentForm } from "./payment.js";

const MAX_SEATS = 6; // backend: max_seats_per_booking

// The search screen stashes the result row so this screen can show times and stations.
export const tripKey = (id, from, to) => `jol.trip.${id}.${from}.${to}`;

function tripHeader(trip, fallbackId) {
  if (!trip) return h("h1", {}, `Рейс №${fallbackId}`);
  const nextDay = fmtDate(trip.arrival_at) !== fmtDate(trip.departure_at);
  return h("header", { class: "trip-head" },
    h("h1", {}, `${trip.from_station} – ${trip.to_station}`),
    h("p", { class: "aside" },
      `${fmtDate(trip.departure_at)}, ${fmtTime(trip.departure_at)} → ${fmtTime(trip.arrival_at)}`,
      nextDay ? ` (${fmtDate(trip.arrival_at)})` : "",
      `. ${trip.route_code}, ${trip.route_name}.`));
}

// Coach layout: two seats, aisle, two seats; a 5-seat back row when the count leaves one over.
function seatRows(seats) {
  const sorted = [...seats].sort((a, b) => a.seat_number - b.seat_number);
  const backRow = sorted.length % 4 === 1 && sorted.length >= 5 ? sorted.splice(-5) : null;
  const rows = [];
  for (let i = 0; i < sorted.length; i += 4) rows.push(sorted.slice(i, i + 4));
  if (backRow) rows.push(backRow);
  return rows;
}

function countdown(el, expiresAt, onExpire) {
  let shown = false; // the panel is attached after the first tick
  const tick = () => {
    if (el.isConnected) shown = true;
    else if (shown) return clearInterval(timer);
    const left = Math.max(0, Math.round((new Date(expiresAt) - Date.now()) / 1000));
    el.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
    if (left === 0) { clearInterval(timer); onExpire(); }
  };
  const timer = setInterval(tick, 1000);
  tick();
}

function ticketList(booking) {
  return h("ul", { class: "ticket-list" }, booking.tickets.map((t) =>
    h("li", {}, h("span", { class: "ticket-seat" }, `Место ${t.seat_number}`),
      h("span", {}, t.passenger_name), h("span", { class: "num" }, tenge(t.price)))));
}

function paidPanel(panel, booking, payment) {
  panel.classList.add("paid");
  panel.replaceChildren(
    h("h2", {}, "Оплачено, билеты ваши"),
    h("p", {}, payment
      ? `Списано ${tenge(payment.amount)}. Бронь №${booking.id} подтверждена.`
      : `Бронь №${booking.id} уже была оплачена.`),
    ticketList(booking),
    h("p", { class: "aside" }, "Покажите имя пассажира и номер места водителю при посадке. Все поездки и отмена: ",
      h("a", { href: "#/bookings" }, "Мои брони"), "."));
}

function heldPanel(booking, retry) {
  const clock = h("strong", { class: "hold-clock" });
  const panel = h("section", { class: "panel held", "aria-live": "polite" });
  const expired = () => {
    panel.replaceChildren(
      h("h2", {}, "Время брони истекло"),
      h("p", {}, "Места снова свободны для всех. Выберите их заново, если они ещё не заняты."),
      h("button", { class: "btn primary", onclick: retry }, "Выбрать места заново"));
  };
  panel.append(
    h("h2", {}, "Места забронированы"),
    h("p", {}, "Бронь держится ещё ", clock, ` (до ${fmtTime(booking.hold_expires_at)}). Если не оплатить за это время, места освободятся.`),
    ticketList(booking),
    h("p", { class: "held-total" }, "Итого: ", h("strong", {}, tenge(booking.total_amount))),
    h("p", { class: "aside" }, `Номер брони: ${booking.id}. Оплатить её можно и позже, в разделе «Мои брони», пока идёт таймер.`),
    paymentForm(booking, {
      onPaid: (payment) => { paidPanel(panel, booking, payment); toast("Оплата прошла."); },
      onExpired: expired,
    }));
  countdown(clock, booking.hold_expires_at, expired);
  return panel;
}

function loginHint() {
  if (isAdmin()) {
    return h("p", { class: "aside" }, "Бронировать могут только пассажиры. Войдите под пассажирским аккаунтом.");
  }
  if (currentUser()) return null;
  const next = encodeURIComponent(location.hash);
  return h("p", { class: "aside" }, "Чтобы забронировать, ",
    h("a", { href: `#/login?next=${next}` }, "войдите"), " или ",
    h("a", { href: `#/register?next=${next}` }, "зарегистрируйтесь"), ".");
}

export async function renderTrip(view, path) {
  const tripId = Number(path.split("?")[0].split("/")[2]);
  const q = new URLSearchParams(path.split("?")[1] ?? "");
  const from = Number(q.get("from"));
  const to = Number(q.get("to"));
  const stash = sessionStorage.getItem(tripKey(tripId, from, to));
  const trip = stash ? JSON.parse(stash) : null;

  const body = h("div", { class: "booking" });
  view.append(
    h("p", {}, h("a", { href: "#/", onclick: (e) => {
      if (history.length > 1) { e.preventDefault(); history.back(); }
    } }, "‹ К результатам поиска")),
    tripHeader(trip, tripId), body);

  const load = async () => {
    body.replaceChildren(h("p", { class: "aside" }, "Загружаем схему мест…"));
    try {
      const { data } = await request(`/trips/${tripId}/seats`, { params: { from, to } });
      seatScreen(body, data, load);
    } catch (err) {
      body.replaceChildren(h("p", { class: "form-error" }, err.message));
    }
  };
  await load();
}

function seatScreen(body, map, reload) {
  const chosen = new Map(); // seat_id -> { seat_number, input }
  let idemKey = null; // reused if the same hold is retried after a lost answer

  const passengers = h("ol", { class: "passengers" });
  const total = h("strong");
  const submit = h("button", { type: "submit", class: "btn primary", disabled: true }, "Забронировать");
  const box = errorBox();
  const hint = h("p", { class: "aside" }, "Выберите места на схеме, по одному на пассажира.");

  const refresh = () => {
    idemKey = null;
    passengers.replaceChildren(...[...chosen.values()]
      .sort((a, b) => a.seat_number - b.seat_number)
      .map((c) => h("li", {}, h("label", { class: "field" },
        h("span", { class: "field-label" }, `Пассажир на месте ${c.seat_number}`), c.input))));
    total.textContent = tenge(Number(map.price) * chosen.size);
    submit.disabled = chosen.size === 0;
    hint.hidden = chosen.size > 0;
    passengers.hidden = chosen.size === 0;
    submit.textContent = chosen.size ? `Забронировать (${chosen.size})` : "Забронировать";
  };

  const seatButton = (s) => {
    const btn = h("button", {
      type: "button", class: "seat", disabled: !s.available, "aria-pressed": "false",
      "aria-label": s.available ? `Место ${s.seat_number}, свободно` : `Место ${s.seat_number}, занято`,
    }, s.seat_number);
    btn.addEventListener("click", () => {
      if (chosen.has(s.seat_id)) {
        chosen.delete(s.seat_id);
        btn.setAttribute("aria-pressed", "false");
      } else {
        if (chosen.size >= MAX_SEATS) { box.show(new Error(`За один раз можно забронировать до ${MAX_SEATS} мест.`)); return; }
        chosen.set(s.seat_id, {
          seat_number: s.seat_number,
          input: h("input", { required: true, maxlength: 100, autocomplete: "name", placeholder: "Имя и фамилия" }),
        });
        btn.setAttribute("aria-pressed", "true");
      }
      box.clear();
      refresh();
    });
    return btn;
  };

  const coach = h("div", { class: "coach", role: "group", "aria-label": "Схема мест" },
    h("div", { class: "coach-front", "aria-hidden": "true" }, "Водитель"),
    seatRows(map.seats).map((row) => h("div", { class: row.length === 5 ? "coach-row back" : "coach-row" },
      row.map(seatButton))));

  const form = h("form", { class: "booking-form panel" },
    h("h2", {}, "Пассажиры"),
    passengers,
    hint,
    h("p", { class: "held-total" }, `Цена за место: ${tenge(map.price)}. Итого: `, total),
    box, submit, loginHint());

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    box.clear();
    if (!currentUser() || isAdmin()) { box.show(new Error("Войдите под пассажирским аккаунтом.")); return; }
    submit.disabled = true;
    idemKey ??= crypto.randomUUID();
    try {
      const { data } = await request("/bookings", {
        method: "POST",
        headers: { "Idempotency-Key": idemKey },
        body: {
          trip_id: map.trip_id,
          from_station_id: map.from_station_id,
          to_station_id: map.to_station_id,
          seats: [...chosen].map(([seat_id, c]) => ({ seat_id, passenger_name: c.input.value.trim() })),
        },
      });
      body.replaceChildren(heldPanel(data, reload));
    } catch (err) {
      submit.disabled = false;
      if (err.status === 409 && err.code === "seat_unavailable") {
        await reload();
        body.prepend(h("p", { class: "form-error", role: "alert" }, err.message));
      } else {
        box.show(err);
      }
    }
  });

  body.replaceChildren(
    h("div", { class: "booking-grid" },
      h("section", {},
        h("h2", {}, `Свободно ${map.free_count} из ${map.seats.length}`),
        h("ul", { class: "seat-legend", "aria-hidden": "true" },
          h("li", {}, h("span", { class: "seat sample" }), "свободно"),
          h("li", {}, h("span", { class: "seat sample picked" }), "выбрано"),
          h("li", {}, h("span", { class: "seat sample taken" }), "занято")),
        coach),
      form));
  refresh();
}
