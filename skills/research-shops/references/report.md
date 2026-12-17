# Judging and the report

The report holds only offers you checked yourself. Search results are raw material: sites add loosely related offers, sellers mislabel things, and rules let noise through.

## Before judging

Read the title, price and description of every candidate, and look at the first photo when the title is vague. Then, for each offer that could qualify:

1. Open it with `details`: is it still for sale, at the same price, and what do the dates mean?
2. Download the photos and look at all of them. Only the seller's photos belong in `data/photos`; keep your own screenshots and crops elsewhere. A contact sheet or screenshot from the seller stays, because it can show accessories no other photo does.
3. Check claims against the photos: a "Japanese" item may have a "Made in China" plate.
4. Look up a fair price.

There is no limit on the number of offers. Use `consider` for every offer the user could reasonably want or compare with, also one with a low score: the score and your comment rank it, and the user filters. Use `reject` only for a deal breaker, a false description or a clearly worse copy of another offer, and say which.

Never remove an offer the user has already seen unless they ask. When they criticise it, correct its scores and comment and keep it. "Not what I am looking for" lowers its score; it is not a request to delete it.

**Compare new with second-hand.** When the user accepts both, the report needs judged offers of each: search shops and a price comparison site as well as classifieds, and include the best new items in the same price range. Say how many new offers you found and judged; a search whose results nobody judged does not count.

## Facts

Most wrong reports come from sentences that sound like facts and were never checked.

- Claims about what an item can or cannot do, such as "does not fit", "phone only" or "no spare parts", need a source for that exact model. Parts that look limiting can often be replaced or unscrewed. Without a source, write it as a question under `unknowns` and use `assumption`.
- A search summary is a lead. Open the page it names with `details <url>`, which uses Chrome when a plain request is refused; when you cannot, say that the claim comes from a summary.
- Look at each accessory at full size and read its marking before you count or name it.
- Read what the user already has, such as earlier research, and check both it and your own claim when they disagree.
- A missing feature the user needs must cost an offer many points, however good the price is. When the user gives a reason against an offer, add it to `requirements.md` and apply it to the other offers.

## Criteria

Agree these with the user at the start and store them in `brief.json`: 3 to 7 criteria with `id`, `label`, `weight` and `hint`. Deal breakers are not criteria. An offer that has one is a `reject`.

### Location

Where an offer is matters most for used items: nearby, the user can check it before paying. For used items give a criterion with the id `location` a high weight, about a quarter of the total; for new ones a low weight or none. The script scores it, so leave it out of `scores`. In a report with both, a new item delivered by a shop gets at least 8, because it can be sent back.

The saved `location` gives four levels: the user's area, their country, Europe when they live there, and elsewhere. When the user prefers another order, such as a neighbouring country before the rest of Europe, write `places` in `~/.agents/research-shops.json`, best first. It applies to every research unless `brief.json` has its own `places`.

```json
"places": [
  { "label": "Madrid area", "regions": ["Madrid"], "cities": ["Toledo"], "score": 10, "visit": true },
  { "label": "Spain", "countries": ["ES"], "score": 7 },
  { "label": "Europe", "countries": ["EUROPE"], "score": 4 },
  { "label": "Elsewhere", "countries": ["*"], "score": 1 }
]
```

The first level that fits counts. `visit` marks places where the user can see the item. Elsewhere an offer that is pickup only gets half the score.

`run` lists the nearest candidates first. Look at all of those, with their photos, before you reject them: a plain offer nearby can beat a better one far away. When sellers write "pickup only" in the description, set `"shipping": false` in `listing`; the sites do not always say so.

Set `currency`, and in `rates` today's rate for each other currency, for example `{ "PLN": 0.2247 }` for EUR.

## Judge

Write a JSON file and run `judge <topic> <file>`. It merges into `offers.json`, records the verdicts in `seen`, and saves nothing until every offer is complete. Title, price, place and date come from the search, so add `listing` only for what is missing or wrong there.

```json
{
  "title": "Used road bikes, December 2026",
  "summary": "Ask about the steel one first.",
  "coverage": "Which services and phrases were searched, and what was not.",
  "needsUser": ["Allegro: solve the CAPTCHA in the research window, then I can finish 2 searches."],
  "offers": [{
    "key": "olx.pt:123",
    "verdict": "recommend",
    "comment": "Your own judgement in two or three sentences.",
    "scores": {
      "price": { "score": 8, "why": "150 EUR, similar ones sell for about 220", "basis": "https://example.com/sold-prices" },
      "quality": { "score": null, "why": "no photo of the drivetrain" }
    },
    "pros": [], "cons": [], "unknowns": [],
    "comparison": "Against the one the user is considering.",
    "message": { "language": "PT", "text": "Ready to paste." }
  }]
}
```

- Verdicts: `recommend`, `consider`, `reject`, `gone`. Only the first two need photos and scores.
- A score is 0 to 10. Use `null` when you do not know. The script calculates the total and counts an unknown as 4, so never guess to fill a gap.
- `basis` says how you know it: `photo`, `listing`, `offers` (the other offers in this research), `user`, the https address of a source you read, or `assumption`. The report marks an assumption as not confirmed.
- Score `price` against the market only. The script then compares it with the other offers in the report, so a good deal that is also the most expensive choice gets a middle score.
- For an offer found by hand, give `listing` with `title`, `url`, `price`, `currency`, `city`, `country`, `shipping`, `created` (YYYY-MM-DD) and `service`.

## Verify

`verify <topic>` opens every offer meant for the report again, compares it with the stored facts and adds views, favourites and the last update. `report` refuses to run when an offer was not verified in the last 24 hours, or when its price or title changed or it is gone: judge it again. `judge` then uses the new price and title by itself.

Read the output, also when nothing changed, and compare your own sentences with it. Comments, reasons and messages are not checked by the script.

- A listing can have several dates: first published (`created`), last edited or renewed (`refreshed`) and the day the seller joined. Name the one you mean. Never write only "added", and mention the last update when the first date is old.
- A value that looks odd, such as a listing several years old or a price far below the others, needs a look at the page before it goes into the report.
- Where `byHand` is true the site gives no structured facts: compare them with the text yourself.
- A page that could not be opened is marked in the report as not confirmed.

## Generate

`report <topic>` writes two files from `offers.json`:

- `report.html` for the user: photos, filters, sorting by score, publication or last update, weights they can change, seller messages to copy. Their choices stay in their browser. "Copy my choices for the agent" gives text to paste back to you: record it with `seen`.
- `report.md` for agents and note apps, with a link to the HTML file at the top. Obsidian hides HTML files, but the link works there: it asks for confirmation, then opens the browser.

Open the HTML file once and check it before handing it over. Give the user both links. Never edit either file by hand: the next `report` overwrites them.

The HTML file loads photos from `data/photos` beside it, so move or share the whole topic folder.
