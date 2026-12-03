// FR-10 "Notifications" (#/notifications). They arrive through the outbox a few seconds after
// the event, so the unread badge in the top bar polls the count.
import { api } from "../api.js";
import { currentUser, isAdmin } from "../auth.js";
import { fmtDateTime, h, tenge } from "../ui.js";

const PAGE = 20;
const POLL_MS = 30_000;

// The worker writes the texts in English (app/notifications/messages.py). The UI is Russian,
// so known templates are retold here; anything unknown is shown as it came.
const DECLINE = { card_declined: "банк отклонил карту", insufficient_funds: "на карте не хватило денег" };
const refundText = (body) => {
  const m = body.match(/refund of ([\d.]+) KZT \((\d+)%\)/);
  return m ? `Вернём ${tenge(m[1])} (${m[2]}%).` : "Деньги не возвращаются.";
};
const amountIn = (body) => tenge(body.match(/of ([\d.]+) KZT/)?.[1] ?? 0);
const TEMPLATES = [
  [/^Booking #(\d+) confirmed$/, (b, body) =>
    [`Бронь №${b} оплачена`, `Получили ${amountIn(body)}. Билеты по брони №${b} подтверждены.`]],
  [/^Trip cancelled: booking #(\d+)$/, (b, body) =>
    [`Рейс отменён, бронь №${b}`, `Перевозчик отменил рейс №${body.match(/trip #(\d+)/)?.[1] ?? "?"}. Бронь №${b} отменена. ${refundText(body)}`]],
  [/^Booking #(\d+) cancelled$/, (b, body) =>
    [`Бронь №${b} отменена`, refundText(body)]],
  [/^Hold expired: booking #(\d+)$/, (b) =>
    [`Бронь №${b} истекла`, "Бронь не оплатили вовремя, места освобождены."]],
  [/^Payment declined: booking #(\d+)$/, (b, body) => {
    const reason = body.match(/declined \((\w+)\)/)?.[1];
    return [`Платёж по брони №${b} отклонён`,
      `Платёж на ${amountIn(body)} не прошёл${DECLINE[reason] ? `: ${DECLINE[reason]}` : ""}. Места держатся, пока идёт таймер брони.`];
  }],
  [/^Payment refunded: booking #(\d+)$/, (b, body) =>
    [`Платёж по брони №${b} возвращён`, `Бронь истекла или была отменена, пока шла оплата. Вернули ${amountIn(body)}.`]],
];

function retell(n) {
  for (const [re, make] of TEMPLATES) {
    const m = n.subject.match(re);
    if (m) return make(m[1], n.body);
  }
  return [n.subject, n.body];
}

// ---- unread badge in the top bar ------------------------------------------
let pollTimer;
export const stopUnreadPolling = () => clearInterval(pollTimer);

// The nav rebuilds on every route change, so each new badge replaces the previous poller.
export function unreadBadge() {
  const badge = h("span", { class: "badge", hidden: true });
  const refresh = async () => {
    try {
      const { unread } = await api.get("/me/notifications", { unread_only: true, page_size: 1 });
      badge.textContent = unread > 99 ? "99+" : String(unread);
      badge.title = `Непрочитанных: ${unread}`;
      badge.hidden = unread === 0;
    } catch { /* the badge is a hint; the screen shows real errors */ }
  };
  stopUnreadPolling();
  pollTimer = setInterval(() => { if (!document.hidden) refresh(); }, POLL_MS);
  refresh();
  return badge;
}
const changed = () => window.dispatchEvent(new Event("notifications-changed"));

// ---- the screen -------------------------------------------------------------
let unreadOnly = false;

function item(n, onRead) {
  const [subject, body] = retell(n);
  const li = h("li", { class: n.read_at ? "note" : "note unread" });
  const mark = n.read_at ? null : h("button", { class: "btn small", onclick: async () => {
    mark.disabled = true;
    try { onRead(li, await api.post(`/me/notifications/${n.id}/read`)); } catch { mark.disabled = false; }
  } }, "Прочитано");
  li.append(...[
    h("div", { class: "note-head" },
      h("h3", {}, subject),
      h("time", { class: "muted", datetime: n.created_at }, fmtDateTime(n.created_at))),
    h("p", {}, body),
    h("p", { class: "note-foot" }, h("a", { href: "#/bookings" }, "Мои брони"), mark),
  ].filter(Boolean));
  return li;
}

export async function renderNotifications(view) {
  view.append(h("h1", {}, "Уведомления"));
  if (!currentUser() || isAdmin()) {
    view.append(h("p", { class: "aside" }, isAdmin()
      ? "Уведомления приходят пассажирам по их броням. У администратора их нет."
      : h("span", {}, "Чтобы увидеть уведомления, ", h("a", { href: "#/login?next=%23%2Fnotifications" }, "войдите"), ".")));
    return;
  }

  const list = h("ol", { class: "note-list" });
  const more = h("button", { class: "btn", hidden: true }, "Показать ещё");
  const count = h("p", { class: "aside" });
  const readAll = h("button", { class: "btn small", hidden: true }, "Прочитать все");
  const toggle = h("label", { class: "check" },
    h("input", { type: "checkbox", checked: unreadOnly, onchange: (e) => { unreadOnly = e.target.checked; reload(); } }),
    "только непрочитанные");
  view.append(h("div", { class: "list-head" }, count, h("div", { class: "note-tools" }, toggle, readAll)), list, more);

  let page = 1;
  let total = 0;
  let unread = 0;
  const showCount = () => {
    count.textContent = total ? `Всего: ${total}, непрочитанных: ${unread}` : "";
    readAll.hidden = unread === 0;
  };
  const onRead = (li, n) => {
    unread = Math.max(0, unread - 1);
    showCount();
    changed();
    if (unreadOnly) li.remove(); else li.replaceWith(item(n, onRead));
  };

  const load = async () => {
    more.disabled = true;
    try {
      const data = await api.get("/me/notifications", { page, page_size: PAGE, unread_only: unreadOnly });
      ({ total, unread } = data);
      list.append(...data.items.map((n) => item(n, onRead)));
      showCount();
      if (!total) {
        list.replaceChildren(h("p", { class: "empty" }, unreadOnly
          ? "Всё прочитано."
          : "Уведомлений пока нет. Они появятся, когда вы оплатите или отмените бронь."));
      }
      more.hidden = page * PAGE >= total;
      page += 1;
    } catch (err) {
      list.replaceChildren(h("p", { class: "form-error" }, err.message));
    } finally {
      more.disabled = false;
    }
  };
  const reload = () => { page = 1; list.replaceChildren(); return load(); };

  // No bulk endpoint; marking read is idempotent, so read the unread ones one by one.
  readAll.addEventListener("click", async () => {
    readAll.disabled = true;
    try {
      const { items } = await api.get("/me/notifications", { unread_only: true, page_size: 100 });
      await Promise.all(items.map((n) => api.post(`/me/notifications/${n.id}/read`)));
      changed();
      await reload();
    } catch (err) {
      list.prepend(h("p", { class: "form-error" }, err.message));
    } finally {
      readAll.disabled = false;
    }
  });
  more.addEventListener("click", load);
  await load();
}
