// Sign-in with Cognito's managed login: the OAuth 2.0 authorisation code flow
// with PKCE, which is the right flow for a browser app. No client secret
// exists here: anyone can read this file, so it holds nothing secret.
import { AUTH } from "../config.js";

const TOKENS = "kestrel.tokens";
const PENDING = "kestrel.signin";

function base64url(bytes) {
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function randomString(size) {
  return base64url(crypto.getRandomValues(new Uint8Array(size)));
}

const redirectUri = () => `${location.origin}/auth/callback`;

export async function signIn(returnTo = location.pathname + location.search) {
  const verifier = randomString(32);
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  const state = randomString(16);
  sessionStorage.setItem(PENDING, JSON.stringify({ verifier, state, returnTo }));
  const url = new URL("/oauth2/authorize", AUTH.url);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: AUTH.clientId,
    redirect_uri: redirectUri(),
    scope: "openid email",
    state,
    code_challenge: base64url(new Uint8Array(digest)),
    code_challenge_method: "S256",
  });
  location.assign(url);
}

// Cognito sends the browser back to /auth/callback?code=...&state=...
export async function finishSignIn() {
  const params = new URLSearchParams(location.search);
  const pending = JSON.parse(sessionStorage.getItem(PENDING) || "null");
  sessionStorage.removeItem(PENDING);
  if (!pending || !params.get("code") || params.get("state") !== pending.state) {
    throw new Error("Sign-in didn't finish. Please try again.");
  }
  const res = await fetch(new URL("/oauth2/token", AUTH.url), {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      client_id: AUTH.clientId,
      code: params.get("code"),
      redirect_uri: redirectUri(),
      code_verifier: pending.verifier,
    }),
  });
  if (!res.ok) throw new Error("Sign-in didn't finish. Please try again.");
  const tokens = await res.json();
  sessionStorage.setItem(TOKENS, JSON.stringify({
    access: tokens.access_token,
    id: tokens.id_token,
    expires: Date.now() + tokens.expires_in * 1000,
  }));
  return pending.returnTo || "/";
}

function saved() {
  const t = JSON.parse(sessionStorage.getItem(TOKENS) || "null");
  return t && t.expires > Date.now() + 30_000 ? t : null;
}

// The access token goes to our API. Cognito signed it; API Gateway checks it.
export function accessToken() {
  return saved()?.access ?? null;
}

// Who's signed in, from the ID token. Display only: the API trusts the access token.
export function currentUser() {
  const t = saved();
  if (!t) return null;
  const part = t.id.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
  return JSON.parse(atob(part));
}

export function signOut() {
  sessionStorage.removeItem(TOKENS);
  const url = new URL("/logout", AUTH.url);
  url.search = new URLSearchParams({ client_id: AUTH.clientId, logout_uri: `${location.origin}/` });
  location.assign(url);
}
