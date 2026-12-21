
import csv
import json
import shutil
from pathlib import Path
from playwright.sync_api import sync_playwright

OUTPUT_JSON = Path("instagram_message_counts.json")
OUTPUT_CSV = Path("instagram_messages.csv")

PARTICIPANTS = {
    "comrade.sandri": "Aleks",
    "adri_isl": "Adri",
    "bulgarian_god": "You",
}

SCROLL_DISTANCE = 0.85
WAIT_MS = 300
EDGE_WAIT_MS = 900
EDGE_STABLE_LIMIT = 12
SAVE_EVERY_STEPS = 3
MAX_STEPS = 20000


def extract_messages(page):
    return page.evaluate("""(participants) => {
        const articles = [...document.querySelectorAll('[role="article"]')];

        return articles.map(article => {
            const text = (article.innerText || "").trim();
            if (!text) return null;

            let username = null;
            let node = article;

            for (let level = 0; node && level < 7; level++) {
                const labels = [
                    node.getAttribute("aria-label") || "",
                    ...[...node.querySelectorAll("[aria-label]")]
                        .map(el => el.getAttribute("aria-label") || "")
                ];

                for (const label of labels) {
                    const match =
                        label.match(/message from\\s+([\\w.]+)/i) ||
                        label.match(/profile page of\\s+([\\w.]+)/i);

                    if (match) {
                        username = match[1].toLowerCase();
                        break;
                    }
                }

                if (username) break;
                node = node.parentElement;
            }

            const timeElement = article.querySelector("time");

            const timestamp = timeElement
                ? (
                    timeElement.getAttribute("datetime") ||
                    timeElement.innerText ||
                    ""
                )
                : "";

            return {
                sender: username
                    ? (participants[username] || "Unknown")
                    : "Unknown",
                username: username || "",
                text,
                timestamp
            };
        }).filter(Boolean);
    }""", PARTICIPANTS)


def find_scroll_container(page):
    result = page.evaluate("""() => {
        const articles = [
            ...document.querySelectorAll('[role="article"]')
        ];

        if (!articles.length) return null;

        let node = articles[0].parentElement;

        while (node && node !== document.body) {
            const style = getComputedStyle(node);

            const scrollable =
                /(auto|scroll)/.test(
                    style.overflowY + " " + style.overflow
                );

            if (
                scrollable &&
                node.scrollHeight > node.clientHeight + 100 &&
                articles.every(article => node.contains(article))
            ) {
                node.setAttribute("data-ig-counter-scroll", "true");

                return {
                    selector: '[data-ig-counter-scroll="true"]',
                    reversed: style.flexDirection === "column-reverse"
                };
            }

            node = node.parentElement;
        }

        return null;
    }""")

    if not result:
        return None, False

    return page.locator(result["selector"]), result["reversed"]


def signature(message):
    return (
        message["sender"],
        message["username"],
        message["text"],
        message["timestamp"]
    )


def merge_batch(collected, batch):
    """
    Merge messages in chronological DOM order (newest to oldest).

    Uses sequence overlap rather than a global set of message
    contents. This preserves repeated messages while avoiding
    recounting overlapping sections.
    """

    if not batch:
        return 0

    if not collected:
        collected.extend(batch)
        return len(batch)

    old = [signature(m) for m in collected]
    new = [signature(m) for m in batch]

    # Case 1: Instagram has expanded the existing sequence.
    if len(new) >= len(old) and new[:len(old)] == old:
        additions = batch[len(old):]
        collected.extend(additions)
        return len(additions)

    # Case 2: This batch is an already-collected prefix.
    if len(old) >= len(new) and old[:len(new)] == new:
        return 0

    # Case 3: Find the largest overlap between the old
    # sequence's end and the new sequence's beginning.
    max_overlap = min(len(old), len(new))

    for size in range(max_overlap, 0, -1):
        if old[-size:] == new[:size]:
            additions = batch[size:]
            collected.extend(additions)
            return len(additions)

    # Case 4: The current batch is already contained in
    # the collected sequence.
    for start in range(len(old) - len(new) + 1):
        if old[start:start + len(new)] == new:
            return 0

    # No overlap found. Preserve the batch instead of
    # silently discarding potentially new messages.
    collected.extend(batch)
    return len(batch)


def get_counts(messages):
    counts = {
        "You": 0,
        "Aleks": 0,
        "Adri": 0,
        "Unknown": 0
    }

    for message in messages:
        counts[message["sender"]] += 1

    return counts


def save_results(messages, steps, status):
    counts = get_counts(messages)

    result = {
        "total_messages": len(messages),
        "counts": counts,
        "scroll_steps": steps,
        "status": status,
        "newest_message": messages[0] if messages else None,
        "oldest_message": messages[-1] if messages else None,
        "messages": messages
    }

    json_temp = Path(str(OUTPUT_JSON) + ".tmp")
    csv_temp = Path(str(OUTPUT_CSV) + ".tmp")

    json_temp.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    with csv_temp.open(
        "w",
        newline="",
        encoding="utf-8-sig"
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=[
                "sender",
                "username",
                "timestamp",
                "text"
            ]
        )

        writer.writeheader()
        writer.writerows(messages)

    json_temp.replace(OUTPUT_JSON)
    csv_temp.replace(OUTPUT_CSV)

    return counts


def backup_previous_results():
    for path in (OUTPUT_JSON, OUTPUT_CSV):
        if path.exists():
            backup = path.with_name(path.stem + "_previous" + path.suffix)
            shutil.copy2(path, backup)
            print(f"Previous results backed up: {backup}")


def print_results(messages, steps, status):
    counts = save_results(messages, steps, status)

    print("\n========== RESULTS ==========")
    print(f"You:     {counts['You']}")
    print(f"Aleks:   {counts['Aleks']}")
    print(f"Adri:    {counts['Adri']}")
    print(f"Unknown: {counts['Unknown']}")
    print(f"Total:   {len(messages)}")

    if messages:
        print("\nNewest message:")
        print(f"{messages[0]['sender']}: {messages[0]['text'][:150]}")

        print("\nOldest message reached:")
        print(f"{messages[-1]['sender']}: {messages[-1]['text'][:150]}")

    print(f"\nCollection status: {status}")
    print(f"Scroll steps: {steps}")

    print("\nSaved:")
    print(OUTPUT_JSON)
    print(OUTPUT_CSV)
    print("\nBrave remains open.")


def main():
    collected = []
    steps = 0
    edge_stable = 0
    status = "Running"

    backup_previous_results()

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(
            "http://127.0.0.1:9222"
        )

        pages = [
            page
            for context in browser.contexts
            for page in context.pages
            if "instagram.com" in page.url
        ]

        if not pages:
            print("Instagram was not found.")
            print("Open the group chat in Brave.")
            return

        page = pages[0]

        print("\nConnected to Instagram.")
        print("Finding the conversation scroll area...")

        page.wait_for_timeout(1000)

        container, reversed_scroll = find_scroll_container(page)

        if not container:
            print("Could not find the conversation scroll area.")
            return

        print(
            "Scroll direction:",
            "REVERSED" if reversed_scroll else "NORMAL"
        )

        # Start from the newest messages.
        if reversed_scroll:
            container.evaluate("(el) => { el.scrollTop = 0; }")
        else:
            container.evaluate("(el) => { el.scrollTop = el.scrollHeight; }")

        page.wait_for_timeout(700)

        position = container.evaluate("""el => ({
            top: el.scrollTop,
            height: el.scrollHeight,
            client: el.clientHeight
        })""")

        print(
            f"Scroll area: {position['height']}px total, "
            f"{position['client']}px visible."
        )

        print("\nCollecting messages...")
        print("Press Ctrl+C to stop safely.\n")

        try:
            while steps < MAX_STEPS:
                batch = extract_messages(page)
                new_count = merge_batch(collected, batch)

                steps += 1

                position = container.evaluate("""el => ({
                    top: el.scrollTop,
                    height: el.scrollHeight,
                    client: el.clientHeight
                })""")

                top = position["top"]
                height = position["height"]
                client = position["client"]

                if reversed_scroll:
                    at_edge = top <= -(height - client) + 3
                else:
                    at_edge = top <= 3

                if at_edge:
                    if new_count == 0:
                        edge_stable += 1
                    else:
                        edge_stable = 0
                else:
                    edge_stable = 0

                if steps == 1 or steps % 2 == 0 or new_count:
                    print(
                        f"Step {steps}: "
                        f"{len(collected)} messages | "
                        f"+{new_count} new | "
                        f"position {top:.0f}px | "
                        f"edge checks {edge_stable}/{EDGE_STABLE_LIMIT}"
                    )

                if new_count or steps % SAVE_EVERY_STEPS == 0:
                    save_results(collected, steps, "Running")

                if edge_stable >= EDGE_STABLE_LIMIT:
                    status = (
                        "No older messages loaded after "
                        f"{EDGE_STABLE_LIMIT} consecutive checks. "
                        "Beginning not independently verified."
                    )
                    break

                distance = client * SCROLL_DISTANCE

                if reversed_scroll:
                    container.evaluate(
                        "(el, distance) => { el.scrollTop -= distance; }",
                        distance
                    )
                else:
                    container.evaluate(
                        """(el, distance) => {
                            el.scrollTop = Math.max(
                                0,
                                el.scrollTop - distance
                            );
                        }""",
                        distance
                    )

                if at_edge:
                    page.wait_for_timeout(EDGE_WAIT_MS)
                else:
                    page.wait_for_timeout(WAIT_MS)

            else:
                status = "Safety limit reached."

            if status == "Running":
                status = "Collection stopped."

        except KeyboardInterrupt:
            status = "Manually interrupted. Partial results saved."
            print("\nCtrl+C detected. Saving progress...")

        except Exception as error:
            status = (
                f"Error: {type(error).__name__}: {error}"
            )
            print("\nAn error occurred:")
            print(status)

        finally:
            # Final attempt to collect the currently rendered messages.
            try:
                batch = extract_messages(page)
                merge_batch(collected, batch)
            except Exception:
                pass

            print_results(collected, steps, status)


if __name__ == "__main__":
    main()
