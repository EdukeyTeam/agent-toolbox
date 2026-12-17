# Services

Checked in December 2026. These are mostly undocumented and can change; a `changed` status, or no results where the website shows some, means a parser needs attention.

| Service | Route | Notes |
|---|---|---|
| olx.pt, olx.pl | `GET /api/v1/offers/?query=`, no browser | Answers `curl`, refuses Node's `fetch` with 403. Full description and photos in search. Fills every search up to about 70 offers with unrelated ones, so use `matching`, not `results`. "Newest" follows the refresh date, so judge age by `created`. The endpoint for one offer answers 403; `details` reads the listing page instead. |
| wallapop | `api.wallapop.com/api/v3/search/section` from inside its own tab | Direct requests get 403. Sort by relevance: sorting by newest returned nothing for some searches of several words. Covers Portugal and Spain. Searches around Madrid unless the service's entry in `brief.json` has `lat` and `lon`. |
| allegro | JSON inside the listing page, research window | Search results lack descriptions: use `details`. The public search API is closed to outside apps. Results include sponsored and loosely related items. |
| allegrolokalnie | JSON-LD in the search page, research window | Plain requests work at first, then get 429 with a JavaScript check. Do not mix the two: a page opened in the window seconds after a refused plain request showed a CAPTCHA. Description only through `details`. |
| amazon.es, amazon.de | Search page, research window | Refuses a client that identifies itself. New items, useful for checking retail prices. |
| astropolis | RSS | Only the 10 latest ads, so it suits monitoring. Prices are in the text. |
| astromaniak | Forum board "Sprzedam" | Titles only. `[S]` means selling. |
| Cloudy Nights (astronomy forum) | `details <thread url>`, research window | Plain requests get 403. Six of six threads opened in the window (December 2026). Owners' measurements and modifications; read the replies too, they correct the first post. |

Photos: OLX returns at most the size it stored, whatever `s=` asks for; `stored` shows that size. Wallapop's largest is 800 px wide. Allegro serves originals at `/original/`.

## Adding a service

Try these in order and stop at the first that works:

1. A documented public API or an RSS feed. Look for `rel="alternate"` links and "API" or "developers" pages.
2. Structured data in the page source: `application/ld+json`, `__NEXT_DATA__`, `application/json` scripts.
3. JSON the page itself loads. Open it in the research window and read `playwright-cli -s=research-shops requests`. If it answers outside the browser, use it there; otherwise call it from inside the tab.
4. The rendered page.

Compare the first results with what the website shows, test an empty query and a second page, and note the pace you used. Start at one page per 10 seconds. Never test how fast a site will let you go while the user depends on it.

If the service will be used again, add it to `scripts/services.mjs` with a parser that returns the shared listing shape and a test with made-up data.
