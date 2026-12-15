#!/usr/bin/env python3
"""Build a personal "albums you might like" RSS feed from metal review sites.

Reads reviews + year-end best-of lists from several metal blogs, scores each
against taste.json, remembers what it has seen in docs/state.json, and writes
docs/feed.xml. Standard library only. Optional: set ANTHROPIC_API_KEY to have
Claude re-rate the shortlist against your taste summary.
"""
import email.utils, html, json, os, re, sys, time, unicodedata
import urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(ROOT, "docs")
STATE = os.path.join(OUT_DIR, "state.json")
FEED = os.path.join(OUT_DIR, "feed.xml")

SOURCES = [
    # (name, feed url)
    ("Angry Metal Guy", "https://www.angrymetalguy.com/feed/"),
    ("No Clean Singing", "https://www.nocleansinging.com/feed/"),
    ("Last Rites", "https://yourlastrites.com/feed/"),
    ("Toilet ov Hell", "https://www.toiletovhell.com/feed/"),
    ("Nine Circles", "https://ninecircles.co/feed/"),
    ("Invisible Oranges", "https://www.invisibleoranges.com/feed/"),
]

CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"
UA = "Mozilla/5.0 (metal-picks RSS builder; personal use)"

AMG_WORDS = {"embarrassing": 1.0, "bad": 1.5, "disappointing": 2.0, "mixed": 2.5,
             "good": 3.0, "very good": 3.5, "great": 4.0, "excellent": 4.5,
             "perfect": 5.0}

LIST_TITLE = re.compile(r"\b(best of|top \d+|year in review|favou?rites|albums of (19|20)\d\d|"
                        r"of the year|listmania|end of year|year-end|best albums)\b", re.I)
LIST_CATS = {"listmania", "best of lists", "lists", "year end lists", "year-end lists",
             "best of", "top lists"}
REVIEW_CATS = {"reviews", "review", "album reviews", "albums"}
TRACK_TITLE = re.compile(r"\b(premiere|new (song|track|single|video)|first (song|track|single)|"
                         r"single|streams?|debuts?)\b", re.I)
TRACK_CATS = {"premieres", "debuts", "streams", "new music", "new songs", "tracks", "videos"}
GENERIC_CATS = {"metal", "not metal", "news", "new stuff", "open swim", "features",
                "opinion", "premieres", "interviews", "profiles", "audio things",
                "daily heresy", "random fucking music", "metal news", "self released",
                "bandcamp", "video", "uncategorized"}


# ---------------------------------------------------------------- helpers
def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9/ -]+", " ", s).strip()


def strip_html(s):
    s = re.sub(r"<(script|style)[\s\S]*?</\1>", " ", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def has(term, text):
    return re.search(r"(?<![a-z0-9])" + re.escape(norm(term)) + r"(?![a-z0-9])", text) is not None


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def clean_xml(raw):
    """Repair common feed breakage: control characters and bare ampersands."""
    t = raw.decode("utf-8", errors="replace")
    t = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", t)
    t = re.sub(r"&(?!(?:[a-zA-Z][a-zA-Z0-9]*|#\d+|#x[0-9a-fA-F]+);)", "&amp;", t)
    return t.encode("utf-8")


def parse_feed(raw, source):
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        root = ET.fromstring(clean_xml(raw))
    out = []
    for it in root.iter("item"):
        g = lambda tag: (it.findtext(tag) or "").strip()
        body = it.findtext(CONTENT_NS) or g("description")
        out.append({
            "source": source,
            "title": html.unescape(g("title")),
            "link": g("link"),
            "guid": g("guid") or g("link"),
            "date": g("pubDate"),
            "cats": [html.unescape((c.text or "").strip()) for c in it.findall("category") if c.text],
            "raw": body,
        })
    return out


# ---------------------------------------------------------------- classify
def kind(item):
    cats = {c.lower() for c in item["cats"]}
    if LIST_TITLE.search(item["title"]) or cats & LIST_CATS:
        return "list"
    if re.search(r"\breview\b", item["title"], re.I) or cats & REVIEW_CATS:
        return "review"
    if TRACK_TITLE.search(item["title"]) or cats & TRACK_CATS:
        return "track"
    return "other"


def band_album(item):
    t = item["title"]
    m = re.match(r"\s*(.+?)\s+[–—-]\s+(.+?)\s+review\s*$", t, re.I)          # AMG / Last Rites
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m = re.search(r":\s*([^:]+?)\s*[,—–-]\s*[\"“](.+?)[\"”]", t)                      # NCS premieres
    if m:
        return m.group(1).strip().title(), m.group(2).strip().title()
    return None, None


def amg_rating(item, text):
    m = re.search(r"rating\s*:?\s*(\d(?:\.\d)?)\s*/\s*5", text, re.I)
    if m:
        return float(m.group(1))
    m = re.search(r"rating\s*:?\s*(very good|embarrassing|disappointing|excellent|perfect|mixed|great|good|bad)\b", text, re.I)
    if m:
        return AMG_WORDS[m.group(1).lower()]
    for c in item["cats"]:
        if re.fullmatch(r"[0-5]\.[05]", c):
            return float(c)
    return None


def band_tags(item, taste):
    """Category tags that look like artist names (used for best-of lists)."""
    out = []
    for c in item["cats"]:
        n = norm(c)
        if (not n or n in GENERIC_CATS or n in LIST_CATS or n in REVIEW_CATS
                or re.search(r"\b(19|20)\d\d\b|^[a-z]{3}\d\d$|^\d", n)
                or re.search(r"\b(metal|rock|core|records|productions|recordings|music|playlist|radio|list)\b", n)
                or n in {norm(g) for g in taste["genres"]}):
            continue
        out.append(c)
    return out


# ---------------------------------------------------------------- must-include lists
def list_watch_hits(item, taste):
    """Watched bands named on a list. Names that are ordinary words only count as tags."""
    cats = norm(" | ".join(item["cats"]))
    text = norm(item["title"] + " " + strip_html(item["raw"]))
    tag_only = {norm(n) for n in taste.get("list_watch_tag_only", [])}
    hits = []
    for name in taste.get("list_watch_bands", []):
        if has(name, cats) or (norm(name) not in tag_only and has(name, text)):
            hits.append(name)
    return hits


# ---------------------------------------------------------------- scoring
def score(item, taste, is_list=False):
    cats = norm(" | ".join(item["cats"]))
    text = norm(item["title"] + " " + strip_html(item["raw"])[:6000])
    s, why = 0.0, []

    base = taste.get("source_baseline", {}).get(item["source"], 0)
    if base and not is_list:
        s += base; why.append(f"{item['source']} baseline ({base:+g})")

    # Lists mention everything in passing, so only reward matches there
    terms = dict(taste["genres"]) if is_list else {**taste["genres"], **taste["avoid_terms"]}
    for term, w in terms.items():
        if has(term, cats):
            s += w; why.append(f"{term} ({w:+g})")
        elif has(term, text):
            s += w / 2; why.append(f"{term} in text ({w/2:+g})")

    band, album = band_album(item)
    tag_only = {norm(n) for n in taste.get("list_watch_tag_only", [])}
    title_n = norm(item["title"])
    for a in taste["liked_artists"]:
        if (band and norm(a) == norm(band)) or (not band and title_n.startswith(norm(a))):
            s += 4; why.append(f"new release from {a}, a band you like (+4)")
            continue
        if has(a, cats):
            s += 3; why.append(f"compared to {a} (+3)")
        elif norm(a) not in tag_only and has(a, text):
            s += 2; why.append(f"mentions {a} (+2)")
    for a in taste["avoid_artists"]:
        if band and norm(a) == norm(band):
            s -= 10; why.append(f"legacy act {a} (-10)")
    for lab in taste["good_labels"]:
        if has(lab, cats) or has(lab, text):
            s += 1; why.append(f"{lab} label (+1)"); break

    r = amg_rating(item, text) if item["source"] == "Angry Metal Guy" else None
    if r is not None:
        adj = {5.0: 4, 4.5: 4, 4.0: 3, 3.5: 2, 3.0: 0.5}.get(r, -3)
        s += adj; why.append(f"AMG {r}/5 ({adj:+g})")
    return round(s, 1), why, r


def llm_rerank(cands, taste):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or not cands:
        return
    for c in cands:
        prompt = (f"Listener's taste: {taste['llm_taste_summary']}\n\n"
                  f"Review from {c['source']}: {c['title']}\nTags: {', '.join(c['cats'][:30])}\n"
                  f"Excerpt: {strip_html(c['raw'])[:2500]}\n\n"
                  'How likely is this listener to enjoy this album? Reply only with JSON: '
                  '{"score": 0-10, "why": "one short sentence"}')
        body = json.dumps({"model": os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5"),
                           "max_tokens": 150,
                           "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
            "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                txt = json.load(r)["content"][0]["text"]
            j = json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
            c["llm"] = float(j["score"]); c["llm_why"] = str(j.get("why", ""))[:300]
            # blend: keyword score counts, Claude's 0-10 counts more
            c["score"] = round(0.4 * c["score"] + 0.9 * c["llm"], 1)
        except Exception as e:  # never let the LLM break the feed
            print(f"  llm skip {c['title'][:50]}: {e}", file=sys.stderr)


# ---------------------------------------------------------------- state & output
def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"items": {}, "lists": {}}


def ts(datestr):
    try:
        return email.utils.parsedate_to_datetime(datestr).timestamp()
    except Exception:
        return time.time()


def write_feed(entries, path):
    now = email.utils.format_datetime(datetime.now(timezone.utc))
    x = ['<?xml version="1.0" encoding="UTF-8"?>', '<rss version="2.0"><channel>',
         "<title>Metal Picks — albums you might like</title>",
         "<link>https://www.angrymetalguy.com/</link>",
         "<description>Reviews and year-end lists from metal blogs, filtered to your taste.</description>",
         f"<lastBuildDate>{now}</lastBuildDate>"]
    e = lambda s: html.escape(s or "", quote=True)
    for it in entries:
        x += ["<item>", f"<title>{e(it['feed_title'])}</title>", f"<link>{e(it['link'])}</link>",
              f'<guid isPermaLink="false">{e(it["id"])}</guid>',
              f"<pubDate>{email.utils.format_datetime(datetime.fromtimestamp(it['ts'], timezone.utc))}</pubDate>",
              f"<category>{e(it['kind'])}</category>",
              f"<description>{e(it['html'])}</description>", "</item>"]
    x.append("</channel></rss>")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(x))


def search_links(q):
    q = urllib.parse.quote(q)
    return (f'<a href="https://open.spotify.com/search/{q}">Spotify</a> · '
            f'<a href="https://bandcamp.com/search?q={q}">Bandcamp</a>')


def build(items, taste, state):
    now = time.time()
    fresh = []
    for it in items:
        k = kind(it)
        if k == "other":
            continue
        s, why, rating = score(it, taste, is_list=(k == "list"))
        band, album = band_album(it)
        rec = {"id": it["guid"], "kind": k, "source": it["source"], "title": it["title"],
               "link": it["link"], "ts": ts(it["date"]), "score": s, "why": why,
               "band": band, "album": album, "rating": rating, "cats": it["cats"], "raw": it["raw"]}
        if k == "list":
            rec["bands"] = band_tags(it, taste)
            rec["watch"] = list_watch_hits(it, taste)
            state["lists"][it["guid"]] = {"title": it["title"], "source": it["source"], "link": it["link"],
                                          "score": s, "bands": rec["bands"], "ts": rec["ts"]}
        if it["guid"] not in state["items"]:
            fresh.append(rec)

    # Optional Claude pass on new reviews that are close to the bar
    llm_rerank([r for r in fresh if r["kind"] in ("review", "track") and r["score"] >= taste["min_score"] - 3], taste)

    for r in fresh:
        r.pop("raw", None); r.pop("cats", None)
        state["items"][r["id"]] = r

    # Year-end consensus: bands named on >=N taste-aligned lists
    aligned = [l for l in state["lists"].values() if l["score"] >= taste["list_min_score"] - 2]
    mentions = {}
    for l in aligned:
        for b in set(l["bands"]):
            mentions.setdefault(norm(b), {"name": b, "lists": []})["lists"].append(l)
    avoid = {norm(a) for a in taste["avoid_artists"]}
    consensus = sorted((m for k_, m in mentions.items()
                        if len({l["source"] for l in m["lists"]}) >= taste["consensus_min_lists"]
                        and k_ not in avoid),
                       key=lambda m: -len({l["source"] for l in m["lists"]}))

    # list-mention boost for reviews
    for r in state["items"].values():
        if r["kind"] in ("review", "track") and r.get("band"):
            n = len(mentions.get(norm(r["band"]), {}).get("lists", []))
            r["list_hits"] = n

    # prune
    cutoff = now - taste["keep_days"] * 86400
    state["items"] = {k_: v for k_, v in state["items"].items() if v["ts"] >= cutoff}
    state["lists"] = {k_: v for k_, v in state["lists"].items() if v["ts"] >= cutoff}

    # ---- assemble feed entries
    entries = []
    for r in state["items"].values():
        eff = r["score"] + 1.5 * min(r.get("list_hits", 0), 3)
        bar = taste["list_min_score"] if r["kind"] == "list" else taste["min_score"]
        watch = r.get("watch") or []
        if eff < bar and not watch:
            continue
        reasons = "".join(f"<li>{html.escape(w)}</li>" for w in r["why"][:8])
        extra = ""
        if r.get("llm_why"):
            extra += f"<p><b>Claude:</b> {html.escape(r['llm_why'])} ({r['llm']:g}/10)</p>"
        if r.get("list_hits"):
            extra += f"<p>Also on {r['list_hits']} year-end list(s).</p>"
        if r["kind"] in ("review", "track"):
            label = f"{r['band']} – {r['album']}" if r.get("band") else r["title"]
            q = f"{r['band']} {r['album']}" if r.get("band") else r["title"]
            body = (f"<p><b>{html.escape(label)}</b> — reviewed by {html.escape(r['source'])}"
                    + (f", rated {r['rating']}/5" if r.get("rating") else "") + f". Match score {eff:g}.</p>"
                    if r["kind"] == "review" else
                    f"<p><b>{html.escape(label)}</b>: new track premiered on {html.escape(r['source'])}. Match score {eff:g}.</p>")
            body += (
                    f"{extra}<p>Why:</p><ul>{reasons}</ul><p>{search_links(q)}</p>")
            ft = (f"🎵 {label} [{r['source']} premiere]" if r["kind"] == "track"
                  else f"{label} [{r['source']}]")
        else:
            bands = r.get("bands", [])[:40]
            body = ((f"<p><b>Includes bands you follow:</b> {html.escape(', '.join(watch))}</p>" if watch else "")
                    + f"<p>Year-end list from {html.escape(r['source'])} (score {eff:g}).</p>"
                    f"<ul>{reasons}</ul><p>Bands on it: {html.escape(', '.join(bands))}</p>")
            ft = f"📋 {r['title']} [{r['source']}]"
            if watch:
                ft += " — features " + ", ".join(watch[:4]) + (f" +{len(watch)-4}" if len(watch) > 4 else "")
        entries.append({**r, "feed_title": ft, "html": body, "eff": eff})

    if consensus:
        rows = "".join(
            f"<li><b>{html.escape(m['name'])}</b> — {len({l['source'] for l in m['lists']})} sites "
            f"({html.escape(', '.join(sorted({l['source'] for l in m['lists']})))}) · {search_links(m['name'])}</li>"
            for m in consensus[:40])
        week = datetime.now(timezone.utc).strftime("%G-W%V")
        entries.append({"id": f"consensus-{week}", "kind": "consensus", "link": aligned[0]["link"],
                        "ts": now, "feed_title": f"🏆 Year-end consensus ({week}): {len(consensus)} bands on multiple lists",
                        "html": f"<p>Bands named on best-of lists from {taste['consensus_min_lists']}+ different sites that match your taste:</p><ul>{rows}</ul>",
                        "eff": 99})

    entries.sort(key=lambda e: -e["ts"])
    return entries[: taste["max_items"]]


def main():
    with open(os.path.join(ROOT, "taste.json")) as f:
        taste = json.load(f)
    os.makedirs(OUT_DIR, exist_ok=True)
    state = load_state()
    items = []
    fixtures = sys.argv[1:]  # optional local feed files for testing: name=path
    if fixtures:
        for a in fixtures:
            name, path = a.split("=", 1)
            items += parse_feed(open(path, "rb").read(), name)
    else:
        days = int(os.environ.get("BACKFILL_DAYS") or 0)
        cutoff = time.time() - days * 86400
        for name, url in SOURCES:
            got = []
            for page in range(1, 120 if days else 2):
                try:
                    batch = parse_feed(fetch(url if page == 1 else f"{url}?paged={page}"), name)
                except Exception as e:
                    if page == 1:
                        print(f"{name}: FAILED {e}", file=sys.stderr)
                    break  # WordPress returns 404 past the last page
                if not batch:
                    break
                got += batch
                if not days or min(ts(b["date"]) for b in batch) < cutoff:
                    break
                time.sleep(1.5)  # be polite to the sites
            if days:
                got = [g for g in got if ts(g["date"]) >= cutoff]
            print(f"{name}: {len(got)} items" + (f" (back {days} days, {page} pages)" if days else ""))
            items += got
    entries = build(items, taste, state)
    with open(STATE, "w") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)
    write_feed(entries, FEED)
    print(f"wrote {len(entries)} picks -> {FEED}")


if __name__ == "__main__":
    main()
