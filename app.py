from flask import Flask, render_template, redirect, url_for, session, request
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from datetime import datetime
import os
from dotenv import load_dotenv
from sentence_transformers import SentenceTransformer
from sklearn.preprocessing import normalize
from werkzeug.utils import secure_filename
import pdfminer.high_level
import docx2txt
import json
from keybert import KeyBERT
load_dotenv()  # take environment variables from .env


from database import get_db_connection, init_db

app = Flask(__name__)
app.secret_key = os.getenv('FLASK_SECRET_KEY', 'change-me')  # set a strong secret in .env

CLIENT_SECRETS_FILE = "client_secrets.json"
SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']

# Initialize DB at startup
with app.app_context():
    init_db()

# Landing Page
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/get_started')
def get_started():
    return render_template('get_started.html')

# ------------------------
# Authorize Page
# ------------------------
@app.route('/authorize')
def authorize():
    flow = Flow.from_client_secrets_file(
        CLIENT_SECRETS_FILE,
        scopes=SCOPES,
        redirect_uri=url_for('callback', _external=True)
    )
    
    # ✅ Ensure refresh token is always returned
    authorization_url, state = flow.authorization_url(
        access_type='offline',
        include_granted_scopes='true',
        prompt='consent'  # <--- ensures Google re-issues refresh_token
    )

    session['state'] = state
    return redirect(authorization_url)


# ------------------------
# OAuth Callback
# ------------------------
@app.route('/callback')
def callback():
    state = session.get('state')
    if not state:
        return "Session expired. Please re-login.", 400

    flow = Flow.from_client_secrets_file(
        CLIENT_SECRETS_FILE,
        scopes=SCOPES,
        state=state,
        redirect_uri=url_for('callback', _external=True)
    )
    flow.fetch_token(authorization_response=request.url)
    credentials = flow.credentials

    # Save credentials in session
    session['credentials'] = credentials_to_dict(credentials)

    # Build Gmail service
    service = build('gmail', 'v1', credentials=credentials)
    profile = service.users().getProfile(userId='me').execute()
    email = profile['emailAddress']
    messages = profile.get('messagesTotal', 0)

    # Extract token details
    access_token = credentials.token
    refresh_token = credentials.refresh_token
    token_uri = credentials.token_uri
    client_id = credentials.client_id
    client_secret = credentials.client_secret
    scopes = " ".join(credentials.scopes)
    expiry = credentials.expiry.isoformat() if credentials.expiry else None

    # --- Database logic ---
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("SELECT id FROM users WHERE email=?", (email,))
    existing_user = cur.fetchone()

    if existing_user:
        # ✅ Update access & refresh tokens if needed
        cur.execute("""
            UPDATE users
            SET access_token=?, refresh_token=COALESCE(?, refresh_token),
                token_uri=?, client_id=?, client_secret=?, scopes=?, updated_at=?
            WHERE email=?
        """, (access_token, refresh_token, token_uri, client_id, client_secret, scopes,
              datetime.now().isoformat(), email))
        conn.commit()

        # Get top 3 recent job mails (optional)
        results = service.users().messages().list(userId='me', maxResults=3, q="subject:job").execute()
        mails = []
        if 'messages' in results:
            for m in results['messages']:
                msg = service.users().messages().get(userId='me', id=m['id']).execute()
                subject = next((h['value'] for h in msg['payload']['headers'] if h['name'] == 'Subject'), "")
                mails.append(subject)
        
        conn.close()
        return render_template('existing_user.html', email=email, messages=messages, mails=mails)

    else:
        # ✅ First-time user: store everything
        cur.execute("""
            INSERT INTO users 
            (email, access_token, refresh_token, token_uri, client_id, client_secret, scopes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (email, access_token, refresh_token, token_uri, client_id, client_secret,
              scopes, datetime.now().isoformat(), datetime.now().isoformat()))
        conn.commit()
        conn.close()

        return render_template('success.html', email=email, messages=messages)



# Success Page (now accepts WhatsApp input)
from twilio.rest import Client
import os

def send_whatsapp_message(to_number, message_body):
    account_sid = os.getenv("TWILIO_SID")
    auth_token = os.getenv("TWILIO_AUTH_TOKEN")
    client = Client(account_sid, auth_token)

    # ensure number always has +91 prefix
    cleaned_number = str(to_number).strip()
    if not cleaned_number.startswith("+91"):
        cleaned_number = "+91" + cleaned_number.lstrip("0")

    message = client.messages.create(
        from_="whatsapp:+14155238886",   # Twilio Sandbox number
        body=message_body,
        to=f"whatsapp:{cleaned_number}"
    )
    return message.sid


@app.route('/success', methods=['GET', 'POST'])
def success():
    if request.method == 'POST':
        whatsapp_number = request.form.get('whatsapp')
        email = request.form.get('email')

        # Update DB
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            UPDATE users SET whatsapp_number=?, updated_at=? WHERE email=?
        """, (whatsapp_number, datetime.now().isoformat(), email))
        conn.commit()
        conn.close()

        # Send welcome message via WhatsApp
        try:
            send_whatsapp_message(
                whatsapp_number,
                "Now get all job alerts from your mail directly !!! 🚀"
            )
        except Exception as e:
            print("Failed to send WhatsApp message:", e)

        return redirect(url_for('index'))


    if 'credentials' not in session:
        return redirect(url_for('index'))

    credentials = dict_to_credentials(session['credentials'])
    service = build('gmail', 'v1', credentials=credentials)
    profile = service.users().getProfile(userId='me').execute()

    return render_template('success.html', 
                         email=profile['emailAddress'],
                         messages=profile['messagesTotal'])

def credentials_to_dict(credentials):
    return {
        'token': credentials.token,
        'refresh_token': credentials.refresh_token,
        'token_uri': credentials.token_uri,
        'client_id': credentials.client_id,
        'client_secret': credentials.client_secret,
        'scopes': credentials.scopes
    }

def dict_to_credentials(credentials_dict):
    from google.oauth2.credentials import Credentials
    return Credentials(**credentials_dict)

import os
import requests

@app.route('/delete_user/<email>')
def delete_user(email):
    conn = get_db_connection()
    cur = conn.cursor()

    # --- 1️⃣ Get user info and tokens ---
    cur.execute("SELECT id, access_token FROM users WHERE email=?", (email,))
    row = cur.fetchone()

    if not row:
        conn.close()
        return f"No user found with email {email}", 404

    user_id = row["id"]
    token = row["access_token"]

    # --- 2️⃣ Revoke Google OAuth token ---
    if token:
        try:
            requests.post(
                'https://oauth2.googleapis.com/revoke',
                params={'token': token},
                headers={'content-type': 'application/x-www-form-urlencoded'}
            )
        except Exception as e:
            print("Error revoking token:", e)

    # --- 3️⃣ Delete resume files from uploads/ ---
    cur.execute("SELECT file_path FROM resumes WHERE user_id=?", (user_id,))
    resumes = cur.fetchall()
    for r in resumes:
        file_path = r["file_path"]
        if file_path and os.path.exists(file_path):
            try:
                os.remove(file_path)
                print(f"Deleted file: {file_path}")
            except Exception as e:
                print(f"Error deleting {file_path}: {e}")

    # --- 4️⃣ Delete associated data from DB ---
    cur.execute("DELETE FROM user_profile WHERE user_id=?", (user_id,))
    cur.execute("DELETE FROM resumes WHERE user_id=?", (user_id,))
    cur.execute("DELETE FROM users WHERE id=?", (user_id,))

    conn.commit()
    conn.close()

    # --- 5️⃣ Clear Flask session and redirect ---
    session.clear()
    return redirect(url_for('index'))


from werkzeug.utils import secure_filename
import pdfminer.high_level
import docx2txt

# ✅ Define absolute upload directory (fixes FileNotFoundError)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)


# ✅ Load embedding + keyword models once globally
model = SentenceTransformer('all-MiniLM-L6-v2')
kw_model = KeyBERT()
@app.route('/upload_resume', methods=['POST'])
def upload_resume():
    email = request.form.get('email')
    whatsapp_number = request.form.get('whatsapp')  # ✅ Capture WhatsApp too
    file = request.files.get('resume')

    if not file or file.filename == '':
        return "No file uploaded", 400

    filename = secure_filename(file.filename)
    file_path = os.path.join(UPLOAD_FOLDER, filename)
    file.save(file_path)

    # --- Extract text based on file type ---
    resume_text = ""
    try:
        if filename.lower().endswith(".pdf"):
            resume_text = pdfminer.high_level.extract_text(file_path)
        elif filename.lower().endswith((".doc", ".docx")):
            resume_text = docx2txt.process(file_path)
    except Exception as e:
        print("❌ Error extracting text:", e)

    if not resume_text.strip():
        return "Failed to extract text from resume.", 400

    # --- Generate embedding using Sentence-BERT ---
    embedding_vector = model.encode(resume_text)
    embedding_vector = normalize([embedding_vector])[0].tolist()
    embedding_json = json.dumps(embedding_vector)

    # --- Database connection ---
    conn = get_db_connection()
    cur = conn.cursor()

    # ✅ 1. Fetch user
    cur.execute("SELECT id FROM users WHERE email=?", (email,))
    user = cur.fetchone()
    if not user:
        conn.close()
        return "User not found", 404
    user_id = user["id"]

    # ✅ 2. Update WhatsApp number if provided
    if whatsapp_number:
        cur.execute("""
            UPDATE users
            SET whatsapp_number=?, updated_at=?
            WHERE id=?
        """, (whatsapp_number, datetime.now().isoformat(), user_id))
        print(f"📞 WhatsApp number saved for {email}: {whatsapp_number}")

        # Send welcome message
        try:
            send_whatsapp_message(
                whatsapp_number,
                "Now get all job alerts from your mail directly !!! 🚀"
            )
        except Exception as e:
            print("⚠️ Failed to send WhatsApp message:", e)

    # ✅ 3. Insert into resumes table
    cur.execute("""
        INSERT INTO resumes (user_id, file_name, file_path, resume_text, embedding, upload_date)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (user_id, filename, file_path, resume_text, embedding_json, datetime.now().isoformat()))

    # ✅ 4. Extract keywords & roles
    keywords = [kw for kw, score in kw_model.extract_keywords(resume_text, top_n=10)]
    job_roles = [
        word for word in keywords
        if any(x in word.lower() for x in ["engineer", "developer", "manager", "analyst", "designer", "consultant"])
    ]
    skills_json = json.dumps(keywords)
    roles_json = json.dumps(job_roles)

    # ✅ 5. Insert/update user_profile
    cur.execute("SELECT id FROM user_profile WHERE user_id=?", (user_id,))
    profile = cur.fetchone()

    if profile:
        cur.execute("""
            UPDATE user_profile
            SET skills=?, job_roles=?, resume_text=?, updated_at=?
            WHERE user_id=?
        """, (skills_json, roles_json, resume_text, datetime.now().isoformat(), user_id))
    else:
        cur.execute("""
            INSERT INTO user_profile (user_id, skills, job_roles, resume_text, updated_at)
            VALUES (?, ?, ?, ?, ?)
        """, (user_id, skills_json, roles_json, resume_text, datetime.now().isoformat()))

    conn.commit()
    conn.close()

    return f"✅ Resume uploaded, WhatsApp saved, embeddings stored, and profile updated successfully for {email}!"



if __name__ == '__main__':
    os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = '1'
    app.run('127.0.0.1', 5000, debug=True)
