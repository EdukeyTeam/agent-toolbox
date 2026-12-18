# Judging and the report

Search wide, report narrow. Judge everything that could fit and keep it in `offers.json`, but show the user only the offers worth their time: the report takes the best 15 (`top` in `brief.json`, or `--top`). Search results are raw material: sites add loosely related offers, sellers mislabel things, and rules let noise through.

## Before judging

Read the title, price and description of every candidate and give it a first score from those. Then, for the shortlist only:

1. Open it with `details`: is it still for sale, at the same price, and what do the dates mean?
2. Run `photos <topic>` and look at all photos. The maker and model are often there when the text lacks them: on a plate, box, manual or receipt, or in a shop screenshot. Crop, enlarge and rotate until you can read it. Only the seller's photos belong in `data/photos`; keep your own screenshots and crops elsewhere. A contact sheet or screenshot from the seller stays, because it can show accessories no other photo does.
3. Check claims against the photos: a "Japanese" item may have a "Made in China" plate.
4. Look up a fair price, and [quality and reviews](#quality-and-reviews) for the exact model.

`consider` means you would suggest it to a friend with these requirements. Use `reject` for the rest and say why: a deal breaker, poor quality, a false description, or clearly worse than another offer at a similar price. A nearby or cheap item is not interesting for that alone.

The script also keeps these out of the report and says so: an unknown maker or model, quality below `minQuality` (5), a comparison site, a shop page that could not be checked, and pickup only where nobody can go. They stay in `offers.json`, and the HTML report names them in one closed list, so nothing the user saw before disappears without a reason. When they criticise an offer, correct its scores and comment.

**Compare new with second-hand.** When the user accepts both, the report needs judged offers of each: search shops and a price comparison site as well as classifieds, and include the best new items in the same price range. Say how many new offers you found and judged; a search whose results nobody judged does not count.

## Facts

Most wrong reports come from sentences that sound like facts and were never checked.

- Claims about what an item can or cannot do, such as "does not fit", "phone only" or "no spare parts", need a source for that exact model. Parts that look limiting can often be replaced or unscrewed. Without a source, write it as a question under `unknowns` and use `assumption`.
- Results from another agent are leads too: open every link before you pass it on, and see [delegating research](delegation.md) for how to brief them.
- A search summary is a lead. Open the page it names with `details <url>`, which uses Chrome when a plain request is refused; when you cannot, say that the claim comes from a summary.
- Look at each accessory at full size and read its marking before you count or name it.
- Read what the user already has, such as earlier research, and check both it and your own claim when they disagree.
- A missing feature the user needs must cost an offer many points, however good the price is. When the user gives a reason against an offer, add it to `requirements.md` and apply it to the other offers.

- Ask whether each number makes sense before you use it: compare it with a similar item, the photos and the maker's data. A weight, size, age or price far from similar items is a question to look up, not a fact. Sites also show numbers that describe something else. Wallapop's "up to 20 kg" is the parcel class the seller chose, for example, not the item's weight.
- What you do not know has no score. Never give a middle score to something unidentified: use `null`.

### Shops and comparison sites

A price comparison site is a lead. Its price and stock are often out of date, so `judge` refuses it. Open the shop it names with `details`, and judge the shop's own page: the price for delivery to the user, delivery cost, stock and who sells it. If the shop cannot be opened after every route in "Try harder", do not show its price; tell the user what you could not check.

For a shop without its own entry in the script, add `"shop": true` to `listing`. When `verify` finds no structured price or stock there, read the page and add `"confirmed": "129 EUR, in stock"` to the offer.

## Quality and reviews

Two items with the same specification can differ greatly. Size, power or capacity says what an item could do; materials, workmanship and tolerances decide what it does. So give every research a criterion with the id `quality`, about a fifth of the total, unless the user does not want it.

Look it up for the shortlist, not for every offer:

1. Find who really makes it and where it stands in that maker's range. A known brand can sell a cheap line made elsewhere, and an unknown brand can be a renamed good product.
2. Read independent tests and owners' reports for the exact model, in specialist forums and in other languages too. Look for repeated defects, weak parts and what owners replaced. Shop ratings help only with many votes, and mostly tell whether beginners were satisfied. For an old or rare item use the same maker's sister models, and say so.
3. Score all shortlisted items on one scale: 9 outstanding for its kind, 7 good, 5 ordinary but usable, 3 poor. Put two items side by side and ask whether you would defend the same score for both, in this criterion and in the ones about performance. An old quality item and a new budget one with equal specifications rarely deserve it.
4. Reviews add to what the specifications say; they never replace it. A review of a brand or a series is not about the exact model, and one score taken from it erases real differences. Two telescopes of one maker with different focal lengths, or two bikes of one series with different groupsets, keep a difference in the criteria those specifications affect. When you change scores from a review, start from the earlier score and its reason, and write in `why` what the review changed and what the specification still says. `judge` lists each replaced score under `replaced`, and under `evened` the offers that differed in a criterion and now share one score: read both and justify or correct them.
5. `basis` must be the address of a page you opened. Found nothing? Score `null` and write what you tried.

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

The first level that fits counts. `visit` marks places where the user can see the item. Where family or friends can collect it, add `pickup` with the score for a pickup-only offer, for example `{ "label": "Sevilla, family", "cities": ["Sevilla"], "score": 7, "pickup": 6 }`, above the level for the whole country.

Anywhere else an offer that is pickup only is left out: nobody crosses a country for a 100 EUR item. For something worth the trip, such as a car, set `"pickupAnywhere": true` in `brief.json`; such an offer then gets half the score.

`run` lists the nearest candidates first. Read all of those before you reject them: a good offer nearby can beat a better one far away. When sellers write "pickup only" in the description, set `"shipping": false` in `listing`; the sites do not always say so.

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
    "model": "Acme Tourer 500, read on the frame in photo 3",
    "comment": "Your own judgement in two or three sentences.",
    "scores": {
      "price": { "score": 8, "why": "150 EUR, similar ones sell for about 220", "basis": "https://example.com/sold-prices" },
      "quality": { "score": null, "why": "no photo of the drivetrain" }
    },
    "pros": [], "cons": [], "unknowns": [],
    "comparison": "Against the one the user is considering.",
    "included": ["what comes with it, as the listing or photos show"],
    "addOns": [{ "item": "what the user must add for their goal", "price": 40, "why": "reason" }],
    "messages": [
      { "step": "availability", "language": "PT", "text": "Is it still available?" },
      { "step": "questions", "language": "PT", "text": "What you could not see." },
      { "step": "offer", "language": "PT", "text": "Only after the answers." }
    ]
  }]
}
```

- Verdicts: `recommend`, `consider`, `reject`, `gone`. Only the first two need `model` and scores, and only the shortlist needs photos.
- `model` is the maker and model and how you know it, or `null` when you could not identify it.
- To add something later, send the key with only the new fields. Scores you leave out stay as they were. A score you send replaces the earlier one, with its reason: keep what the earlier reason knew.
- A score is 0 to 10. Use `null` when you do not know. The script calculates the total and counts an unknown as 4, so never guess to fill a gap.
- `basis` says how you know it: `photo`, `listing`, `offers` (the other offers in this research), `user`, the https address of a source you read, or `assumption`. The report marks an assumption as not confirmed.
- Score `price` against the market only. The script then compares it with the other offers in the report, so a good deal that is also the most expensive choice gets a middle score.
- `included` and `addOns` show the real cost: what the item does with only what is in the box, what the user must add for their goal, and the total. Price add-ons in the report currency; use `null` when the price is unknown.
- `messages` go in steps: `availability` first, `questions` once it is confirmed, and `offer` only after the answers. Never negotiate before the seller confirms the item is still for sale. The older single `message` still works and is shown as questions.
- Put the date the user needs the item by in `brief.json` as `neededBy`; the report shows it, and an offer that cannot arrive in time is a `reject`.
- For an offer found by hand, give `listing` with `title`, `url`, `price`, `delivery` when it is extra, `currency`, `city`, `country`, `shipping`, `created` (YYYY-MM-DD) and `service`.

## Verify

`verify <topic>` opens every shortlisted offer again, compares it with the stored facts and adds views, favourites and the last update. `report` refuses to run when an offer was not verified in the last 24 hours, or when its price or title changed or it is gone: judge it again. `judge` then uses the new price and title by itself.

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

## Gallery

`gallery <topic> <manifest.json>` writes `gallery.html` beside the report: real examples of what each option gives, side by side at the same settings, such as photos through two telescopes at the same magnification or sample shots from two cameras at the same focal length. It downloads each picture once into `data/gallery/` and keeps pages that refuse the download as cards without a picture.

```json
{
  "title": "What to expect: 60 mm refractor or 150 mm reflector",
  "intro": ["Each row compares the same magnification.", "Photos belong to their authors; for private viewing only."],
  "columns": ["60 mm refractor", "150 mm reflector"],
  "empty": "No example at this setting",
  "sections": [{
    "title": "Jupiter", "note": "What the eye sees compared with the photos.",
    "rows": [{ "label": "Medium, 50-100x",
      "cells": [
        [{ "image": "https://example.com/a.jpg", "caption": "Tasco 60/800", "setting": "80x", "kind": "Phone, single shot", "author": "name", "source": "https://example.com/post" }],
        []
      ] }]
  }]
}
```

- One row per setting. A comparison of different settings side by side misleads; leave a cell empty instead.
- Label processed or stacked images: they look better than the eye or a single shot.
- `image` is an https address or a file inside the topic folder. Look at every picture before it goes in.
