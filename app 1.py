"""
AstraMind v2 - Multi-Agent Assistant for Zimbabwe
Agents:
  1. Official Info Agent  - answers ONLY from trusted Zimbabwean official websites
  2. Menu Agent           - answers menu, price, allergy and dietary questions
  3. Booking Agent        - books / checks / cancels tables + WhatsApp confirmation
  4. Router               - picks the right agent (Auto mode)
"""

import json
import re
import sqlite3
import datetime as dt

import requests
import streamlit as st
import anthropic

# ----------------------------------------------------------------------------
# SETTINGS (edit these)
# ----------------------------------------------------------------------------
MODEL = "claude-sonnet-5-5"
RESTAURANT_NAME = "Ristorante Astra"
OPENING_HOUR = 12
CLOSING_HOUR = 22          # last booking at 21:30
SEATS_PER_SLOT = 40
MAX_PARTY = 20
DB_FILE = "bookings.db"

# ----------------------------------------------------------------------------
# OFFICIAL WEBSITES (grouped). Please verify each domain once!
# ----------------------------------------------------------------------------
OFFICIAL_SITES = {
    "Tax, money & business": {
        "ZIMRA (tax, customs)": "zimra.co.zw",
        "Reserve Bank of Zimbabwe": "rbz.co.zw",
        "Ministry of Finance": "zimtreasury.gov.zw",
        "Zimbabwe Stock Exchange": "zse.co.zw",
        "ZIDA (investment)": "zida.co.zw",
        "ZimTrade (exports)": "zimtrade.co.zw",
        "NSSA (pensions)": "nssa.org.zw",
        "ZIMSTAT (statistics)": "zimstat.co.zw",
    },
    "News": {
        "The Herald": "herald.co.zw",
        "The Sunday Mail": "sundaymail.co.zw",
        "The Chronicle": "chronicle.co.zw",
        "ZBC News": "zbc.co.zw",
        "NewsDay": "newsday.co.zw",
    },
    "Telecoms & utilities": {
        "POTRAZ (regulator)": "potraz.gov.zw",
        "Econet": "econet.co.zw",
        "NetOne": "netone.co.zw",
        "TelOne": "telone.co.zw",
        "ZETDC (electricity)": "zetdc.co.zw",
        "ZESA Holdings": "zesa.co.zw",
        "ZINWA (water)": "zinwa.co.zw",
    },
    "Banks & insurance": {
        "CBZ Bank": "cbz.co.zw",
        "FBC Bank": "fbc.co.zw",
        "Steward Bank": "stewardbank.co.zw",
        "Old Mutual Zimbabwe": "oldmutual.co.zw",
        "CIMAS (medical aid)": "cimas.co.zw",
    },
    "Government & services": {
        "Government of Zimbabwe": "zim.gov.zw",
        "Parliament of Zimbabwe": "parlzim.gov.zw",
        "Ministry of Health": "mohcc.gov.zw",
        "ZIMSEC (exams)": "zimsec.co.zw",
        "ZINARA (roads)": "zinara.co.zw",
        "Zimbabwe Republic Police": "zrp.gov.zw",
        "ZEC (elections)": "zec.org.zw",
    },
    "Travel & tourism": {
        "Zimbabwe Tourism Authority": "zimbabwetourism.net",
        "Air Zimbabwe": "airzimbabwe.aero",
        "ZimPost": "zimpost.co.zw",
    },
}

# ----------------------------------------------------------------------------
# MENU (EDIT THIS! These are example dishes and prices only)
# ----------------------------------------------------------------------------
MENU = [
    {"name": "Bruschetta al Pomodoro", "category": "Starters", "price": 6.0,
     "tags": ["vegetarian", "vegan"], "desc": "Toasted bread, tomato, basil, garlic."},
    {"name": "Calamari Fritti", "category": "Starters", "price": 9.0,
     "tags": [], "desc": "Crispy squid with lemon aioli. Contains seafood, gluten, egg."},
    {"name": "Margherita Pizza", "category": "Mains", "price": 11.0,
     "tags": ["vegetarian"], "desc": "Tomato, mozzarella, basil."},
    {"name": "Spaghetti Bolognese", "category": "Mains", "price": 13.0,
     "tags": [], "desc": "Beef ragu, parmesan. Contains gluten, dairy."},
    {"name": "Grilled Beef Fillet", "category": "Mains", "price": 22.0,
     "tags": ["gluten-free", "halal"], "desc": "Served with roast veg and peppercorn sauce."},
    {"name": "Penne Arrabbiata", "category": "Mains", "price": 10.0,
     "tags": ["vegetarian", "vegan"], "desc": "Spicy tomato sauce, chilli, garlic."},
    {"name": "Tiramisu", "category": "Desserts", "price": 7.0,
     "tags": ["vegetarian"], "desc": "Coffee, mascarpone, cocoa. Contains egg, dairy, gluten."},
    {"name": "Fresh Lemonade", "category": "Drinks", "price": 3.0,
     "tags": ["vegan", "gluten-free"], "desc": "Freshly squeezed."},
]
CURRENCY = "USD"

client = anthropic.Anthropic(api_key=st.secrets["ANTHROPIC_API_KEY"])


def now_harare():
    return dt.datetime.utcnow() + dt.timedelta(hours=2)  # CAT = UTC+2


def all_domains(categories):
    return [d for c in categories for d in OFFICIAL_SITES[c].values()]


# ----------------------------------------------------------------------------
# PHONE + WHATSAPP (via Twilio)
# ----------------------------------------------------------------------------
def normalize_phone(raw):
    """Turn 0772 123 456 / 263772123456 / +263 77 212 3456 into +263772123456."""
    p = re.sub(r"[^\d+]", "", raw or "")
    if p.startswith("+"):
        return p
    if p.startswith("00"):
        return "+" + p[2:]
    if p.startswith("263"):
        return "+" + p
    if p.startswith("0"):
        return "+263" + p[1:]
    return "+263" + p


def send_whatsapp(to_phone, body):
    """Returns 'sent', 'not_configured' or 'failed: reason'."""
    sid = st.secrets.get("TWILIO_ACCOUNT_SID", "")
    token = st.secrets.get("TWILIO_AUTH_TOKEN", "")
    sender = st.secrets.get("TWILIO_WHATSAPP_FROM", "")  # e.g. +14155238886
    if not (sid and token and sender):
        return "not_configured"
    try:
        r = requests.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
            auth=(sid, token),
            data={"From": f"whatsapp:{sender}", "To": f"whatsapp:{to_phone}", "Body": body},
            timeout=15,
        )
        if r.status_code in (200, 201):
            return "sent"
        return f"failed: {r.json().get('message', r.status_code)}"
    except Exception as e:
        return f"failed: {e}"


# ----------------------------------------------------------------------------
# DATABASE
# ----------------------------------------------------------------------------
def db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT, phone TEXT, date TEXT, time TEXT,
            party_size INTEGER, notes TEXT,
            status TEXT DEFAULT 'confirmed',
            created_at TEXT,
            whatsapp TEXT
        )"""
    )
    try:  # for databases made by version 1
        conn.execute("ALTER TABLE bookings ADD COLUMN whatsapp TEXT")
    except sqlite3.OperationalError:
        pass
    return conn


def seats_taken(conn, date, time):
    row = conn.execute(
        "SELECT COALESCE(SUM(party_size),0) AS s FROM bookings "
        "WHERE date=? AND time=? AND status='confirmed'",
        (date, time),
    ).fetchone()
    return row["s"]


def validate_slot(date, time, party_size):
    try:
        d = dt.datetime.strptime(date, "%Y-%m-%d")
        t = dt.datetime.strptime(time, "%H:%M")
    except ValueError:
        return "Date must be YYYY-MM-DD and time must be HH:MM (24-hour)."
    if d.replace(hour=t.hour, minute=t.minute) < now_harare():
        return "That time is in the past."
    if not (OPENING_HOUR <= t.hour < CLOSING_HOUR) or t.minute not in (0, 30):
        return (f"We take bookings from {OPENING_HOUR:02d}:00 to "
                f"{CLOSING_HOUR - 1:02d}:30, on the hour or half hour.")
    if not (1 <= party_size <= MAX_PARTY):
        return f"Party size must be between 1 and {MAX_PARTY}."
    return None


# ---- booking tools ----
def check_availability(date, time, party_size):
    err = validate_slot(date, time, party_size)
    if err:
        return {"available": False, "reason": err}
    conn = db()
    hour = time[:2]
    taken = sum(seats_taken(conn, date, f"{hour}:{m}") for m in ("00", "30"))
    left = SEATS_PER_SLOT - taken
    return {"available": left >= party_size, "seats_left": left}


def create_booking(name, phone, date, time, party_size, notes=""):
    avail = check_availability(date, time, party_size)
    if not avail["available"]:
        return {"success": False, **avail}
    phone = normalize_phone(phone)
    conn = db()
    cur = conn.execute(
        "INSERT INTO bookings (name, phone, date, time, party_size, notes, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (name, phone, date, time, party_size, notes, now_harare().isoformat()),
    )
    conn.commit()
    bid = cur.lastrowid
    msg = (
        f"✅ Booking confirmed at {RESTAURANT_NAME}\n"
        f"Name: {name}\nDate: {date}\nTime: {time}\nGuests: {party_size}\n"
        f"Booking ID: #{bid}\n\nKeep this ID if you need to change or cancel. See you soon! 🍝"
    )
    status = send_whatsapp(phone, msg)
    conn.execute("UPDATE bookings SET whatsapp=? WHERE id=?", (status, bid))
    conn.commit()
    return {"success": True, "booking_id": bid, "name": name, "phone": phone,
            "date": date, "time": time, "party_size": party_size,
            "whatsapp_confirmation": status}


def find_bookings(phone):
    conn = db()
    rows = conn.execute(
        "SELECT id, name, date, time, party_size, status FROM bookings "
        "WHERE phone=? ORDER BY date, time",
        (normalize_phone(phone),),
    ).fetchall()
    return {"bookings": [dict(r) for r in rows]}


def cancel_booking(booking_id, phone):
    phone = normalize_phone(phone)
    conn = db()
    cur = conn.execute(
        "UPDATE bookings SET status='cancelled' WHERE id=? AND phone=? AND status='confirmed'",
        (booking_id, phone),
    )
    conn.commit()
    if cur.rowcount == 0:
        return {"success": False, "reason": "No active booking matches that ID and phone number."}
    status = send_whatsapp(
        phone, f"❌ Your booking #{booking_id} at {RESTAURANT_NAME} has been cancelled.")
    return {"success": True, "whatsapp_confirmation": status}


BOOKING_TOOLS = [
    {"name": "check_availability",
     "description": "Check if there are enough seats at a date and time.",
     "input_schema": {"type": "object", "properties": {
         "date": {"type": "string", "description": "YYYY-MM-DD"},
         "time": {"type": "string", "description": "HH:MM 24-hour"},
         "party_size": {"type": "integer"}},
         "required": ["date", "time", "party_size"]}},
    {"name": "create_booking",
     "description": "Make a reservation. Only call after the guest confirmed all details. "
                    "A WhatsApp confirmation is sent automatically.",
     "input_schema": {"type": "object", "properties": {
         "name": {"type": "string"}, "phone": {"type": "string"},
         "date": {"type": "string", "description": "YYYY-MM-DD"},
         "time": {"type": "string", "description": "HH:MM 24-hour"},
         "party_size": {"type": "integer"},
         "notes": {"type": "string", "description": "Allergies, birthday, etc."}},
         "required": ["name", "phone", "date", "time", "party_size"]}},
    {"name": "find_bookings",
     "description": "Look up a guest's bookings by phone number.",
     "input_schema": {"type": "object", "properties": {"phone": {"type": "string"}},
                      "required": ["phone"]}},
    {"name": "cancel_booking",
     "description": "Cancel a booking. Needs the booking ID and the phone used to book.",
     "input_schema": {"type": "object", "properties": {
         "booking_id": {"type": "integer"}, "phone": {"type": "string"}},
         "required": ["booking_id", "phone"]}},
]
BOOKING_HANDLERS = {
    "check_availability": check_availability, "create_booking": create_booking,
    "find_bookings": find_bookings, "cancel_booking": cancel_booking,
}


# ---- menu tool ----
def search_menu(category=None, max_price=None, dietary=None, keyword=None):
    items = MENU
    if category:
        items = [i for i in items if i["category"].lower() == category.lower()]
    if max_price is not None:
        items = [i for i in items if i["price"] <= max_price]
    if dietary:
        items = [i for i in items if dietary.lower() in i["tags"]]
    if keyword:
        k = keyword.lower()
        items = [i for i in items if k in i["name"].lower() or k in i["desc"].lower()]
    return {"currency": CURRENCY, "items": items}


MENU_TOOLS = [{
    "name": "search_menu",
    "description": "Search the restaurant menu. All arguments are optional filters.",
    "input_schema": {"type": "object", "properties": {
        "category": {"type": "string", "description": "Starters, Mains, Desserts or Drinks"},
        "max_price": {"type": "number"},
        "dietary": {"type": "string",
                    "description": "vegetarian, vegan, halal or gluten-free"},
        "keyword": {"type": "string", "description": "Ingredient or dish name"}}},
}]
MENU_HANDLERS = {"search_menu": search_menu}


def booking_system_prompt():
    n = now_harare()
    return (
        f"You are the friendly booking assistant for {RESTAURANT_NAME} in Zimbabwe. "
        f"Today is {n.strftime('%A %d %B %Y')} and the time is {n.strftime('%H:%M')} (Harare). "
        f"We are open {OPENING_HOUR:02d}:00 to {CLOSING_HOUR:02d}:00, bookings on the hour or "
        f"half hour. Max {MAX_PARTY} guests per booking. "
        "To book you need: full name, WhatsApp phone number, date, time, number of guests. "
        "Ask for missing details one or two at a time. Always check availability first, "
        "repeat the details back and get a clear YES before calling create_booking. "
        "After booking, give the booking ID and say whether the WhatsApp confirmation was sent "
        "(if status is not_configured or failed, just tell them to save the ID). "
        "Be warm, short and clear. Never invent availability; use the tools."
    )


def menu_system_prompt():
    return (
        f"You are the menu assistant for {RESTAURANT_NAME}. Use the search_menu tool to answer "
        "questions about dishes, prices, categories and dietary needs. Only recommend dishes "
        "that exist on the menu. For allergies, only repeat what the menu description says and "
        "tell the guest to confirm with the staff when they arrive, because you cannot "
        "guarantee allergen safety. Prices are in " + CURRENCY + ". Keep answers short, warm "
        "and appetising. If the guest wants a table, tell them you can pass them to the "
        "booking assistant."
    )


# ----------------------------------------------------------------------------
# AGENT LOOPS
# ----------------------------------------------------------------------------
def text_of(content):
    return "".join(b.text for b in content if getattr(b, "type", "") == "text")


def run_tool_agent(system, history, tools, handlers):
    """Generic tool-using agent. history is kept in session_state."""
    for _ in range(8):
        resp = client.messages.create(
            model=MODEL, max_tokens=1200, system=system, tools=tools, messages=history)
        history.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason != "tool_use":
            return text_of(resp.content)
        results = []
        for b in resp.content:
            if b.type == "tool_use":
                try:
                    out = handlers[b.name](**b.input)
                except Exception as e:
                    out = {"error": str(e)}
                results.append({"type": "tool_result", "tool_use_id": b.id,
                                "content": json.dumps(out)})
        history.append({"role": "user", "content": results})
    return "Sorry, something went wrong. Please try again."


def run_info_agent(question, recent_chat, domains):
    system = (
        "You are AstraMind's Zimbabwe information agent. Answer ONLY using information found "
        "on the official websites you are allowed to search. If they do not have the answer, "
        "say so honestly and suggest which institution to contact. Give clear, simple answers, "
        "mention which official source each fact came from, and remind the user to confirm "
        "important figures (tax, rates, fees) with the institution directly. "
        f"Today is {now_harare().strftime('%d %B %Y')}."
    )
    messages = recent_chat + [{"role": "user", "content": question}]
    tools = [{"type": "web_search_20250305", "name": "web_search",
              "max_uses": 4, "allowed_domains": domains}]
    sources, text = [], ""
    for _ in range(4):
        resp = client.messages.create(
            model=MODEL, max_tokens=1500, system=system, tools=tools, messages=messages)
        text += text_of(resp.content)
        for b in resp.content:
            if getattr(b, "type", "") == "web_search_tool_result" and isinstance(b.content, list):
                for r in b.content:
                    if getattr(r, "url", None):
                        sources.append((r.title, r.url))
        if resp.stop_reason != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": resp.content}]
    seen, uniq = set(), []
    for t, u in sources:
        if u not in seen:
            seen.add(u)
            uniq.append((t, u))
    return text.strip(), uniq[:5]


def route(message, last_agent):
    resp = client.messages.create(
        model=MODEL, max_tokens=5,
        system=(
            "Pick the agent for the user's message. Reply with ONE word: booking, menu or info.\n"
            "booking = reserving, checking or cancelling a table, or continuing a booking chat.\n"
            "menu = dishes, prices, ingredients, allergies, vegetarian/halal options, drinks.\n"
            "info = Zimbabwe taxes, ZIMRA, exchange rates, banks, news, telecoms, electricity, "
            "statistics, government services, tourism.\n"
            f"The previous message was handled by: {last_agent or 'none'}. "
            "If the user is clearly continuing that topic, keep the same agent."
        ),
        messages=[{"role": "user", "content": message}],
    )
    word = text_of(resp.content).lower()
    for a in ("booking", "menu"):
        if a in word:
            return a
    return "info"


# ----------------------------------------------------------------------------
# UI
# ----------------------------------------------------------------------------
st.set_page_config(page_title="AstraMind", page_icon="✨", layout="centered")
st.title("✨ AstraMind")
st.caption("Your multi-agent assistant for Zimbabwe")

ss = st.session_state
ss.setdefault("display", [])
ss.setdefault("booking_hist", [])
ss.setdefault("menu_hist", [])
ss.setdefault("last_agent", None)

AGENT_LABELS = {"info": "Official Info Agent", "menu": "Menu Agent", "booking": "Booking Agent"}

with st.sidebar:
    st.header("Choose agent")
    mode = st.radio("Mode", ["Auto (recommended)", "Official Info Agent",
                             "Menu Agent", "Booking Agent"])
    st.markdown("**Official source groups**")
    chosen = st.multiselect("Search these groups", list(OFFICIAL_SITES),
                            default=list(OFFICIAL_SITES))
    with st.expander("See all websites"):
        for cat in chosen:
            st.markdown(f"**{cat}**")
            for name, domain in OFFICIAL_SITES[cat].items():
                st.markdown(f"- [{name}](https://{domain})")
    if st.button("Clear chat"):
        ss.display, ss.booking_hist, ss.menu_hist, ss.last_agent = [], [], [], None
        st.rerun()

tab_chat, tab_menu, tab_staff = st.tabs(["💬 Chat", "🍽️ Menu", "🔒 Staff"])

with tab_chat:
    for m in ss.display:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
            if m.get("agent"):
                st.caption(f"Answered by: {m['agent']}")

    prompt = st.chat_input("Ask about Zimbabwe info, our menu, or book a table...")
    if prompt:
        ss.display.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        if mode.startswith("Auto"):
            agent = route(prompt, ss.last_agent)
        else:
            agent = {"Official Info Agent": "info", "Menu Agent": "menu",
                     "Booking Agent": "booking"}[mode]
        ss.last_agent = agent

        with st.chat_message("assistant"):
            with st.spinner("Thinking..."):
                try:
                    if agent == "booking":
                        ss.booking_hist.append({"role": "user", "content": prompt})
                        reply = run_tool_agent(booking_system_prompt(), ss.booking_hist,
                                               BOOKING_TOOLS, BOOKING_HANDLERS)
                    elif agent == "menu":
                        ss.menu_hist.append({"role": "user", "content": prompt})
                        reply = run_tool_agent(menu_system_prompt(), ss.menu_hist,
                                               MENU_TOOLS, MENU_HANDLERS)
                    else:
                        recent = [{"role": m["role"], "content": m["content"]}
                                  for m in ss.display[-7:-1]]
                        while recent and recent[0]["role"] != "user":
                            recent.pop(0)
                        domains = all_domains(chosen) or all_domains(list(OFFICIAL_SITES))
                        reply, srcs = run_info_agent(prompt, recent, domains)
                        if srcs:
                            reply += "\n\n**Sources:**\n" + "\n".join(
                                f"- [{t}]({u})" for t, u in srcs)
                    label = AGENT_LABELS[agent]
                except Exception as e:
                    reply, label = f"Sorry, something broke: {e}", None
            st.markdown(reply)
            if label:
                st.caption(f"Answered by: {label}")
        ss.display.append({"role": "assistant", "content": reply, "agent": label})

with tab_menu:
    st.subheader(f"{RESTAURANT_NAME} menu")
    for cat in dict.fromkeys(i["category"] for i in MENU):
        st.markdown(f"### {cat}")
        for i in [x for x in MENU if x["category"] == cat]:
            tags = " ".join(f"`{t}`" for t in i["tags"])
            st.markdown(f"**{i['name']}** — {CURRENCY} {i['price']:.2f} {tags}  \n{i['desc']}")

with tab_staff:
    pw = st.text_input("Staff password", type="password")
    if pw and pw == st.secrets.get("ADMIN_PASSWORD", ""):
        conn = db()
        rows = conn.execute(
            "SELECT id, name, phone, date, time, party_size, notes, status, whatsapp "
            "FROM bookings ORDER BY date DESC, time DESC").fetchall()
        st.dataframe([dict(r) for r in rows], use_container_width=True)
    elif pw:
        st.error("Wrong password.")
