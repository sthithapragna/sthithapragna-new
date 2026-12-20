import { MODE, API_BASE } from "../config.js";
import { ukToUtc, FIRST_HOUR, LAST_HOUR } from "./time.js";
import { accessToken } from "./auth.js";

export const isSample = MODE === "sample";

// Signed-in calls carry the access token. Errors keep the API's own message.
async function request(path, options = {}) {
  const headers = { Accept: "application/json", ...options.headers };
  const token = accessToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(path, { ...options, headers });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(body.error || body.message || `${res.status} ${res.statusText} from ${path}`);
    err.status = res.status;
    throw err;
  }
  return body;
}

const getJson = path => request(path);

export async function getStores() {
  const stores = isSample
    ? await getJson(new URL("../sample/stores.json", import.meta.url))
    : await getJson(`${API_BASE}/api/stores`);
  return stores.filter(s => !s.hidden);
}

// Slots for one store on one UK date: [{ slot_start: "2026-10-24T08:00:00Z", capacity, booked }]
export async function getSlots(store, dateStr) {
  if (!isSample) {
    return getJson(`${API_BASE}/api/stores/${encodeURIComponent(store.store_id)}/slots?date=${dateStr}`);
  }
  const slots = [];
  for (let hour = FIRST_HOUR; hour <= LAST_HOUR; hour++) {
    const start = ukToUtc(dateStr, hour);
    slots.push({
      slot_start: start.toISOString().replace(".000Z", "Z"),
      capacity: store.capacity,
      booked: sampleBooked(`${store.store_id}|${dateStr}|${hour}`, store.capacity),
    });
  }
  return slots;
}

// The whole booking window at once: [{ date: "2026-10-24", slots: [...] }, ...]
export async function getWeek(store, days) {
  if (!isSample) {
    return getJson(`${API_BASE}/api/stores/${encodeURIComponent(store.store_id)}/week`);
  }
  return Promise.all(days.map(async date => ({ date, slots: await getSlots(store, date) })));
}

// Repeatable made-up demand, so the sample screens look the same every run.
function sampleBooked(key, capacity) {
  let h = 2166136261;
  for (const ch of key) { h ^= ch.charCodeAt(0); h = Math.imul(h, 16777619); }
  h ^= h >>> 16; h = Math.imul(h, 0x85ebca6b); h ^= h >>> 13; h = Math.imul(h, 0xc2b2ae35); h ^= h >>> 16;
  const r = (h >>> 0) / 4294967296;
  return r > 0.82 ? capacity : Math.floor(r * capacity * 1.1);
}

// Book a slot: { store_id, slot_start } -> the new booking
export async function createBooking(store, slotStart) {
  return request(`${API_BASE}/api/bookings`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ store_id: store.store_id, slot_start: slotStart }),
  });
}

// The signed-in customer's bookings, oldest slot first
export async function getBookings() {
  return request(`${API_BASE}/api/bookings`);
}

// One booking, by its ID
export async function getBooking(id) {
  return request(`${API_BASE}/api/bookings/${encodeURIComponent(id)}`);
}

// Cancel one of your own bookings -> the booking, now CANCELLED
export async function cancelBooking(id) {
  return request(`${API_BASE}/api/bookings/${encodeURIComponent(id)}/cancel`, { method: "POST" });
}

// Staff: one store's orders for one UK date
export async function getStoreOrders(storeId, dateStr) {
  return request(`${API_BASE}/api/staff/stores/${encodeURIComponent(storeId)}/bookings?date=${dateStr}`);
}

// Staff: move an order on to its next status
export async function setStatus(bookingId, status) {
  return request(`${API_BASE}/api/staff/bookings/${encodeURIComponent(bookingId)}/status`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status }),
  });
}
