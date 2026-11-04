import os
import csv
import time
import requests

from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv(dotenv_path=".env.local")

# -------------------------
# 1. Configuration
# -------------------------

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_SITE_URL = os.getenv("OPENROUTER_SITE_URL")
OPENROUTER_SITE_NAME = os.getenv("OPENROUTER_SITE_NAME")

MODEL = "typesafe/jev-1.14"
DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"

ARCTIC_SHIFT_URL = "https://arctic-shift.photon-reddit.com/api/posts/search"

SUBREDDIT = "ClaudeCode"
MONTHS_BACK = 3
POSTS_PER_PAGE = 100
MAX_POSTS = None  # Set an int to cap a test run, e.g. 50.

# -------------------------
# 2. Arctic Shift fetching
# -------------------------


def fetch_arctic_page(params):

    for attempt in range(4):

        try:
            response = requests.get(ARCTIC_SHIFT_URL, params=params, timeout=60)

        except requests.RequestException:
            if attempt < 3:
                time.sleep(2**attempt)
                continue
            raise

        timed_out = response.status_code == 400 and "timed out" in response.text.lower()

        if response.status_code == 429 or response.status_code >= 500 or timed_out:
            if attempt < 3:
                time.sleep(2**attempt)
                continue

        if not response.ok:
            raise requests.HTTPError(
                f"Arctic Shift error {response.status_code}: {response.text[:500]}",
                response=response,
            )

        return response.json().get("data", [])

    return []


def fetch_posts(subreddit, since_ts, until_ts):
    """Yield every post in the subreddit created between since_ts and until_ts."""

    seen = set()
    cursor = since_ts

    while True:

        params = {
            "subreddit": subreddit,
            "after": int(cursor),
            "before": int(until_ts),
            "limit": POSTS_PER_PAGE,
            "sort": "asc",
        }

        data = fetch_arctic_page(params)

        if not data:
            break

        new_posts = 0

        for post in data:

            post_id = post.get("id")

            if not post_id or post_id in seen:
                continue

            seen.add(post_id)
            new_posts += 1

            yield post

        next_cursor = int(data[-1]["created_utc"])

        # The date filters are inclusive, so guard against a page made
        # entirely of posts that were already yielded.
        if new_posts == 0 or next_cursor <= cursor:
            next_cursor = cursor + 1

        cursor = next_cursor

        time.sleep(0.3)


# -------------------------
# 3. Jev evaluation rules
# -------------------------

QUESTIONS = {
    "specificity": {
        "type": "score",
        "instructions": (
            "How concrete is the author's firsthand evidence "
            "of experiencing a real problem? Do not infer "
            "facts that are not stated."
        ),
        "criteria": [
            "No personal experience or only a general opinion.",
            "Vague personal complaint without a concrete event.",
            "Specific firsthand incident is described.",
            "Detailed recent or repeated firsthand experience.",
        ],
    },
    "frequency": {
        "type": "score",
        "instructions": (
            "How frequently does the problem occur? " "Use only explicit evidence."
        ),
        "criteria": [
            "Frequency is unknown.",
            "Rare or isolated occurrence.",
            "Recurring monthly or weekly.",
            "Frequent or daily.",
        ],
    },
    "impact": {
        "type": "score",
        "instructions": (
            "How much real business impact does the problem "
            "cause in time, money, lost customers or revenue?"
        ),
        "criteria": [
            "No impact described.",
            "Minor inconvenience only.",
            "Clear time, money or customer impact.",
            "Significant or quantified business loss.",
        ],
    },
    "workaround": {
        "type": "score",
        "instructions": (
            "How much evidence is there that the author "
            "has attempted to solve the problem already?"
        ),
        "criteria": [
            "No solution attempt mentioned.",
            "General search for a solution.",
            "Uses a manual workaround or tool.",
            "Tried or pays for solutions but the problem persists.",
        ],
    },
    "frustration": {
        "type": "score",
        "instructions": (
            "How strongly does the author express frustration "
            "with this problem? Do not confuse emotional language "
            "with evidence of actual business impact."
        ),
        "criteria": [
            "No frustration expressed.",
            "Mild annoyance.",
            "Clear frustration.",
            "Strong frustration or urgency.",
        ],
    },
    "payment_signal": {
        "type": "score",
        "instructions": (
            "What evidence of willingness to pay is present? "
            "Do not assume willingness to pay from a complaint."
        ),
        "criteria": [
            "No payment signal.",
            "Wants a free tool or asks for recommendations.",
            "Compares paid solutions or mentions a budget.",
            "Already pays or explicitly offers to pay.",
        ],
    },
}

WEIGHTS = {"specificity": 0.30, "frequency": 0.20, "impact": 0.30, "workaround": 0.20}

# -------------------------
# 4. Send post to Jev
# -------------------------


def evaluate_post(title, body):

    state = {
        "title": title,
        "body": body,
        "instruction": (
            "Evaluate the evidence in this Reddit post. "
            "Do not invent missing facts. "
            "A feature request alone is not proof of a real pain point."
        ),
    }

    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
    }

    if OPENROUTER_SITE_URL:
        headers["HTTP-Referer"] = OPENROUTER_SITE_URL

    if OPENROUTER_SITE_NAME:
        headers["X-OpenRouter-Title"] = OPENROUTER_SITE_NAME

    payload = {"model": MODEL, "state": state, "questions": QUESTIONS}

    for attempt in range(3):

        response = requests.post(
            DECISIONS_URL, headers=headers, json=payload, timeout=60
        )

        if response.status_code == 429 or response.status_code >= 500:
            if attempt < 2:
                time.sleep(2**attempt)
                continue

        if not response.ok:
            raise requests.HTTPError(
                f"OpenRouter error {response.status_code}: {response.text[:500]}",
                response=response,
            )

        return response.json()["answers"]


# -------------------------
# 5. Calculate final score
# -------------------------


def answer_confidence(answer):

    if "confidence" in answer:
        return float(answer["confidence"])

    probabilities = answer.get("probabilities")

    if isinstance(probabilities, dict) and probabilities:
        return max(float(value) for value in probabilities.values())

    return None


def calculate_result(answers):

    scores = {}
    confidences = []

    for key in QUESTIONS:

        answer = answers[key]

        scores[key] = round(float(answer["score"]), 2)

        confidence = answer_confidence(answer)

        if confidence is not None:
            confidences.append(confidence)

    overall = sum(scores[key] * weight for key, weight in WEIGHTS.items())

    confidence = min(confidences) if confidences else None

    # Missing evidence is not automatically proof
    # that the problem does not exist.

    if (
        overall >= 2.0
        and scores["specificity"] >= 2
        and scores["impact"] >= 2
        and (confidence is None or confidence >= 0.55)
    ):
        category = "STRONG_PAIN"

    elif overall >= 1.3:
        category = "REVIEW"

    else:
        category = "WEAK_SIGNAL"

    return {
        **scores,
        "overall_score": round(overall, 2),
        "confidence": round(confidence, 2) if confidence is not None else "",
        "category": category,
    }


# -------------------------
# 6. Save results
# -------------------------


def save_results(rows, filename):

    if not rows:
        return

    with open(filename, "w", newline="", encoding="utf-8-sig") as file:

        writer = csv.DictWriter(file, fieldnames=rows[0].keys())

        writer.writeheader()
        writer.writerows(rows)


# -------------------------
# 7. Fetch and evaluate subreddit
# -------------------------


def should_skip(post):
    """Return a reason string when the post should not be evaluated."""

    if post.get("stickied") or post.get("pinned"):
        return "stickied"

    if post.get("removed_by_category"):
        return "removed"

    body = (post.get("selftext") or "").strip().lower()

    if body.startswith("[removed]") or body.startswith("[deleted]"):
        return "removed"

    if not (post.get("title") or "").strip():
        return "no_title"

    return None


def build_row(post, result):

    permalink = post.get("permalink")
    subreddit = post.get("subreddit") or SUBREDDIT

    if permalink:
        url = f"https://reddit.com{permalink}"
    else:
        url = f"https://reddit.com/r/{subreddit}/comments/{post['id']}"

    created_utc = post.get("created_utc")
    created = (
        datetime.fromtimestamp(created_utc, tz=timezone.utc).strftime("%Y-%m-%d")
        if created_utc
        else ""
    )

    return {
        "id": post["id"],
        "title": post.get("title", ""),
        "url": url,
        "subreddit": subreddit,
        "author": post.get("author", ""),
        "created": created,
        **result,
    }


def main():

    if not OPENROUTER_API_KEY:
        raise ValueError("Missing OPENROUTER_API_KEY")

    subreddit = SUBREDDIT.strip().removeprefix("r/").strip("/")

    until_ts = int(time.time())
    since_ts = until_ts - MONTHS_BACK * 30 * 24 * 60 * 60

    since_date = datetime.fromtimestamp(since_ts, tz=timezone.utc).strftime("%Y-%m-%d")
    print(f"Fetching r/{subreddit} posts since {since_date}")

    strong_posts = []
    review_posts = []
    all_results = []

    fetched = 0
    evaluated = 0
    errors = 0
    skip_counts = {}

    try:

        for post in fetch_posts(subreddit, since_ts, until_ts):

            if MAX_POSTS is not None and evaluated >= MAX_POSTS:
                print(f"\nReached MAX_POSTS={MAX_POSTS}, stopping.")
                break

            fetched += 1

            reason = should_skip(post)

            if reason:
                skip_counts[reason] = skip_counts.get(reason, 0) + 1
                continue

            title = post.get("title") or ""
            body = post.get("selftext") or ""

            try:

                answers = evaluate_post(title, body)

                result = calculate_result(answers)

            except requests.RequestException as error:
                errors += 1
                print("Jev API error:", error)
                continue

            except (KeyError, TypeError, ValueError) as error:
                errors += 1
                print("Evaluation error:", error)
                continue

            row = build_row(post, result)

            all_results.append(row)

            if result["category"] == "STRONG_PAIN":
                strong_posts.append(row)

            elif result["category"] == "REVIEW":
                review_posts.append(row)

            evaluated += 1

            print(
                f"[{evaluated}] {result['category']} "
                f"{result['overall_score']} — {title[:70]}"
            )

    except requests.RequestException as error:
        print("Arctic Shift API error:", error)
        print("Saving results collected so far...")

    finally:

        suffix = subreddit.lower()

        save_results(strong_posts, f"strong_pain_points_{suffix}.csv")

        save_results(review_posts, f"review_posts_{suffix}.csv")

        save_results(all_results, f"all_evaluated_posts_{suffix}.csv")

    print("\nFinished!")
    print("Fetched:", fetched)
    print("Skipped:", sum(skip_counts.values()), skip_counts)
    print("Errors:", errors)
    print("Strong:", len(strong_posts))
    print("Review:", len(review_posts))
    print("Evaluated:", len(all_results))


if __name__ == "__main__":
    main()
