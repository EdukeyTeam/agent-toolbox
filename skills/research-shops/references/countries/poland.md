# Poland

Checked in December 2026. Search in Polish.

| Check every time | What for |
|---|---|
| olx.pl | Second-hand, the largest |
| allegrolokalnie | Second-hand, private sellers and auctions |
| allegro | New items, and used ones from shops |

Ask first: `vinted.pl` is not supported by the script yet; open it with `details`. Facebook Marketplace mostly needs the user's account.

## Notes

- **allegro**: JSON inside the listing page, research window. Search results lack descriptions: use `details`. The public search API is closed to outside apps. Results include sponsored and loosely related items. Pages opened quickly one after another time out.
- **allegrolokalnie**: JSON-LD in the search page, research window. Plain requests work at first, then get 429 with a JavaScript check. Do not mix the two: a page opened in the window seconds after a refused plain request showed a CAPTCHA.
- Sellers write "teleskop japan" or "teleskop japoński"; almost nobody writes "teleskop japonia". Try the same three forms for other origins and brands.
