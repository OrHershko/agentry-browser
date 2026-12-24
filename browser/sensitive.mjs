// Sensitive hosts: sites a guest window never loads (top-level page, frame, image, script, XHR, WebSocket, redirect hop).
// Pure, no side effects at import. A deny-list cannot be complete: the README says so, and users extend it with
// `agentry_browser.sensitive_hosts` (passed in as SENSITIVE_EXTRA, a comma list of host names).
//
// A host matches an entry when it IS the entry or a subdomain of it (`login.example.com` matches `example.com`).
// On top of the list, two label rules catch whole families: any label that contains "bank", and government/military
// labels (`gov`, `gouv`, `gob`, `govt`, `mil`, and the `.gov` / `.mil` top-level domains).

export const SENSITIVE_DEFAULT = Object.freeze([
  // identity providers and account pages
  "accounts.google.com", "myaccount.google.com", "accounts.youtube.com", "login.microsoftonline.com", "login.live.com",
  "account.microsoft.com", "account.live.com", "apple.com", "icloud.com", "okta.com", "oktapreview.com", "auth0.com",
  "onelogin.com", "duosecurity.com", "login.yahoo.com", "login.aol.com", "id.atlassian.com", "accounts.firefox.com",
  // social and messaging accounts
  "facebook.com", "instagram.com", "messenger.com", "whatsapp.com", "web.telegram.org", "x.com", "twitter.com",
  "linkedin.com", "reddit.com", "discord.com", "slack.com",
  // mail
  "mail.google.com", "outlook.live.com", "outlook.office.com", "outlook.office365.com", "mail.yahoo.com", "proton.me",
  "protonmail.com", "fastmail.com",
  // password managers
  "1password.com", "bitwarden.com", "lastpass.com", "dashlane.com", "keepersecurity.com",
  // payments, cards, money transfer, crypto
  "paypal.com", "stripe.com", "squareup.com", "wise.com", "revolut.com", "venmo.com", "cash.app", "klarna.com",
  "adyen.com", "pay.google.com", "payments.google.com", "wallet.google.com", "americanexpress.com", "visa.com",
  "mastercard.com", "discover.com", "chase.com", "wellsfargo.com", "citi.com", "capitalone.com", "hsbc.com",
  "barclays.co.uk", "santander.com", "coinbase.com", "binance.com", "kraken.com", "crypto.com",
  // app stores, developer and cloud consoles, code hosting, package registries
  "play.google.com", "console.cloud.google.com", "console.firebase.google.com", "github.com", "githubusercontent.com",
  "gitlab.com", "bitbucket.org", "aws.amazon.com", "signin.aws.amazon.com", "portal.azure.com", "azure.com",
  "cloudflare.com", "tailscale.com", "npmjs.com", "pypi.org", "hub.docker.com", "vercel.com", "netlify.com",
  "heroku.com", "digitalocean.com",
  // shopping accounts that hold cards and addresses
  "amazon.com", "ebay.com",
]);

const GOV_LABELS = new Set(["gov", "gouv", "gob", "govt", "mil"]);
const HOST_RE = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/;

export const normHost = (h) => String(h || "").trim().toLowerCase().replace(/\.+$/, "");

// "a.com, b.org" -> ["a.com", "b.org"]; entries that are not plain host names (no scheme, port, path, wildcard) are dropped.
export function parseExtra(s) {
  return String(s || "").split(",").map(normHost).filter((h) => h.length <= 253 && HOST_RE.test(h));
}

// true when `host` is sensitive. Fails closed on anything that is not a usable host string.
export function isSensitiveHost(host, extra = []) {
  const h = normHost(host);
  if (!h) return false;   // no host (about:blank, data:): not a site at all; the URL guards decide about those
  const list = SENSITIVE_DEFAULT.concat(extra);
  if (list.some((s) => h === s || h.endsWith("." + s))) return true;
  const labels = h.split(".");
  if (labels.some((l) => l.includes("bank"))) return true;
  return labels.some((l, i) => GOV_LABELS.has(l) && (i > 0 || labels.length <= 2));   // `gov.example.com` is just a subdomain name
}

// The same rule as a PAC-file function body (Firefox evaluates it for every request, redirect hops included).
// Returns JavaScript source of `function isSensitive(h) { ... }`; the list is embedded as JSON, never interpolated as code.
export function pacSensitiveFunction(extra = []) {
  const list = JSON.stringify(SENSITIVE_DEFAULT.concat(extra));
  const gov = JSON.stringify([...GOV_LABELS]);
  return `function isSensitive(h) {
  var S = ${list}, G = ${gov};
  for (var i = 0; i < S.length; i++) { var s = S[i]; if (h === s || (h.length > s.length && h.slice(-(s.length + 1)) === "." + s)) return true; }
  var L = h.split(".");
  for (var j = 0; j < L.length; j++) {
    if (L[j].indexOf("bank") >= 0) return true;
    if (G.indexOf(L[j]) >= 0 && (j > 0 || L.length <= 2)) return true;
  }
  return false;
}`;
}
