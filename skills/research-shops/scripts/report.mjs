// Checks the agent's judgements and turns them into report.md (for agents) and report.html (for the user).
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const VERDICTS = ['recommend', 'consider', 'reject', 'gone'];
// Where a score comes from: something seen, or a page that says so. Anything else is an assumption and is shown as one.
export const BASIS = ['photo', 'listing', 'offers', 'user', 'assumption'];
export const photoFolder = key => key.replace(/[^\w.-]/g, '_');
const shown = o => o.verdict === 'recommend' || o.verdict === 'consider';
// First ask whether it is still for sale, then ask about it, and offer a price only after the answers.
export const MESSAGE_STEPS = { availability: 'Is it still available?', questions: 'Questions about it', offer: 'Price offer, only after the answers' };
export const sellerMessages = o => (Array.isArray(o.messages) ? o.messages : o.message?.text ? [{ step: 'questions', ...o.message }] : []).filter(m => m?.text);
// Extras the user needs for their goals, priced in the report currency. The total says what the item really costs.
export const addOnTotal = o => (o.addOns ?? []).reduce((sum, a) => sum + (typeof a.price === 'number' ? a.price : 0), 0);

const EUROPE = 'AD AL AT BA BE BG CH CY CZ DE DK EE ES FI FR GB GR HR HU IE IS IT LI LT LU LV MC MD ME MK MT NL NO PL PT RO RS SE SI SK SM UA'.split(' ');
const plain = s => String(s ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/ł/gi, 'l').toLowerCase().trim();

// Levels for a user who saved only where they are. `places` in the settings or the brief replaces them.
export function defaultPlaces({ country, city, regions = [] } = {}) {
  if (!country) return [];
  const near = [...new Set([city, ...regions].filter(Boolean))];
  return [
    ...(near.length ? [{ label: `${city ?? regions[0]} area`, countries: [country], regions, cities: city ? [city] : [], score: 10, visit: true }] : []),
    { label: country, countries: [country], score: 7 },
    ...(EUROPE.includes(country) ? [{ label: 'Europe', countries: ['EUROPE'], score: 4 }] : []),
    { label: 'Elsewhere', countries: ['*'], score: 1 },
  ];
}

// The first of the user's location levels that fits, best first. A level without regions and cities covers its whole countries.
export function placeOf(listing, places = []) {
  if (!listing.country) return null;
  const i = places.findIndex(p => {
    const country = !p.countries || p.countries.some(c => c === '*' || c === listing.country || (c === 'EUROPE' && EUROPE.includes(listing.country)));
    const local = !p.regions && !p.cities || (p.regions ?? []).some(r => plain(r) === plain(listing.region)) || (p.cities ?? []).some(c => plain(c) === plain(listing.city));
    return country && local;
  });
  return i < 0 ? null : { level: i + 1, label: places[i].label, score: places[i].score, visit: Boolean(places[i].visit), ...(typeof places[i].pickup === 'number' ? { pickup: places[i].pickup } : {}) };
}

// Pickup only, where neither the user nor someone they know can go, is not an option. An unknown place or unknown shipping is a question for the seller.
export const reachable = (listing, place) => listing.shipping !== false || !place || place.visit || typeof place.pickup === 'number';

// The script scores the criterion called "location", so it is the same for every offer.
export function locationScore(listing, place, shop = false) {
  if (!place) return { score: null, why: 'location unknown' };
  // A new item from a shop can be returned, so seeing it first matters much less.
  if (shop && listing.shipping !== false) return { score: Math.max(place.score, 8), why: `${place.label}: new, from a shop, delivered` };
  if (place.visit) return { score: place.score, why: `${place.label}: you can see it before paying` };
  if (listing.shipping === false && typeof place.pickup === 'number') return { score: place.pickup, why: `${place.label}: pickup only, but someone can collect and check it` };
  if (listing.shipping === false) return { score: place.score / 2, why: `${place.label}: pickup only` };
  return { score: place.score, why: `${place.label}: ${listing.shipping ? 'ships, but you cannot check it first' : 'ask about shipping'}` };
}

// The agent scores "price" against the market. A good deal can still be the most expensive choice, so half of the
// final score compares the price with the other offers in the report: 10 for the cheapest, 2 for the most expensive.
export function priceScore(score, price, prices) {
  const known = prices.filter(p => typeof p === 'number'), low = Math.min(...known), high = Math.max(...known);
  if (!score || typeof score.score !== 'number' || typeof price !== 'number' || known.length < 2 || low === high) return score;
  const cost = Math.round((10 - 8 * (price - low) / (high - low)) * 10) / 10;
  return { ...score, score: Math.round((score.score + cost) * 5) / 10, why: `${score.why} (deal ${score.score}, cost against the other offers here ${cost})` };
}

// Weighted average, 0-10. An unknown criterion (null) counts as 4: a risk, so it must not lift an offer above a checked one.
// Also runs in the browser, so keep it free of outside references.
export function total(scores, criteria) {
  let sum = 0, known = 0, all = 0;
  for (const c of criteria) {
    const s = scores?.[c.id]?.score;
    all += c.weight;
    sum += (typeof s === 'number' ? s : 4) * c.weight;
    if (typeof s === 'number') known += c.weight;
  }
  return { score: known ? Math.round((sum / all) * 10) / 10 : null, known: all ? Math.round((known / all) * 100) : 0 };
}

// Why a judged offer stays in offers.json and out of the report, or null when it belongs there.
export function leftOut(o, minQuality = 5) {
  if (!shown(o)) return o.verdict === 'gone' ? 'no longer available' : 'rejected';
  if (o.compares) return 'a comparison site, not a shop';
  if (!o.model) return 'maker and model not identified';
  if (!reachable(o.listing, o.place)) return 'pickup only, too far';
  if (o.shop && o.live && o.live.status !== 'ok') return 'shop page could not be checked';
  return typeof o.scores?.quality?.score === 'number' && o.scores.quality.score < minQuality ? 'low quality' : null;
}

// Returns what is missing. `final` adds what only an offer in the report needs: photos, and quality looked up at a source.
export function problems(offer, criteria, photoCount, final = false) {
  const p = [];
  const text = v => typeof v === 'string' && v.trim().length > 0;
  if (!VERDICTS.includes(offer.verdict)) p.push(`verdict must be one of ${VERDICTS.join(', ')}`);
  if (!text(offer.comment)) p.push('comment: say in your own words why');
  if (!offer.listing?.title || !/^https:\/\//.test(offer.listing?.url ?? '')) p.push('listing: title and https url are unknown, add them under "listing"');
  if (!shown(offer)) return p;
  for (const m of offer.messages ?? []) if (!MESSAGE_STEPS[m?.step] || !text(m?.text)) p.push(`messages: each needs "step" (${Object.keys(MESSAGE_STEPS).join(', ')}) and "text"`);
  if (offer.included !== undefined && !(Array.isArray(offer.included) && offer.included.every(text))) p.push('included: a list of what comes with the item, as text');
  for (const a of offer.addOns ?? []) if (!text(a?.item) || !(a.price === null || typeof a.price === 'number')) p.push('addOns: each needs "item" and a "price" in the report currency, or null when unknown');
  if (offer.model !== null && !text(offer.model)) p.push('model: maker and model with how you know them, or null when you cannot identify it');
  if (final && !photoCount && offer.listing?.photos !== 0) p.push('photos: download and look at them first');
  for (const c of criteria) {
    if (c.id === 'location') continue;
    const s = offer.scores?.[c.id];
    if (!s || !text(s.why) || !(s.score === null || (typeof s.score === 'number' && s.score >= 0 && s.score <= 10))) p.push(`scores.${c.id}: give 0-10, or null when unknown, with a reason in "why"`);
    else if (s.score !== null && !BASIS.includes(s.basis) && !/^https:\/\//.test(s.basis ?? '')) p.push(`scores.${c.id}.basis: ${BASIS.join(', ')} or the https address of the source`);
    else if (final && c.id === 'quality' && s.score !== null && !/^https:\/\//.test(s.basis)) p.push('scores.quality.basis: look up reviews or owners\' reports and give the https address, or score null when there are none');
  }
  return p;
}

// Compares the judged facts with the live page. `judgeAgain` means the judgement no longer fits the offer.
export function compare(listing, live) {
  const day = v => (v ? String(v).slice(0, 10) : v), changes = [];
  // "Pickup only" often stands only in the description, where the judge read it. The site's own flag must not undo that.
  const pickup = listing.shipping === false;
  for (const [name, read] of [['title', v => v], ['price', v => v], ['currency', v => v], ['city', v => v], ...(pickup ? [] : [['shipping', v => v]]), ['created', day]]) {
    const was = read(listing[name] ?? null), now = read(live[name] ?? null);
    if (was !== null && now !== null && was !== '' && now !== '' && was !== now) changes.push(`${name}: ${was} -> ${now}`);
  }
  if (live.active === false) changes.push('no longer active');
  if (live.reserved) changes.push('reserved');
  const fresh = Object.fromEntries(['refreshed', 'views', 'favourites', 'shipping', 'reserved', 'seller', 'rating', 'ratings', 'soldBy', 'delivery'].filter(k => (['soldBy', 'delivery'].includes(k) ? k in live : live[k] !== null && live[k] !== undefined) && !(k === 'shipping' && pickup)).map(k => [k, live[k]]));
  // Kept apart until the offer is judged again: the scores still describe the old price.
  const now = Object.fromEntries(['title', 'price', 'currency'].filter(k => live[k] !== null && live[k] !== undefined && live[k] !== '').map(k => [k, live[k]]));
  return { changes, now, judgeAgain: live.active === false || changes.some(c => /^(title|price|currency): /.test(c)), listing: { ...listing, created: listing.created ?? live.created ?? null, ...fresh } };
}

// Why the report cannot be written yet. A page that could not be opened does not stop it, but is shown in the report.
export function unverified(offers, now = Date.now()) {
  return offers.filter(shown).flatMap(o => (!o.live || now - Date.parse(o.live.at) > 24 * 3600e3 ? [`${o.key}: not verified in the last 24 hours`]
    : o.live.byHand && o.shop && !o.confirmed ? [`${o.key}: the shop page gives no structured price. Read it and judge again with "confirmed": the price and stock you saw`]
    : o.live.judgeAgain ? [`${o.key}: judge it again, ${o.live.changes.join('; ')}`] : []));
}

export function rank(offers, criteria) {
  const order = o => (shown(o) ? 0 : 1);
  return offers.map(o => ({ ...o, total: total(o.scores, criteria) }))
    .sort((a, b) => order(a) - order(b) || (b.total.score ?? -1) - (a.total.score ?? -1) || String(b.listing.created ?? '').localeCompare(String(a.listing.created ?? '')));
}

export function inCurrency(listing, currency, rates = {}) {
  if (typeof listing.price !== 'number') return null;
  if (!listing.currency || listing.currency === currency) return listing.price;
  const rate = rates[listing.currency];
  return rate ? Math.round(listing.price * rate) : null;
}

const cell = v => String(v ?? '').replace(/\s+/g, ' ').replace(/[\\|[\]<>*_`]/g, '\\$&').trim();
const where = l => [l.city, l.country].filter(Boolean).join(', ');
const price = (o, currency) => (o.listing.price === null || o.listing.price === undefined ? 'no price' : `${o.listing.price} ${o.listing.currency ?? ''}${o.listing.currency !== currency && o.converted ? ` (${o.converted} ${currency})` : ''}`.trim());
const dates = l => [l.created ? `first published ${l.created.slice(0, 10)}` : 'publication date unknown', l.refreshed && `last updated ${l.refreshed.slice(0, 10)}`].filter(Boolean).join(', ');
const interest = l => [typeof l.views === 'number' && `${l.views} views`, typeof l.favourites === 'number' && `${l.favourites} favourites`].filter(Boolean).join(', ');
const ship = l => (l.shipping === true ? 'ships' : l.shipping === false ? 'pickup only' : 'shipping unknown');

export function toMarkdown(r) {
  const best = r.offers;
  const basis = s => (s.basis === 'assumption' ? ' **Not confirmed.**' : /^https:/.test(s.basis ?? '') ? ` ([source](<${s.basis}>))` : '');
  const list = (name, items) => (items?.length ? [`- ${name}: ${items.map(cell).join('; ')}`] : []);
  const out = [`# ${cell(r.title)}`, '', `**[Open the interactive report](report.html)** - photos, filters, sorting. Generated ${r.generated}; change \`offers.json\` with \`judge\`, not this file.`, ''];
  if (r.needsUser?.length) out.push('## Needs you', '', ...r.needsUser.map(n => `- ${cell(n)}`), '');
  if (r.neededBy) out.push(`Needed by ${cell(r.neededBy)}: delivery time counts.`, '');
  if (r.summary) out.push(r.summary.trim(), '');
  out.push('## Ranking', '', '| Score | Offer | Price | Where | First published | Updated | Views |', '|---|---|---|---|---|---|---|');
  for (const o of best) out.push(`| ${o.total.score ?? '?'} | [${cell(o.listing.title)}](<${o.listing.url}>) | ${cell(price(o, r.currency))} | ${cell(where(o.listing))}${o.place ? ` (${cell(o.place.label)})` : ''}, ${ship(o.listing)} | ${o.listing.created?.slice(0, 10) ?? 'unknown'} | ${o.listing.refreshed?.slice(0, 10) ?? 'unknown'} | ${o.listing.views ?? 'unknown'} |`);
  if (!best.length) out.push('| | Nothing qualifies | | | | | |');
  for (const o of best) {
    out.push('', `## ${o.total.score ?? '?'}/10 ${cell(o.listing.title)}`, '', `\`${o.key}\`, ${o.verdict}. ${cell(o.model)}. ${[dates(o.listing), interest(o.listing), o.listing.reserved && 'RESERVED', o.live?.status === 'ok' ? `live page checked ${o.live.at.slice(0, 10)}` : `live page NOT confirmed: ${o.live?.status}`].filter(Boolean).join(', ')}`, '', cell(o.comment), '');
    out.push(...r.criteria.map(c => `- ${cell(c.label)} ${o.scores[c.id].score ?? 'unknown'}: ${cell(o.scores[c.id].why)}${basis(o.scores[c.id])}`));
    out.push(...list('For', o.pros), ...list('Against', o.cons), ...list('Ask or check', o.unknowns), ...list('Compared', o.comparison ? [o.comparison] : []));
    out.push(...list('In the box', o.included));
    if (o.addOns?.length) out.push(`- To add: ${o.addOns.map(a => `${cell(a.item)} (${typeof a.price === 'number' ? `${a.price} ${r.currency}` : 'price unknown'})`).join('; ')}. Total with these: ${typeof o.converted === 'number' ? `${Math.round(o.converted + addOnTotal(o))} ${r.currency}` : 'unknown'}${o.addOns.some(a => typeof a.price !== 'number') ? ', not counting unknown prices' : ''}.`);
    for (const m of sellerMessages(o)) out.push('', `Message ${Object.keys(MESSAGE_STEPS).indexOf(m.step) + 1}, ${MESSAGE_STEPS[m.step] ?? m.step} (${cell(m.language)}):`, '', ...m.text.trim().split('\n').map(l => `> ${l}`));
  }
  if (r.leftOut?.length) out.push('', `${r.leftOut.length} more judged offers, with the reason each was left out, are in \`offers.json\` and at the end of the HTML report.`);
  out.push('', '## How it was scored', '', `Weights: ${r.criteria.map(c => `${cell(c.label)} ${c.weight}`).join(', ')}. An unknown criterion counts as 4, because it is a risk.`);
  if (r.coverage) out.push('', r.coverage.trim());
  return `${out.join('\n')}\n`;
}

const esc = v => String(v ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
const safeUrl = u => (/^https?:\/\//.test(u ?? '') ? u : null);

// A side-by-side page of example results, so the user sees what each option gives at the same settings.
// `image(item)` returns the local path of the item's picture, or null when there is none.
export function toGallery(m, image) {
  const columns = m.columns ?? [];
  const card = it => {
    const src = image(it), link = safeUrl(it.source);
    return `<article class="card">${src ? `<a href="${esc(src)}"><img src="${esc(src)}" alt="${esc(it.caption)}" loading="lazy"></a>` : '<p class="none">No picture</p>'}`
      + `<p><strong>${esc(it.caption)}</strong></p>${it.setting ? `<p class="setting">${esc(it.setting)}</p>` : ''}${it.kind ? `<p><span class="badge">${esc(it.kind)}</span></p>` : ''}`
      + `<p class="by">${esc([it.author, it.note].filter(Boolean).join(' · '))}${link ? ` · <a href="${esc(link)}" rel="noopener noreferrer">Source</a>` : ''}</p></article>`;
  };
  const row = r => `<div class="row"><h3>${esc(r.label)}</h3><div class="cols" style="--n:${Math.max(columns.length, 1)}">${columns.map((c, i) => `<div><h4>${esc(c)}</h4>${(r.cells?.[i] ?? []).length ? r.cells[i].map(card).join('') : `<p class="none">${esc(m.empty ?? 'No example found')}</p>`}</div>`).join('')}</div></div>`;
  return `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>${esc(m.title)}</title><style>
body{font:16px/1.5 system-ui,sans-serif;margin:0 auto;max-width:1200px;padding:16px;background:#fff;color:#222}
@media (prefers-color-scheme:dark){body{background:#15171c;color:#e6e6e6}.card{background:#1f232b!important;border-color:#333!important}a{color:#8ab4ff}}
.cols{display:grid;grid-template-columns:repeat(var(--n),minmax(0,1fr));gap:16px}@media (max-width:700px){.cols{grid-template-columns:minmax(0,1fr)}}
.card{border:1px solid #ddd;border-radius:8px;padding:10px;margin-bottom:12px;background:#fafafa}.card img{width:100%;height:auto;border-radius:6px;display:block}
.none{color:#888;font-style:italic}.badge{background:#3b6ea5;color:#fff;border-radius:4px;padding:1px 6px;font-size:.85em}.setting{font-weight:600}.by{font-size:.9em;color:#888}
.intro p{max-width:75ch}section{border-top:1px solid #8884;margin-top:24px}</style></head><body>
<h1>${esc(m.title)}</h1><div class="intro">${(m.intro ?? []).map(p => `<p>${esc(p)}</p>`).join('')}</div>
${(m.sections ?? []).map(s => `<section><h2>${esc(s.title)}</h2>${s.note ? `<p>${esc(s.note)}</p>` : ''}${(s.rows ?? []).map(row).join('')}</section>`).join('\n')}
</body></html>
`;
}

export function toHtml(r) {
  const template = fs.readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'assets', 'report.html'), 'utf8');
  // Functions as replacements, because listing text may contain "$&". Escaping "<" keeps it from closing the script element.
  return template.replace('/*TOTAL*/', () => total.toString())
    .replace('/*DATA*/', () => JSON.stringify(r).replace(/</g, '\\u003c'));
}
