// node --test browser/tests/   (no browser, no network)
import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import { isSensitiveHost, parseExtra, pacSensitiveFunction, SENSITIVE_DEFAULT } from "../sensitive.mjs";

const SENSITIVE = ["accounts.google.com", "ACCOUNTS.GOOGLE.COM.", "github.com", "gist.github.com", "www.paypal.com", "appleid.apple.com",
  "www.apple.com", "login.microsoftonline.com", "x.com", "mobile.twitter.com", "www.reddit.com", "old.reddit.com", "mail.google.com",
  "www.bankofamerica.com", "onlinebanking.example.com", "examplebank.co.uk", "www.gov.uk", "gov.uk", "service.gov.uk", "usa.gov",
  "www.irs.gov", "army.mil", "impots.gouv.fr", "www.gob.mx", "www.gov.il", "play.google.com", "console.aws.amazon.com", "www.amazon.com",
  "www.ebay.com", "login.tailscale.com", "vault.bitwarden.com", "my.1password.com", "www.chase.com", "web.whatsapp.com"];
const PUBLIC = ["duckduckgo.com", "www.google.com", "en.wikipedia.org", "example.com", "news.ycombinator.com", "www.bbc.co.uk",
  "maps.google.com", "gov.example.com", "governance.example.org", "xcom.example.org", "notgithub.com", "postman-echo.com", "www.amazon.de"];

test("sensitive hosts are recognised (case, trailing dot, subdomains, label rules)", () => {
  for (const h of SENSITIVE) assert.equal(isSensitiveHost(h), true, h);
});

test("ordinary public hosts are not sensitive", () => {
  for (const h of PUBLIC) assert.equal(isSensitiveHost(h), false, h);
});

test("no host is not a site", () => {
  assert.equal(isSensitiveHost(""), false);
  assert.equal(isSensitiveHost(undefined), false);
});

test("user extra hosts extend the list (subdomains included) and bad entries are dropped", () => {
  const extra = parseExtra(" Intranet.Example.com. , https://x.y/ , *.wild.com, nodot, a..b.com, shop.example.org ");
  assert.deepEqual(extra, ["intranet.example.com", "shop.example.org"]);
  assert.equal(isSensitiveHost("wiki.intranet.example.com", extra), true);
  assert.equal(isSensitiveHost("shop.example.org", extra), true);
  assert.equal(isSensitiveHost("example.org", extra), false);
  assert.deepEqual(parseExtra(undefined), []);
});

test("the PAC copy of the rule agrees with the JS rule on every test host", () => {
  const extra = ["intranet.example.com"];
  const ctx = vm.createContext({});
  vm.runInContext(pacSensitiveFunction(extra), ctx);
  for (const h of [...SENSITIVE, ...PUBLIC, "wiki.intranet.example.com"]) {
    const norm = h.toLowerCase().replace(/\.+$/, "");
    assert.equal(ctx.isSensitive(norm), isSensitiveHost(h, extra), h);
  }
});

test("the default list is plain host names only", () => {
  for (const h of SENSITIVE_DEFAULT) assert.match(h, /^[a-z0-9.-]+\.[a-z]{2,}$/, h);
  assert.equal(new Set(SENSITIVE_DEFAULT).size, SENSITIVE_DEFAULT.length);
});
