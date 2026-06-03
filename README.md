# Financial Intelligence Agent

Automated daily market intelligence brief for IB / coverage analyst preparation.

**Pipeline:** Gmail (IMAP) → Gemini API → Email (SMTP) + optional Notion page.
**Cost:** 0€ (Gemini free tier: 1500 req/day, we use 1).
**Author:** Kylian Sidibe.

---

## What it does

Every weekday at 9:30 AM CET, the system:
1. Connects to Gmail via IMAP and pulls newsletters from the last day (3 days on Mondays).
2. Extracts clean text from each newsletter (FT Unhedged, Aktionnaire, TLDR, etc.).
3. Sends them to **Google Gemini API** (free tier) for structured analysis.
4. Receives back a complete Market Intelligence Brief in pedagogical format.
5. Emails the brief to your inbox as a styled HTML email.
6. Optionally creates a Notion page under your parent page.

If any step fails, an error email is sent so you're never left in the dark.

---

## First-time setup (20 minutes)

### 1. Clone & install dependencies

```bash
cd %USERPROFILE%
git clone https://github.com/ksid2104/Newsletter-Automation.git financial-intelligence-agent
cd financial-intelligence-agent
pip install -r requirements.txt
```

### 2. Get a Gemini API key (FREE, 2 minutes)

1. Go to https://aistudio.google.com/apikey
2. Sign in with your Google account (any account works — you can use kyliansidibe7@gmail.com)
3. Click **"Create API key"**
4. Copy the key (looks like `AIzaSy...`)

### 3. Verify your Gmail app password

You already have one (`sbza ryzh odtq eczs`). Verify it's still active:
1. https://myaccount.google.com/apppasswords
2. If it's gone, generate a new one (label it "Financial Intelligence Agent")

### 4. Create your `.env` file

Copy `.env.example` to `.env` and fill in your real values:

```bash
copy .env.example .env
notepad .env
```

Fill in:
- `GMAIL_PRIMARY_APP_PASSWORD` (16 chars, no spaces)
- `GEMINI_API_KEY` (from step 2)
- `CREATE_NOTION_PAGE=false` (set to `true` later if you want Notion too)

### 5. Test the script manually

```bash
python run_daily_brief.py
```

You should see:
- `Connecting to Gmail IMAP for kyliansidibe7@gmail.com...`
- `Found X emails from FT@newsletters.ft.com`
- `Calling Gemini API...`
- `Brief generated (XXXX chars)`
- `Email sent successfully`

Check your inbox — the brief should be there within 1-2 minutes.

### 6. Set up the Windows scheduled task

```powershell
& "$env:USERPROFILE\financial-intelligence-agent\setup_scheduled_task.ps1"
```

The task runs weekdays at 9:30 AM. Verify with:

```powershell
Get-ScheduledTask -TaskName "MarketIntelligenceBrief" | Format-List
```

You're done. Tomorrow morning at 9:30, the brief lands in your inbox.

---

## Notion integration (optional)

If you want the brief also saved as a Notion page:

1. Create an internal integration: https://www.notion.so/profile/integrations
2. Copy the **Internal Integration Token** (starts with `secret_...` or `ntn_...`)
3. In Notion, open your parent page (the "Newsletters" page)
4. Click `...` → **Connections** → add your new integration
5. In `.env`, set:
   ```
   CREATE_NOTION_PAGE=true
   NOTION_TOKEN=ntn_xxxxxxxxxxxxxxxx
   ```

---

## Troubleshooting

### "GEMINI_API_KEY not set"
Your `.env` file is missing or the variable isn't filled in. Check `notepad .env`.

### "IMAP error: Invalid credentials"
Your Gmail app password is wrong. Regenerate at https://myaccount.google.com/apppasswords.

### "No newsletters found"
- Check that your newsletters arrive on `kyliansidibe7@gmail.com` (not just `b00821972@essec.edu`)
- The script only reads accounts you've configured an app password for
- ESSEC Outlook accounts don't allow IMAP app passwords by default

### "Brief is too short / low quality"
- Try changing `gemini_model` in `run_daily_brief.py` to `gemini-2.5-pro` (still free)
- Check the `logs/brief_YYYYMMDD.log` to see what the script extracted from the newsletters

### Email not arriving
- Check your spam folder
- Check `logs/brief_YYYYMMDD.log` for any SMTP errors
- The sender = destination (you're emailing yourself), which sometimes triggers spam filters

### Reading the ESSEC account too
ESSEC uses Microsoft 365, which doesn't allow Gmail-style app passwords. Two options:
- **Easiest**: set up auto-forwarding from ESSEC to your Gmail. Then the script picks up everything.
- **Advanced**: implement OAuth2 for Microsoft 365 (more complex, ask Claude for help if needed).

---

## Architecture

```
┌─────────────────┐
│ Task Scheduler  │  (Windows, 9:30 AM weekdays)
└────────┬────────┘
         │
         ▼
┌─────────────────────────────┐
│  run_daily_brief.py         │
│                             │
│  1. IMAP → Gmail            │ → pulls newsletters
│  2. BeautifulSoup           │ → extracts clean text
│  3. Gemini API              │ → analyzes & structures
│  4. SMTP → Gmail            │ → sends brief
│  5. Notion API (optional)   │ → creates page
└─────────────────────────────┘
```

No external dependencies on Claude Code, Claude Pro, or any paid service. Pure Python + free APIs.

---

## Files

| File | Purpose |
|------|---------|
| `run_daily_brief.py` | Main pipeline script |
| `requirements.txt` | Python dependencies |
| `.env.example` | Template for environment variables |
| `.env` | Your secrets (gitignored) |
| `run_brief_scheduler.bat` | Windows wrapper invoked by Task Scheduler |
| `setup_scheduled_task.ps1` | One-time setup of the Windows task |
| `.gitignore` | Prevents committing secrets |
| `logs/` | Daily execution logs |

---

## License

Personal project. Not for redistribution.
