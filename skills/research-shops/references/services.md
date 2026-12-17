# Services

Checked in December 2026. These are mostly undocumented and can change; a `changed` status, or no results where the website shows some, means a parser needs attention.

Read only what this research needs:

- Countries: [Portugal](countries/portugal.md), [Poland](countries/poland.md). Read the user's country, and others they buy from.
- Hobbies: [astronomy](hobbies/astronomy.md).

## Services used in several countries

| Service | Route | Notes |
|---|---|---|
| olx.pt, olx.pl | `GET /api/v1/offers/?query=`, no browser | Answers `curl`, refuses Node's `fetch` with 403. Full description and photos in search. Fills every search up to about 70 offers with unrelated ones, so use `matching`, not `results`. "Newest" follows the refresh date, so judge age by `created`. The endpoint for one offer answers 403; `details` reads the listing page instead. |
| wallapop (Spain, Portugal) | `api.wallapop.com/api/v3/search/section` from inside its own tab | Direct requests get 403. Sort by relevance: sorting by newest returned nothing for some searches of several words. Spanish offers crowd out the rest, so the script searches near the user first (`lat`, `lon` and `nearKm`, from the saved location or the brief), then everywhere. |
| amazon.es, amazon.de, amazon.pt | Search page, research window. Product page, no browser | New items. Search refuses a client that identifies itself, and sometimes answers every page with an error and code 200: the script reports `site error`. Product pages then still answered plain requests. Without a featured price, `details` reads the list of other sellers and gives the cheapest with `soldBy` and `delivery`. Prices include the tax of the delivery country, so the user may see a slightly different one. |

Photos: OLX returns at most the size it stored, whatever `s=` asks for; `stored` shows that size. Wallapop's largest is 800 px wide. Allegro serves originals at `/original/`.

## Adding a country

When the user's country has no file here, build it once instead of searching from memory:

1. Search the web in the local language for the most used second-hand sites, marketplaces and price comparison sites. Cover second-hand and new.
2. Test each with one common product: does it answer, how many offers match, do the price, place and date agree with the website?
3. Propose the 3 to 6 most useful to the user and save their choice in `alwaysCheck`. Sites without a script entry still work through `details` and the research window.
4. Write what you learned in the user's `learnings.md`, in the layout of the files above: what to check every time, what to ask about first, notes. Offer it as `references/countries/<country>.md` for this skill's repository, without anything about the user.

## Adding a service

Try these in order and stop at the first that works:

1. A documented public API or an RSS feed. Look for `rel="alternate"` links and "API" or "developers" pages.
2. Structured data in the page source: `application/ld+json`, `__NEXT_DATA__`, `application/json` scripts.
3. JSON the page itself loads. Open it in the research window and read `playwright-cli -s=research-shops requests`. If it answers outside the browser, use it there; otherwise call it from inside the tab.
4. The rendered page.

Compare the first results with what the website shows, test an empty query and a second page, and note the pace you used. Start at one page per 10 seconds. Never test how fast a site will let you go while the user depends on it.

If the service will be used again, add it to `scripts/services.mjs` with a parser that returns the shared listing shape and a test with made-up data.
