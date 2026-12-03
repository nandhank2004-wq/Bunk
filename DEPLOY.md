# Putting the billing system online

## Files and layout
Everything is in ONE flat folder (no sub-folders), so you can upload all files to GitHub from a phone:
open github.com in your phone browser (Desktop site), create a new repository, choose **uploading an existing file**,
select ALL the files from the unzipped folder at once, and commit. Python files start with `bl_`; `server.py` and `wsgi.py` start the app.

## NOT Vercel
Vercel's disk is temporary and is wiped between requests, and this app keeps its database in a file. Bills would be lost.
Use a host with a permanent disk (below).

## Option C: Render, deploying straight from your GitHub repository (works from a phone)
Pricing seen on Render's pricing page (December 2026): cheapest paid web service US$7/month, permanent disk US$0.25 per GB per month,
so about US$7.25/month with a 1 GB disk. Source: https://render.com/pricing.md . I could not confirm whether free instances can attach a disk; do not rely on them. Check the page before paying.
The screen names below are from memory and may differ slightly.
1. Sign up at render.com with your GitHub account. Choose **New > Web Service** and pick your repository.
2. Language/runtime: **Docker** (it finds the `Dockerfile` itself). Instance type: the cheapest paid one.
3. Under **Disks**, add a disk: mount path `/data`, size 1 GB. Without this, data is lost on every deploy.
4. Under **Environment**, add `ADMIN_USERNAME` and `ADMIN_PASSWORD` (a long password only you know). Deploy.
5. When it shows your web address, add `PUBLIC_URL` with that address, and redeploy. Open the address and sign in.
6. After first sign-in, delete `ADMIN_PASSWORD` from the environment list.

The app is one small Python web service plus one database file (SQLite) in `DATA_DIR`.
**Whatever host you choose must give that folder permanent storage**, otherwise saved bills vanish on restart.

## Cost and host choice (checked December 2026)
- PythonAnywhere **free** accounts: web app expires after 1 month and must be renewed, so it is not suitable for a business.
- PythonAnywhere **Developer** plan: US$10/month, 5 GB storage, always-on HTTPS address `yourname.pythonanywhere.com`. Source: https://blog.pythonanywhere.com/222/
- Any host that runs Docker and offers a persistent volume also works (a small VPS, Fly.io, Railway, or Render's paid disk). Prices change, so check the host's current pricing page before you pay.

## Option A: PythonAnywhere (Developer plan)
1. Create an account, upgrade to Developer. Open a **Bash console**.
2. Upload this folder (zip it, use **Files > Upload**, then `unzip`), say into `/home/YOURNAME/arul-nandi-billing`.
3. `cd arul-nandi-billing && pip3 install --user -r requirements.txt` (you may skip gunicorn).
4. **Web** tab > Add a new web app > Manual configuration > Python 3.12.
5. Set *Source code* to the folder. Edit the WSGI file to contain only:
   ```python
   import os, sys
   sys.path.insert(0, "/home/YOURNAME/arul-nandi-billing")
   os.environ["DATA_DIR"] = "/home/YOURNAME/billing-data"
   os.environ["ADMIN_USERNAME"] = "admin"
   os.environ["ADMIN_PASSWORD"] = "a-long-password-only-you-know"
   os.environ["TRUST_PROXY"] = "1"
   os.environ["PUBLIC_URL"] = "https://YOURNAME.pythonanywhere.com"
   from wsgi import app as application
   ```
6. Press **Reload**. Open the address. You should see the sign-in page. Sign in as the admin.
7. Remove the `ADMIN_PASSWORD` line from the WSGI file after first sign-in (it is only used when there are no users).
PythonAnywhere may block outgoing email on some plans. If so, skip the SMTP settings and use the download-backup buttons (see Backups).

## Option B: Docker host with a volume
```
docker build -t billing .
docker run -d -p 8080:8080 -v billing-data:/data \
  -e ADMIN_USERNAME=admin -e ADMIN_PASSWORD='a-long-password' \
  -e PUBLIC_URL=https://your-domain billing
```
Put it behind HTTPS (the host's built-in HTTPS, Caddy, or nginx). Keep `COOKIE_SECURE=1` and `TRUST_PROXY=1`.
Set the same environment variables from `env-example.txt` in your host's dashboard.

## First-day checklist (inside the app, as admin)
1. **Settings > Fuels & prices**: prices start at zero on purpose. Enter today's Petrol, XP, Diesel, XtraGreen prices.
2. **Settings > Business** and **Bill layout**: address, phone, GSTIN, logo, paper size. Press **Preview bill**.
3. **Settings > Numbering**: set the prefix and the next number so it continues from your paper bills.
4. **Users**: create staff accounts; **Staff permissions**: choose what staff may do.
5. Print one real test bill on your printer and compare with your paper bill; adjust in Bill layout.

## Backups (read this)
- A consistent copy of the database is made automatically the first time anyone uses the system each day; the newest 30 are kept in `DATA_DIR/backups`.
- That folder is on the same disk as the database. For protection against losing the disk or account, set `SMTP_*` and `BACKUP_EMAIL` so each daily backup is also emailed, **or** download one regularly from **Settings > Backups**.
- To restore: stop the app, gunzip a backup, save it as `DATA_DIR/billing.sqlite3`, start the app.

## Forgot password
With email set up, the sign-in page emails a 30-minute reset link. Without email, the admin sees a "reset requested" badge on **Users** and presses **Reset link** to hand over a one-time link. If the only admin is locked out, set `ADMIN_USERNAME`/`ADMIN_PASSWORD` for a new database or use `Set password` from another admin.

## Updating the app
Upload new files over the old ones and reload. The database in `DATA_DIR` is untouched.

## Running the tests
`python3 -m unittest tests.test_api` (45 checks), and `tests/e2e_browser.py` drives a real browser against a local server.
