# Flyer poster: setup guide

Your Windows PC can post flyers from local folders to your Facebook Page on a custom dashboard schedule,
or on the legacy 09:00 and 18:00 schedule. Claude writes the caption and local SQLite keeps the posting history.

## 1. How a run works

| # | Step | If it fails |
|---|------|-------------|
| 1 | Task Scheduler starts `poster.py` | Missed times run when the PC is next available |
| 2 | Wait for the internet (5 tries, 1 minute apart) | Alert, stop |
| 3 | Claim the scheduled interval (or legacy half-day) in the local SQLite database | Already handled or posted within 6 hours: stop quietly |
| 4 | List the Active folder, finish any leftover moves | |
| 5 | Drop non-images, used, held and duplicate flyers | |
| 6 | None left | **"Flyer folder is empty" alert**, stop |
| 7 | `random.choice(pool)` picks one (also fine with one left) | |
| 8 | Download, turn upright, resize | Alert, file stays |
| 9 | Claude reads the flyer and writes the caption | Alert, file stays. On hold after 3 flyer problems |
| 10 | Mark `publishing`, upload photo to the Page | Refused: file stays, can be retried. Unclear: on hold (`needs_check`) |
| 11 | Mark `published`, then move to Posted, mark `posted` | Never reposted. Move retried next run |
| 12 | 4 or fewer left | "Flyers running low" alert |

A file is only moved after Facebook confirms the post.

## 2. Setup (do these once)

### A. PC
1. Install Python 3.11 or newer from python.org. Tick **Add python.exe to PATH**.
2. Unzip this folder somewhere permanent, for example `C:\flyer-poster`.
3. Set the PC time zone to Ghana (UTC).
4. Open PowerShell in the folder and run:
   `powershell -ExecutionPolicy Bypass -File .\setup.ps1`

This creates your settings file, `.env`. Open it in Notepad and fill it in as you go.

### B. Local flyer folders
The app creates `flyers\Active` and `flyers\Posted` in the project folder automatically. Put flyers to publish in `Active`. Successfully published flyers move to `Posted`. Set `FLYERS_DIR` in `.env` to choose another parent folder.

### C. Local history
Posting history and schedule slot claims are stored in `flyer-history.sqlite3` beside the app. The file is created automatically; keep it with the app and back it up with your other local settings.

### D. Claude
Create an API key at platform.claude.com and add credit. API use is billed separately from the Claude app,
including the free plan. Put the key in `ANTHROPIC_API_KEY`.

### E. Facebook
1. At developers.facebook.com/apps create an app with the **Manage everything on your Page** use case.
2. In Graph API Explorer, choose your app, add `pages_show_list`, `pages_read_engagement` and
   `pages_manage_posts`, then generate a user token and select your Page.
3. Run `.\.venv\Scripts\python.exe get_page_token.py` and copy the two lines it prints into `.env`.
   The Page ID may differ from the number in your profile link. Use the printed one.
4. **Switch the app to Live** (it asks for a privacy policy web address). Posts made by an app in
   Development mode are visible only to people with a role on the app, so the public sees nothing.
   Depending on your setup Meta may also ask for App Review.

### F. Alerts
Install the **ntfy** app on your phone. Make up a long random topic name, subscribe to it, and put the
same name in `NTFY_TOPIC`. Anyone who knows the name can read the alerts, so keep it hard to guess.

## 3. Safe testing, in this order

Put only 2 or 3 flyers in the Active folder for testing. Run each command from the project folder,
starting with `.\.venv\Scripts\python.exe poster.py`:

| Add | What it proves | Public? | Expect |
|-----|----------------|---------|--------|
| `--check` | Folders, database, Page, Claude key | No | `ALL CHECKS PASSED` |
| `--test-alert` | Phone alerts | No | Notification on your phone |
| `--dry-run` | Caption quality (run it several times) | No | Caption matches the flyer |
| `--test-publish` | Token can upload to the Page | No (hidden, then deleted) | `Hidden upload worked` |
| `--now` | The whole chain, **real post** | **Yes** | Post on the Page, file in Posted |

After `--now`:
- Open the Page in a private browser window, signed out, and confirm the post and picture show.
- Confirm the file moved and the local status is `posted` in `flyer-history.sqlite3`.
- To test the empty alert, take the other flyers out of the Active folder and run `--now` again.

## Local dashboard

Start the dashboard from this folder with `.\.venv\Scripts\python.exe app.py`, then open
`http://127.0.0.1:8765` in your browser. It runs only on this PC and uses the same `.env`,
local flyer folders as the poster. Posting history stays in the local SQLite database.

The dashboard shows your flyer counts, thumbnails of the flyers waiting in the queue, and offers the setup check, visible caption preview, hidden
photo upload test and test alert. **Publish a flyer** asks for confirmation because it creates a
real, public Facebook post. The **Flyers** section previews images in the configured Active and
Posted folders and uploads new images into Active. The **Posting schedule** lets you choose
an interval from 6 to 24 hours and an end date; enabling it requires confirmation because posts are
public. **Stop schedule** disables future runs, but does not interrupt a post already in progress.
The computer must be on or asleep for scheduled posts. Close the PowerShell window to stop the
dashboard. To use another port, set `FLYER_DASHBOARD_PORT` before starting `app.py`.

## Choosing Facebook Pages

Run `.\.venv\Scripts\python.exe get_page_token.py` and grant every Page you want to post to. It saves
them to `facebook-pages.json` (private, like `.env`). Under **Posting schedule**, tick the Pages and
enable or update the schedule. Each run posts the same flyer to every ticked Page, with a caption
written for each. **Publish** uses the last saved selection, or the `.env` Page if there is none.
If only some Pages accept a flyer, it still moves to Posted to avoid duplicates, and you get an alert.

**Published posts** lists the 12 latest posts on a connected Page. Only Facebook Pages are supported.

## 4. Turn on the schedule

Use **Posting schedule** in the dashboard to set a custom interval and end date. To keep the legacy
09:00 and 18:00 schedule instead, run:

`powershell -ExecutionPolicy Bypass -File .\schedule.ps1`

Then test it: Task Scheduler > FlyerPoster > Run. This posts for real if no post completed in the last 6 hours.

- Keep the PC **on or asleep and signed in**. It cannot post, or alert you, while shut down.
- Waking from sleep needs "Allow wake timers" enabled in Windows power settings.
- After downtime it posts once when it can. It does not post a backlog.

## 5. When you get an alert

Details are in `logs\poster.log` and the local database file `flyer-history.sqlite3`.

| Status | Meaning | What to do |
|--------|---------|------------|
| `failed` | Nothing was posted | Fix the cause (often an expired token or no API credit). It can be picked again |
| `needs_check` | May or may not be live | Look at the Page. Live: keep the status as `needs_check` and resolve it before posting again. Not live: clear the flyer record from the local database |
| `held` | Duplicate image, or caption failed 3 times | Check the file, then clear its record from the local database to allow it |
| `published` | Posted, move failed | Check folder sharing. The move retries itself |

If Facebook says the token is invalid (for example after a password change), repeat step E2 and E3.

## 6. Changing the captions

The system and user prompts are in `prompts.py`. They forbid invented dates, prices and links.
The program also rejects any caption containing a number, link or email that Claude did not read on the
flyer, and asks once more. This check cannot catch a wrong name or a month written in words, and it relies on
Claude reading the flyer correctly, so look over the posts during the first week.

## 7. Your original brief, mapped

| Brief | Here |
|-------|------|
| Make modules and filters | The steps in section 1, in `poster.py` |
| Array, random and empty-folder formulas | `pool` list, `random.choice(pool)`, `if not pool` |
| AI prompt | `prompts.py` |
| Error handling and alerts | Sections 1 and 5 |
| Manual testing | Section 3 |

Keep `.env` private. Back up the local `flyers` folders and `flyer-history.sqlite3` database as needed.
