import json
import os
import sys
from datetime import datetime, timezone
import requests

STATE_FILE = "sync_state.json"


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"last_synced_at": None, "synced_ids": [], "total_synced": 0}


def save_state(state):
    state["synced_ids"] = state["synced_ids"][-500:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def fetch_trakt_history(client_id, username, access_token, start_at):
    headers = {
        "Content-Type": "application/json",
        "trakt-api-version": "2",
        "trakt-api-key": client_id,
    }
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"

    target = username if username else "me"
    url = f"https://api.trakt.tv/users/{target}/history"
    params = {"limit": 50}
    if start_at:
        params["start_at"] = start_at

    resp = requests.get(url, headers=headers, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def push_to_simkl(items, simkl_client_id, simkl_token):
    if not (simkl_client_id and simkl_token):
        return "Simkl skipped (secrets not set)"

    payload = {"movies": [], "shows": []}
    for item in items:
        watched_at = item.get("watched_at")
        if item.get("type") == "movie" and "movie" in item:
            raw_ids = item["movie"].get("ids", {})
            clean_ids = {k: v for k, v in raw_ids.items() if k in ("imdb", "tmdb", "tvdb") and v}
            if clean_ids:
                payload["movies"].append({"watched_at": watched_at, "ids": clean_ids})

        elif item.get("type") == "episode" and "show" in item and "episode" in item:
            raw_ids = item["show"].get("ids", {})
            clean_ids = {k: v for k, v in raw_ids.items() if k in ("imdb", "tmdb", "tvdb") and v}
            ep = item["episode"]
            if clean_ids:
                payload["shows"].append({
                    "ids": clean_ids,
                    "seasons": [{
                        "number": ep.get("season", 1),
                        "episodes": [{"number": ep.get("number", 1), "watched_at": watched_at}]
                    }]
                })

    if not payload["movies"] and not payload["shows"]:
        return "Simkl skipped (no matching external IDs)"

    headers = {
        "Content-Type": "application/json",
        "simkl-api-key": simkl_client_id,
        "Authorization": f"Bearer {simkl_token}",
    }
    resp = requests.post("https://api.simkl.com/sync/history", headers=headers, json=payload, timeout=30)
    resp.raise_for_status()
    return f"Simkl synced ({len(payload['movies'])} movies, {len(payload['shows'])} episodes)"


def notify_discord(webhook_url, titles, simkl_status):
    if not webhook_url:
        return

    preview = "\n".join(f"- {t}" for t in titles[:15])
    if len(titles) > 15:
        preview += f"\n...and {len(titles) - 15} more"

    embed = {
        "title": f"Tokyo BH Server Sync ({len(titles)} new)",
        "description": preview,
        "color": 5814783,
        "footer": {"text": simkl_status},
        "timestamp": datetime.now(timezone.utc).isoformat()
    }
    requests.post(webhook_url, json={"embeds": [embed]}, timeout=20)


def main():
    client_id = os.getenv("TRAKT_CLIENT_ID", "").strip()
    username = os.getenv("TRAKT_USERNAME", "").strip()
    access_token = os.getenv("TRAKT_ACCESS_TOKEN", "").strip()

    if not client_id:
        print("TRAKT_CLIENT_ID is missing in GitHub Secrets. Exiting.")
        sys.exit(1)

    state = load_state()
    history = fetch_trakt_history(client_id, username, access_token, state.get("last_synced_at"))

    if not history:
        print("No history returned from Trakt.")
        return

    # First run sets baseline timestamp without re-syncing old history
    if not state.get("last_synced_at"):
        state["last_synced_at"] = history[0]["watched_at"]
        state["synced_ids"] = [h["id"] for h in history]
        save_state(state)
        print(f"Baseline initialized at {state['last_synced_at']}.")
        return

    known = set(state.get("synced_ids", []))
    new_items = [h for h in reversed(history) if h["id"] not in known]

    if not new_items:
        print("Up to date. No new watches found.")
        return

    titles = []
    for h in new_items:
        if h.get("type") == "movie":
            m = h["movie"]
            titles.append(f"{m['title']} ({m.get('year', '')})")
        elif h.get("type") == "episode":
            ep = h["episode"]
            titles.append(f"{h['show']['title']} S{ep['season']:02d}E{ep['number']:02d}")

    simkl_status = push_to_simkl(
        new_items,
        os.getenv("SIMKL_CLIENT_ID", "").strip(),
        os.getenv("SIMKL_ACCESS_TOKEN", "").strip()
    )
    notify_discord(os.getenv("DISCORD_WEBHOOK_URL", "").strip(), titles, simkl_status)

    for h in new_items:
        state["synced_ids"].append(h["id"])
    state["last_synced_at"] = new_items[-1]["watched_at"]
    state["total_synced"] = state.get("total_synced", 0) + len(new_items)
    save_state(state)

    print(f"Synced {len(new_items)} items. {simkl_status}")


if __name__ == "__main__":
    main()
