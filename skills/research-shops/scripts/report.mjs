// Checks the agent's judgements and turns them into report.md (for agents) and report.html (for the user).
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const VERDICTS = ['recommend', 'consider', 'reject', 'gone'];
export const photoFolder = key => key.replace(/[^\w.-]/g, '_');
const shown = o => o.verdict === 'recommend' || o.verdict === 'consider';

// Weighted average of the known scores, 0-10. Unknown criteria (null) are left out instead of counting as zero.
// Also runs in the browser, so keep it free of outside references.
export function total(scores, criteria) {
  let sum = 0, known = 0, all = 0;
  for (const c of criteria) {
    const s = scores?.[c.id]?.score;
    all += c.weight;
    if (typeof s === 'number') { sum += s * c.weight; known += c.weight; }
  }
  return { score: known ? Math.round((sum / known) * 10) / 10 : null, known: all ? Math.round((known / all) * 100) : 0 };
}

// Returns what is missing before an offer may be shown to the user.
export function problems(offer, criteria, photoCount) {
  const p = [];
  const text = v => typeof v === 'string' && v.trim().length > 0;
  if (!VERDICTS.includes(offer.verdict)) p.push(`verdict must be one of ${VERDICTS.join(', ')}`);
  if (!text(offer.comment)) p.push('comment: say in your own words why');
  if (!offer.listing?.title || !/^https:\/\//.test(offer.listing?.url ?? '')) p.push('listing: title and https url are unknown, add them under "listing"');
  if (!shown(offer)) return p;
  if (!/^\d{4}-\d\d-\d\d$/.test(offer.checked ?? '')) p.push('checked: open the offer, confirm it is still active and give the date');
  if (!photoCount && offer.listing?.photos !== 0) p.push('photos: download and look at them first');
  for (const c of criteria) {
    const s = offer.scores?.[c.id];
    if (!s || !text(s.why) || !(s.score === null || (typeof s.score === 'number' && s.score >= 0 && s.score <= 10))) p.push(`scores.${c.id}: give 0-10, or null when unknown, with a reason in "why"`);
  }
  return p;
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
const place = l => [l.city, l.country].filter(Boolean).join(', ');
const price = (o, currency) => (o.listing.price === null || o.listing.price === undefined ? 'no price' : `${o.listing.price} ${o.listing.currency ?? ''}${o.listing.currency !== currency && o.converted ? ` (${o.converted} ${currency})` : ''}`.trim());
const ship = l => (l.shipping === true ? 'ships' : l.shipping === false ? 'pickup only' : 'shipping unknown');

export function toMarkdown(r) {
  const best = r.offers.filter(shown), rest = r.offers.filter(o => !shown(o));
  const list = (name, items) => (items?.length ? [`- ${name}: ${items.map(cell).join('; ')}`] : []);
  const out = [`# ${cell(r.title)}`, '', `**[Open the interactive report](report.html)** - photos, filters, sorting. Generated ${r.generated}; change \`offers.json\` with \`judge\`, not this file.`, ''];
  if (r.needsUser?.length) out.push('## Needs you', '', ...r.needsUser.map(n => `- ${cell(n)}`), '');
  if (r.summary) out.push(r.summary.trim(), '');
  out.push('## Ranking', '', '| Score | Offer | Price | Where | Added |', '|---|---|---|---|---|');
  for (const o of best) out.push(`| ${o.total.score ?? '?'} | [${cell(o.listing.title)}](<${o.listing.url}>) | ${cell(price(o, r.currency))} | ${cell(place(o.listing))}, ${ship(o.listing)} | ${o.listing.created?.slice(0, 10) ?? 'unknown'} |`);
  if (!best.length) out.push('| | Nothing qualifies | | | |');
  for (const o of best) {
    out.push('', `## ${o.total.score ?? '?'}/10 ${cell(o.listing.title)}`, '', `\`${o.key}\`, ${o.verdict}, checked ${o.checked}`, '', cell(o.comment), '');
    out.push(...r.criteria.map(c => `- ${cell(c.label)} ${o.scores[c.id].score ?? 'unknown'}: ${cell(o.scores[c.id].why)}`));
    out.push(...list('For', o.pros), ...list('Against', o.cons), ...list('Ask or check', o.unknowns), ...list('Compared', o.comparison ? [o.comparison] : []));
    if (o.message?.text) out.push('', `Message (${cell(o.message.language)}):`, '', ...o.message.text.trim().split('\n').map(l => `> ${l}`));
  }
  if (rest.length) out.push('', '## Judged and left out', '', ...rest.map(o => `- [${cell(o.listing.title)}](<${o.listing.url}>), ${cell(price(o, r.currency))}: ${o.verdict === 'gone' ? 'no longer available. ' : ''}${cell(o.comment)}`));
  out.push('', '## How it was scored', '', `Weights: ${r.criteria.map(c => `${cell(c.label)} ${c.weight}`).join(', ')}. Unknown criteria are left out of the average.`);
  if (r.coverage) out.push('', r.coverage.trim());
  return `${out.join('\n')}\n`;
}

export function toHtml(r) {
  const template = fs.readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'assets', 'report.html'), 'utf8');
  // Functions as replacements, because listing text may contain "$&". Escaping "<" keeps it from closing the script element.
  return template.replace('/*TOTAL*/', () => total.toString())
    .replace('/*DATA*/', () => JSON.stringify(r).replace(/</g, '\\u003c'));
}
