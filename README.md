# Metal Picks: an RSS feed of albums you might like

Every day this reads new reviews and year-end best-of lists from:

- Angry Metal Guy
- No Clean Singing
- Last Rites
- Toilet ov Hell
- Nine Circles
- Invisible Oranges

It scores each post against `taste.json` and publishes only the matches to `docs/feed.xml`.

## What shows up in the feed

- **Album reviews** that clear `min_score`. Each item says why it matched (genre tags, comparisons to bands you like, the label, the AMG rating) and has Spotify and Bandcamp search links.
- **📋 Year-end lists** that lean toward your genres.
- **🏆 Year-end consensus**: bands named on best-of lists from 2 or more different sites, refreshed weekly during list season.

## Setup (about 5 minutes, free)

1. Create a **public** GitHub repo, for example `metal-picks`, and upload everything in this folder. Include the `.github` folder; it can be hidden in your file browser.
2. Go to **Settings → Pages**. Set Source to "Deploy from a branch", choose `main`, then the `/docs` folder, and save.
3. Go to **Actions**, enable workflows, open "Build metal picks feed", and click **Run workflow**.
4. Subscribe to `https://<your-username>.github.io/metal-picks/feed.xml` in any RSS reader.

After that it updates itself every morning.

### Optional: smarter picks with Claude

Keyword scoring is decent but blunt. You can add a repo secret named `ANTHROPIC_API_KEY` under Settings → Secrets and variables → Actions. With the key set, each candidate review is also rated 0–10 by Claude Haiku against `llm_taste_summary`, and that rating is blended into the score. This costs a few cents a month.

## Tuning

Edit `taste.json` and the next run uses your changes:

- `liked_artists`: reviews that compare an album to one of these get a big boost. Add bands as you discover them.
- `genres` / `avoid_terms`: weights for tags and words. A match in a tag counts in full; a match only in the review text counts half.
- `min_score`: raise it for fewer, tighter picks, or lower it for more.
- `consensus_min_lists`: how many different sites must list a band before it appears in the consensus post.

To add a site, append a `(name, feed_url)` line to `SOURCES` in `build_feed.py`. Any WordPress blog's `/feed/` URL works.
