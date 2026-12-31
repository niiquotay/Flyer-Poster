"""Local web dashboard for the flyer poster."""

import base64
import binascii
import io
import json
import os
import re
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "web"
SCHEDULE_FILE = ROOT / "dashboard-schedule.json"
HOST = "127.0.0.1"
PORT = int(os.getenv("FLYER_DASHBOARD_PORT", "8765"))
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_UPLOAD_REQUEST_BYTES = 28 * 1024 * 1024
ACTION_FLAGS = {
    "check": "--check",
    "preview": "--dry-run",
    "test-publish": "--test-publish",
    "test-alert": "--test-alert",
    "publish": "--now",
}

_job_lock = threading.Lock()
_state_lock = threading.Lock()
_schedule_lock = threading.Lock()
_job = {
    "status": "idle",
    "action": None,
    "started_at": None,
    "finished_at": None,
    "message": "Ready when you are.",
    "output": "",
}


def _read_schedule():
    if not SCHEDULE_FILE.exists():
        return {"enabled": False, "interval_hours": 12, "end_date": None}
    schedule = json.loads(SCHEDULE_FILE.read_text(encoding="utf-8"))
    if not isinstance(schedule, dict) or type(schedule.get("enabled")) is not bool:
        raise ValueError("The saved schedule configuration is invalid.")
    interval = schedule.get("interval_hours")
    if isinstance(interval, bool) or not isinstance(interval, int) or not 6 <= interval <= 24:
        raise ValueError("The saved posting interval is invalid.")
    end_date = schedule.get("end_date")
    if end_date is not None:
        try:
            parsed_end_date = date.fromisoformat(end_date)
        except (TypeError, ValueError):
            raise ValueError("The saved schedule end date is invalid.") from None
        if parsed_end_date.isoformat() != end_date:
            raise ValueError("The saved schedule end date is invalid.")
    elif schedule["enabled"]:
        raise ValueError("The enabled schedule is missing an end date.")
    page_ids = schedule.get("page_ids", [])
    if not isinstance(page_ids, list) or not all(isinstance(i, str) for i in page_ids):
        raise ValueError("The saved Page selection is invalid.")
    return schedule


def _save_schedule(schedule):
    temporary = SCHEDULE_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(schedule, indent=2) + "\n", encoding="utf-8")
    temporary.replace(SCHEDULE_FILE)


def _powershell(arguments):
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(ROOT / "schedule.ps1"), *arguments],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=60, check=False,
    )
    if result.returncode:
        detail = _redact((result.stderr or result.stdout).strip())
        raise RuntimeError(detail or "Task Scheduler rejected the request.")
    return _redact(result.stdout.strip())


def _task_info():
    command = (
        "$task = Get-ScheduledTask -TaskName 'FlyerPoster' -ErrorAction SilentlyContinue; "
        "if ($null -eq $task) { @{ state = 'Not registered'; next_run = $null } | ConvertTo-Json -Compress } "
        "else { $info = Get-ScheduledTaskInfo -TaskName 'FlyerPoster'; "
        "@{ state = [string]$task.State; next_run = $(if ($info.NextRunTime) "
        "{ $info.NextRunTime.ToString('o') } else { $null }) } | ConvertTo-Json -Compress }"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=30, check=False,
    )
    if result.returncode:
        raise RuntimeError(_redact(result.stderr.strip()) or "Could not read the scheduled task.")
    return json.loads(result.stdout)


def _redact(text):
    secrets = [
        value for key, value in {**dotenv_values(ROOT / ".env"), **os.environ}.items()
        if any(part in key.upper() for part in ("TOKEN", "SECRET", "API_KEY"))
    ]
    try:
        pages = json.loads((ROOT / "facebook-pages.json").read_text(encoding="utf-8-sig"))
        secrets += [page["token"] for page in pages]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    for value in secrets:
        if value:
            text = text.replace(value, "[redacted]")
    return text


def _run_action(action):
    flag = ACTION_FLAGS[action]
    started_at = datetime.now(timezone.utc).isoformat()
    with _state_lock:
        _job.update(
            status="running",
            action=action,
            started_at=started_at,
            finished_at=None,
            message="Working…",
            output="",
        )
    try:
        result = subprocess.run(
            [sys.executable, str(ROOT / "poster.py"), flag],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
            check=False,
        )
        output = _redact((result.stdout + "\n" + result.stderr).strip())[-8000:]
        status = "succeeded" if result.returncode == 0 else "failed"
        message = (
            "Facebook confirmed the post successfully."
            if action == "publish" and result.returncode == 0
            else "Finished successfully." if result.returncode == 0
            else "The run failed. See details below."
        )
    except subprocess.TimeoutExpired:
        status, message, output = "failed", "The run exceeded the 15-minute limit.", ""
    except OSError as error:
        status, message, output = "failed", "Could not start the poster process.", _redact(str(error))
    except Exception as error:
        status, message, output = "failed", "The poster process encountered an error.", _redact(str(error))
    with _state_lock:
        _job.update(
            status=status,
            finished_at=datetime.now(timezone.utc).isoformat(),
            message=message,
            output=output,
        )
    _job_lock.release()


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "FlyerDashboard/1.0"

    def _headers(self, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self'; script-src 'self'; "
            "img-src 'self' data: https://*.fbcdn.net; connect-src 'self'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'",
        )
        self.end_headers()

    def _json(self, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self._headers("application/json; charset=utf-8", status)
        self.wfile.write(body)

    def _host_allowed(self):
        host = self.headers.get("Host", "").lower()
        return host in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def do_GET(self):
        if not self._host_allowed():
            return self._json({"error": "Local requests only."}, 403)

        route = urlparse(self.path).path
        if route == "/":
            return self._serve_file(WEB_ROOT / "index.html")
        if route == "/static/styles.css":
            return self._serve_file(WEB_ROOT / "styles.css")
        if route == "/static/app.js":
            return self._serve_file(WEB_ROOT / "app.js")
        if route == "/api/folders":
            try:
                from poster import Drive

                drive = Drive()
                return self._json({
                    "active": {"id": str(drive.active), "name": drive.folder(drive.active)["name"]},
                    "posted": {"id": str(drive.posted), "name": drive.folder(drive.posted)["name"]},
                })
            except Exception as error:
                return self._json({"error": _redact(str(error))}, 503)
        if route == "/api/flyers":
            folder = parse_qs(urlparse(self.path).query).get("folder", ["active"])[0]
            if folder not in ("active", "posted"):
                return self._json({"error": "Choose the Active or Posted folder."}, 400)
            try:
                from poster import IMAGE_TYPES, Drive

                drive = Drive()
                folder_id = drive.active if folder == "active" else drive.posted
                files = [
                    {"id": f["id"], "name": f["name"], "mime_type": f["mimeType"]}
                    for f in drive.list_folder(folder_id) if f["mimeType"] in IMAGE_TYPES
                ]
                return self._json({"files": files})
            except Exception as error:
                return self._json({"error": _redact(str(error))}, 503)
        preview_match = re.fullmatch(r"/api/flyers/([A-Za-z0-9_-]+)/preview", route)
        if preview_match:
            try:
                from poster import IMAGE_TYPES, Drive, prepare_image

                drive = Drive()
                file = drive.file(preview_match.group(1))
                if file["mimeType"] not in IMAGE_TYPES or not set(file.get("parents", [])) & {
                    str(drive.active), str(drive.posted)
                }:
                    return self._json({"error": "Flyer not found in a configured folder."}, 404)
                jpeg = prepare_image(drive.download(file["id"]))
                self._headers("image/jpeg")
                self.wfile.write(jpeg)
                return
            except Exception as error:
                return self._json({"error": _redact(str(error))}, 503)
        if route == "/api/schedule":
            try:
                schedule = _read_schedule()
                task = _task_info()
                schedule["legacy"] = not SCHEDULE_FILE.exists()
                schedule["task_state"] = task["state"]
                schedule["next_run"] = task["next_run"]
                configured = schedule.get("enabled", False)
                legacy = schedule["legacy"] and task["state"] not in ("Not registered", "Disabled")
                if schedule.get("end_date") and schedule["end_date"] < date.today().isoformat():
                    configured = False
                schedule["enabled"] = bool(
                    (configured or legacy) and task["state"] not in ("Not registered", "Disabled")
                )
                return self._json(schedule)
            except (OSError, ValueError, RuntimeError) as error:
                return self._json({"error": _redact(str(error))}, 503)
        if route == "/api/pages":
            try:
                from poster import load_pages, selected_page_ids

                return self._json({
                    "pages": [{"id": p["id"], "name": p["name"]} for p in load_pages().values()],
                    "selected": selected_page_ids(),
                })
            except Exception as error:
                return self._json({"error": _redact(str(error))}, 503)
        if route == "/api/posts":
            page_id = parse_qs(urlparse(self.path).query).get("page", [""])[0]
            try:
                from poster import graph_get, load_pages

                page = load_pages().get(page_id)
                if not page:
                    return self._json({"error": "Choose a connected Facebook Page."}, 400)
                result = graph_get(page, f"{page['id']}/published_posts", limit=12,
                                   fields="id,message,created_time,permalink_url,full_picture")
                return self._json({"posts": [
                    {key: post.get(key) for key in
                     ("id", "message", "created_time", "permalink_url", "full_picture")}
                    for post in result.get("data", [])
                ]})
            except Exception as error:
                return self._json({"error": _redact(str(error))}, 503)
        if route == "/api/job":
            with _state_lock:
                return self._json(dict(_job))
        if route == "/api/status":
            try:
                from poster import IMAGE_TYPES, Drive, Store, candidates

                files = Drive().list_active()
                images = [f for f in files if f["mimeType"] in IMAGE_TYPES]
                data = {"active_images": len(images), "updated_at": datetime.now(timezone.utc).isoformat()}
                try:
                    rows = Store().flyers()
                except (Exception, SystemExit) as error:
                    data["history_error"] = _redact(str(error))
                    queue = images
                else:
                    queue = [f for f, _, twin in candidates(files, rows) if not twin]
                    counts = {}
                    attention = []
                    for row in rows.values():
                        status = row.get("status", "unknown")
                        counts[status] = counts.get(status, 0) + 1
                        if status in ("held", "needs_check"):
                            attention.append({
                                "id": row.get("drive_file_id"),
                                "name": row.get("name") or "Unnamed flyer",
                                "status": status,
                                "detail": _redact(row.get("error") or "No extra details were recorded."),
                            })
                    data.update(
                        ready=len(queue),
                        posted=counts.get("posted", 0),
                        held=counts.get("held", 0),
                        needs_check=counts.get("needs_check", 0),
                        attention=attention,
                    )
                data["queue"] = [{"id": f["id"], "name": f["name"]} for f in queue]
                return self._json(data)
            except Exception as error:
                return self._json({"error": _redact(str(error))}, 503)
        return self._json({"error": "Not found."}, 404)

    def do_POST(self):
        if not self._host_allowed():
            return self._json({"error": "Local requests only."}, 403)
        route = urlparse(self.path).path
        limits = {"/api/actions": 1024, "/api/schedule": 1024,
                  "/api/attention/resolve": 1024,
                  "/api/upload": MAX_UPLOAD_REQUEST_BYTES}
        if route not in limits:
            return self._json({"error": "Not found."}, 404)
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            return self._json({"error": "Send a JSON request."}, 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > limits[route]:
                raise ValueError("Invalid request size.")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("Invalid request.")
        except (ValueError, json.JSONDecodeError):
            return self._json({"error": "Invalid request."}, 400)

        if route == "/api/attention/resolve":
            file_id = body.get("id")
            resolution = body.get("resolution")
            if not isinstance(file_id, str) or not file_id or resolution not in ("posted", "retry"):
                return self._json({"error": "Choose a valid attention item and resolution."}, 400)
            try:
                from poster import Drive, Store, now_iso

                store = Store()
                row = store.flyers().get(file_id)
                if not row or row.get("status") not in ("held", "needs_check"):
                    return self._json({"error": "This item no longer needs attention. Refresh the dashboard."}, 409)
                if resolution == "posted":
                    if row.get("status") != "needs_check":
                        return self._json({"error": "Only an unresolved post can be marked as posted."}, 400)
                    drive = Drive()
                    try:
                        drive.file(file_id)
                    except FileNotFoundError:
                        pass
                    else:
                        drive.move_to_posted(file_id)
                    store.save(file_id, status="posted", posted_at=now_iso(), error=None)
                    message = "Marked as posted and cleared from Attention."
                else:
                    store.save(file_id, status="failed", error=None)
                    message = "Cleared from Attention and released for retry."
                return self._json({"message": message})
            except Exception as error:
                return self._json({"error": _redact(str(error))}, 503)

        if route == "/api/actions":
            action = body.get("action")
            if not isinstance(action, str) or action not in ACTION_FLAGS:
                return self._json({"error": "Unknown action."}, 400)
            if action == "publish" and body.get("confirm_public_post") is not True:
                return self._json({"error": "Confirm before publishing publicly."}, 400)
            if not _job_lock.acquire(blocking=False):
                return self._json({"error": "Another action is already running."}, 409)

            with _state_lock:
                _job.update(status="queued", action=action, message="Starting…", output="")
            thread = threading.Thread(target=_run_action, args=(action,), daemon=True)
            thread.start()
            return self._json({"accepted": True, "action": action}, 202)

        if route == "/api/schedule":
            action = body.get("action")
            if action not in ("start", "stop"):
                return self._json({"error": "Choose start or stop."}, 400)
            try:
                with _schedule_lock:
                    if action == "stop":
                        _powershell(["-Stop"])
                        try:
                            schedule = _read_schedule()
                        except (OSError, ValueError):
                            schedule = {"interval_hours": 12, "end_date": None}
                        schedule["enabled"] = False
                        schedule["updated_at"] = datetime.now(timezone.utc).isoformat()
                        _save_schedule(schedule)
                    else:
                        schedule = _read_schedule()
                        interval = body.get("interval_hours")
                        if isinstance(interval, bool) or not isinstance(interval, int) or not 6 <= interval <= 24:
                            return self._json({"error": "Choose an interval from 6 to 24 hours."}, 400)
                        try:
                            end_date = date.fromisoformat(body.get("end_date", ""))
                        except (TypeError, ValueError):
                            return self._json({"error": "Choose a valid end date."}, 400)
                        if end_date < date.today() or end_date > date.today() + timedelta(days=365):
                            return self._json({"error": "End date must be within the next 365 days."}, 400)
                        page_ids = body.get("page_ids")
                        if not isinstance(page_ids, list) or not page_ids or not all(
                            isinstance(i, str) for i in page_ids
                        ):
                            return self._json({"error": "Select at least one Facebook Page."}, 400)
                        page_ids = list(dict.fromkeys(page_ids))
                        try:
                            from poster import Store, graph_get, load_pages

                            pages = load_pages()
                            if any(i not in pages for i in page_ids):
                                return self._json({"error": "Choose only connected Facebook Pages."}, 400)
                        except Exception as error:
                            return self._json({"error": _redact(str(error))}, 503)
                        try:
                            for page_id in page_ids:
                                graph_get(pages[page_id], page_id, fields="name")
                        except RuntimeError as error:
                            return self._json({"error": _redact(str(error))}, 503)
                        try:
                            Store().flyers()
                        except (Exception, SystemExit) as error:
                            return self._json({"error": "Local posting history is unavailable, so "
                                               f"posts cannot run: {_redact(str(error))}"}, 503)
                        _powershell(["-IntervalHours", str(interval), "-EndDate", end_date.isoformat()])
                        schedule = {
                            "enabled": True,
                            "interval_hours": interval,
                            "end_date": end_date.isoformat(),
                            "page_ids": page_ids,
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                        }
                        try:
                            _save_schedule(schedule)
                        except OSError as save_error:
                            try:
                                _powershell(["-Stop"])
                            except (OSError, RuntimeError, subprocess.SubprocessError) as stop_error:
                                raise RuntimeError(
                                    "Schedule setup failed and the new task could not be disabled: "
                                    f"{_redact(str(stop_error))}"
                                ) from save_error
                            raise
                task = _task_info()
                schedule["task_state"] = task["state"]
                schedule["next_run"] = task["next_run"]
                return self._json(schedule)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                return self._json({"error": _redact(str(error))}, 503)

        if route == "/api/upload":
            name, encoded = body.get("name"), body.get("data")
            if not isinstance(name, str) or not isinstance(encoded, str):
                return self._json({"error": "Choose an image to upload."}, 400)
            try:
                raw = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError):
                return self._json({"error": "The selected file could not be read."}, 400)
            if not raw or len(raw) > MAX_UPLOAD_BYTES:
                return self._json({"error": "Choose an image smaller than 20 MB."}, 413)
            safe_name = name.replace("\\", "/").rsplit("/", 1)[-1]
            stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", Path(safe_name).stem).strip(" .")
            if not stem:
                return self._json({"error": "Choose a file with a valid name."}, 400)
            try:
                from PIL import Image
                from poster import prepare_image
            except ImportError as error:
                return self._json({"error": _redact(str(error))}, 503)

            try:
                with Image.open(io.BytesIO(raw)) as image:
                    if image.format not in ("JPEG", "PNG", "WEBP"):
                        return self._json({"error": "Choose a JPG, PNG, or WebP image."}, 415)
                    if image.width * image.height > 40_000_000:
                        return self._json({"error": "The image dimensions are too large."}, 413)
                jpeg = prepare_image(raw)
            except (OSError, ValueError, Image.DecompressionBombError) as error:
                return self._json({"error": f"Could not process this image: {_redact(str(error))}"}, 400)
            try:
                from poster import Drive

                result = Drive().upload_image(stem[:150] + ".jpg", jpeg)
                return self._json({"file": {"id": result["id"], "name": result["name"]}}, 201)
            except Exception as error:
                return self._json({"error": _redact(str(error))}, 503)

    def _serve_file(self, path):
        try:
            body = path.read_bytes()
        except OSError:
            return self._json({"error": "Dashboard files are missing."}, 404)
        content_type = "text/html; charset=utf-8" if path.suffix == ".html" else (
            "text/css; charset=utf-8" if path.suffix == ".css" else "text/javascript; charset=utf-8"
        )
        self._headers(content_type)
        self.wfile.write(body)

    def log_message(self, format_string, *args):
        pass


if __name__ == "__main__":
    print(f"Flyer dashboard: http://{HOST}:{PORT}")
    print("Press Ctrl+C to stop.")
    ThreadingHTTPServer((HOST, PORT), DashboardHandler).serve_forever()
