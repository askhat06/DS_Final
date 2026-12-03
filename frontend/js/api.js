// Thin fetch wrapper for the backend behind nginx (/api -> app1..app3).
import { getToken, logout } from "./auth.js";

const BASE = "/api";

const MESSAGES = {
  station_exists: "Станция с таким названием уже есть.",
  station_in_use: "Станция входит в маршрут, удалить её нельзя.",
  station_not_found: "Станция не найдена.",
  route_exists: "Маршрут с таким кодом уже есть.",
  route_in_use: "По маршруту есть рейсы, удалить его нельзя.",
  route_not_found: "Маршрут не найден.",
  bus_not_found: "Автобус не найден.",
  trip_not_found: "Рейс не найден.",
  trip_not_cancellable: "Рейс уже отменён или завершён.",
  departure_in_past: "Время отправления должно быть в будущем.",
  seat_unavailable: "Кто-то только что занял одно из выбранных мест. Схема обновлена, выберите другое.",
  invalid_seats: "Таких мест нет в этом автобусе.",
  station_not_on_route: "Этой остановки нет на маршруте рейса.",
  bad_direction: "Остановка высадки должна быть после остановки посадки.",
  trip_not_bookable: "На этот рейс бронирование закрыто.",
  trip_departed: "Рейс уже отправился.",
  trip_cancelled: "Рейс отменён.",
  booking_not_found: "Бронь не найдена.",
  booking_already_paid: "Бронь уже оплачена.",
  booking_not_payable: "Эту бронь уже нельзя оплатить.",
  hold_expired: "Время брони истекло, места освободились.",
  payment_gateway_unavailable: "Платёжный шлюз не отвечает. Попробуйте ещё раз через несколько секунд: деньги не спишутся дважды.",
  payment_gateway_error: "Платёжный шлюз отклонил запрос. Попробуйте позже.",
};

export class ApiError extends Error {
  constructor(status, message, fields = [], code = null) {
    super(message);
    this.status = status;
    this.fields = fields;
    this.code = code;
  }
}

function toError(status, data) {
  const detail = data?.detail;
  if (Array.isArray(data?.errors)) {
    const fields = data.errors.map((e) => `${e.field}: ${e.message}`);
    return new ApiError(status, "Проверьте поля формы.", fields);
  }
  if (detail && typeof detail === "object") {
    return new ApiError(status, MESSAGES[detail.code] ?? detail.message ?? "Ошибка запроса.", [], detail.code);
  }
  if (status === 401) return new ApiError(status, "Войдите, чтобы продолжить.");
  if (status === 403) return new ApiError(status, "Для этого действия у вашего аккаунта нет прав.");
  if (status >= 500 || !data) return new ApiError(status, "Сервер не ответил. Попробуйте ещё раз.");
  return new ApiError(status, typeof detail === "string" ? detail : "Ошибка запроса.");
}

// Returns { data, headers }. Throws ApiError on a non-2xx answer.
export async function request(path, { method = "GET", body, params, headers: extra } = {}) {
  const url = new URL(BASE + path, location.origin);
  for (const [k, v] of Object.entries(params ?? {})) url.searchParams.set(k, v);

  const headers = { ...extra };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;

  let res;
  try {
    res = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, "Нет связи с сервером.");
  }
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (res.status === 401 && token) logout();
  if (!res.ok) {
    const err = toError(res.status, data);
    err.data = data; // e.g. the PaymentOut body of a 402 decline
    throw err;
  }
  return { data, headers: res.headers };
}

export const api = {
  get: (path, params) => request(path, { params }).then((r) => r.data),
  post: (path, body) => request(path, { method: "POST", body }).then((r) => r.data),
  put: (path, body) => request(path, { method: "PUT", body }).then((r) => r.data),
  del: (path) => request(path, { method: "DELETE" }).then((r) => r.data),
};
