<div align="center">

<br />

<img src="assets/icon.png" width="76" height="76" alt="Agentry app icon" />

# agentry-browser

**A live browser card for your Hermes agent, in the [Agentry](https://apps.apple.com/app/id6826202576) iPhone app.**

**[Install](#install)** &nbsp;·&nbsp; **[How it works](#how-it-works)** &nbsp;·&nbsp; **[Security](#privacy-and-security)** &nbsp;·&nbsp; **[Configuration](#configuration)**

[![License: MIT](https://img.shields.io/badge/license-MIT-c92035)](LICENSE)
![Hermes Agent plugin](https://img.shields.io/badge/Hermes_Agent-plugin-30363d)
![Tested on Windows](https://img.shields.io/badge/tested_on-Windows-30363d)
![Requires Tailscale](https://img.shields.io/badge/requires-Tailscale-30363d)
[![Agentry: free on the App Store](https://img.shields.io/badge/Agentry-free_on_the_App_Store-30363d?logo=apple&logoColor=white)](https://apps.apple.com/app/id6826202576)

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/hero-light.svg" />
  <img src="assets/hero-dark.svg" width="900" alt="Watch the page your agent has open as a card in the Agentry chat, take over to use it yourself while the agent is paused, then hand it back" />
</picture>

</div>

<br />

> The agent browses in a throwaway browser window on your Hermes machine. You watch it in a card in
> the chat, tap **Take over** to use the page yourself, and **Hand back** when you are done.

<br />

## How it works

1. You ask the agent to show you something in the browser. It calls `agentry_browser` and a card appears in the chat.
2. The card shows the page while the agent works.
3. You tap **Take over**. The agent is paused completely and you use the page on your phone.
4. You tap **Hand back** and the agent continues in the same window.

<div align="center">
<img src="assets/demo.gif" width="300" alt="From the Agentry launch video: the browser card on a demo bed and breakfast site, then Take over and the page opening on the phone" />
<br />
<sub>From the Agentry launch video, on a public test site.</sub>
</div>

## What you get

- Tool `agentry_browser` with actions `open`, `navigate`, `text`, `ask`, `close`, `status`, `doctor`.
- `ask` is for a step only you can do (CAPTCHA, sign-in, a code): the card says **Your turn in the browser** until you take over.
- Opt-in rule `mirror_lookups`: the first `web_search` / `web_extract` / `browser_navigate` of a chat session opens the window and
  the agent posts its link and card; later lookups are shown in the window before they run.
- The browser is [Camoucat](https://camoubrowser.com) (formerly Camoufox, a hardened Firefox) driven by Playwright, headless by default.

## Requirements

| What | Why |
| --- | --- |
| Hermes Agent with plugin support | the plugin registers one tool and three hooks |
| The [Agentry iOS app](https://apps.apple.com/app/id6826202576) (free), a version that accepts card files on port 8446 | shows the card and the window |
| **Tailscale**, logged in on the Hermes machine and on the iPhone, with **MagicDNS** and **HTTPS certificates** enabled | the phone reaches the window and the card only over your tailnet; `tailscale serve` provides HTTPS |
| The Agentry app connected to Hermes **through this machine's MagicDNS name** (`<machine>.<tailnet>.ts.net`) | the app only loads card files from the host it is connected to |
| Node.js **22.13 or newer** with npm, on the `PATH` of the Hermes process | runs the browser stack |
| About 2.7 GB of disk (4 GB free during setup) | Camoucat (1.3 GB download, about 2.6 GB unpacked) and the runtime, under your Hermes home |
| Windows | the tested platform, see below |

**Platforms.** Windows is tested. Linux has been tested locally only. macOS is untested. The code handles all three:
everything is started without a shell and process trees are stopped per platform.

On Linux, `tailscale serve` needs root or an operator: run once `sudo tailscale set --operator=$USER`.

## Install

```bash
hermes plugins install OrHershko/agentry-browser --force
hermes plugins enable agentry-browser
python3 ~/.hermes/plugins/agentry-browser/doctor.py setup
```

On Windows (PowerShell) the Hermes home is `%LOCALAPPDATA%\hermes` and there is usually no `python3`, so the last line is:

```powershell
$py = (Get-Item "$env:LOCALAPPDATA\hermes\tools\python-*\python.exe" | Select-Object -Last 1).FullName
& $py "$env:LOCALAPPDATA\hermes\plugins\agentry-browser\doctor.py" setup
```

`setup` needs `node` and `npm` on the `PATH` of the shell you run it in. Hermes keeps its own copy under `<Hermes home>/tools`,
which is not on your `PATH`; either install Node.js or add those folders first. Ubuntu 24.04's `nodejs` package is too old (18).

On a minimal or server Linux the browser also needs the Firefox system libraries, otherwise the window "did not come up"
(`doctor` does not check this). Ubuntu 24.04: `sudo apt-get install libgtk-3-0t64 libdbus-glib-1-2 libx11-xcb1 libasound2t64`.

The Camoucat download is one 1.3 GB file from its GitHub release. If it fails, run `setup` again (it starts over).

> Why `--force`: Hermes scans community plugins and blocks any that start processes until you accept it. This one starts a browser, a phone controller and `tailscale serve`. The scan's one "high" finding is the text of the `sudo tailscale set --operator` hint in `doctor.py`; the plugin never runs `sudo`. To read the findings, run the command once without `--force`.


Then restart Hermes (gateway or CLI). Adjust the path if your Hermes home or plugin folder is elsewhere; for another profile add
`--home <that profile's HERMES_HOME>`. In a chat, `agentry_browser` with `action: doctor` prints the same checks with the full path.

`setup` is the only step that downloads anything, and nothing is installed globally:

- `npm ci --omit=dev --ignore-scripts` with this repository's pinned `browser/package-lock.json` (camoucore 0.10.0,
  playwright-core 1.62.1) into `<HERMES_HOME>/plugin-data/agentry-browser/runtime`; no package runs an install script;
- the Camoucat browser 159.0-beta.48 into `<HERMES_HOME>/plugin-data/agentry-browser/camoucat`, checked against a SHA-256 pinned in
  `browser_build.py`. Upgrading: update the plugin and run `setup` again; it also deletes the old Camoufox download.

Nothing is downloaded or started when Hermes loads the plugin. `doctor.py` without arguments only checks: Node.js version, npm,
the pinned dependencies, the Camoucat binary, Tailscale (running, MagicDNS name, HTTPS certificates, operator on Linux) and that the
ports are free. Each failure prints the exact fix.

## Use

Ask the agent to open the browser ("show me the results in the browser"). It calls `agentry_browser` with `action: open` and posts
a link and a ```` ```browser ```` card. The card shows the page and who is in control:

- **Agent is using the browser**: you watch. Tap **Take over** to use the page yourself (the agent is paused completely).
- **You're in control**: tap and type on the page. **Hand back** returns it to the agent. If you typed into a password field, you
  are offered **Sign out and hand back**, which clears that site's cookies first.
- The window closes after 15 minutes without a real action (configurable), after 2 hours at most, when the agent or you close it,
  or when Hermes stops. The card then says **Session ended**.

### The pinned card

The Agentry app does not need the assistant to write the card: it discovers an open window itself and pins the card at
the top of the chat. It polls the plugin's dashboard route (under the dashboard's own authentication):

`GET /api/plugins/agentry-browser/current` → `{"open": false}` or
`{"open": true, "card": {"v":1,"title":"…","state":"https://HOST/…/state.json","frame":"…/frame.jpg","open":"https://HOST:8445/…"}}`.

`card` is exactly the JSON body of the ```browser block. `open` is true only while the window is live: the route reads
the window and card files under the plugin data dir (written on open, removed on close) and reports a stale or dead
window as closed. There is no new unauthenticated surface.

## Architecture

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/arch-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/arch-light.svg" />
  <img src="assets/arch-dark.svg" width="900" alt="Architecture: the Hermes agent drives a browser on your machine. The Agentry app reaches the phone page on port 8445 and the card files on port 8446 through tailscale serve" />
</picture>
</div>

## Configuration

In the profile's `config.yaml` (every key optional; a wrong value falls back to the default):

```yaml
agentry_browser:
  mirror_lookups: false          # true: every web lookup in a chat session is shown in the window first
  idle_minutes: 15               # 1..240: close after this long without a real action
  ttl_minutes: 120               # 5..720: close after this long in any case
  sensitive_hosts: []            # extra host names a window never loads (subdomains included), e.g. [intranet.example.com]
  start_url: https://duckduckgo.com/
  search_url: https://duckduckgo.com/?q=
  headless: true                 # false: also show the window on this machine's screen
  chat_platforms: [tui, cli, desktop, webui]   # where mirror_lookups applies; other platforms (Telegram, Discord, ...) are exempt
  tailscale: true                # false: local links only (testing on the Hermes machine itself)
  tailscale_bin: tailscale       # e.g. /Applications/Tailscale.app/Contents/MacOS/Tailscale on macOS
  node_bin: node
  ports:
    browser: 9340                # loopback: the browser (agent routes)
    controller: 9341             # loopback: the phone page
    cards: 9342                  # loopback: the card files
    publish_controller: 8445     # tailnet HTTPS port of the phone page (the app expects 8445)
    publish_cards: 8446          # tailnet HTTPS port of the card files (the app accepts 443 or 8446)
```

### The mirror rule (`mirror_lookups: true`)

Only `web_search`, `web_extract` and `browser_navigate` are mirrored. Nothing else is shown in the window first: not the agent's
own browser clicks (a `browser_click` tool), not MCP browser tools, and not anything it fetches in a terminal.

- The first lookup in a chat session is refused **once** with a message that holds the link and the card and tells the agent to
  write them and repeat the call immediately, without waiting for you. A reply that lacks the link gets it appended.
- Later lookups are navigated in the window **before** they run. If the window cannot show a lookup, the lookup does not run.
- Pages the window cannot load (sensitive sites, non-https addresses) are shown as a search for their address instead.
- While you are in control, lookups wait until you hand back.
- Cron jobs and messaging platforms are never affected. Subagents are mirrored but never post the link.

## Privacy and security

**What the card shows.** `frame.jpg` is a screenshot of the page the agent has open, refreshed every 2 seconds while the agent is in
control. It is deleted within 2 seconds of you taking over (the agent cannot watch you type) and when the window closes. `state.json` holds the
phase, the site's host name and a short status text, never a URL, a page title, a token or a field value.

**Who on your tailnet can reach what.** Every device on your tailnet can open TCP connections to the two published ports, so the
plugin does not rely on "tailnet only":

| Port | What | Access control |
| --- | --- | --- |
| 8445 | the phone page (screen, taps, typing) | the one-time pair link: it works **once**, only within 60 minutes of the window opening, and sets an HttpOnly, Secure, SameSite=Strict cookie. Requests also need the right Host header; actions need a matching Origin and a JSON body. There is no re-pairing. |
| 8446 | the card files | anyone who knows the card folder name (128 random bits). The name is only ever written into your chat. Only `state.json` and `frame.jpg` are served, read-only, no listing. |

**The frames are readable by anyone on the tailnet who has the card address.** The folder name is unguessable (128 random bits),
but there is no login or second factor on the card files: whoever knows the address can read `frame.jpg` and `state.json`, and that
address is in the chat transcript. Treat the chat transcript as sensitive: it contains the pair link (spent once you opened it) and
the card address (valid until the card folder is deleted, at least a day after the window ended). If other people share your
tailnet, restrict ports 8445 and 8446 to your own devices with a Tailscale ACL.

**What the window refuses.** It never loads a *sensitive* host, for any request (page, frame, image, script, redirect hop): identity
providers and account pages, mail, password managers, payments, banks (any host with "bank" in a label), government and military
sites, app stores, cloud and developer consoles, code hosting, social networks and large shopping accounts. The list is in
[`browser/sensitive.mjs`](browser/sensitive.mjs); add your own with `sensitive_hosts`. It is a deny-list and cannot be complete. A
refused page shows "That site is not available in this window". It also never loads private addresses: loopback, LAN, CGNAT/tailnet
ranges, `*.ts.net`, `.local`, IP literals, and names that resolve to them (checked by the browser itself for every request and redirect).

**What it keeps.** Nothing between windows: each window is a fresh browser profile that is deleted when it closes. No cookies,
passwords or page content are written to disk by the plugin. Sign-ins you make in the window last only for that window. Secure
sign-ins with a saved, encrypted profile are **not** part of this release.

**What the agent can do.** Through the tool: open pages and read their text. The browser server also accepts click and type
requests with the agent's token (stored in the window folder), so an agent with a shell on this machine can drive the page. It
cannot see the phone's routes or press your Take over / Hand back buttons: those use a separate token the agent never gets. Page
text is passed to the agent as untrusted content.

**Local files.** Everything lives in `<HERMES_HOME>/plugin-data/agentry-browser/`: the runtime, the browser, per-window logs and the
agent token of the open window (mode 0600 on Linux and macOS), and the card folders. Window and card folders older than a day are
deleted when the next window opens.

## The app

[Agentry](https://apps.apple.com/app/id6826202576) is a free iPhone client for your own Hermes agent. The browser card is one part of it.

<div align="center">
<img src="assets/app-approval.jpg" width="250" alt="Agentry chat: the agent's steps and an approval request with Decline and Allow once" />
&nbsp;
<img src="assets/app-browser.jpg" width="250" alt="Agentry chat with the browser card and its Open and Take over buttons" />
&nbsp;
<img src="assets/app-live.jpg" width="250" alt="Agentry Live Activity in the Dynamic Island while the agent reads files" />
<br />
<sub>App Store screenshots, with demo data.</sub>
</div>

## Uninstall

```bash
python3 ~/.hermes/plugins/agentry-browser/doctor.py remove-data --yes     # (Windows: as above) deletes <HERMES_HOME>/plugin-data/agentry-browser
hermes plugins disable agentry-browser
```

Then remove the plugin folder (or use your Hermes version's plugin remove command) and restart Hermes. The `tailscale serve`
mappings stop with the processes that created them; if one is left after a crash: `tailscale serve --https=8445 off` and
`tailscale serve --https=8446 off`.

## Tests

<details>
<summary><b>Run the tests</b></summary>

<br />

```bash
python3 -m pytest tests                                  # hooks (stubbed window), tool, settings, card server, card feeder
node --test browser/tests/*.test.mjs                     # sensitive-host list
node browser/tests/controller_check.mjs                  # phone page access rules (stub browser)
AGENTRY_NODE_DIR=<HERMES_HOME>/plugin-data/agentry-browser/runtime \
AGENTRY_BROWSER_EXE=<HERMES_HOME>/plugin-data/agentry-browser/camoucat/159.0-beta.48/camoucat.exe \
node browser/tests/guest_check.mjs                       # a real browser: guards, roles, idle (uses the public internet)
```

</details>

## Limits

- One window per machine at a time (it owns fixed loopback ports); several profiles on one machine need different `ports`.
- Hermes and Tailscale must run on the same host (or network namespace): the published ports forward to `127.0.0.1`.
- The sensitive-host list is a deny-list. The guest-login sign-out only sees normal password fields.

## License

MIT, see [LICENSE](LICENSE).
