// FR-9 "My bookings" (#/bookings): pay a held booking later (FR-7) or cancel one (FR-8).
// Bookings carry stop indexes only; GET /trips/{id} turns them into stations and times.
import { api, request } from "../api.js";
import { currentUser, isAdmin } from "../auth.js";
import { fmtDate, fmtDateTime, fmtTime, h, tenge, toast } from "../ui.js";
import { paymentForm } from "./payment.js";

const PAGE = 10;
const STATUS = {
  HELD: ["ждёт оплаты", "st-held"],
  CONFIRMED: ["оплачена", "st-confirmed"],
  CANCELLED: ["отменена", "st-cancelled"],
  EXPIRED: ["истекла", "st-expired"],
};
const FILTERS = [["", "Все"], ["HELD", "Ждут оплаты"], ["CONFIRMED", "Оплаченные"], ["CANCELLED", "Отменённые"], ["EXPIRED", "Истёкшие"]];

const trips = new Map(); // trip_id -> Promise<TripDetailOut>
const tripOf = (id) => {
  if (!trips.has(id)) trips.set(id, api.get(`/trips/${id}`).catch(() => null));
  return trips.get(id);
};

// FR-8 bands, shown before the user confirms; the server's answer is what counts.
function refundPercent(departureIso) {
  const hours = (new Date(departureIso) - Date.now()) / 3_600_000;
  if (hours <= 0) return null;
  if (hours > 24) return 100;
  return hours >= 2 ? 50 : 0;
}

function holdLive(b) {
  return b.status === "HELD" && b.hold_expires_at && new Date(b.hold_expires_at) > Date.now();
}

async function cancel(b, leg) {
  const pct = b.status === "CONFIRMED" ? refundPercent(leg.departs) : 0;
  const refund = b.status === "CONFIRMED"
    ? `Вернём ${pct}% (${tenge(Number(b.total_amount) * pct / 100)}): больше 24 ч до отправления 100%, от 2 до 24 ч 50%, меньше 2 ч 0%.`
    : "Бронь ещё не оплачена, деньги не списывались.";
  if (!confirm(`Отменить бронь №${b.id}?\n${refund}`)) return false;
  const key = crypto.randomUUID();
  const { data } = await request(`/bookings/${b.id}/cancel`, { method: "POST", headers: { "Idempotency-Key": key } });
  toast(Number(data.refund_amount) > 0
    ? `Бронь отменена. Возврат ${tenge(data.refund_amount)} (${data.refund_percent}%).`
    : "Бронь отменена.");
  return true;
}

function bookingCard(b, trip, reload) {
  const first = b.tickets[0];
  const stop = (idx) => trip?.stops.find((s) => s.stop_idx === idx);
  const from = stop(first.from_idx);
  const to = stop(first.to_idx);
  const leg = { departs: from?.at, arrives: to?.at };
  const [label, cls] = STATUS[b.status] ?? [b.status, ""];
  const live = holdLive(b);
  const tripCancelled = trip?.status === "CANCELLED";
  const departed = leg.departs && new Date(leg.departs) <= Date.now();

  const card = h("li", { class: `booking-card ${cls}` });
  const actions = h("div", { class: "booking-actions" });
  const errorLine = h("p", { class: "form-error", role: "alert", hidden: true });
  const fail = (err) => { errorLine.textContent = err.message; errorLine.hidden = false; };

  if (live) {
    actions.append(h("button", { class: "btn small primary", onclick: () => {
      actions.replaceWith(paymentForm(b, {
        onPaid: () => { toast("Оплата прошла."); reload(); },
        onExpired: () => { toast("Время брони истекло.", "error"); reload(); },
      }));
    } }, `Оплатить ${tenge(b.total_amount)}`));
  }
  if ((live || b.status === "CONFIRMED") && !tripCancelled && !departed) {
    actions.append(h("button", { class: "btn small danger", onclick: async (e) => {
      e.target.disabled = true;
      try { if (await cancel(b, leg)) reload(); } catch (err) { fail(err); }
      e.target.disabled = false;
    } }, "Отменить бронь"));
  }

  const note = tripCancelled && b.status !== "EXPIRED"
    ? "Рейс отменён перевозчиком. Оплаченные брони возвращаются полностью."
    : live ? `Оплатите до ${fmtTime(b.hold_expires_at)}, иначе места освободятся.`
      : b.status === "HELD" ? "Время на оплату вышло, места освобождаются." : null;

  card.append(...[
    h("div", { class: "booking-top" },
      h("div", {},
        h("h3", {}, from && to ? `${from.station} – ${to.station}` : `Рейс №${first.trip_id}`),
        h("p", { class: "aside" },
          from ? `${fmtDateTime(from.at)} → ${fmtTime(to.at)}${fmtDate(to.at) !== fmtDate(from.at) ? ` (${fmtDate(to.at)})` : ""}` : "",
          trip ? `. ${trip.route_code}` : "")),
      h("div", { class: "booking-sum" },
        h("span", { class: `status ${cls}` }, label),
        h("strong", {}, tenge(b.total_amount)))),
    h("ul", { class: "ticket-list" }, b.tickets.map((t) =>
      h("li", {}, h("span", { class: "ticket-seat" }, `Место ${t.seat_number}`),
        h("span", {}, t.passenger_name), h("span", { class: "num" }, tenge(t.price))))),
    note ? h("p", { class: "booking-note" }, note) : null,
    h("p", { class: "muted booking-id" }, `Бронь №${b.id}, создана ${fmtDateTime(b.created_at)}`),
    errorLine,
    actions.children.length ? actions : null,
  ].filter(Boolean));
  return card;
}

let filter = "";

export async function renderBookings(view) {
  view.append(h("h1", {}, "Мои брони"));
  if (!currentUser() || isAdmin()) {
    view.append(h("p", { class: "aside" }, isAdmin()
      ? "У администратора нет своих броней. Войдите под пассажирским аккаунтом."
      : h("span", {}, "Чтобы увидеть брони, ", h("a", { href: "#/login?next=%23%2Fbookings" }, "войдите"), ".")));
    return;
  }

  const list = h("ol", { class: "booking-list" });
  const more = h("button", { class: "btn", hidden: true }, "Показать ещё");
  const select = h("select", { "aria-label": "Показать брони", onchange: (e) => { filter = e.target.value; reload(); } },
    FILTERS.map(([v, l]) => h("option", { value: v, selected: v === filter }, l)));
  const head = h("div", { class: "list-head" }, h("p", { class: "aside" }), select);
  view.append(head, list, more);

  let page = 1;
  const load = async () => {
    more.disabled = true;
    try {
      const data = await api.get("/me/bookings", { page, page_size: PAGE, ...(filter ? { status: filter } : {}) });
      const details = await Promise.all(data.items.map((b) => tripOf(b.tickets[0]?.trip_id)));
      list.append(...data.items.map((b, i) => bookingCard(b, details[i], reload)));
      head.firstChild.textContent = data.total ? `Всего: ${data.total}` : "";
      if (!data.total) {
        list.replaceChildren(h("p", { class: "empty" }, filter
          ? "С таким статусом броней нет."
          : h("span", {}, "Броней пока нет. ", h("a", { href: "#/" }, "Найдите рейс"), " и выберите места.")));
      }
      more.hidden = page * PAGE >= data.total;
      page += 1;
    } catch (err) {
      list.replaceChildren(h("p", { class: "form-error" }, err.message));
    } finally {
      more.disabled = false;
    }
  };
  const reload = () => { trips.clear(); page = 1; list.replaceChildren(); return load(); };
  more.addEventListener("click", load);
  await load();
}
