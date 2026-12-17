# Browser access

## Setup once

Services marked "research window", such as Allegro, Amazon and Wallapop, need Google Chrome and the Playwright CLI (`npm install -g @playwright/cli`). Other listed services need neither. Some systems, such as Omarchy, wrap `playwright-cli` around the `playwright` package, whose commands need `cli` in front; the script notices that by itself. `details` also opens any other page there, such as a forum thread, when the site refuses a plain request.

## Research window (default)

The scripts start ordinary Chrome with its own profile in `~/.local/share/research-shops/`, then connect to it over a local port. It has no access to the user's accounts. It stays open between runs, so cookies and solved CAPTCHAs are kept.

Do not start the browser with `playwright-cli open`. In tests on Allegro (December 2026) a Chrome started by Playwright was blocked on the first page 3 times out of 3. Ordinary Chrome, connected afterwards, loaded 19 of 19 test pages, including in two new profiles.

Settings: `RESEARCH_SHOPS_CHROME` (browser path), `RESEARCH_SHOPS_PORT` (default 9333), `RESEARCH_SHOPS_STATE` (profile folder), `RESEARCH_SHOPS_HOME` (research folder, overrides the saved one).

Never ask the user to open a page you can open yourself.

## CAPTCHA or block

1. The script waits a minute, then opens the page once in a new tab of the same window and closes the blocked one.
2. Still blocked: it reports `captcha`, searches the other services, and tries this one again at the end. The tab stays open.
3. Still blocked after that: follow "Try harder" in SKILL.md. When the user says it is solved, run that service again with `--service`.

Do not add more retries. Repeating them, switching profiles or hiding automation is not acceptable and makes blocks worse.

## The user's own account

Use this only when the task needs a login, for example reading replies to a message. For public pages it gives nothing the research window does not.

1. Say what the account is needed for, and get permission.
2. `open-account "<url>"` opens the page in their Chrome.
3. Ask them to confirm **they are logged in** there, and to log in first if not. Wait for the answer.
4. Say what is coming: a Playwright page lists their tabs, they pick that one and click Allow. Access covers that tab, tabs opened from it and whatever the account can do there, including messages. Name what you will not touch.
5. `share-account --logged-in` waits up to 15 minutes. Run it in the background. Then add `--account` to `search`, `details` or `run`.
6. If they close the sharing page, treat it as no.
7. When finished: `playwright-cli -s=research-shops-account detach`. This ends your access and leaves the tab open.

The extension must be installed in that Chrome profile: [Playwright Extension](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm).
