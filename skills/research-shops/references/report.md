# Judging and the report

The report holds only offers you checked yourself. Search results are raw material: sites add loosely related offers, sellers mislabel things, and rules let noise through.

## Before judging

Read the title, price and description of every candidate, and look at the first photo when the title is vague. Then, for each offer that could qualify:

1. Open it with `details` and confirm it is still active at the same price.
2. Download the photos and look at all of them.
3. Check claims against the photos: a "Japanese" item may have a "Made in China" plate.
4. Look up a fair price.

Show the few offers worth the user's time, usually 3 to 10. Add near misses as `reject` only when the user would otherwise wonder why they are missing.

## Criteria

Agree these with the user at the start and store them in `brief.json`: 3 to 7 criteria with `id`, `label`, `weight` and `hint`. Deal breakers are not criteria. An offer that has one is a `reject`.

Set `currency`, and in `rates` today's rate for each other currency, for example `{ "PLN": 0.2247 }` for EUR.

## Judge

Write a JSON file and run `judge <topic> <file>`. It merges into `offers.json`, records the verdicts in `seen`, and saves nothing until every offer is complete. Title, price, place and date come from the search, so add `listing` only for what is missing or wrong there.

```json
{
  "title": "Used road bikes, December 2026",
  "summary": "Ask about the steel one first.",
  "coverage": "Which services and phrases were searched, and what was not.",
  "needsUser": [],
  "offers": [{
    "key": "olx.pt:123",
    "verdict": "recommend",
    "checked": "2026-12-17",
    "comment": "Your own judgement in two or three sentences.",
    "scores": {
      "price": { "score": 8, "why": "150 EUR, similar ones sell for about 220" },
      "quality": { "score": null, "why": "no photo of the drivetrain" }
    },
    "pros": [], "cons": [], "unknowns": [],
    "comparison": "Against the one the user is considering.",
    "message": { "language": "PT", "text": "Ready to paste." }
  }]
}
```

- Verdicts: `recommend`, `consider`, `reject`, `gone`. Only the first two need `checked`, photos and scores.
- A score is 0 to 10. Use `null` when you do not know. The script calculates the total and leaves unknown criteria out, so never guess to fill a gap.
- For an offer found by hand, give `listing` with `title`, `url`, `price`, `currency`, `city`, `country`, `shipping`, `created` (YYYY-MM-DD) and `service`.

## Generate

`report <topic>` writes two files from `offers.json`:

- `report.html` for the user: photos, filters, sorting by score or date, weights they can change, seller messages to copy. Their choices stay in their browser. "Copy my choices for the agent" gives text to paste back to you: record it with `seen`.
- `report.md` for agents and note apps, with a link to the HTML file at the top. Obsidian hides HTML files, but the link works there: it asks for confirmation, then opens the browser.

Open the HTML file once and check it before handing it over. Give the user both links. Never edit either file by hand: the next `report` overwrites them.

The HTML file loads photos from `data/photos` beside it, so move or share the whole topic folder.
