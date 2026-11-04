# Reddit Pain Signal Finder

Crawl a subreddit, read every post from the last N months, and score each one for
evidence of a genuine, first-hand business problem. Posts are ranked into
`STRONG_PAIN`, `REVIEW` and `WEAK_SIGNAL` so you can find potential customers
instead of drowning in threads.

## How it works

1. **Fetch** — pulls posts from the [Arctic Shift](https://arctic-shift.photon-reddit.com)
   archive API, ascending by `created_utc` with cursor pagination. No Reddit OAuth
   required. Retries with exponential backoff on `429`, `5xx` and upstream timeouts.
2. **Filter** — skips stickied/pinned posts, removed or deleted content, and posts
   without a title.
3. **Evaluate** — sends the title and body to the Jev decision endpoint on
   OpenRouter with six rubric questions, each scored 0–3: `specificity`,
   `frequency`, `impact`, `workaround`, `frustration`, `payment_signal`.
4. **Score** — weighted sum, then bucketed into a category.
5. **Export** — three CSVs, flushed in a `finally` block so a mid-run API failure
   still keeps whatever was collected.

## Scoring

| Signal | Weight |
| --- | --- |
| specificity | 0.30 |
| impact | 0.30 |
| frequency | 0.20 |
| workaround | 0.20 |
| frustration | — |
| payment_signal | — |

`frustration` and `payment_signal` are collected and written to the CSV but left
unweighted on purpose: emotional language and "I'd pay for this" are weak proof
on their own.

A post lands in:

- **`STRONG_PAIN`** — overall ≥ 2.0 **and** specificity ≥ 2 **and** impact ≥ 2
  **and** the lowest per-question confidence ≥ 0.55.
- **`REVIEW`** — overall ≥ 1.3.
- **`WEAK_SIGNAL`** — everything else.

The prompt forbids the model from inventing missing facts, and states that a
feature request alone is not evidence of a real problem.

## Requirements

Python 3.10+ (uses `str.removeprefix`), `requests`, `python-dotenv`.

## Setup

```bash
git clone https://github.com/<you>/reddit-pain-signal-finder.git
cd reddit-pain-signal-finder
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### Environment

Create `.env.local`:

```dotenv
OPENROUTER_API_KEY=sk-or-v1-...
OPENROUTER_SITE_URL=https://github.com/<you>/reddit-pain-signal-finder  # optional
OPENROUTER_SITE_NAME=reddit-pain-signal-finder                          # optional
```

The two optional vars only feed OpenRouter's app-attribution headers.

## Usage

```bash
python pain_signal_finder.py
```

| Constant | Default | Meaning |
| --- | --- | --- |
| `MODEL` | `typesafe/jev-1.14` | Jev model on OpenRouter |
| `SUBREDDIT` | `ClaudeCode` | Target subreddit (`r/` prefix optional) |
| `MONTHS_BACK` | `3` | Lookback window (30-day months) |
| `POSTS_PER_PAGE` | `100` | Arctic Shift page size |
| `MAX_POSTS` | `None` | Cap evaluations for a cheap test run, e.g. `50` |

## Output

| File | Contents |
| --- | --- |
| `strong_pain_points_<subreddit>.csv` | posts that cleared the strict threshold |
| `review_posts_<subreddit>.csv` | borderline posts worth a human look |
| `all_evaluated_posts_<subreddit>.csv` | every successfully evaluated post |

Columns: `id, title, url, subreddit, author, created`, the six signal scores,
then `overall_score`, `confidence` and `category`.

## Cost and rate limits

- One API call per evaluated post — a few thousand posts is a few thousand requests.
- Arctic Shift pagination sleeps 0.3s between pages; failed calls back off at
  1s / 2s / 4s.
- Start with `MAX_POSTS = 50` to sanity-check quality before a full run.

## Limitations

- State is in memory only — no dedupe across runs, so re-running re-evaluates and
  re-bills the same posts.
- Scores are LLM judgments, not ground truth. `REVIEW` exists because the
  threshold is deliberately imprecise.
- `confidence` is the **minimum** across the six questions, so one shaky answer
  drags the whole post down. Intentionally conservative.
- CSVs are written `utf-8-sig` so Excel opens them without mangling non-ASCII.

## License

MIT — add a `LICENSE` file if you publish this.
