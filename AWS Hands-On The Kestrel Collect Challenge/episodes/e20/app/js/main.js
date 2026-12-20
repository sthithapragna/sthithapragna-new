import { getStores, getWeek, createBooking, getBookings, getBooking, cancelBooking, getStoreOrders, setStatus, isSample } from "./api.js";
import { signIn, finishSignIn, currentUser, signOut } from "./auth.js";
import { bookableDays, collectionHours, formatDay, formatTime, CLOSE_MINUTES } from "./time.js";

const view = document.getElementById("view");
let storesCache = null;

const routes = [
  [/^\/$/, home],
  [/^\/stores\/(\d{4})\/?$/, store],
  [/^\/bookings\/?$/, bookings],
  [/^\/bookings\/([0-9A-Z]{26})$/, bookingPage],
  [/^\/staff\/?$/, staffPage],
  [/^\/assistant\/?$/, assistant],
  [/^\/auth\/callback$/, authCallback],
];

function esc(s) {
  return String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function stores() {
  storesCache ??= await getStores();
  return storesCache;
}

async function render() {
  const path = location.pathname;
  account();
  document.querySelectorAll("nav a").forEach(a =>
    a.toggleAttribute("aria-current", a.getAttribute("href") === path ||
      (a.getAttribute("href") === "/" && path.startsWith("/stores"))));
  for (const [re, fn] of routes) {
    const m = path.match(re);
    if (m) {
      try { await fn(...m.slice(1)); }
      catch (err) { failed(err); }
      window.scrollTo(0, 0);
      return;
    }
  }
  notFound();
}

async function home() {
  const list = await stores();
  document.title = "Kestrel Collect";
  view.innerHTML = `
    <section class="intro">
      <h1>Book your collection slot</h1>
      <p>Choose your store, pick a one-hour slot, and collect your shopping when it suits you. Collection is free, seven days a week, at every store.</p>
    </section>
    <ul class="stores">
      ${list.map(s => `
        <li><a class="store-card" href="/stores/${s.store_id}" data-link>
          <span class="store-name">${esc(s.name)}</span>
          <span class="store-meta">${esc(s.region)} &middot; ${esc(s.format)}</span>
          <span class="store-meta">Collection ${collectionHours()}</span>
          <span class="store-go">See slots</span>
        </a></li>`).join("")}
    </ul>`;
}

let cachedWeek = null;

async function store(id, day) {
  const s = (await stores()).find(x => x.store_id === id);
  if (!s) return notFound();
  const days = bookableDays();
  const chosen = new URLSearchParams(location.search).get("day");
  day = days.includes(chosen) ? chosen : days[0];
  document.title = `${s.name} - Kestrel Collect`;
  if (!isSample && !currentUser()) {
    view.innerHTML = `
      <a class="back" href="/" data-link>All stores</a>
      <h1>${esc(s.name)}</h1>
      <div class="placeholder">
        <p>Sign in to see and book collection slots.</p>
        <p><button type="button" class="primary" data-signin>Sign in</button></p>
      </div>`;
    return;
  }
  // One request for the week, kept for 30 seconds, so changing day is instant.
  // The day tabs show how many places each day has left.
  if (cachedWeek?.id !== id || Date.now() - cachedWeek.at > 30_000) {
    cachedWeek = { id, at: Date.now(), week: await getWeek(s, days) };
  }
  const week = cachedWeek.week;
  const slots = week.find(d => d.date === day)?.slots ?? [];
  const now = Date.now();
  const free = d => d.slots.reduce((n, slot) =>
    n + (new Date(slot.slot_start).getTime() - now < CLOSE_MINUTES * 60_000 ? 0 : Math.max(0, slot.capacity - slot.booked)), 0);
  view.innerHTML = `
    <a class="back" href="/" data-link>All stores</a>
    <h1>${esc(s.name)}</h1>
    <p class="sub">Slots are one hour, from 8am. Booking closes an hour before each slot. All times are UK time.</p>
    <div class="days" role="tablist" aria-label="Day">
      ${week.map(d => `<a role="tab" href="/stores/${id}?day=${d.date}" data-link aria-selected="${d.date === day}">${d.date === days[0] ? "Today" : formatDay(d.date)}<span class="day-free">${free(d) ? `${free(d)} free` : "Full"}</span></a>`).join("")}
    </div>
    <h2 class="day-head">${formatDay(day, "long")}</h2>
    <ul class="slots">
      ${slots.map(slot => {
        const start = new Date(slot.slot_start);
        const end = new Date(start.getTime() + 3600_000);
        const left = slot.capacity - slot.booked;
        const closed = start.getTime() - now < CLOSE_MINUTES * 60_000;
        const state = closed ? "closed" : left <= 0 ? "full" : "open";
        const label = state === "closed" ? "Closed" : state === "full" ? "Full" : `${left} left`;
        return `<li class="slot ${state}">
          <span class="slot-time">${formatTime(start)} - ${formatTime(end)}</span>
          <span class="slot-left">${label}</span>
          <button type="button" ${state === "open" ? "" : "disabled"} data-book="${slot.slot_start}">Book</button>
        </li>`;
      }).join("")}
    </ul>`;
  view.querySelectorAll("[data-book]").forEach(b => b.addEventListener("click", () => book(s, b)));
}

async function book(s, button) {
  if (isSample) return toast("Sample data: booking needs the live API.");
  button.disabled = true;
  try {
    const booking = await createBooking(s, button.dataset.book);
    cachedWeek = null;
    const start = new Date(booking.slot_start);
    toast(`Booked: ${s.name}, ${formatDay(booking.store_day.split("#")[1], "long")}, ${formatTime(start)}.`);
    await render();
  } catch (err) {
    if (err.status === 401) return signIn();
    toast(err.message);
    button.disabled = false;
  }
}

async function bookings() {
  document.title = "My bookings - Kestrel Collect";
  if (isSample || !currentUser()) {
    view.innerHTML = `
      <h1>My bookings</h1>
      <div class="placeholder">
        <p>Sign in to see your bookings.</p>
        ${isSample ? `<p class="muted">Sample data: bookings need the live API.</p>`
                   : `<p><button type="button" class="primary" data-signin>Sign in</button></p>`}
      </div>`;
    return;
  }
  const [list, all] = await Promise.all([getBookings(), stores()]);
  const names = Object.fromEntries(all.map(x => [x.store_id, x.name]));
  view.innerHTML = `
    <h1>My bookings</h1>
    ${list.length ? `<ul class="bookings">
      ${list.map(b => {
        const start = new Date(b.slot_start);
        return `<li class="booking">
          <a class="booking-store" href="/bookings/${b.booking_id}" data-link>${esc(names[b.store_id] ?? `Store ${b.store_id}`)}</a>
          <span class="booking-when">${formatDay(b.store_day.split("#")[1], "long")}, ${formatTime(start)}</span>
          <span class="booking-status">${esc(b.status.toLowerCase())}</span>
        </li>`;
      }).join("")}
    </ul>` : `<div class="placeholder"><p>No bookings yet.</p><p><a href="/" data-link>Choose a store</a></p></div>`}`;
}

async function bookingPage(id) {
  document.title = "Booking - Kestrel Collect";
  if (isSample || !currentUser()) return bookings();
  let b;
  try {
    b = await getBooking(id);
  } catch (err) {
    if (err.status === 404) {
      view.innerHTML = `<h1>We can't find that booking</h1><p><a href="/bookings" data-link>My bookings</a></p>`;
      return;
    }
    throw err;
  }
  const all = await stores();
  const store = all.find(x => x.store_id === b.store_id);
  const start = new Date(b.slot_start);
  // The API checks this again: cancelling closes an hour before the slot.
  const cancellable = ["BOOKED", "PICKING", "READY"].includes(b.status)
    && Date.now() < start.getTime() - CLOSE_MINUTES * 60_000;
  view.innerHTML = `
    <a class="back" href="/bookings" data-link>My bookings</a>
    <h1>${esc(store?.name ?? `Store ${b.store_id}`)}</h1>
    <dl class="details">
      <dt>When</dt><dd>${formatDay(b.store_day.split("#")[1], "long")}, ${formatTime(start)} to ${formatTime(new Date(start.getTime() + 3600_000))}</dd>
      <dt>Status</dt><dd class="cap">${esc(b.status.toLowerCase())}</dd>
      <dt>Reference</dt><dd class="mono">${esc(b.booking_id)}</dd>
    </dl>
    ${cancellable ? `<p class="actions"><button type="button" class="danger" data-cancel>Cancel this booking</button></p>` : ""}`;
  view.querySelector("[data-cancel]")?.addEventListener("click", async e => {
    e.target.disabled = true;
    try {
      await cancelBooking(b.booking_id);
      cachedWeek = null;
      toast("Booking cancelled. The place has gone back to the store.");
      await render();
    } catch (err) { toast(err.message); e.target.disabled = false; }
  });
}

// Staff groups look like staff-0023. The API checks them again on every call.
function staffStores() {
  return (currentUser()?.["cognito:groups"] ?? []).filter(g => g.startsWith("staff-")).map(g => g.slice(6));
}

async function staffPage() {
  document.title = "Store orders - Kestrel Collect";
  const mine = staffStores();
  if (isSample || !mine.length) return notFound();
  const storeId = mine[0];
  const day = bookableDays()[0];
  const [orders, all] = await Promise.all([getStoreOrders(storeId, day), stores()]);
  const name = all.find(x => x.store_id === storeId)?.name ?? `Store ${storeId}`;
  const next = { BOOKED: "PICKING", PICKING: "READY", READY: "COLLECTED" };
  const live = orders.filter(o => o.status !== "CANCELLED");
  view.innerHTML = `
    <h1>${esc(name)}: today's orders</h1>
    <p class="sub">${live.length} orders for ${formatDay(day, "long")}.</p>
    <ul class="bookings">
      ${live.map(o => `<li class="booking">
        <span class="booking-store">${formatTime(new Date(o.slot_start))}</span>
        <span class="booking-when mono">${esc(o.booking_id)}</span>
        <span class="booking-status">${next[o.status]
          ? `<button type="button" class="link" data-status="${next[o.status]}" data-id="${o.booking_id}">${esc(next[o.status].toLowerCase())}</button>`
          : esc(o.status.toLowerCase())}</span>
      </li>`).join("")}
    </ul>`;
  view.querySelectorAll("[data-status]").forEach(b => b.addEventListener("click", async () => {
    b.disabled = true;
    try { await setStatus(b.dataset.id, b.dataset.status); await render(); }
    catch (err) { toast(err.message); b.disabled = false; }
  }));
}

async function authCallback() {
  view.innerHTML = `<p class="muted">Signing you in...</p>`;
  const next = await finishSignIn();
  history.replaceState({}, "", next);
  return render();
}

function account() {
  const el = document.getElementById("account");
  if (isSample) { el.innerHTML = ""; return; }
  const user = currentUser();
  const staff = staffStores().length ? `<a href="/staff" data-link>Store orders</a>` : "";
  el.innerHTML = user
    ? `${staff}<span class="who">${esc(user.email)}</span> <button type="button" class="link" data-signout>Sign out</button>`
    : `<button type="button" class="link" data-signin>Sign in</button>`;
}

function assistant() {
  document.title = "Ask Kestrel - Kestrel Collect";
  view.innerHTML = `
    <h1>Ask Kestrel</h1>
    <div class="placeholder">
      <p>Questions about collection, refunds or opening hours, answered from Kestrel's own policies.</p>
      <p class="muted">Ask Kestrel arrives in Level 3, episode 24.</p>
    </div>`;
}

function notFound() {
  document.title = "Page not found - Kestrel Collect";
  view.innerHTML = `
    <h1>We can't find that page</h1>
    <p><a href="/" data-link>Go to the store list</a></p>`;
}

function failed(err) {
  view.innerHTML = `
    <h1>Something went wrong</h1>
    <p>We couldn't load this page. Try again in a moment.</p>
    <pre class="error">${esc(err.message)}</pre>`;
}

let toastTimer;
function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 4000);
}

document.addEventListener("click", e => {
  if (e.target.closest("[data-signin]")) return signIn();
  if (e.target.closest("[data-signout]")) return signOut();
  const a = e.target.closest("a[data-link]");
  if (!a || e.metaKey || e.ctrlKey || e.shiftKey) return;
  e.preventDefault();
  history.pushState({}, "", a.getAttribute("href"));
  render();
});
window.addEventListener("popstate", render);

document.getElementById("mode").textContent = isSample ? "Sample data" : "Live";
document.getElementById("mode").dataset.mode = isSample ? "sample" : "live";
render();
