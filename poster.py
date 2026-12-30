"""Post one random unposted flyer from local folders to a Facebook Page.

  python poster.py --check         test every connection, change nothing
  python poster.py --dry-run       write a caption for a random flyer, publish nothing
  python poster.py --test-publish  upload a HIDDEN photo to the Page, then delete it
  python poster.py --test-alert    send a test notification
  python poster.py --now           publish one flyer now (real post)
  python poster.py                 scheduled run: at most one post per half-day
"""
import argparse
import base64
import hashlib
import io
import json
import logging
import os
import random
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv
from PIL import Image, ImageOps

from prompts import SYSTEM_PROMPT, USER_PROMPT

APP_URL = "https://www.caliberdesk.com"

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env", encoding="utf-8-sig")
PAGES_FILE = ROOT / "facebook-pages.json"
SCHEDULE_FILE = ROOT / "dashboard-schedule.json"
HISTORY_FILE = ROOT / "flyer-history.sqlite3"

IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
FOLDER_TYPE = "application/vnd.google-apps.folder"
BLOCKED = {"publishing", "published", "posted", "needs_check", "held"}
MAX_CAPTION_FAILURES = 3
log = logging.getLogger("poster")


class NotPublished(Exception):
    """Facebook definitely did not publish. Safe to try again later."""


class Uncertain(Exception):
    """The post may or may not be live. Never retry automatically."""


def env(name, default=None):
    value = os.getenv(name, default)
    if not value:
        raise SystemExit(f"Missing setting {name} in .env")
    return value.strip()


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def notify(title, message):
    log.warning("ALERT %s: %s", title, message)
    topic = os.getenv("NTFY_TOPIC")
    if not topic:
        return False
    try:
        requests.post("https://ntfy.sh/", timeout=20, json={
            "topic": topic.strip(), "title": title, "message": message[:1000],
        }).raise_for_status()
        return True
    except requests.RequestException as e:
        log.error("Could not send the alert: %s", e)
        return False


# ---------- Local flyer folders ----------
class Drive:
    def __init__(self):
        base = Path(os.getenv("FLYERS_DIR", "flyers").strip() or "flyers")
        if not base.is_absolute():
            base = ROOT / base
        self.active = base / "Active"
        self.posted = base / "Posted"
        self.active.mkdir(parents=True, exist_ok=True)
        self.posted.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _file_id(path):
        return hashlib.sha256(path.name.encode("utf-8")).hexdigest()[:32]

    def folder(self, folder_id):
        path = Path(folder_id)
        return {"name": path.name, "capabilities": {"canAddChildren": path.is_dir()}}

    def list_folder(self, folder_id):
        files = []
        for path in sorted(Path(folder_id).iterdir(), key=lambda item: item.name.casefold()):
            if not path.is_file():
                continue
            mime_type = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                         ".png": "image/png", ".webp": "image/webp"}.get(path.suffix.lower())
            if not mime_type:
                mime_type = "application/octet-stream"
            digest = hashlib.md5(path.read_bytes()).hexdigest()
            files.append({"id": self._file_id(path), "name": path.name, "mimeType": mime_type,
                          "md5Checksum": digest, "capabilities": {"canMoveItemWithinDrive": True}})
        return files

    def list_active(self):
        return self.list_folder(self.active)

    def file(self, file_id):
        for folder in (self.active, self.posted):
            for path in folder.iterdir():
                if path.is_file() and self._file_id(path) == file_id:
                    mime_type = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                                 ".png": "image/png", ".webp": "image/webp"}.get(
                                     path.suffix.lower(), "application/octet-stream")
                    return {"id": file_id, "name": path.name, "mimeType": mime_type,
                            "parents": [str(folder)]}
        raise FileNotFoundError("Flyer not found in the local Active or Posted folders.")

    def download(self, file_id):
        file = self.file(file_id)
        return (Path(file["parents"][0]) / file["name"]).read_bytes()

    def upload_image(self, name, jpeg):
        path = self.active / name
        if path.exists():
            path = self.active / f"{path.stem}-{int(time.time())}{path.suffix}"
        path.write_bytes(jpeg)
        return {"id": self._file_id(path), "name": path.name, "mimeType": "image/jpeg",
                "md5Checksum": hashlib.md5(jpeg).hexdigest()}

    def move_to_posted(self, file_id):
        file = self.file(file_id)
        source = Path(file["parents"][0]) / file["name"]
        if source.parent == self.posted:
            return
        destination = self.posted / source.name
        if destination.exists():
            destination = self.posted / f"{source.stem}-{int(time.time())}{source.suffix}"
        source.replace(destination)


# ---------- Local posting history ----------
class Store:
    def __init__(self):
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS flyers (
                drive_file_id TEXT PRIMARY KEY,
                name TEXT,
                md5 TEXT,
                status TEXT NOT NULL DEFAULT 'new',
                failures INTEGER NOT NULL DEFAULT 0,
                caption TEXT,
                fb_post_id TEXT,
                posted_at TEXT,
                error TEXT,
                updated_at TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS post_slots (
                slot TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")

    @staticmethod
    def _connect():
        db = sqlite3.connect(HISTORY_FILE, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def flyers(self):
        with self._connect() as db:
            rows = db.execute("SELECT * FROM flyers ORDER BY drive_file_id").fetchall()
            return {row["drive_file_id"]: dict(row) for row in rows}

    def save(self, file_id, **fields):
        allowed = {"name", "md5", "status", "failures", "caption", "fb_post_id", "posted_at", "error"}
        fields = {key: value for key, value in fields.items() if key in allowed}
        fields.update(drive_file_id=file_id, updated_at=now_iso())
        columns = list(fields)
        updates = ", ".join(f"{key}=excluded.{key}" for key in columns if key != "drive_file_id")
        with self._connect() as db:
            db.execute(
                f"INSERT INTO flyers ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)}) "
                f"ON CONFLICT(drive_file_id) DO UPDATE SET {updates}",
                [fields[key] for key in columns],
            )

    def claim_slot(self, slot):
        """True if this run may post for the slot."""
        now = datetime.now(timezone.utc)
        stale = (now - timedelta(minutes=30)).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status, updated_at FROM post_slots WHERE slot=?", (slot,)).fetchone()
            if row is None:
                db.execute("INSERT INTO post_slots (slot,status,updated_at) VALUES (?, 'running', ?)",
                           (slot, now.isoformat()))
                return True
            if row["status"] == "failed" or (row["status"] == "running" and row["updated_at"] < stale):
                db.execute("UPDATE post_slots SET status='running', updated_at=? WHERE slot=?",
                           (now.isoformat(), slot))
                return True
            return False

    def finish_slot(self, slot, status):
        with self._connect() as db:
            db.execute("UPDATE post_slots SET status=?, updated_at=? WHERE slot=?",
                       (status, now_iso(), slot))

    def last_completed_post(self):
        with self._connect() as db:
            row = db.execute("SELECT updated_at FROM post_slots WHERE status='done' "
                             "ORDER BY updated_at DESC LIMIT 1").fetchone()
            return datetime.fromisoformat(row["updated_at"]) if row else None


# ---------- Image and caption ----------
def prepare_image(raw):
    """Upright JPEG, longest side 2000 px at most: readable and within API limits."""
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
    if img.mode != "RGB":
        rgba = img.convert("RGBA")
        img = Image.new("RGB", rgba.size, "white")
        img.paste(rgba, mask=rgba.getchannel("A"))
    img.thumbnail((2000, 2000))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def unsupported_facts(caption, flyer_text):
    """Numbers, links and emails in the caption that are not in the flyer text."""
    source = flyer_text.lower()
    digits = lambda s: set(re.findall(r"\d+", re.sub(r"(?<=\d),(?=\d{3})", "", s)))
    bad = sorted(digits(caption) - digits(source))
    links = re.findall(
        r"(?:https?://|www\.)\S+|[\w.+-]+@[\w-]+\.[\w.-]+|\b[\w-]+\.(?:com|org|net|gh|io)\b\S*",
        caption.lower())
    squashed = re.sub(r"\s+", "", source)
    bad += [x for x in (l.rstrip(".,!?)") for l in links) if x not in squashed]
    return bad


def tag(text, name):
    m = re.search(rf"<{name}>(.*?)</{name}>", text, re.S)
    return m.group(1).strip() if m else ""


def make_caption(jpeg, file, client=None, page_name=None):
    if client is None:
        import anthropic
        client = anthropic.Anthropic(api_key=env("ANTHROPIC_API_KEY"), max_retries=4)
    messages = [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                     "data": base64.b64encode(jpeg).decode()}},
        {"type": "text", "text": USER_PROMPT.format(
            page_name=page_name or os.getenv("PAGE_NAME") or "our Page",
            file_name=file["name"],
            description=file.get("description") or "none")},
    ]}]
    problem = ""
    for _ in range(2):
        reply = client.messages.create(
            model=env("CLAUDE_MODEL", "claude-sonnet-5-6"),
            max_tokens=4000, system=SYSTEM_PROMPT, messages=messages)
        text = "".join(b.text for b in reply.content if b.type == "text")
        caption, flyer_text = tag(text, "caption"), tag(text, "flyer_text")
        if reply.stop_reason != "end_turn":
            problem = f"Claude stopped early ({reply.stop_reason})"
        elif not caption or not flyer_text:
            problem = "no caption: " + (tag(text, "problem") or "unexpected reply")
        else:
            bad = unsupported_facts(caption, flyer_text)
            if not bad:
                return f"{caption.rstrip()}\n\n{APP_URL}"
            problem = f"caption contained details not found on the flyer: {bad}"
        messages += [
            {"role": "assistant", "content": text or "(empty)"},
            {"role": "user", "content": f"Rejected: {problem}. Try again in the same format. "
                                        "Copy every number and link exactly as printed, or leave it out."}]
    raise RuntimeError(problem)


# ---------- Facebook ----------
def graph_url(path):
    return f"https://graph.facebook.com/{env('GRAPH_VERSION', 'v27.0')}/{path}"


def load_pages():
    """Every Page with a token: the one in .env plus those in facebook-pages.json."""
    pages = {}
    page_id, token = os.getenv("FB_PAGE_ID"), os.getenv("FB_PAGE_TOKEN")
    if page_id and token:
        page_id = page_id.strip()
        pages[page_id] = {"id": page_id, "name": os.getenv("PAGE_NAME") or page_id, "token": token.strip()}
    if PAGES_FILE.exists():
        for page in json.loads(PAGES_FILE.read_text(encoding="utf-8-sig")):
            page_id = str(page["id"])
            pages[page_id] = {"id": page_id, "name": page.get("name") or page_id, "token": page["token"]}
    return pages


def selected_page_ids():
    """Pages chosen in the dashboard, else the .env Page."""
    if SCHEDULE_FILE.exists():
        chosen = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8")).get("page_ids")
        if chosen:
            return chosen
    default = os.getenv("FB_PAGE_ID", "").strip()
    return [default] if default else []


def target_pages():
    pages, chosen = load_pages(), selected_page_ids()
    missing = [page_id for page_id in chosen if page_id not in pages]
    if missing or not chosen:
        raise RuntimeError(
            f"No access token for the selected Facebook Page ({', '.join(missing) or 'none selected'}).")
    return [pages[page_id] for page_id in chosen]


def graph_get(page, path, **params):
    params["access_token"] = page["token"]
    try:
        body = requests.get(graph_url(path), params=params, timeout=30).json()
    except (requests.RequestException, ValueError):
        # The exception text can contain the request URL, which includes the token
        raise RuntimeError("Could not reach Facebook. Check your connection.") from None
    error = body.get("error")
    if error:
        if error.get("code") == 190:
            raise RuntimeError(f"The access token for {page['name']} has expired. "
                               "Run get_page_token.py to renew it.")
        raise RuntimeError(f"{page['name']}: {error.get('message', 'Facebook rejected the request.')}")
    return body


def publish_photo(jpeg, caption, page, published=True):
    try:
        r = requests.post(
            graph_url(f"{page['id']}/photos"), timeout=(20, 120),
            data={"message": caption, "published": str(published).lower(),
                  "access_token": page["token"]},
            files={"source": ("flyer.jpg", jpeg, "image/jpeg")})
    except requests.ConnectTimeout as e:
        raise NotPublished("could not reach Facebook") from e
    except requests.RequestException as e:
        raise Uncertain(f"connection dropped during upload ({type(e).__name__})") from e
    try:
        body = r.json()
    except ValueError:
        raise Uncertain(f"unreadable reply, HTTP {r.status_code}")
    if r.ok and body.get("id"):
        return body.get("post_id") or body["id"]
    err = body.get("error", {})
    detail = f"HTTP {r.status_code}, code {err.get('code')}: {err.get('message')}"
    if 400 <= r.status_code < 500 and err and err.get("code") not in (1, 2):
        raise NotPublished(detail)
    raise Uncertain(detail)


# ---------- The run ----------
def archive(drive, store, file):
    """Move a published flyer. A failure here never causes a second post."""
    try:
        drive.move_to_posted(file["id"])
        store.save(file["id"], status="posted", error=None)
        return True
    except Exception as e:
        notify("Flyer posted but not moved",
               f"{file['name']} will not be reposted. The move is retried next run. {e}")
        return False


def reconcile(drive, store, files, rows):
    """Tidy up anything an earlier run left unfinished."""
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=15)
    for f in files:
        row = rows.get(f["id"])
        if not row:
            continue
        if row["status"] == "published":
            archive(drive, store, f)
        elif row["status"] == "publishing" and datetime.fromisoformat(row["updated_at"]) < cutoff:
            store.save(f["id"], status="needs_check", error="run stopped during publishing")
            row["status"] = "needs_check"
            notify("Check the Page", f"A run stopped while publishing {f['name']}. See the README.")


def candidates(files, rows):
    used = {r["md5"]: r["name"] for r in rows.values()
            if r.get("md5") and r["status"] in ("publishing", "published", "posted", "needs_check")}
    pool = []
    for f in files:
        row = rows.get(f["id"], {})
        if f["mimeType"] in IMAGE_TYPES and row.get("status") not in BLOCKED:
            pool.append((f, row, used.get(f.get("md5Checksum"))))
    return pool


def post_one(drive, store):
    """Returns True if a flyer was published to at least one selected Page."""
    pages = target_pages()
    files = drive.list_active()
    rows = store.flyers()
    reconcile(drive, store, files, rows)

    pool = []
    for f, row, twin in candidates(files, rows):
        if twin:
            store.save(f["id"], name=f["name"], status="held", error=f"same image as {twin}")
            notify("Duplicate flyer skipped", f"{f['name']} is the same image as {twin}.")
        else:
            pool.append((f, row))

    if not pool:
        notify("Flyer folder is empty",
               f"No unposted flyers left. Add new ones to the Active folder. "
               f"Files there that cannot be posted: {len(files)}.")
        return False

    f, row = random.choice(pool)  # works the same with one file left
    log.info("Picked %s (%d available)", f["name"], len(pool))
    if not f.get("capabilities", {}).get("canMoveItemWithinDrive", True):
        raise RuntimeError(f"No permission to move {f['name']}. Nothing was posted.")

    try:
        jpeg = prepare_image(drive.download(f["id"]))
        captions = [make_caption(jpeg, f, page_name=page["name"]) for page in pages]
    except Exception as e:
        # Only problems with the flyer itself count towards putting it on hold
        bad_flyer = isinstance(e, (RuntimeError, OSError)) and not isinstance(e, ConnectionError)
        failures = row.get("failures", 0) + (1 if bad_flyer else 0)
        status = "held" if failures >= MAX_CAPTION_FAILURES else "failed"
        store.save(f["id"], name=f["name"], status=status, failures=failures, error=str(e)[:500])
        notify("Caption step failed", f"{f['name']} stays in the Active folder ({status}). {e}")
        raise

    store.save(f["id"], name=f["name"], md5=f.get("md5Checksum"), caption=captions[0],
               status="publishing", error=None)
    post_ids, refused, unclear = [], [], []
    for page, caption in zip(pages, captions):
        try:
            post_ids.append(publish_photo(jpeg, caption, page))
            log.info("Published %s to %s as %s", f["name"], page["name"], post_ids[-1])
        except NotPublished as e:
            refused.append(f"{page['name']}: {e}")
        except Exception as e:
            unclear.append(f"{page['name']}: {e}")
    problems = "; ".join(refused + unclear)

    if not post_ids:
        if unclear:
            store.save(f["id"], status="needs_check", error=problems[:500])
            notify("Check the Page", f"{f['name']} may or may not be live. It is on hold. {problems}")
            raise Uncertain(problems)
        store.save(f["id"], status="failed", error=problems[:500])
        notify("Facebook refused the post", f"{f['name']} stays in the Active folder. {problems}")
        raise NotPublished(problems)

    # Once any Page has the flyer it is never picked again, which avoids duplicate posts
    store.save(f["id"], status="published", fb_post_id=",".join(post_ids), posted_at=now_iso())
    if problems:
        notify("Flyer missed some Pages",
               f"{f['name']} was posted, but not confirmed everywhere. {problems}")
    archive(drive, store, f)
    left = len(pool) - 1
    if left <= 4:
        notify("Flyers running low", f"{left} unposted flyer(s) left.")
    return True


def check(drive, store):
    ok = True
    for label, folder_id in (("Active", drive.active), ("Posted", drive.posted)):
        info = drive.folder(folder_id)
        can = info["capabilities"]["canAddChildren"]
        ok &= can
        print(f"{label} folder: {info['name']} | can add files: {can}")
    files = drive.list_active()
    images = [f for f in files if f["mimeType"] in IMAGE_TYPES]
    stuck = [f["name"] for f in images if not f["capabilities"]["canMoveItemWithinDrive"]]
    other = [f["name"] for f in files if f["mimeType"] not in IMAGE_TYPES]
    print(f"Flyers found: {len(images)}")
    if other:
        print("Ignored (not JPG, PNG or WebP):", ", ".join(other))
    if stuck:
        ok = False
        print("CANNOT MOVE these:", ", ".join(stuck))
    
    print(f"Local posting history: {len(store.flyers())} flyers ({HISTORY_FILE.name})")
    
    for page in target_pages():
        try:
            print(f"Facebook Page: {graph_get(page, page['id'], fields='name')['name']}")
        except RuntimeError as e:
            ok = False
            print(f"Facebook Page: ERROR - {e}")
    
    # Check Claude API only if using a real key (not demo)
    api_key = env("ANTHROPIC_API_KEY", "")
    if api_key and "demo" not in api_key.lower():
        import anthropic
        model = env("CLAUDE_MODEL", "claude-sonnet-5-6")
        anthropic.Anthropic(api_key=api_key).models.retrieve(model)
        print("Claude API key and model: OK", model)
    else:
        print("Claude API key: Demo mode (skipped)")
    print("ALL CHECKS PASSED" if ok else "SOMETHING NEEDS FIXING (see above)")
    return ok


def random_flyer(drive):
    images = [f for f in drive.list_active() if f["mimeType"] in IMAGE_TYPES]
    if not images:
        raise SystemExit("No flyers in the Active folder.")
    f = random.choice(images)
    return f, prepare_image(drive.download(f["id"]))


def with_retries(make, tries=5, wait=60):
    """The network is often not ready just after a PC wakes up."""
    for attempt in range(1, tries + 1):
        try:
            drive, store = make()
            drive.list_active()
            store.flyers()
            return drive, store
        except Exception as e:
            log.warning("Connection attempt %d failed: %s", attempt, e)
            if attempt == tries:
                raise
            time.sleep(wait)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group()
    for flag in ("check", "dry-run", "test-publish", "test-alert", "now"):
        g.add_argument(f"--{flag}", action="store_true")
    a = p.parse_args()

    (ROOT / "logs").mkdir(exist_ok=True)
    handlers = [logging.FileHandler(ROOT / "logs" / "poster.log", encoding="utf-8")]
    if sys.stderr:  # pythonw.exe has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # emojis on Windows

    if a.test_alert:
        sent = notify("Test alert", "Your flyer poster can reach you.")
        print("Sent." if sent else "Not sent. Check NTFY_TOPIC.")
        return 0 if sent else 1

    try:
        if a.check:
            return 0 if check(Drive(), Store()) else 1
        if a.dry_run or a.test_publish:
            f, jpeg = random_flyer(Drive())
            print("Flyer:", f["name"])
            if a.dry_run:
                pages, chosen = load_pages(), selected_page_ids()
                names = [pages[i]["name"] for i in chosen if i in pages] or [None]
                for name in names:
                    if name:
                        print(f"\nPage: {name}")
                    print("\n" + make_caption(jpeg, f, page_name=name))
                return 0
            for page in target_pages():
                photo = publish_photo(jpeg, "Hidden test upload", page, published=False)
                gone = requests.delete(graph_url(photo), timeout=30,
                                       params={"access_token": page["token"]}).ok
                print(f"{page['name']}: hidden upload worked.",
                      "Deleted again." if gone else f"Delete photo {photo} by hand.")
            return 0

        schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8")) if SCHEDULE_FILE.exists() else None
        if not a.now and schedule is not None:
            if not schedule.get("enabled") or schedule.get("end_date", "") < datetime.now().date().isoformat():
                log.info("Automated schedule is stopped or expired. Nothing to do.")
                return 0

        drive, store = with_retries(lambda: (Drive(), Store()))
        t = datetime.now()
        if a.now:
            slot = f"manual-{t:%Y%m%d-%H%M%S}"
        elif schedule is not None:
            latest = store.last_completed_post()
            if latest and datetime.now(timezone.utc) - latest.astimezone(timezone.utc) < timedelta(hours=6):
                log.info("A post completed within the last 6 hours. Nothing to do.")
                return 0
            interval = int(schedule["interval_hours"])
            window = int(datetime.now(timezone.utc).timestamp() // (interval * 3600))
            slot = f"auto-v1-{interval}-{window}"
        else:
            slot = f"{t:%Y-%m-%d}-{'am' if t.hour < int(env('PM_STARTS_AT', '15')) else 'pm'}"
        if not store.claim_slot(slot):
            log.info("Slot %s already handled. Nothing to do.", slot)
            return 0
        status = "failed"
        try:
            status = "done" if post_one(drive, store) else "failed"
        finally:
            store.finish_slot(slot, status)
        return 0
    except Exception as e:
        log.exception("Run failed")
        notify("Flyer run failed", f"{type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
