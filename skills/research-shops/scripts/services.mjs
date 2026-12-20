// Service definitions and pure parsers. Every parser returns the same listing shape, so
// deduplication, filtering and monitoring never need to know where a listing came from.

export const decode = (s = '') => String(s)
  .replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCodePoint(parseInt(h, 16)))
  .replace(/&#(\d+);/g, (_, d) => String.fromCodePoint(Number(d)))
  .replace(/&([a-z])(acute|grave|circ|tilde|uml|cedil|ring);/gi, (_, c, mark) => (c + { acute: '\u0301', grave: '\u0300', circ: '\u0302', tilde: '\u0303', uml: '\u0308', cedil: '\u0327', ring: '\u030a' }[mark.toLowerCase()]).normalize('NFC'))
  .replace(/&nbsp;/g, ' ').replace(/&quot;/g, '"').replace(/&#39;|&apos;/g, "'")
  .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&raquo;/g, '»').replace(/&amp;/g, '&');

export const stripHtml = (s = '') => decode(String(s)
  .replace(/<(script|style|noscript)\b[\s\S]*?<\/\1>/gi, ' ')
  .replace(/<br\s*\/?>|<\/p>|<\/li>|<\/h\d>/gi, '\n').replace(/<[^>]+>/g, ' '))
  .replace(/[ \t\u00a0]+/g, ' ').replace(/\s*\n\s*/g, '\n').trim();

export function parsePrice(text) {
  if (typeof text === 'number') return text;
  let s = String(text ?? '').replace(/[^\d.,]/g, '');
  if (!s) return null;
  const last = Math.max(s.lastIndexOf(','), s.lastIndexOf('.'));
  // A separator followed by exactly three digits groups thousands; otherwise it is the decimal mark.
  if (last >= 0 && s.length - last - 1 !== 3) s = `${s.slice(0, last).replace(/[.,]/g, '')}.${s.slice(last + 1)}`;
  else s = s.replace(/[.,]/g, '');
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

// created: first published. refreshed: last edited or renewed. Sites may also give the date the seller joined: never use it here.
const listing = (service, id, rest) => ({
  key: `${service}:${id}`, service, id: String(id), aliases: [], title: '', price: null, currency: null, url: null,
  created: null, refreshed: null, views: null, favourites: null, city: null, region: null, country: null, shipping: null, condition: null,
  description: '', photos: [], ...rest,
});

const jsonScripts = (html, type) => [...html.matchAll(new RegExp(`<script[^>]*${type.replace(/[/+]/g, '\\$&')}[^>]*>([\\s\\S]*?)</script>`, 'g'))]
  .flatMap(m => { try { return [JSON.parse(m[1])]; } catch { return []; } });

// OLX returns at most the stored size however large `s=` is, so request the maximum and keep the real size.
export const olxPhoto = p => {
  const url = typeof p === 'string' ? p : p.link;
  return { url: `${url.split(';s=')[0]};s=4000x4000`, width: p.width ?? null, height: p.height ?? null };
};
const olxShortId = url => /-(ID[\w]+)\.html/.exec(url ?? '')?.[1];

export function parseOlx(json, service) {
  return (json.data ?? []).map(o => {
    const param = key => o.params?.find(p => p.key === key)?.value;
    const short = olxShortId(o.url);
    return listing(service, o.id, {
      aliases: short ? [`${service}:${short}`] : [], title: o.title, url: o.url,
      price: param('price')?.value ?? null, currency: param('price')?.currency ?? null,
      created: o.created_time, refreshed: o.last_refresh_time, city: o.location?.city?.name ?? null,
      region: o.location?.region?.name ?? null, country: service === 'olx.pl' ? 'PL' : 'PT',
      // Without OLX delivery the seller may still post it, so that is unknown, not "pickup only".
      shipping: o.delivery?.rock?.active || null, condition: param('state')?.key ?? null,
      description: stripHtml(o.description), photos: (o.photos ?? []).map(olxPhoto),
    });
  });
}

export function parseOlxPage(html, service) {
  const m = /window\.__PRERENDERED_STATE__\s*=\s*"((?:[^"\\]|\\.)*)"/.exec(html);
  if (!m) return null;
  const ad = JSON.parse(JSON.parse(`"${m[1]}"`)).ad?.ad;
  if (!ad?.id) return null;
  const short = olxShortId(ad.url);
  return listing(service, ad.id, {
    aliases: short ? [`${service}:${short}`] : [], title: ad.title, url: ad.url, active: ad.isActive,
    price: ad.price?.regularPrice?.value ?? parsePrice(ad.price?.displayValue), currency: ad.price?.regularPrice?.currencyCode ?? null,
    created: ad.createdTime, refreshed: ad.lastRefreshTime, city: ad.location?.cityName ?? null, region: ad.location?.regionName ?? null,
    country: service === 'olx.pl' ? 'PL' : 'PT', condition: ad.itemCondition ?? null,
    description: stripHtml(ad.description), photos: (ad.photos ?? []).map(olxPhoto),
  });
}

export function parseWallapop(items) {
  return items.map(i => listing('wallapop', i.id, {
    aliases: /(\d+)$/.test(i.web_slug ?? '') ? [`wallapop:${/(\d+)$/.exec(i.web_slug)[1]}`] : [],
    title: i.title, price: i.price?.amount ?? null, currency: i.price?.currency ?? null,
    url: `https://pt.wallapop.com/item/${i.web_slug}`, created: i.created_at ? new Date(i.created_at).toISOString() : null,
    refreshed: i.modified_at ? new Date(i.modified_at).toISOString() : null, city: i.location?.city ?? null,
    region: i.location?.region ?? null, country: i.location?.country_code ?? null,
    shipping: i.shipping ? Boolean(i.shipping.item_is_shippable && i.shipping.user_allows_shipping) : null,
    reserved: i.reserved?.flag ?? false, description: i.description ?? '',
    photos: (i.images ?? []).map(p => ({ url: p.urls?.big, width: null, height: null })).filter(p => p.url),
  }));
}

// The listing page has no first publication date, but it adds views, favourites and whether the item is sold.
export function parseWallapopPage(html) {
  const props = jsonScripts(html, '__NEXT_DATA__')[0]?.props?.pageProps, i = props?.item;
  if (!i?.id) return null;
  const seller = props.itemSeller;
  const iso = ms => (ms ? new Date(ms).toISOString() : null);
  return listing('wallapop', i.id, {
    title: i.title?.original ?? '', url: `https://pt.wallapop.com/item/${i.slug}`, price: i.price?.cash?.amount ?? null, currency: i.price?.cash?.currency ?? null,
    refreshed: iso(i.modifiedDate), views: i.views ?? null, favourites: i.favorites ?? null, city: i.location?.city ?? null, country: i.location?.countryCode ?? null,
    active: !(i.flags?.sold || i.flags?.expired || i.flags?.onHold), reserved: Boolean(i.flags?.reserved),
    shipping: i.shipping ? Boolean(i.shipping.isItemShippable && i.shipping.isShippingAllowedByUser) : null, condition: i.condition?.value ?? null, parcelClassUpToKg: i.goodsAndFashionInfo?.upToKg ?? null,
    description: i.description?.original ?? '', photos: (i.images ?? []).map(p => ({ url: p.urls?.big, width: null, height: null })).filter(p => p.url),
    seller: seller ? { joined: iso(seller.registerDate), rating: seller.stats?.ratingAverage ?? null, reviews: seller.stats?.counters?.reviews ?? null, sold: seller.stats?.counters?.sold ?? null } : null,
  });
}

export const allegroPhoto = url => ({ url: url.replace(/(allegroimg\.com)\/s\d+(?:x\d+)?\//, '$1/original/'), width: null, height: null });

// A page also shows photos of recommended offers, in sizes up to 480, and banners without a name in the address.
export function allegroGallery(html) {
  const ids = [...html.matchAll(/https:\/\/a\.allegroimg\.com\/s(\d+)(x\d+)?\/([0-9a-f]+\/[0-9a-f]+)(\/[\w-]+)?/g)]
    .filter(([, size, square, , name]) => Number(size) >= 512 && (square || name)).map(m => m[3]);
  return [...new Set(ids)].map(id => `https://a.allegroimg.com/original/${id}`);
}

export function parseAllegro(elements) {
  return elements.filter(e => e.offerId && e.price?.mainPrice).map(e => {
    const param = e.parameters?.find(p => /^stan$/i.test(p.name))?.values?.[0];
    return listing('allegro', e.offerId, {
      title: e.title?.text ?? e.alt ?? '', price: parsePrice(e.price.mainPrice.amount), currency: e.price.mainPrice.currency,
      url: e.url ?? null, country: 'PL', shipping: e.deliveryInfo?.text ? true : null, condition: param ?? null,
      sponsored: Boolean(e.isSponsored), description: (e.parameters ?? []).map(p => `${p.name}: ${p.values?.join(', ')}`).join('; '),
      photos: e.mainThumbnail ? [allegroPhoto(e.mainThumbnail)] : [],
    });
  });
}

export function parseAllegroLokalnie(html) {
  const list = jsonScripts(html, 'application/ld+json').find(d => d['@type'] === 'ItemList');
  return (list?.itemListElement ?? []).map(({ item }) => listing('allegrolokalnie', item.url.split('/').pop(), {
    title: item.name, price: parsePrice(item.offers?.price), currency: item.offers?.priceCurrency ?? null, url: item.url,
    country: 'PL', condition: item.itemCondition?.split('/').pop() ?? null,
    photos: item.image?.url ? [{ url: item.image.url, width: null, height: null }] : [],
  }));
}

export function parseAmazon(html, service) {
  const origin = `https://www.${service}`;
  return html.split('data-component-type="s-search-result"').slice(1).flatMap((block, i, all) => {
    const id = /\/dp\/([A-Z0-9]{10})/.exec(block)?.[1];
    const title = /<h2[^>]*>([\s\S]*?)<\/h2>/.exec(block)?.[1];
    if (!id || !title) return [];
    const price = /class="a-price"[\s\S]*?class="a-offscreen">([^<]+)/.exec(block)?.[1];
    const img = /class="s-image"[^>]*src="([^"]+)"/.exec(block)?.[1];
    return [listing(service, id, {
      title: stripHtml(title), price: price ? parsePrice(decode(price)) : null, currency: price ? 'EUR' : null, country: service.split('.').pop().toUpperCase(), shipping: true, url: `${origin}/dp/${id}`,
      condition: 'new', photos: img ? [{ url: img.replace(/\._[^/]*_\.(\w+)$/, '.$1'), width: null, height: null }] : [],
    })];
  });
}

export function parseAstropolis(xml) {
  return [...xml.matchAll(/<item>([\s\S]*?)<\/item>/g)].map(([, x]) => {
    const tag = t => decode(new RegExp(`<${t}[^>]*>([\\s\\S]*?)</${t}>`).exec(x)?.[1]?.replace(/^<!\[CDATA\[|\]\]>$/g, '') ?? '');
    const body = tag('description');
    return listing('astropolis', tag('guid'), {
      title: tag('title'), url: tag('link'), country: 'PL', created: new Date(tag('pubDate')).toISOString(), description: stripHtml(body),
      photos: [...body.matchAll(/<img[^>]*src=['"]([^'"]+\/monthly_[^'"]+)/g)].map(m => ({ url: m[1], width: null, height: null })),
    });
  });
}

export function parseAstromaniak(html) {
  const seen = new Set();
  return [...html.matchAll(/<a href="\.\/viewtopic\.php\?t=(\d+)[^"]*" class="topictitle[^"]*">([\s\S]*?)<\/a>/g)].flatMap(([, id, title]) => {
    if (seen.has(id)) return [];
    seen.add(id);
    return [listing('astromaniak', id, { title: stripHtml(title), url: `https://astromaniak.pl/viewtopic.php?t=${id}`, country: 'PL' })];
  });
}

// Ordinary page: title, readable text and images, for listings whose search result lacks them.
export function parsePage(html, url, maxText = 6000) {
  const images = [...new Set([...html.matchAll(/https:\/\/[^"'\s)\\]+?\.(?:jpe?g|png|webp)|https:\/\/a\.allegroimg\.com\/original\/[\w/]+/gi)].map(m => decode(m[0])))];
  return { url, title: decode(/<title[^>]*>([^<]*)/i.exec(html)?.[1] ?? '').trim(), text: stripHtml(html.replace(/[\s\S]*?<body/i, '<body')).slice(0, maxText), images, links: pageLinks(html, url) };
}

// The page's links with their text, so an agent without a search tool can follow a forum thread, a results page or a gallery.
export function pageLinks(html, url, max = 300) {
  const seen = new Map();
  for (const [, href, inner] of html.matchAll(/<a\b[^>]*?\shref\s*=\s*["']([^"']+)["'][^>]*>([\s\S]*?)<\/a>/gi)) {
    let to;
    try { to = new URL(decode(href), url); } catch { continue; }
    if (!/^https?:$/.test(to.protocol)) continue;
    to.hash = '';
    const text = stripHtml(inner).replace(/\s+/g, ' ').trim().slice(0, 120);
    if (!seen.has(to.href) || (!seen.get(to.href) && text)) seen.set(to.href, text);
    if (seen.size >= max) break;
  }
  return [...seen].map(([href, text]) => ({ href, text }));
}

const q = encodeURIComponent;
const olx = (service, host) => ({
  transport: 'http', hosts: [host], paceMs: 3000, pageSize: 40, details: html => parseOlxPage(html, service),
  url: ({ query, maxPrice, page }) => `https://${host}/api/v1/offers/?query=${q(query)}&limit=40&offset=${page * 40}` +
    (maxPrice ? `&${q('filter_float_price:to')}=${maxPrice}` : ''),
  parse: body => parseOlx(JSON.parse(body), service), more: body => { const d = JSON.parse(body); return Boolean(d.links?.next); },
});
const amazon = host => ({
  transport: 'browser', shop: true, hosts: [`www.${host}`], paceMs: 8000, details: (html, offers) => parseAmazonPage(html, host, offers), plainDetails: true,
  // The cheapest seller when the page has no price of its own. Without it, "only from other sellers" looks like "sold out".
  offersUrl: id => `https://www.${host}/gp/product/ajax/aodAjaxMain/?asin=${id}&pc=dp&experienceId=aodAjaxMain`,
  url: ({ query, page }) => `https://www.${host}/s?k=${q(query)}&page=${page + 1}`,
  parse: body => parseAmazon(body, host), more: body => /s-pagination-next(?![^"]*disabled)/.test(body),
});

const nextData = html => jsonScripts(html, '__NEXT_DATA__')[0]?.props?.pageProps ?? {};

// The site gives one date, which moves when the ad is renewed, so it is `refreshed`. `firstApprovedAd` belongs to the seller.
export function parseCustoJusto(html) {
  return (nextData(html).listItems ?? []).filter(i => i.type === 'sell').map(i => listing('custojusto', i.listID, {
    title: i.title, url: new URL(i.url, 'https://www.custojusto.pt').href.split('?')[0], price: i.price || null, currency: 'EUR', refreshed: i.listTime ?? null,
    city: i.locationNames?.county ?? null, region: i.locationNames?.district ?? null, country: 'PT', description: i.body ?? '',
    photos: i.imageFullURL ? [{ url: i.imageFullURL }] : [],
  }));
}

export function parseCustoJustoPage(html) {
  const a = nextData(html).adData;
  if (!a?.listID) return null;
  return listing('custojusto', a.listID, {
    title: a.title, url: new URL(a.url, 'https://www.custojusto.pt').href, price: a.price || null, currency: 'EUR', refreshed: a.listTime ?? null, active: true,
    city: a.adResources?.areaName ?? null, region: a.adResources?.regionName ?? null, country: 'PT', description: stripHtml(a.body),
    photos: (a.extraImages ?? []).map(p => ({ url: p.yams_oid.replace('{rule}', 'play') })),
  });
}

// A price comparison site for new items: the lowest price among shops that deliver to Portugal, without delivery.
const kuanto = (p, rest) => listing('kuantokusta', p.id, { title: p.name, url: `https://www.kuantokusta.pt${p.url}`, price: p.priceMin ?? null, currency: 'EUR', country: 'PT', shipping: true, condition: 'new', photos: (p.images ?? []).map(url => ({ url })), ...rest });
export const parseKuantoKusta = html => (nextData(html).basePage?.data ?? []).filter(p => p.id && p.url && p.totalOffers !== 0).map(p => kuanto(p, { offers: p.totalOffers }));
export function parseKuantoKustaPage(html) {
  const { basePage, features } = nextData(html), p = basePage?.product;
  if (!p?.id) return null;
  // Amazon's product code ends the name, so the shop's own page can be opened directly.
  const shops = (p.offers ?? []).map(o => { const code = /^amazon spain/i.test(o.storeName) && /\bB0[A-Z0-9]{8}\b/.exec(o.productName ?? '')?.[0];
    return `${o.storeName}: ${o.price} EUR, delivery ${o.shipping?.minimumPrice ?? 'unknown'}${code ? `, open https://www.amazon.es/dp/${code}` : ''}`; });
  return kuanto(p, { active: p.tags?.inStock !== false && p.totalOffers > 0, offers: p.totalOffers, shops, description: stripHtml(features?.description ?? '') });
}

export function parseAmazonPage(html, host, offers = '') {
  const id = /<input[^>]*id="ASIN"[^>]*value="(\w+)"/.exec(html)?.[1] ?? /\/dp\/(\w{10})/.exec(/<link[^>]*rel="canonical"[^>]*>/.exec(html)?.[0] ?? '')?.[1];
  const title = stripHtml(/id="productTitle"[^>]*>([\s\S]*?)<\/span>/.exec(html)?.[1] ?? '');
  if (!id || !title) return null;
  const box = /id="(?:corePriceDisplay_desktop_feature_div|corePrice_feature_div|apex_desktop)"[\s\S]{0,6000}/.exec(html)?.[0] ?? '';
  const featured = /id="outOfStock"/.test(html) ? null : parsePrice(/class="a-offscreen">\s*([^<]*\d[^<]*)</.exec(box)?.[1]);
  const [other] = offers.split('id="aod-offer"').slice(1).map(o => ({ price: parsePrice(/apex-pricetopay-accessibility-label"[^>]*>\s*([^<]*\d[^<]*)</.exec(o)?.[1]), deliveryText: /data-csa-c-delivery-price="([^"]*)"/.exec(o)?.[1],
    seller: stripHtml(/id="aod-offer-soldBy"[\s\S]*?<a\b[^>]*>([^<]*)</.exec(o)?.[1] ?? '') || null })).filter(o => o.price !== null).sort((a, b) => a.price - b.price);
  const price = featured ?? other?.price ?? null;
  const stars = /([\d.,]+) (?:de|out of|von|em) 5 /.exec(html)?.[1], votes = /id="acrCustomerReviewText"[^>]*>\(?([\d.,]+)/.exec(html)?.[1];
  return listing(host, id, {
    soldBy: featured === null ? other?.seller ?? null : null, delivery: featured === null && other?.deliveryText ? parsePrice(other.deliveryText) ?? 0 : null,
    ...(stars ? { rating: Number(stars.replace(',', '.')), ratings: votes ? Number(votes.replace(/\D/g, '')) : null } : {}),
    title, url: `https://www.${host}/dp/${id}`, price, currency: 'EUR', active: price !== null, country: host === 'amazon.pt' ? 'PT' : host === 'amazon.de' ? 'DE' : 'ES', shipping: true, condition: 'new',
    description: stripHtml(/id="feature-bullets"[^>]*>([\s\S]*?)<\/ul>/.exec(html)?.[1] ?? ''), photos: [...new Set([...html.matchAll(/"hiRes":"(https:[^"]+)"/g)].map(m => m[1]))].map(url => ({ url })),
  });
}

// Shops describe the product for search engines, so most unknown shops give a price and stock without their own parser.
export function parseProduct(html) {
  const all = jsonScripts(html, 'application/ld+json').flatMap(d => (Array.isArray(d) ? d : d?.['@graph'] ?? [d]));
  const p = all.find(d => [d?.['@type']].flat().includes('Product')), offer = [p?.offers].flat()[0];
  const price = offer && parsePrice(String(offer.price ?? offer.lowPrice ?? offer.priceSpecification?.[0]?.price ?? ''));
  if (!p || typeof price !== 'number') return null;
  return { name: stripHtml(String(p.name ?? '')), price, currency: offer.priceCurrency ?? null, active: offer.availability ? !/OutOfStock|SoldOut|Discontinued/i.test(offer.availability) : null, stock: offer.availability?.split('/').at(-1) ?? 'not stated' };
}

// Vinted shows neither the date nor the country in search. The price is the seller's, without the buyer protection fee.
export function parseVinted(html) {
  return [...html.matchAll(/<img\b[^>]*product-item-id-(\d+)--image--img[^>]*>/g)].map(([tag, id]) => {
    const alt = decode(/\balt="([^"]*)"/.exec(tag)?.[1] ?? ''), prices = [...alt.matchAll(/([\d\s.,]+)\s*€/g)].map(m => parsePrice(m[1]));
    return listing('vinted.pt', id, {
      title: alt.split(/, (?:marca|estado|tamanho): |, [\d\s.,]+€/)[0].trim(), url: `https://www.vinted.pt${new RegExp(`/items/${id}[^"?]*`).exec(html)?.[0] ?? `/items/${id}`}`,
      price: prices[0] ?? null, currency: 'EUR', condition: /estado: ([^,]+)/.exec(alt)?.[1] ?? null, shipping: true,
      photos: /\bsrc="([^"]+)"/.test(tag) ? [{ url: decode(/\bsrc="([^"]+)"/.exec(tag)[1]) }] : [],
    });
  });
}

export function parseVintedPage(html) {
  const p = jsonScripts(html, 'application/ld+json').find(j => j['@type'] === 'Product'), id = /\/items\/(\d+)/.exec(p?.offers?.url ?? '')?.[1];
  if (!id) return null;
  // The seller's avatar has the same address format as the photos of the item.
  const avatars = new Set([...html.matchAll(/<img role="img" src="([^"]+)"/g)].map(m => decode(m[1])));
  return listing('vinted.pt', id, {
    title: p.name, url: p.offers.url, price: parsePrice(p.offers.price), currency: p.offers.priceCurrency, active: /InStock/.test(p.offers.availability), shipping: true,
    description: p.description ?? '', photos: [...new Set([...html.matchAll(/https:\/\/images\d*\.vinted\.net\/t\/[^"\\\s]+?\/f800\/[^"\\\s]+/g)].map(m => decode(m[0])))].filter(url => !avatars.has(url)).map(url => ({ url })),
  });
}

export const SERVICES = {
  'olx.pt': olx('olx.pt', 'www.olx.pt'),
  'olx.pl': olx('olx.pl', 'www.olx.pl'),
  allegrolokalnie: {
    transport: 'browser', hosts: ['allegrolokalnie.pl'], paceMs: 12000, parse: parseAllegroLokalnie,
    url: ({ query, page }) => `https://allegrolokalnie.pl/oferty/q/${q(query)}${page ? `?page=${page + 1}` : ''}`,
  },
  custojusto: {
    transport: 'http', hosts: ['www.custojusto.pt'], paceMs: 4000, parse: parseCustoJusto, details: parseCustoJustoPage,
    url: ({ query, page }) => `https://www.custojusto.pt/portugal/q/${q(query)}${page ? `?o=${page + 1}` : ''}`, more: html => Boolean(nextData(html).metadata?.next),
  },
  kuantokusta: {
    transport: 'http', shop: true, compares: true, hosts: ['www.kuantokusta.pt'], paceMs: 5000, parse: parseKuantoKusta, details: parseKuantoKustaPage,
    url: ({ query, page }) => `https://www.kuantokusta.pt/search?q=${q(query)}${page ? `&pag=${page + 1}` : ''}`,
  },
  'vinted.pt': {
    transport: 'http', hosts: ['www.vinted.pt'], paceMs: 5000, parse: parseVinted, details: parseVintedPage,
    url: ({ query, maxPrice, page }) => `https://www.vinted.pt/catalog?search_text=${q(query)}${maxPrice ? `&price_to=${maxPrice}&currency=EUR` : ''}${page ? `&page=${page + 1}` : ''}`,
  },
  // Announced for 2027 without a day. Until it opens, the address redirects to amazon.es, which `opensAt` detects.
  'amazon.pt': { ...amazon('amazon.pt'), opensAt: 'https://www.amazon.pt/' },
  'amazon.es': amazon('amazon.es'), 'amazon.de': amazon('amazon.de'),
  astropolis: { transport: 'http', hosts: ['astropolis.pl'], paceMs: 3000, feed: true, url: () => 'https://astropolis.pl/classifieds/adverts.xml/', parse: parseAstropolis },
  astromaniak: { transport: 'http', hosts: ['astromaniak.pl'], paceMs: 3000, feed: true, url: () => 'https://astromaniak.pl/viewforum.php?f=31', parse: parseAstromaniak },
  wallapop: { transport: 'browser', hosts: ['pt.wallapop.com'], paceMs: 2500, home: 'https://pt.wallapop.com/', parse: parseWallapop, details: parseWallapopPage },
  allegro: {
    transport: 'browser', hosts: ['allegro.pl'], paceMs: 10000, parse: parseAllegro,
    url: ({ query, maxPrice, used, page }) => `https://allegro.pl/listing?string=${q(query)}` +
      (maxPrice ? `&price_to=${maxPrice}` : '') + (used ? `&stan=${q('używane')}` : '') + (page ? `&p=${page + 1}` : ''),
  },
};

export const serviceForUrl = url => {
  const host = new URL(url).host;
  return Object.keys(SERVICES).find(n => SERVICES[n].hosts.includes(host)) ?? null;
};

const norm = s => String(s).normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/ł/g, 'l').replace(/Ł/g, 'L');
const matches = (rule, text) => new RegExp(norm(rule), 'i').test(text);

// First rule that rules a listing out, or null. Rules are case- and accent-insensitive regular expressions.
export function triage(item, { require = [], reject = [], rejectTitle = [], maxPrice, minPrice } = {}) {
  const title = norm(item.title), all = `${title}\n${norm(item.description)}`;
  if (item.reserved) return 'reserved';
  if (maxPrice && item.price > maxPrice) return `price over ${maxPrice}`;
  if (minPrice && item.price !== null && item.price < minPrice) return `price under ${minPrice}`;
  if (require.length && !require.some(r => matches(r, title))) return 'title does not match the topic';
  const accessory = rejectTitle.find(r => matches(r, title));
  if (accessory) return `title rule: ${accessory}`;
  const hit = reject.find(r => matches(r, all));
  return hit ? `reject rule: ${hit}` : null;
}

// Sites pad short result lists with loosely related offers, so count only those that contain every word of the query.
export function matchesQuery(item, query) {
  const text = norm(`${item.title}\n${item.description ?? ''}`).toLowerCase();
  return norm(query).toLowerCase().split(/\s+/).filter(Boolean).every(word => text.includes(word));
}

export function seenEntry(item, seen) {
  return [item.key, ...(item.aliases ?? [])].map(k => seen[k]).find(Boolean) ?? null;
}

// A listing already judged comes back only when its price fell by at least 10%.
export function isNew(item, seen) {
  const old = seenEntry(item, seen);
  if (!old) return { fresh: true };
  if (old.price && typeof item.price === 'number' && item.price <= old.price * 0.9) return { fresh: true, priceWas: old.price };
  return { fresh: false };
}
