// Where Kestrel Collect gets its data.
//
// "sample": no cloud needed. Stores come from /sample/stores.json and slots
//           are generated in the browser. Used until the API exists.
// "live":   calls the Collect API. API_BASE is the API's address
//           (episode 15), or "" once the API is served from this site's
//           own domain under /api.
export const MODE = "live";
export const API_BASE = "";

// Sign-in (episode 16): the Cognito managed login address and the app
// client's ID. Neither is secret: every visitor's browser needs both.
export const AUTH = {
  url: "https://kestrel-collect-abc123.auth.us-east-1.amazoncognito.com",
  clientId: "replace-with-your-app-client-id",
};
