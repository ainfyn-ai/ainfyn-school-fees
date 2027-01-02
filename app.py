from datetime import date, datetime, timedelta, timezone
import json
import urllib.parse
import urllib.request
import pandas as pd
import streamlit as st
from supabase import create_client

st.set_page_config(
    page_title="AINFYN School Fee",
    layout="wide",
    initial_sidebar_state="collapsed",
)

SUPABASE_URL = st.secrets.get("SUPABASE_URL", "")
SUPABASE_ANON_KEY = st.secrets.get("SUPABASE_ANON_KEY", "")
REMINDER_WEBHOOK_URL = st.secrets.get("REMINDER_WEBHOOK_URL", "")
SUPER_ADMIN_PIN = str(st.secrets.get("SUPER_ADMIN_PIN", "")).strip()

if not SUPABASE_URL or not SUPABASE_ANON_KEY:
    st.error("Streamlit Secrets ನಲ್ಲಿ SUPABASE_URL ಮತ್ತು SUPABASE_ANON_KEY ಸೆಟ್ ಮಾಡಿ.")
    st.stop()

supabase = create_client(SUPABASE_URL, SUPABASE_ANON_KEY)

def get_active_role():
    is_admin_route = (st.query_params.get("admin") == "1")

    if is_admin_route:
        pin = st.text_input("Super Admin PIN", type="password", key="super_admin_pin")
        expected_pin = st.secrets.get("SUPER_ADMIN_PIN", "")

        if expected_pin and pin == expected_pin:
            st.session_state["role"] = "Super Admin"
            return "Super Admin"

        st.warning("Super Admin ಲಾಗಿನ್‌ಗೆ ಸರಿಯಾದ PIN ಅಗತ್ಯವಿದೆ.")
        st.stop()

    st.session_state["role"] = "School Owner"
    return "School Owner"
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
        days_left = max(1, (trial_ends - now).days)
        return True, f"Free Trial ({days_left} days)"
    return False, "Subscription Expired"
def clean_phone_91(phone) -> str:
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if len(digits) == 10:
        return "91" + digits
    return digits

def build_whatsapp_reminder_url(student_name: str, phone, balance: float, due_date: str = "") -> str:
    due_part = f" ({due_date} ಒಳಗೆ)" if due_date else ""
    msg = (
        f"ನಮಸ್ತೆ, {student_name} ಅವರ ಶಾಲಾ ಶುಲ್ಕದ ಬಾಕಿ ₹{balance:,.0f}{due_part} ಇದೆ. "
        f"ದಯವಿಟ್ಟು ಶೀಘ್ರ ಪಾವತಿಸಿ."
    )
    clean_phone = clean_phone_91(phone)
    return f"https://wa.me/{clean_phone}?text={urllib.parse.quote(msg)}"

def build_renewal_whatsapp_url(school_name: str, phone, expiry_date: str = "") -> str:
    exp_part = f" ({expiry_date} ರಂದು)" if expiry_date else ""
    msg = (
        f"ನಮಸ್ತೆ, {school_name} ಶಾಲೆಯ AINFYN ಸಾಫ್ಟ್‌ವೇರ್ ಚಂದಾ ಅವಧಿ{exp_part} ಮುಗಿಯಲಿದೆ. "
        f"ಸೇವೆ ಮುಂದುವರಿಸಲು ದಯವಿಟ್ಟು ನವೀಕರಣ (renewal) ಮಾಡಿ."
    )
    clean_phone = clean_phone_91(phone)
    return f"https://wa.me/{clean_phone}?text={urllib.parse.quote(msg)}"
def get_schools():
    try:
        res = (
            supabase.table("schools")
            .select("id, name, owner_email, owner_pin, is_active, subscription_status, paid_until, trial_ends_at")
            .execute()
        )
        return res.data or []
    except Exception:
        res = supabase.table("schools").select("*").execute()
        return res.data or []

def calc_fee_summary(total_fee: float, installments: list[dict]):
    paid_total = sum(
        float(i.get("amount", 0) or 0)
        for i in installments
        if (i.get("paid_status") or "").lower() == "paid"
    )
    balance = max(float(total_fee or 0) - paid_total, 0.0)
    pending_dates = [
        str(i.get("due_date"))
        for i in installments
        if (i.get("paid_status") or "").lower() != "paid" and i.get("due_date")
    ]
    next_due = (
        min(pending_dates)
        if pending_dates
        else (str(date.today() + timedelta(days=30)) if balance > 0 else "-")
    )
    return paid_total, balance, next_due
def get_school_expiry_date(school_row):
    raw = (school_row or {}).get("paid_until") or (school_row or {}).get("trial_ends_at")
    return date.fromisoformat(str(raw)[:10]) if raw else None

def enforce_owner_expiry_logout(school_row, role):
    if (role or "").lower() in ("super_admin", "super admin"):
        return False
    exp = get_school_expiry_date(school_row)
    if exp and date.today() > exp:
        st.session_state.auth_role = None
        st.session_state.auth_school = None
        st.error("30 ದಿನದ ಅವಧಿ ಮುಗಿದಿದೆ. ಲಾಗ್ ಔಟ್ ಆಗಿದೆ.")
        st.stop()
        return True
    return False

if "auth_role" not in st.session_state:
    st.session_state.auth_role = None
    st.session_state.auth_school = None

st.title("AINFYN School Fee & Installment Portal")

# ---------------- LOGIN SCREEN ----------------
if st.session_state.auth_role is None:
        mode = st.radio(
            "ಲಾಗಿನ್ ವಿಧಾನವನ್ನು ಆಯ್ಕೆಮಾಡಿ",
            ["School Owner", "Super Admin (All Schools)"],
        )
        if mode == "School Owner":
            email_input = st.text_input("Owner Email").strip().lower()
            pin_input = st.text_input("PIN Code", type="password").strip()
          if st.button("Owner Login"):
            schools = [s for s in get_schools() if s.get("is_active", True)]
            matched = next(
                (
                    s
                    for s in schools
                    if str(s.get("owner_email", "")).strip().lower() == email_input
                    and str(s.get("owner_pin", "")).strip() == pin_input
                ),
                None,
            )
            if matched:
                st.session_state.auth_role = "owner"
                st.session_state.auth_school = matched
                if enforce_owner_expiry_logout(matched, "school_owner"):
                    st.stop()
                st.rerun()
            else:
                st.error("ತಪ್ಪಾದ Email ಅಥವಾ PIN!")
                    st.stop()
                st.rerun()
            else:
                st.error("ತಪ್ಪಾದ Email ಅಥವಾ PIN!")
            st.error("ತಪ್ಪಾದ Email ಅಥವಾ PIN!")
            if st.button("Super Admin Login"):
                if SUPER_ADMIN_PIN and admin_pin_input == SUPER_ADMIN_PIN:
                    st.session_state.auth_role = "admin"
                    st.session_state.auth_school = None
                    st.rerun()
                else:
                    st.error("ತಪ್ಪಾದ Super Admin PIN!")
        st.stop()
if st.session_state.get("auth_role") == "admin":
    with st.expander("➕ ಹೊಸ ಶಾಲೆ ಸೇರಿಸಿ (Super Admin)"):
        new_name = st.text_input("ಶಾಲೆಯ ಹೆಸರು")
        new_email = st.text_input("Owner Email").strip().lower()
        new_pin = st.text_input("Owner PIN").strip()
        if st.button("Create School"):
            if new_name.strip() and new_email and new_pin:
                supabase.table("schools").insert(
                    {
                        "name": new_name.strip(),
                        "owner_email": new_email,
                        "owner_pin": new_pin,
                        "is_active": True,
                        "subscription_status": "trial",
                        "trial_ends_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
                    }
                ).execute()
                st.success("ಹೊಸ ಶಾಲೆ ಸೇರಿದೆ!")
                st.rerun()
        schools_list = get_schools()
        if schools_list:
            with st.expander("🏫 All Schools & Renewal Reminders", expanded=False):
                for sch in schools_list:
                    sch_name = sch.get("name", "School")
                    exp_date = str(sch.get("trial_ends_at") or sch.get("paid_until") or "")[:10]
                    st.write(f"*{sch_name}* — Status: {sch.get('subscription_status', '-')} | Expiry: {exp_date or '-'}")
                    sch_phone = (
                    sch.get("phone")
                    or sch.get("owner_phone")
                    or sch.get("contact_phone")
                    or sch.get("mobile")
                )
                if sch_phone:
                    ren_url = build_renewal_whatsapp_url(
                        school_name=sch_name,
                        phone=sch_phone,
                        expiry_date=exp_date,
                    )
                    st.link_button(f"📲 Renewal WhatsApp ({sch_name})", ren_url)
def check_school_access(school):
    if not school:
        return False, "ಶಾಲೆಯ ವಿವರ ಸಿಕ್ಕಿಲ್ಲ."
    if school.get("is_active", True) is False:
        return False, "ಈ ಶಾಲೆಯ ಖಾತೆ ನಿಷ್ಕ್ರಿಯವಾಗಿದೆ."
    return True, ""

school_id = None
active_school = None

if st.session_state.get("auth_role") == "admin":
    st.caption("Super Admin View (All Schools)")
else:
    active_school = st.session_state.get("auth_school")
    allowed, access_msg = check_school_access(active_school)
    school_name = active_school.get("name", "School") if isinstance(active_school, dict) else "School"
    st.caption(f"{school_name} | {access_msg}")
    if not allowed:
        st.error("ಈ ಶಾಲೆಯ ಚಂದಾ ಅವಧಿ ಮುಗಿದಿದೆ. Super Admin ಸಂಪರ್ಕಿಸಿ.")
        st.stop()
    school_id = active_school.get("id") if isinstance(active_school, dict) else None

students_query = supabase.table("students").select("*")
if school_id:
    students_query = students_query.eq("school_id", school_id)
students = students_query.order("created_at", desc=True).execute().data or []

installments_query = supabase.table("student_installments").select("*")
if school_id:
    installments_query = installments_query.eq("school_id", school_id)
installments = installments_query.order("due_date").execute().data or []
inst_by_student = {}
for inst in installments:
    inst_by_student.setdefault(inst["student_id"], []).append(inst)
# ---------------- TABS ----------------
tab1, tab2, tab3 = st.tabs(["Students & Balance", "Record Payment / Installments", "Bulk Excel/CSV Import"])

with tab1:
    if students:
        summary_rows = []
        for s in students:
            s_inst = inst_by_student.get(s["id"], [])
            paid_amt, bal_amt, next_due = calc_fee_summary(s.get("total_fee", 0), s_inst)
            summary_rows.append({
                    "student_name": s.get("student_name"),
                    "parent_phone": str(s.get("parent_phone") or "").removesuffix(".0").strip(),
                    "roll_no": s.get("roll_no"),
                    "total_fee": float(s.get("total_fee", 0) or 0),
                    "paid_amount": paid_amt,
                    "balance": bal_amt,
                    "next_due_date": next_due,
                })
        st.dataframe(pd.DataFrame(summary_rows), use_container_width=True)
    else:
        st.info("ಇನ್ನೂ ವಿದ್ಯಾರ್ಥಿಗಳ ದಾಖಲೆ ಇಲ್ಲ.")

with tab2:
    if students:
        student_map = {f"{s['student_name']} ({s.get('class_name', '')})": s for s in students}
        selected_student_label = st.selectbox("ವಿದ್ಯಾರ್ಥಿ ಆಯ್ಕೆಮಾಡಿ", list(student_map.keys()))
        sel_student = student_map[selected_student_label]
        sel_inst = inst_by_student.get(sel_student["id"], [])
        paid_amt, bal_amt, next_due = calc_fee_summary(sel_student.get("total_fee", 0), sel_inst)

        c1, c2, c3 = st.columns(3)
        c1.metric("Total Fee", f"₹{float(sel_student.get('total_fee', 0) or 0):,.0f}")
        c2.metric("Paid", f"₹{paid_amt:,.0f}")
        c3.metric("Balance (Next Due)", f"₹{bal_amt:,.0f}", delta=next_due)
        wa_phone = sel_student.get("parent_phone")
        if bal_amt > 0 and wa_phone:
            wa_url = build_whatsapp_reminder_url(
                student_name=sel_student.get("student_name", "Student"),
                phone=wa_phone,
                balance=bal_amt,
                due_date=next_due if next_due != "-" else "",
            )
            st.link_button("📲 WhatsApp Reminder (Parent)", wa_url) 
        paid_now = st.number_input("ಪೋಷಕರು ಈಗ ಕೊಟ್ಟ ಮೊತ್ತ (₹)", min_value=0.0, max_value=max(bal_amt, 0.0), step=500.0)
        if st.button("ಪಾವತಿ ದಾಖಲಿಸಿ (Auto Balance & Due Date)"):
            if paid_now > 0:
                next_no = len(sel_inst) + 1
                supabase.table("student_installments").insert({
                    "school_id": school_id,
                    "student_id": sel_student["id"],
                    "installment_no": next_no,
                    "amount": float(paid_now),
                    "due_date": str(date.today()),
                    "paid_status": "paid",
                    "paid_date": str(date.today()),
                }).execute()
                remaining = max(bal_amt - float(paid_now), 0.0)
                if remaining > 0:
                    supabase.table("student_installments").insert({
                        "school_id": school_id,
                        "student_id": sel_student["id"],
                        "installment_no": next_no + 1,
                        "amount": remaining,
                        "due_date": str(date.today() + timedelta(days=30)),
                        "paid_status": "pending",
                    }).execute()
                st.success("ಪಾವತಿ ಸೇವ್ ಆಗಿದೆ; ಬಾಕಿ ಮತ್ತು ಮುಂದಿನ ಡ್ಯೂ ಡೇಟ್ ಅಪ್‌ಡೇಟ್ ಆಗಿದೆ.")
                st.rerun()

    if installments:
        st.dataframe(pd.DataFrame(installments), use_container_width=True)

with tab3:
            st.write("CSV ಕಾಲಮ್‌ಗಳು: student_name, class_name, roll_no, parent_phone, total_fee")
            uploaded_file = st.file_uploader("CSV ಫೈಲ್ ಆಯ್ಕೆಮಾಡಿ", type=["csv"])
            if uploaded_file is not None:
                df = pd.read_csv(uploaded_file)
                st.dataframe(df.head(20), use_container_width=True)
                if st.button("ಎಲ್ಲಾ ವಿದ್ಯಾರ್ಥಿಗಳನ್ನು Supabase ಗೆ ಸೇರಿಸಿ"):
                    rows = []
                    for _, r in df.iterrows():
                        raw_fee = r.get("total_fee", 0)
                        fee_val = (
                            float(raw_fee)
                            if raw_fee is not None and str(raw_fee).strip() not in ("", "nan", "NaN", "None")
                            else 0.0
                        )
                        if fee_val != fee_val or fee_val in (float("inf"), float("-inf")):
                            fee_val = 0.0
                        rows.append({
                            "school_id": school_id,
                            "student_name": str(r.get("student_name", "")).strip(),
                            "class_name": str(r.get("class_name", "")).strip(),
                            "roll_no": str(r.get("roll_no", "")).strip(),
                            "parent_phone": str(r.get("parent_phone", "")).strip(),
                            "total_fee": fee_val,
                        })

                    inserted_count = 0
                    failed_rows = []
                    for idx, row in enumerate(rows, start=1):
                        try:
                            supabase.table("students").insert(row).execute()
                            inserted_count += 1
                        except Exception as e:
                            failed_rows.append(f"Row {idx} ({row.get('student_name', '')}): {e}")

                    if inserted_count:
                        st.success(f"{inserted_count} ವಿದ್ಯಾರ್ಥಿಗಳನ್ನು ಸೇರಿಸಲಾಗಿದೆ!")
                    if failed_rows:
                        st.warning(f"{len(failed_rows)} ಸಾಲುಗಳು ಸೇರಿಲ್ಲ:")
                        for msg in failed_rows:
                            st.write(msg)
                    if inserted_count and not failed_rows:
                        st.rerun()
