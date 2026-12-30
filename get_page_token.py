"""One-time helper: turn a short-lived token into a long-lived Page token."""
import json
from getpass import getpass
from pathlib import Path

import requests

VERSION = "v27.0"
BASE = f"https://graph.facebook.com/{VERSION}"


def get(path, **params):
    body = requests.get(f"{BASE}/{path}", params=params, timeout=30).json()
    if "error" in body:
        raise SystemExit(body["error"]["message"])
    return body


app_id = input("App ID: ").strip()
secret = getpass("App secret (hidden): ").strip()
short = getpass("User token from Graph API Explorer (hidden): ").strip()

long_lived = get("oauth/access_token", grant_type="fb_exchange_token",
                 client_id=app_id, client_secret=secret, fb_exchange_token=short)["access_token"]
pages = get("me/accounts", access_token=long_lived)["data"]
if not pages:
    raise SystemExit("No Pages returned. Tick your Page when granting access.")
for page in pages:
    print(f"\nPage: {page['name']}\nFB_PAGE_ID={page['id']}\nFB_PAGE_TOKEN={page['access_token']}")
saved = [{"id": p["id"], "name": p["name"], "token": p["access_token"]} for p in pages]
(Path(__file__).resolve().parent / "facebook-pages.json").write_text(
    json.dumps(saved, indent=2), encoding="utf-8")
print(f"\nSaved {len(saved)} Page(s) to facebook-pages.json for the dashboard. Keep that file private.")
