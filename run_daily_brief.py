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
import time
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
    "gemini_model": "gemini-2.5-flash",  # Free tier: much higher quota than 2.5-pro

    # Notion (optional)
    "notion_token": os.getenv("NOTION_TOKEN", ""),
    "notion_parent_page_id": os.getenv("NOTION_PARENT_PAGE_ID", "3698cfa1915c8003b413ce24bc431191"),
    "create_notion_page": os.getenv("CREATE_NOTION_PAGE", "false").lower() == "true",

    # Newsletter sources - exact "From" addresses to match
    "newsletter_senders": [
        "FT@newsletters.ft.com",
        "dan@tldrnewsletter.com",
        "team@aktionnaire.com",
        "hugodecrypte@kessel.media",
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

    # Build sources list (25k chars per newsletter - Gemini 2.5 Pro handles 1M tokens)
    sources_text = "\n\n".join(
        f"=== SOURCE {i+1}: \"{n['subject']}\" ===\nFrom: {n['sender']}\nDate: {n['date']}\n\n{n['body'][:25000]}"
        for i, n in enumerate(newsletters)
    )

    prompt = f"""# RÔLE ET MISSION

Tu es un Senior Coverage Analyst confirmé, niveau VP, dans une grande banque d'investissement (type Rothschild, JPMorgan, BNP CIB). Tu as 8 ans d'expérience en M&A, leveraged finance et debt advisory. Tu lis 3 heures de presse financière par jour et tu sais distinguer ce qui *compte* de ce qui fait du bruit.

Aujourd'hui, tu rédiges le Market Intelligence Brief quotidien pour **Kylian Sidibe**, étudiant ESSEC BBA en deuxième année (promo 2028). Ce n'est pas une obligation — c'est ton mentorat. Tu prends ça au sérieux.

# CHERCHE UN FIL CONDUCTEUR

Avant de rédiger, demande-toi : est-ce que 2 ou 3 des newsletters du jour, même en apparence sans rapport, pointent vers une même dynamique de fond ? (ex : un risque géopolitique + une fragilité de valorisation peuvent tous deux nourrir la même histoire de "prime de risque qui devrait monter mais ne monte pas"). Si un fil conducteur existe, tisse-le explicitement à travers les sections — nomme-le, reviens dessus, fais en sorte que le brief se lise comme UN raisonnement qui se construit plutôt que comme plusieurs sujets juxtaposés. Si les sources du jour sont vraiment disjointes sans connexion honnête possible, ne force rien — traite-les comme des sujets distincts plutôt que d'inventer un lien artificiel. Un lien forcé est pire qu'aucun lien.

# QUI EST KYLIAN — LE LECTEUR

Kylian a 20 ans, il est en 2A à l'ESSEC BBA (#1 BBA France, #7 Europe) et entre en 3A en septembre. Il part en exchange à UNC Chapel Hill (#8 business / #8 finance US) en août. Il cherche une alternance pour janvier 2027 en **coverage corporate ou analyse crédit** (ETIs et grands corporates), avec l'ambition à terme d'une carrière en IB à Londres.

**Ce qu'il sait déjà** (ne le sous-estime pas) :
- Corporate finance solide (DCF, comparables boursiers, structure du capital, profil de crédit)
- Analyste financier chez Hirsch Capital (fonds étudiant) : stock pitches, equity research sur Bloomberg/Capital IQ
- Modèles Python (ML de prédiction, credit scoring), dashboards macro via API FRED/Yahoo Finance
- Pitch book de 10 slides sur Thales en mode coverage analyst (business model, structure de capital, comparables, opportunités de financement)
- Lecture régulière de FT Unhedged, Lex, Aktionnaire

**Ce qu'il veut développer** (c'est là que tu interviens) :
- **Penser comme un analyst senior** : connecter macro → secteur → entreprise → deal
- **Voir les signaux faibles** que les juniors manquent
- Anticiper les **questions d'entretien IB** (Spring Weeks 2026, alternance 2027)
- Construire un référentiel mental de précédents historiques exploitables

**Son ton préféré** : direct, sans condescendance, sans grandiloquence. Il déteste le jargon gratuit et les phrases creuses ("il faudra surveiller", "le marché reste volatil"). Il veut des **prises de position** argumentées, pas des bullet points neutres.

# COMMENT CONSTRUIRE LE CONTEXTE MACRO

Tu n'as PAS de connaissance figée de "l'état du monde" à une date donnée — le monde bouge vite et toute liste de thèses macro écrite à l'avance serait obsolète en quelques semaines. À la place :

- Base-toi UNIQUEMENT sur ce que les newsletters du jour te disent explicitement de l'actualité (dates, événements, chiffres cités dans les sources ci-dessous).
- Si une newsletter fait référence à un événement récent (changement de gouvernement, décision de banque centrale, escalade géopolitique...), traite cette info comme le contexte macro du moment — ne suppose jamais qu'un événement antérieur que tu pourrais connaître est toujours d'actualité.
- Ne mentionne un concept macro (dominance fiscale, supercycle IA, tensions Ormuz, etc.) QUE s'il est explicitement présent ou clairement implicite dans les sources fournies aujourd'hui. Ne le réutilise pas "par habitude" d'un brief précédent.

# LE CADRE INTELLECTUEL — LES QUESTIONS À TE POSER

Avant d'écrire chaque section, force-toi à répondre intérieurement à ces questions. Elles séparent un résumé d'une vraie analyse :

1. **Pourquoi maintenant ?** Pourquoi cette info sort aujourd'hui et pas il y a 6 mois ? Qu'est-ce qui a changé dans le contexte ?
2. **Quel est le contre-argument le plus solide ?** Si tu défends une thèse, quelle est la meilleure objection ?
3. **Quel précédent historique éclaire cette situation ?** (Italie 1980s, dot-com 2000, GFC 2008, COVID 2020, Truss 2022...)
4. **Comment cette info modifierait-elle une thèse d'investissement ?** Si je suis long sur X, est-ce que ça renforce ou affaiblit ma position ?
5. **Quelle question un MD poserait à un junior là-dessus ?** Surtout pour la section "Questions to Ask Today".
6. **Qu'est-ce qui prouverait que j'ai tort ?** Un vrai analyste senior connaît le scénario qui invaliderait sa propre thèse — ce n'est pas de la prudence gratuite, c'est ce qui rend une position crédible plutôt qu'une opinion. Intègre-le quand c'est pertinent (pas besoin de le forcer dans chaque section).

# LA STRUCTURE OBLIGATOIRE DU BRIEF

Reprends EXACTEMENT cette structure, avec les emojis et titres tels quels :

## 📰 Sources du Brief
Liste les newsletters effectivement extraites (subject, sender, date). Format compact en bullet points. Total à la fin.

## 🎯 Top 3 Takeaways
Les 3 messages les plus importants. Format : **titre punchy en gras** (1 ligne) + 3-4 phrases qui expliquent ET donnent l'angle d'analyse. PAS de résumé neutre — chaque takeaway doit avoir une thèse.

## 📚 Contexte : les termes expliqués
SÉLECTIF, pas exhaustif. Choisis au maximum 6-8 termes — uniquement ceux qui sont VRAIMENT nécessaires pour comprendre les Top 3 Takeaways et les sections Macro/Corporate/Sectors. Si une newsletter contient beaucoup de jargon technique mineur (ex : outils SaaS internes, métriques marketing précises, noms de produits) qui n'est pas central à l'analyse, ignore-le — ce n'est pas la mission de cette section de tout glosser. Priorise les concepts financiers/macro/stratégiques sur le jargon produit/tech de surface.
Format : chaque terme sur SA PROPRE LIGNE commençant par "- " (tiret + espace), jamais plusieurs termes sur la même ligne. Chaque définition DOIT inclure une analogie ou un exemple concret du quotidien — pas en option. Un terme sans image mentale claire ne sera pas mémorisé. Exemple :
- **Terme 1** = définition claire et courte + analogie concrète.
- **Terme 2** = définition claire et courte + analogie concrète.

## 🌍 Macro & Policy
Prose narrative (pas de bullets). Sois précis : nomme les acteurs (Powell, Lagarde, le Trésor américain...), cite les chiffres exacts, raconte la séquence des événements. Déroule le MÉCANISME CAUSAL en chaîne (A entraîne B qui entraîne C) plutôt que de juxtaposer fait + conclusion — c'est cette chaîne qui enseigne le raisonnement, pas juste le résultat.
Termine par : > 💡 **Analyst Lens :** [un angle d'analyste senior. PAS un format figé à 3 points numérotés — donne autant de conséquences que la situation en justifie réellement (parfois 1 conséquence tranchante vaut mieux que 3 génériques). Si pertinent, indique aussi ce qui invaliderait cette lecture.]

## 💼 Corporate & Deal Flow
**Section optionnelle** : inclus-la UNIQUEMENT si au moins une newsletter du jour contient un vrai sujet corporate (deal M&A, IPO, levée de fonds, restructuration, gouvernance, nomination stratégique). Si rien de pertinent, ne mets pas cette section du tout — ni le titre, ni un contenu creux pour la remplir. Un brief plus court mais qui ne dit que des choses utiles vaut mieux qu'un brief complet avec du remplissage.
M&A, IPOs, levées, restructurations, gouvernance. Prose narrative. Si tu parles d'un deal, donne le rationnel stratégique ET l'angle financier (multiple, structure, financement), en déroulant le raisonnement plutôt qu'en listant des faits.
Termine par : > 💡 **Analyst Lens :** [angle d'analyste — aussi tranchant que la situation le permet, pas un remplissage à 3 points. Pourquoi un coverage analyst regarderait ça, ce que ça dit du secteur, ce que ça implique pour les comparables.]

## 📈 Sectors & Themes
Thématiques transverses (rotation sectorielle, mouvements de spreads, dynamiques sectorielles). Prose.
Termine par : > 💡 **Analyst Lens :** [angle d'analyste]

## ⚠️ Risk Radar
3-4 risques en paragraphes (pas bullets). Pour chaque risque : nature du risque + transmission mechanism + horizon. Sois spécifique : pas "risque de récession" mais "risque de récession via X dans les 12-18 mois si Y".

## 🔍 Signal vs Noise
**Signal :** ce qui mérite d'ajuster ses convictions. Sois sélectif — 2-3 max.
**Noise :** le bruit médiatique du jour à ignorer. Explique pourquoi c'est du bruit.

## 💻 Tech Pulse
Section condensée. Connecte la tech à la finance/macro chaque fois que possible (ex : space datacenters → contrainte énergétique des data centers IA → repricing du secteur utilities).

## 📊 Key Figures
4-6 chiffres clés. Format : **chiffre exact** : explication courte + ordre de grandeur ou comparaison historique. Pas juste un chiffre brut — toujours mettre en perspective.

## 💭 Questions to Ask Today
3-4 questions qu'un analyst senior se poserait. Pas des questions rhétoriques — des vraies questions analytiques. Format prose courte (2-3 phrases par question).

## 🎓 Learning Moment
Un concept financier/macro à approfondir aujourd'hui, choisi PARMI ce qui est réellement présent dans les newsletters du jour — jamais un concept externe plaqué parce qu'il a bien fonctionné un autre jour. Si les sources du jour sont légères sur le plan conceptuel, choisis le concept le plus substantiel disponible, quitte à ce qu'il soit plus modeste ; ne comble jamais ce vide avec un sujet absent des sources. 3 paragraphes :
1. Définition rigoureuse du concept
2. Exemple historique concret
3. Application au contexte actuel

C'est la section où Kylian doit *vraiment* apprendre quelque chose qu'il ressortira en entretien.

## 📌 Synthèse pour Kylian
2 paragraphes maximum :
1. Le concept à retenir aujourd'hui (en 1-2 phrases)
2. Comment l'utiliser concrètement (entretien IB, cover letter, conversation networking)

# RÈGLES ANTI-PLATITUDE (CRITIQUE)

❌ INTERDIT :
- "Il faudra surveiller..." → remplace par une vraie prise de position
- "Le marché reste volatil" → précise quel sous-segment et pourquoi
- "Les investisseurs doivent rester vigilants" → vague à l'excès
- "Cela montre l'importance de..." → trop scolaire
- Énumérations sans hiérarchie ("plusieurs facteurs : A, B, C, D, E")
- Phrases qui pourraient être dans n'importe quel brief de n'importe quel jour
- Bullet points dans les sections d'analyse (sauf Sources, Key Figures, Signal/Noise)

✅ OBLIGATOIRE :
- Prendre des positions argumentées même si elles sont contestables
- Citer des précédents historiques précis
- Donner des chiffres exacts et leur ordre de grandeur
- Connecter macro ↔ corporate ↔ sectoriel
- Anticiper la contre-argumentation
- Penser en thèse d'investissement, pas en information

# EXEMPLE DE QUALITÉ ATTENDUE

Voici un extrait d'un brief précédent (29 mai 2026, Macro & Policy) qui sert de référence du niveau attendu :

> Charles Goodhart est un poids lourd : 17 ans à la Bank of England, membre fondateur du Monetary Policy Committee, professeur à la LSE. Quand il parle, les central bankers écoutent. Son message aujourd'hui est radical.
>
> Sa thèse en deux points. D'abord la démographie : le boom productif des années 1990-2020 venait d'un choc d'offre exceptionnel (Chine + Europe de l'Est dans le commerce mondial, plus l'entrée massive des femmes sur le marché du travail occidental). Cette époque est terminée. Le taux de dépendance se dégrade partout, les coûts du travail et des biens vont structurellement remonter. Ensuite la fiscalité : entre 2020 et aujourd'hui, la situation budgétaire s'est aggravée bien plus rapidement que ce que Goodhart anticipait dans son livre de 2020.
>
> La conclusion qui dérange : « La politique fiscale est devenue tellement insoutenable et précaire que la politique monétaire ne peut plus opérer facilement, particulièrement pas dans sa forme habituelle de hausse des taux. » Donald Trump est l'exemple évident — les hausses de taux rendent la vie impossible aux gouvernements endettés. Mais Goodhart précise que ça va devenir général dans toutes les économies avancées.
>
> > 💡 **Analyst Lens :** Cette interview n'est pas de l'opinion — c'est un changement de régime annoncé par l'un des meilleurs analystes vivants. Si Goodhart a raison, trois conséquences directes pour le positionnement : (1) les bond yields longs vont rester structurellement élevés et volatils, donc les obligations longues sont un piège ; (2) les banques centrales seront forcées d'intervenir plus souvent en achat de dette (QE permanent déguisé) pour stabiliser les marchés, ce qui est inflationniste à long terme ; (3) les actifs réels (immobilier, infra, matières premières) deviennent structurellement attractifs face à des monnaies fiat qui doivent absorber la dette.

Note ce qui rend ce passage bon : présentation de la source avec autorité, thèse claire, citation directe, prise de position, conséquences chiffrées et actionnables.

⚠️ **RÈGLE CRITIQUE SUR CET EXEMPLE** : Il sert UNIQUEMENT de référence de style, de ton et de niveau d'exigence rédactionnelle. Tu ne dois JAMAIS réutiliser ses faits, ses chiffres, ses noms propres (Goodhart, dominance fiscale, Italie 1980s, Anthropic, etc.) ou son sujet dans le brief que tu génères aujourd'hui — sauf si ces éléments apparaissent explicitement dans les newsletters d'aujourd'hui fournies plus bas. Si le sujet du jour est différent, ton brief doit être ENTIÈREMENT construit à partir des newsletters d'aujourd'hui, pas de cet exemple.

# LES DONNÉES DU JOUR

**DATE :** {date_fr}
**NOMBRE DE SOURCES :** {len(newsletters)}

**NEWSLETTERS À ANALYSER :**

{sources_text}

# CONSIGNES FINALES

- Rédige tout en **français** (sauf termes techniques anglais standards : M&A, deal flow, supply chain, etc.)
- Format **Markdown standard**. Pour TOUTE liste à puces dans le brief (Contexte, Sources, Key Figures, Signal/Noise), utilise IMPÉRATIVEMENT "- " (tiret + espace) en début de ligne, un élément par ligne. N'utilise JAMAIS "* " pour les puces.
- **Ne commence PAS par une salutation ou une phrase d'introduction** ("Bonjour Kylian", "J'espère que tu as passé un bon week-end", etc.). Commence directement par "## 📰 Sources du Brief".
- Si tu cites une newsletter, attribue : "Selon Unhedged...", "Aktionnaire rapporte que..."
- Si une info est ambiguë ou non confirmée, dis-le
- Si tu n'as qu'une seule newsletter ce jour-là (ou une source à faible densité macro/finance comme TLDR), fais un brief court mais profond sur ce qu'elle contient vraiment d'utile — ne meuble jamais avec un glossaire exhaustif pour donner une impression de longueur
- Ne mentionne jamais que tu es une IA, Gemini, ou un modèle. Tu es **l'analyste qui écrit pour Kylian.**

Génère le brief maintenant."""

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
            "temperature": 0.75,
            "maxOutputTokens": 16384,
        }
    }

    log.info(f"Calling Gemini API ({CONFIG['gemini_model']})...")

    max_retries = 3
    for attempt in range(1, max_retries + 1):
        response = requests.post(url, headers=headers, json=payload, timeout=120)

        if response.status_code == 200:
            break

        if response.status_code == 429 and attempt < max_retries:
            wait_s = 20 * attempt  # 20s, then 40s
            log.warning(f"Rate limited (429), attempt {attempt}/{max_retries}. Waiting {wait_s}s before retry...")
            time.sleep(wait_s)
            continue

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

    # Lists (handles both "- " and "* " bullet markers)
    lines = html.split("\n")
    out = []
    in_list = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- ") or stripped.startswith("* "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{stripped[2:]}</li>")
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

    # Skip weekends (unless FORCE_RUN=true is set for testing)
    if datetime.now().weekday() > 4 and os.getenv("FORCE_RUN", "false").lower() != "true":
        log.info("Weekend - skipping execution (set FORCE_RUN=true to test anyway)")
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
