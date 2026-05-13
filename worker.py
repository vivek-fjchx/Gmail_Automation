# worker.py
from database import get_db_connection
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from bs4 import BeautifulSoup
#from langchain_openai import ChatOpenAI
from langchain_openai import ChatOpenAI
from langchain.prompts import ChatPromptTemplate
from sentence_transformers import SentenceTransformer
from sklearn.metrics.pairwise import cosine_similarity
from twilio.rest import Client
from datetime import datetime
import base64
import json
import os
import os
from dotenv import load_dotenv
import requests

# Load API key from .env file
load_dotenv()


# ✅ Load embedding model once
model = SentenceTransformer('all-MiniLM-L6-v2')

# ---------------------------------------------------------------------
# DATABASE + USER HELPERS
# ---------------------------------------------------------------------
def get_all_users():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE access_token IS NOT NULL AND whatsapp_number IS NOT NULL")
    users = cur.fetchall()
    conn.close()
    return users

def build_credentials(user_row):
    return Credentials(
        token=user_row["access_token"],
        refresh_token=user_row["refresh_token"],
        token_uri=user_row["token_uri"],
        client_id=user_row["client_id"],
        client_secret=user_row["client_secret"],
        scopes=user_row["scopes"].split()
    )

def get_resume_embedding(user_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT embedding FROM resumes WHERE user_id=? ORDER BY upload_date DESC LIMIT 1", (user_id,))
    row = cur.fetchone()
    conn.close()
    if not row or not row["embedding"]:
        return None
    return json.loads(row["embedding"])

# ---------------------------------------------------------------------
# WHATSAPP SEND FUNCTION
# ---------------------------------------------------------------------

from twilio.rest import Client
import os

def send_whatsapp(to_number, message_body):
    account_sid = os.getenv("TWILIO_SID")
    auth_token = os.getenv("TWILIO_AUTH_TOKEN")
    client = Client(account_sid, auth_token)

    # Ensure +91 prefix
    if not to_number.startswith("+"):
        to_number = "+91" + to_number

    try:
        msg = client.messages.create(
            from_="whatsapp:+14155238886",  # Twilio sandbox number
            body=message_body,
            to=f"whatsapp:{to_number}"
        )
        print(f"📩 WhatsApp sent to {to_number}: {msg.sid}")
    except Exception as e:
        print("❌ Error sending WhatsApp:", e)


# ---------------------------------------------------------------------
# GMAIL HELPERS
# ---------------------------------------------------------------------
def decode_base64(data):
    return base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")

def extract_body(payload):
    """Extract plain text and html body from Gmail payload"""
    body_text, body_html = "", ""

    if "parts" in payload:
        for part in payload["parts"]:
            mime_type = part["mimeType"]
            if "data" in part["body"]:
                data = decode_base64(part["body"]["data"])
                if mime_type == "text/plain":
                    body_text += data
                elif mime_type == "text/html":
                    body_html += data
            elif "parts" in part:  # nested multiparts
                t, h = extract_body(part)
                body_text += t
                body_html += h
    else:
        if "data" in payload.get("body", {}):
            body_text = decode_base64(payload["body"]["data"])

    return body_text.strip(), body_html.strip()

def fetch_latest_emails(creds, email):
    service = build('gmail', 'v1', credentials=creds)
    results = service.users().messages().list(
        userId='me',
        maxResults=5,
        q="newer_than:1d"
    ).execute()
    messages = results.get('messages', [])
    latest_msgs = []

    for m in messages:
        msg = service.users().messages().get(userId='me', id=m['id'], format="full").execute()
        headers = msg["payload"]["headers"]
        subject = next((h["value"] for h in headers if h["name"] == "Subject"), "")
        body_text, body_html = extract_body(msg["payload"])
        soup = BeautifulSoup(body_html, "html.parser") if body_html else None

        latest_msgs.append({
            "id": m["id"],
            "subject": subject,
            "body_text": body_text,
            "body_html": body_html,
            "links": [a["href"] for a in soup.find_all("a", href=True)] if soup else []
        })
    return latest_msgs

# ---------------------------------------------------------------------
# MAIN LOGIC
# ---------------------------------------------------------------------
def main():
    users = get_all_users()
    if not users:
        print("⚠️ No users found in DB")
        return
    
    for user in users:
        email = user["email"]
        whatsapp = user["whatsapp_number"]
        creds = build_credentials(user)

        print(f"\n🔄 Checking inbox for {email} ...")
        latest = fetch_latest_emails(creds, email)

        # Get the user's resume embedding
        resume_emb = get_resume_embedding(user["id"])
        if not resume_emb:
            print(f"⚠️ No resume embedding found for {email}")
            continue

        for msg in latest:
            subject = msg['subject']
            body_text = msg['body_text'] or ""
            full_text = f"{subject}\n{body_text}"

            # --- Create embedding for email content ---
            email_emb = model.encode(full_text)
            sim = cosine_similarity([resume_emb], [email_emb])[0][0]
            print(f"🔍 Similarity for {email}: {sim:.2f}")

            # --- If 35% or higher match ---
            if sim >= 0.25:
                print(f"✅ Potential job match found for {email}: {subject}")

                # ✅ Initialize LLM with explicit key (safer way)
                llm = ChatOpenAI(
                    model="gpt-4o-mini",
                    temperature=0.4,
                    api_key=os.getenv("OPENAI_API_KEY"),
                    base_url="https://api.openai.com/v1"
                )


                prompt = ChatPromptTemplate.from_template("""
                You are an assistant that writes polite, short WhatsApp messages.
                Based on this job email:
                {email_text}
                First determine if it's a job/internship offer or invitation to skill course 
                if fomer, then state the company/organisation name and if you figure what job is about state that too and
                if not, state me to IGNORE. Write a concise (under 90 words) WhatsApp message JOTTING said details.
                """)
                chain = prompt | llm
                try:
                    resp = chain.invoke({"email_text": full_text})
                    message_text = resp.content.strip()
                except Exception as e:
                    print("⚠️ OpenAI error:", e)
                    message_text = (
                        f"💼 We spotted a new email titled '{subject}' that looks like a potential job opportunity "
                        f"Matching your resume. You might want to check your inbox and follow up if it interests you!"
                    )


                send_whatsapp(whatsapp, message_text)
                break
            else:
                print(f"❌ No significant match for {email}: {subject}")
if __name__ == "__main__":
    main()
