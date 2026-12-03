// FR-7: pay for a HELD booking through part C's gateway (POST /bookings/{id}/payment).
// One Idempotency-Key per payment intent: a retry after a lost answer or a 503 resends the
// same key, so the card is charged at most once; a new card choice starts a new intent.
import { request } from "../api.js";
import { errorBox, h, tenge } from "../ui.js";

// The gateway is a simulator; its test tokens decide the answer, like Stripe's test cards.
const CARDS = [
  ["tok_visa", "Visa ···· 4242", "оплата пройдёт"],
  ["tok_declined", "Mastercard ···· 0002", "банк отклонит карту"],
  ["tok_insufficient_funds", "Visa ···· 9995", "на карте не хватит денег"],
];

const DECLINES = {
  card_declined: "Банк отклонил карту. Выберите другую карту.",
  insufficient_funds: "На карте недостаточно средств. Выберите другую карту.",
};

export function paymentForm(booking, { onPaid, onExpired }) {
  let key = null;
  let keyCard = null;
  const box = errorBox();
  const pay = h("button", { type: "submit", class: "btn primary" }, `Оплатить ${tenge(booking.total_amount)}`);

  const form = h("form", { class: "pay-form" },
    h("fieldset", { class: "cards" },
      h("legend", {}, "Карта"),
      CARDS.map(([token, label, outcome], i) => h("label", { class: "card-option" },
        h("input", { type: "radio", name: "card", value: token, checked: i === 0 }),
        h("span", {}, label), h("span", { class: "muted" }, outcome)))),
    h("p", { class: "aside" }, "Это тестовый платёжный шлюз: настоящие деньги не списываются, а ответ банка зависит от выбранной карты."),
    box, pay);

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    box.clear();
    const card = new FormData(form).get("card");
    if (card !== keyCard) { key = crypto.randomUUID(); keyCard = card; }
    pay.disabled = true;
    pay.textContent = "Оплачиваем…";
    try {
      const { data } = await request(`/bookings/${booking.id}/payment`, {
        method: "POST", headers: { "Idempotency-Key": key }, body: { payment_method: card },
      });
      onPaid(data);
      return;
    } catch (err) {
      if (err.status === 402) {
        key = null; keyCard = null; // declined: the next attempt is a new intent
        box.show(new Error(DECLINES[err.data?.decline_reason] ?? "Платёж отклонён. Выберите другую карту."));
      } else if (err.code === "booking_already_paid") {
        onPaid(null);
        return;
      } else if (err.code === "hold_expired" || err.code === "booking_not_payable") {
        onExpired();
        return;
      } else if (!err.code && (err.status === 0 || err.status === 409)) {
        // Lost answer, gateway down or the same key still in flight: keep the key.
        box.show(new Error(`${err.message} Нажмите «Оплатить» ещё раз: повторный запрос не спишет деньги дважды.`));
      } else {
        box.show(err);
      }
    }
    pay.disabled = false;
    pay.textContent = `Оплатить ${tenge(booking.total_amount)}`;
  });
  return form;
}
