#!/usr/bin/env python3
"""
Financial Intelligence Agent - Production Script
Author: Kylian Sidibe
Version: 2.0 (29 May 2026)

Pipeline:
1. Fetch newsletters from Gmail via IMAP (both accounts)
2. Extract clean text content
3. Send to Gemini API for structured analysis
4. Email the brief back to inbox via SMTP
5. (Optional) Create a Notion page

All credentials are loaded from environment variables via .env file.
"""

import os
import sys
import smtplib
import imaplib
import email
import json
import logging
from email.message import EmailMessage
from email.header import decode_header
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# ==============================================================================
# CONFIGURATION
# ==============================================================================

CONFIG = {
    # Email accounts to scan
    "gmail_accounts": [
        {
            "email": os.getenv("GMAIL_PRIMARY_EMAIL", "kyliansidibe7@gmail.com"),
            "app_password": os.getenv("GMAIL_PRIMARY_APP_PASSWORD", ""),
        },
        # Add ESSEC account if you generate an app password for it
        # {
        #     "email": "b00821972@essec.edu",
        #     "app_password": os.getenv("GMAIL_ESSEC_APP_PASSWORD", ""),
        # },
    ],

    # Where to send the final brief
    "destination_email": os.getenv("DESTINATION_EMAIL", "kyliansidibe7@gmail.com"),

    # Sender (must match one of the accounts above)
    "sender_email": os.getenv("GMAIL_PRIMARY_EMAIL", "kyliansidibe7@gmail.com"),
    "sender_app_password": os.getenv("GMAIL_PRIMARY_APP_PASSWORD", ""),

    # Gemini API
    "gemini_api_key": os.getenv("GEMINI_API_KEY", ""),
    "gemini_model": "gemini-2.0-flash-exp",  # Free tier, very capable

    # Notion (optional)
    "notion_token": os.getenv("NOTION_TOKEN", ""),
    "notion_parent_page_id": os.getenv("NOTION_PARENT_PAGE_ID", "3698cfa1915c8003b413ce24bc431191"),
    "create_notion_page": os.getenv("CREATE_NOTION_PAGE", "false").lower() == "true",

    # Newsletter sources (sender email patterns to look for)
    "newsletter_senders": [
        "FT@newsletters.ft.com",
        "newsletters.ft.com",
        "team@aktionnaire.com",
        "dan@tldrnewsletter.com",
        "tldrnewsletter.com",
    ],

    # Logging
    "log_dir": Path(__file__).parent / "logs",
}

# Setup logging
CONFIG["log_dir"].mkdir(exist_ok=True)
log_file = CONFIG["log_dir"] / f"brief_{datetime.now().strftime('%Y%m%d')}.log"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(log_file, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)


# ==============================================================================
# STEP 1: FETCH NEWSLETTERS FROM GMAIL VIA IMAP
# ==============================================================================

def get_lookback_days() -> int:
    """Monday looks back 3 days (covers weekend), other weekdays look back 1 day."""
    weekday = datetime.now().weekday()
    return 3 if weekday == 0 else 1


def fetch_newsletters_from_account(account: dict, lookback_days: int) -> list:
    """Fetch recent newsletters from one Gmail account via IMAP."""
    newsletters = []

    if not account["app_password"]:
        log.warning(f"No app password for {account['email']}, skipping.")
        return newsletters

    try:
        log.info(f"Connecting to Gmail IMAP for {account['email']}...")
        mail = imaplib.IMAP4_SSL("imap.gmail.com", 993)
        mail.login(account["email"], account["app_password"])
        mail.select("INBOX")

        # Build search query: recent emails from newsletter senders
        since_date = (datetime.now() - timedelta(days=lookback_days)).strftime("%d-%b-%Y")

        # Search for each sender separately and merge results
        all_ids = set()
        for sender in CONFIG["newsletter_senders"]:
            status, data = mail.search(None, f'(SINCE "{since_date}" FROM "{sender}")')
            if status == "OK" and data[0]:
                ids = data[0].split()
                all_ids.update(ids)
                log.info(f"  Found {len(ids)} emails from {sender}")

        log.info(f"  Total unique emails: {len(all_ids)}")

        # Fetch each email
        for email_id in all_ids:
            try:
                status, msg_data = mail.fetch(email_id, "(RFC822)")
                if status != "OK":
                    continue

                raw = msg_data[0][1]
                msg = email.message_from_bytes(raw)

                # Decode subject
                subject_raw = msg.get("Subject", "")
                subject_parts = decode_header(subject_raw)
                subject = "".join(
                    part.decode(enc or "utf-8") if isinstance(part, bytes) else part
                    for part, enc in subject_parts
                )

                sender = msg.get("From", "")
                date_str = msg.get("Date", "")

                # Extract body
                body = extract_email_body(msg)

                newsletters.append({
                    "subject": subject,
                    "sender": sender,
                    "date": date_str,
                    "body": body,
                    "account": account["email"],
                })
            except Exception as e:
                log.warning(f"Failed to parse email {email_id}: {e}")

        mail.close()
        mail.logout()

    except Exception as e:
        log.error(f"IMAP error for {account['email']}: {e}")

    return newsletters


def extract_email_body(msg) -> str:
    """Extract clean text from email, stripping HTML."""
    body_html = ""
    body_text = ""

    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition", ""))
            if "attachment" in disp:
                continue
            try:
                payload = part.get_payload(decode=True)
                if payload is None:
                    continue
                charset = part.get_content_charset() or "utf-8"
                decoded = payload.decode(charset, errors="replace")
                if ctype == "text/html":
                    body_html += decoded
                elif ctype == "text/plain":
                    body_text += decoded
            except Exception:
                continue
    else:
        try:
            payload = msg.get_payload(decode=True)
            if payload:
                charset = msg.get_content_charset() or "utf-8"
                content = payload.decode(charset, errors="replace")
                if msg.get_content_type() == "text/html":
                    body_html = content
                else:
                    body_text = content
        except Exception:
            pass

    # Prefer HTML (cleaner with BeautifulSoup), fallback to plain text
    if body_html:
        soup = BeautifulSoup(body_html, "html.parser")
        # Remove scripts, styles, and tracking pixels
        for tag in soup(["script", "style", "head", "meta", "link"]):
            tag.decompose()
        text = soup.get_text(separator="\n")
        # Clean up excessive whitespace
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        return "\n".join(lines)

    return body_text.strip()


def fetch_all_newsletters() -> list:
    """Fetch newsletters from all configured accounts."""
    lookback = get_lookback_days()
    log.info(f"Looking back {lookback} day(s) for newsletters")

    all_newsletters = []
    for account in CONFIG["gmail_accounts"]:
        newsletters = fetch_newsletters_from_account(account, lookback)
        all_newsletters.extend(newsletters)

    log.info(f"Total newsletters fetched: {len(all_newsletters)}")
    return all_newsletters


# ==============================================================================
# STEP 2: ANALYZE WITH GEMINI API
# ==============================================================================

def build_analysis_prompt(newsletters: list) -> str:
    """Build the prompt sent to Gemini."""
    now = datetime.now()
    date_fr = now.strftime("%A %d %B %Y")
    # Translate weekday/month to French
    fr_days = {"Monday": "Lundi", "Tuesday": "Mardi", "Wednesday": "Mercredi",
               "Thursday": "Jeudi", "Friday": "Vendredi", "Saturday": "Samedi", "Sunday": "Dimanche"}
    fr_months = {"January": "Janvier", "February": "Février", "March": "Mars", "April": "Avril",
                 "May": "Mai", "June": "Juin", "July": "Juillet", "August": "Août",
                 "September": "Septembre", "October": "Octobre", "November": "Novembre", "December": "Décembre"}
    for en, fr in fr_days.items():
        date_fr = date_fr.replace(en, fr)
    for en, fr in fr_months.items():
        date_fr = date_fr.replace(en, fr)

    # Build sources list
    sources_text = "\n".join(
        f"--- SOURCE {i+1}: {n['subject']} (de {n['sender']}, le {n['date']}) ---\n{n['body'][:8000]}"
        for i, n in enumerate(newsletters)
    )

    prompt = f"""Tu es un analyste financier senior chez Rothschild/JPMorgan, niveau Managing Director. Tu rédiges un Market Intelligence Brief quotidien pour un étudiant ESSEC BBA en préparation d'alternance en coverage corporate / analyse crédit.

DATE DU BRIEF : {date_fr}
NOMBRE DE SOURCES : {len(newsletters)}

NEWSLETTERS À ANALYSER :
{sources_text}

INSTRUCTIONS DE RÉDACTION :

Le brief DOIT suivre EXACTEMENT cette structure (utilise les emojis et titres tels quels) :

## 📰 Sources du Brief
Liste les newsletters trouvées (sender, subject, date). Indique le total.

## 🎯 Top 3 Takeaways
Les 3 messages les plus importants de la journée. Format : titre en gras + 2-3 phrases d'explication.

## 📚 Contexte : les termes expliqués
Explique TOUS les termes techniques/jargon qui apparaissent dans le brief. Format : **Terme** = définition claire avec analogie si possible.

## 🌍 Macro & Policy
Synthèse macro (banques centrales, fiscalité, géopolitique). Prose pédagogique, pas de listes.
Termine par : > 💡 **Analyst Lens :** [angle d'analyste senior, 2-3 phrases]

## 💼 Corporate & Deal Flow
Deals M&A, IPOs, levées de fonds, restructurations. Prose narrative.
Termine par : > 💡 **Analyst Lens :** [angle d'analyste senior]

## 📈 Sectors & Themes
Tendances sectorielles et thématiques transverses.
Termine par : > 💡 **Analyst Lens :** [angle d'analyste senior]

## ⚠️ Risk Radar
3-4 risques identifiés cette semaine. Format paragraphes (pas bullets).

## 🔍 Signal vs Noise
**Signal :** [ce qui compte vraiment]
**Noise :** [le bruit médiatique à ignorer]

## 💻 Tech Pulse
Section condensée sur l'actu tech, lien fait avec la finance/macro quand pertinent.

## 📊 Key Figures
4-6 chiffres clés du jour en bullet points. Format : **chiffre** : explication.

## 💭 Questions to Ask Today
3-4 questions intelligentes qu'un analyst se poserait aujourd'hui. Format prose.

## 🎓 Learning Moment
Un concept financier/macro à approfondir aujourd'hui. 2-3 paragraphes pédagogiques.

## 📌 Synthèse pour Kylian
Conclusion personnalisée : quel est le concept à retenir, comment l'utiliser en entretien IB.

RÈGLES IMPORTANTES :
- Niveau INTERMÉDIAIRE-AVANCÉ (étudiant finance BBA 2A → 3A)
- TOUJOURS expliquer les termes techniques
- TOUJOURS donner le "pourquoi" et "et alors ?"
- PROSE NATURELLE dans les sections (sauf Key Figures et Sources)
- Ton respectueux, ni condescendant ni grandiloquent
- Connecte les newsletters entre elles quand possible
- Format Markdown standard

GÉNÈRE LE BRIEF MAINTENANT :"""

    return prompt


def analyze_with_gemini(newsletters: list) -> str:
    """Send newsletters to Gemini API and get back the structured brief."""
    if not CONFIG["gemini_api_key"]:
        raise ValueError("GEMINI_API_KEY not set in environment")

    if not newsletters:
        return "## ⚠️ Aucune newsletter trouvée aujourd'hui\n\nVérifie que tes abonnements sont actifs et que les emails arrivent bien dans la boîte."

    prompt = build_analysis_prompt(newsletters)

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{CONFIG['gemini_model']}:generateContent"

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": CONFIG["gemini_api_key"],
    }

    payload = {
        "contents": [{
            "parts": [{"text": prompt}]
        }],
        "generationConfig": {
            "temperature": 0.7,
            "maxOutputTokens": 8192,
        }
    }

    log.info(f"Calling Gemini API ({CONFIG['gemini_model']})...")
    response = requests.post(url, headers=headers, json=payload, timeout=120)

    if response.status_code != 200:
        log.error(f"Gemini API error {response.status_code}: {response.text}")
        raise RuntimeError(f"Gemini API failed: {response.status_code}")

    data = response.json()
    brief_markdown = data["candidates"][0]["content"]["parts"][0]["text"]
    log.info(f"Brief generated ({len(brief_markdown)} chars)")

    return brief_markdown


# ==============================================================================
# STEP 3: SEND EMAIL VIA SMTP
# ==============================================================================

def markdown_to_html(md: str) -> str:
    """Convert Markdown brief to nice HTML email."""
    # Lightweight Markdown → HTML conversion (no external lib needed)
    html = md

    # Headers
    import re
    html = re.sub(r"^## (.+)$", r'<h2 style="color:#0066cc;border-bottom:1px solid #ddd;padding-bottom:6px;margin-top:28px;">\1</h2>', html, flags=re.MULTILINE)
    html = re.sub(r"^### (.+)$", r'<h3 style="color:#0066cc;">\1</h3>', html, flags=re.MULTILINE)

    # Bold
    html = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html)
    # Italic
    html = re.sub(r"\*(.+?)\*", r"<em>\1</em>", html)

    # Blockquotes (Analyst Lens)
    html = re.sub(
        r"^> (.+)$",
        r'<blockquote style="background:#fff8e6;border-left:4px solid #f5a623;padding:12px 16px;margin:12px 0;border-radius:4px;">\1</blockquote>',
        html, flags=re.MULTILINE
    )

    # Lists
    lines = html.split("\n")
    out = []
    in_list = False
    for line in lines:
        if line.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{line[2:]}</li>")
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(line)
    if in_list:
        out.append("</ul>")
    html = "\n".join(out)

    # Paragraphs (double newlines)
    html = re.sub(r"\n\n+", "</p><p>", html)
    html = f"<p>{html}</p>"

    # Wrap in nice template
    template = f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><style>
body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; line-height: 1.7; color: #222; max-width: 800px; margin: 0 auto; padding: 24px; background: #f8f9fa; }}
.container {{ background: white; padding: 36px; border-radius: 8px; box-shadow: 0 2px 8px rgba(0,0,0,0.06); }}
h1 {{ color: #0066cc; border-bottom: 3px solid #0066cc; padding-bottom: 12px; }}
strong {{ color: #000; }}
blockquote {{ font-style: italic; }}
ul {{ padding-left: 20px; }}
li {{ margin-bottom: 6px; }}
.footer {{ margin-top: 36px; padding-top: 16px; border-top: 1px solid #eee; color: #999; font-size: 12px; text-align: center; }}
</style></head>
<body><div class="container">
<h1>📊 Market Intelligence Brief</h1>
{html}
<div class="footer">Financial Intelligence Agent · Brief généré automatiquement via Gemini API</div>
</div></body></html>"""

    return template


def send_email(subject: str, markdown_body: str, html_body: str):
    """Send the brief via SMTP."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = CONFIG["sender_email"]
    msg["To"] = CONFIG["destination_email"]
    msg.set_content(markdown_body)  # Plain text fallback
    msg.add_alternative(html_body, subtype="html")

    log.info(f"Sending email to {CONFIG['destination_email']}...")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(CONFIG["sender_email"], CONFIG["sender_app_password"])
        server.send_message(msg)
    log.info("Email sent successfully")


def send_error_email(error_message: str, newsletters_found: list = None):
    """Fallback: send a simple email when the main pipeline fails."""
    body = f"""⚠️ Le brief automatique a échoué ce matin.

Erreur : {error_message}

"""
    if newsletters_found:
        body += f"Newsletters trouvées dans la boîte ({len(newsletters_found)}) :\n"
        for n in newsletters_found:
            body += f"  - {n['subject']} (de {n['sender']})\n"
        body += "\nTu peux les lire directement, ou demander à Claude de te générer un brief manuellement."
    else:
        body += "Aucune newsletter n'a pu être lue. Vérifie tes abonnements et les credentials Gmail."

    msg = EmailMessage()
    msg["Subject"] = "⚠️ Market Brief - Erreur ce matin"
    msg["From"] = CONFIG["sender_email"]
    msg["To"] = CONFIG["destination_email"]
    msg.set_content(body)

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(CONFIG["sender_email"], CONFIG["sender_app_password"])
            server.send_message(msg)
        log.info("Error notification sent")
    except Exception as e:
        log.error(f"Even the error email failed: {e}")


# ==============================================================================
# STEP 4: OPTIONAL - CREATE NOTION PAGE
# ==============================================================================

def create_notion_page(brief_markdown: str):
    """Create a Notion page with the brief (optional)."""
    if not CONFIG["create_notion_page"]:
        log.info("Notion page creation disabled (set CREATE_NOTION_PAGE=true to enable)")
        return

    if not CONFIG["notion_token"]:
        log.warning("NOTION_TOKEN not set, skipping Notion page creation")
        return

    now = datetime.now()
    date_fr = now.strftime("%d %B %Y")

    url = "https://api.notion.com/v1/pages"
    headers = {
        "Authorization": f"Bearer {CONFIG['notion_token']}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    # Notion has a 2000-char limit per block, so we chunk the markdown
    chunks = [brief_markdown[i:i+1900] for i in range(0, len(brief_markdown), 1900)]
    blocks = [
        {
            "object": "block",
            "type": "paragraph",
            "paragraph": {
                "rich_text": [{"type": "text", "text": {"content": chunk}}]
            }
        }
        for chunk in chunks
    ]

    payload = {
        "parent": {"page_id": CONFIG["notion_parent_page_id"]},
        "icon": {"type": "emoji", "emoji": "📊"},
        "properties": {
            "title": {
                "title": [{"type": "text", "text": {"content": f"📊 Market Brief - {date_fr}"}}]
            }
        },
        "children": blocks,
    }

    log.info("Creating Notion page...")
    response = requests.post(url, headers=headers, json=payload, timeout=30)
    if response.status_code == 200:
        log.info(f"Notion page created: {response.json().get('url', 'OK')}")
    else:
        log.error(f"Notion API error {response.status_code}: {response.text}")


# ==============================================================================
# MAIN
# ==============================================================================

def main():
    """Main pipeline."""
    log.info("=" * 70)
    log.info(f"FINANCIAL INTELLIGENCE AGENT - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    log.info("=" * 70)

    # Skip weekends
    if datetime.now().weekday() > 4:
        log.info("Weekend - skipping execution")
        return

    newsletters = []
    try:
        # Step 1: Fetch newsletters
        newsletters = fetch_all_newsletters()

        if not newsletters:
            log.warning("No newsletters found")
            send_error_email("Aucune newsletter trouvée dans la boîte ce matin.")
            return

        # Step 2: Analyze with Gemini
        brief_md = analyze_with_gemini(newsletters)

        # Step 3: Send email
        now = datetime.now()
        date_fr = now.strftime("%d %B %Y")
        html_body = markdown_to_html(brief_md)
        send_email(
            subject=f"📊 Market Intelligence Brief - {date_fr}",
            markdown_body=brief_md,
            html_body=html_body,
        )

        # Step 4: Optional Notion page
        create_notion_page(brief_md)

        log.info("✅ Pipeline completed successfully")

    except Exception as e:
        log.exception(f"Pipeline failed: {e}")
        try:
            send_error_email(str(e), newsletters)
        except Exception as e2:
            log.error(f"Error notification also failed: {e2}")
        sys.exit(1)


if __name__ == "__main__":
    main()
