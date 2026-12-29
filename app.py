from datetime import datetime, timezone
import json
import urllib.parse
import urllib.request
import pandas as pd
import streamlit as st
from supabase import create_client

st.set_page_config(
    page_title="AINFYN School Fees",
    layout="wide",
    initial_sidebar_state="collapsed",
)

SUPABASE_URL = st.secrets.get("SUPABASE_URL", "")
SUPABASE_ANON_KEY = st.secrets.get("SUPABASE_ANON_KEY", "")
REMINDER_WEBHOOK_URL = st.secrets.get("REMINDER_WEBHOOK_URL", "")

if not SUPABASE_URL or not SUPABASE_ANON_KEY:
    st.error("Streamlit Secrets ನಲ್ಲಿ SUPABASE_URL ಮತ್ತು SUPABASE_ANON_KEY ಹಾಕಿ.")
    st.stop()

supabase = create_client(SUPABASE_URL, SUPABASE_ANON_KEY)


def parse_dt(val):
    if not val:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def check_school_access(school: dict):
    now = datetime.now(timezone.utc)
    status = (school.get("subscription_status") or "trial").lower()
    paid_until = parse_dt(school.get("paid_until"))
    trial_ends = parse_dt(school.get("trial_ends_at"))

    if status == "active" and (paid_until is None or paid_until >= now):
        return True, f"Active till {paid_until.date()}" if paid_until else "Active"
    if trial_ends and trial_ends >= now:
        days_left = max(0, (trial_ends - now).days)
        return True, f"Free Trial ({days_left} days left)"
    if status == "trial":
        return True, "Free Trial (30 days)"
    return False, "Locked"


if "auth_session" not in st.session_state:
    st.session_state.auth_session = None

st.title("AINFYN School Fee & Installment Portal")

if st.session_state.auth_session is None:
    st.subheader("Login")
    with st.form("login_form"):
        email = st.text_input("Email")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Login")
    if submitted:
        try:
            res = supabase.auth.sign_in_with_password({"email": email, "password": password})
            st.session_state.auth_session = res.session
            st.rerun()
        except Exception as e:
            st.error(f"Login failed: {e}")
    st.stop()

session = st.session_state.auth_session
supabase.postgrest.auth(session.access_token)

col_top1, col_top2 = st.columns([4, 1])
with col_top2:
    if st.button("Logout"):
        supabase.auth.sign_out()
        st.session_state.auth_session = None
        st.rerun()

user_id = session.user.id
profile_res = supabase.table("profiles").select("school_id, role").eq("id", user_id).limit(1).execute()
if not profile_res.data:
    st.error("Profiles ಟೇಬಲ್‌ನಲ್ಲಿ ನಿಮ್ಮ school_id ಲಿಂಕ್ ಆಗಿಲ್ಲ.")
    st.stop()

school_id = profile_res.data[0]["school_id"]
school_res = supabase.table("schools").select("*").eq("id", school_id).limit(1).execute()
if not school_res.data:
    st.error("School ದಾಖಲೆ ಸಿಗಲಿಲ್ಲ.")
    st.stop()

school = school_res.data[0]
unlocked, status_text = check_school_access(school)

st.caption(f"{school.get('name', 'School')}  |  Status: {status_text}")

if not unlocked:
    st.error("ನಿಮ್ಮ 1 ತಿಂಗಳ ಫ್ರೀ ಟ್ರಯಲ್ / ಸಬ್‌ಸ್ಕ್ರಿಪ್ಷನ್ ವ್ಯಾಲಿಡಿಟಿ ಮುಗಿದಿದೆ. ಅಕೌಂಟ್ ಲಾಕ್ ಆಗಿದೆ.")
    st.info(
        f"Plan: {school.get('billing_cycle', 'monthly')} | "
        f"Monthly: ₹{school.get('monthly_fee', 1500)} | "
        f"Yearly: ₹{school.get('yearly_fee', 15000)} | "
        f"UPI: {school.get('upi_id') or 'Contact Admin'}"
    )
    st.warning("PhonePe/UPI ಮೂಲಕ ಪಾವತಿ ಮಾಡಿ ಅಥವಾ ಆಡಳಿತ ಕಚೇರಿಗೆ ಕ್ಯಾಶ್ ನೀಡಿ ನಿಮ್ಮ ಲಾಗಿನ್ ಅನ್‌ಲಾಕ್ ಮಾಡಿಸಿಕೊಳ್ಳಿ.")
    st.stop()

tab1, tab2, tab3 = st.tabs(["Students", "Installments & Reminders", "Parent Notices"])

with tab1:
    students_res = supabase.table("students").select("*").eq("school_id", school_id).execute()
    students_rows = students_res.data or []
    if students_rows:
        st.dataframe(pd.DataFrame(students_rows), use_container_width=True)
    else:
        st.info("ಇನ್ನೂ ವಿದ್ಯಾರ್ಥಿಗಳ ದಾಖಲೆ ಇಲ್ಲ.")

with tab2:
    inst_res = supabase.table("student_installments").select("*").eq("school_id", school_id).execute()
    rows = inst_res.data or []
    if rows:
        st.dataframe(pd.DataFrame(rows), use_container_width=True)
        pending_ids = [r["id"] for r in rows if str(r.get("paid_status", "")).lower() != "paid"]
        if pending_ids and REMINDER_WEBHOOK_URL:
            selected_id = st.selectbox("Pending Installment ID", pending_ids)
            if st.button("Send WhatsApp + AI Call Reminder"):
                payload = json.dumps({"installment_id": selected_id, "school_id": school_id}).encode()
                req = urllib.request.Request(
                    REMINDER_WEBHOOK_URL,
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        st.success(f"Reminder triggered ({resp.status})")
                except Exception as e:
                    st.error(f"Webhook error: {e}")
    else:
        st.info("ಕಂತುಗಳ ದಾಖಲೆ ಇಲ್ಲ.")

with tab3:
    st.subheader("ಪೋಷಕರಿಗೆ ಸಂದೇಶ / ಸೂಚನೆ")
    audience = st.radio("ಯಾರಿಗೆ ಕಳುಹಿಸಬೇಕು?", ["Single Student", "Entire School"], horizontal=True)
    message_text = st.text_area(
        "ಸಂದೇಶ ಬರೆಯಿರಿ",
        placeholder="ಉದಾ: ನಾಳೆ ಶಾಲೆಗೆ ರಜೆ ಇದೆ / ಪೋಷಕರ ಸಭೆ ಬೆಳಿಗ್ಗೆ 10ಕ್ಕೆ ಇರುತ್ತದೆ.",
    )

    selected_student = None
    phone_val = ""
    if audience == "Single Student" and students_rows:
        labels = {
            f"{s.get('name', s.get('id'))} ({s.get('parent_phone') or s.get('phone') or 'No phone'})": s
            for s in students_rows
        }
        chosen_label = st.selectbox("ವಿದ್ಯಾರ್ಥಿಯನ್ನು ಆಯ್ಕೆ ಮಾಡಿ", list(labels.keys()))
        selected_student = labels[chosen_label]
        phone_val = str(
            selected_student.get("parent_phone")
            or selected_student.get("phone")
            or selected_student.get("mobile")
            or ""
        ).strip()

    if audience == "Single Student" and phone_val and message_text.strip():
        digits = "".join(ch for ch in phone_val if ch.isdigit())
        if len(digits) == 10:
            digits = "91" + digits
        wa_url = f"https://wa.me/{digits}?text={urllib.parse.quote(message_text.strip())}"
        st.link_button("WhatsApp ನಲ್ಲಿ ನೇರವಾಗಿ ತೆರೆಯಿರಿ", wa_url)

    if st.button("Save & Queue Notice"):
        if not message_text.strip():
            st.warning("ದಯವಿಟ್ಟು ಮೊದಲು ಸಂದೇಶ ಬರೆಯಿರಿ.")
        else:
            payload = {
                "school_id": school_id,
                "student_id": selected_student["id"] if selected_student else None,
                "audience": "single" if audience == "Single Student" else "all",
                "channel": "whatsapp",
                "message_text": message_text.strip(),
                "sent_by": user_id,
                "status": "queued",
            }
            try:
                ins = supabase.table("parent_messages").insert(payload).execute()
                if REMINDER_WEBHOOK_URL and ins.data:
                    body = json.dumps({"notice": ins.data[0], "school_id": school_id}).encode()
                    req = urllib.request.Request(
                        REMINDER_WEBHOOK_URL,
                        data=body,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    urllib.request.urlopen(req, timeout=15).close()
                st.success("ಸಂದೇಶ ದಾಖಲಾಗಿದೆ.")
            except Exception as e:
                st.error(f"Error: {e}")

    logs_res = (
        supabase.table("parent_messages")
        .select("created_at, audience, message_text, status")
        .eq("school_id", school_id)
        .order("created_at", desc=True)
        .limit(20)
        .execute()
    )
    if logs_res.data:
        st.dataframe(pd.DataFrame(logs_res.data), use_container_width=True)
