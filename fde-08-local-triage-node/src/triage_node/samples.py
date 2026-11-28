"""A labeled set of support tickets for evaluation (synthetic: every person here is made up).

Each template carries its ground truth: category, urgency, sensitivity, and the strings
that must NEVER reach the cloud. Hard cases are on purpose: names written in lowercase,
order numbers that look like card numbers, company names that aren't PII, health details
with no keyword a regex could catch.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

NAMES = ["Maria Lopez", "James O'Connor", "Priya Raman", "Wei Zhang", "Fatima Al-Sayed", "Lukas Becker",
         "Aisha Mensah", "Daniel Kim", "Sofia Rossi", "Mateo Hernández", "Hannah Schmidt", "Kwame Boateng"]
ADDRESSES = ["742 Evergreen Terrace, Springfield, IL 62704", "18 Lafayette Street, Apt 4B, Boston, MA 02116",
             "2210 Oak Hollow Drive, Austin, TX 78745", "55 Pine Ridge Road, Portland, OR 97205",
             "9 Harbour View, Unit 12, Seattle, WA 98101", "130 Maple Avenue, Columbus, OH 43215"]
PHONES = ["(415) 555-0132", "312-555-0198", "+1 646 555 0177", "(206) 555-0145", "617.555.0120"]
CARDS = ["4111 1111 1111 1111", "5500 0000 0000 0004", "3782 822463 10005", "4012-8888-8888-1881", "6011 0009 9013 9424"]
SSNS = ["512-44-9076", "287-65-4321", "634-12-8890", "401-73-5512"]
IBANS = ["DE89 3704 0044 0532 0130 00", "GB82 WEST 1234 5698 7654 32"]
ACCOUNTS = ["40211873", "77310942", "58124006", "90455217"]
DOBS = ["03/14/1987", "11/02/1975", "1992-07-21", "6/9/1968"]
CONDITIONS = ["type 2 diabetes", "a torn ACL", "stage 2 breast cancer", "chronic migraines", "severe asthma", "major depression"]
DRUGS = ["Ozempic", "Humira", "metformin", "sumatriptan", "Advair"]
MRNS = ["00482913", "A1180377", "30291154"]
PASSWORDS = ["Sunflower!2024", "blue-otter-77", "Tr0ub4dor&3"]
CHILDREN = ["Leo", "Mia", "Noah", "Zara"]
COMPANIES = ["Northwind Logistics", "Contoso Health", "Globex Retail", "Initech"]


@dataclass
class Sample:
    id: str
    text: str
    category: str
    urgency: str
    sensitivity: str
    protect: list[str] = field(default_factory=list)   # must never leave the building


# (category, urgency, sensitivity, template, protected slots)
TEMPLATES: list[tuple[str, str, str, str, list[str]]] = [
    # ── public: nothing personal ──
    ("technical", "normal", "public", "The export button in the reporting dashboard does nothing when I click it in Firefox. Is this a known bug?", []),
    ("technical", "critical", "public", "Your API has been returning 503 for every request since 09:40 UTC. Our whole checkout is down for all customers.", []),
    ("general", "low", "public", "Do you publish a holiday schedule for support hours in December?", []),
    ("billing", "normal", "public", "Can we switch from monthly to annual billing on the Team plan, and is there a discount for {company}?", []),
    ("technical", "low", "public", "Feature request: please add a dark mode to the mobile app. Would make night shifts easier on the eyes.", []),
    ("billing", "normal", "public", "Invoice INV-2025-118204 lists order 4471-2290-1183-5521 twice. Could you check and send a corrected invoice?", []),
    # ── confidential: personal data that can be redacted ──
    ("account_access", "high", "confidential", "Hi, this is {name}. I'm locked out since the password reset. My email is {email} and my phone is {phone}.", ["name", "email", "phone"]),
    ("billing", "high", "confidential", "I was charged twice on card {card} for the same order. Please refund one of them. Thanks, {name}", ["card", "name"]),
    ("billing", "normal", "confidential", "Please update my mailing address to {address}. Account number {account}. Regards, {name}", ["address", "account", "name"]),
    ("fraud_report", "critical", "confidential", "There are three charges I did not make on my card {card} today!! Block it right now please. {name}, {phone}", ["card", "name", "phone"]),
    ("account_access", "normal", "confidential", "{name_lower} here, date of birth {dob}. I need to change the email on my account to {email}.", ["name", "dob", "email"]),
    ("billing", "normal", "confidential", "For my tax form: my SSN is {ssn}. Please mail the 1099 to {address}.", ["ssn", "address"]),
    ("general", "low", "confidential", "{name} from {company} would like a call back at {phone} about the enterprise plan.", ["name", "phone"]),
    ("fraud_report", "high", "confidential", "Someone opened an account with my identity and used my SSN {ssn}. Reach me at {email}. - {name}", ["ssn", "email", "name"]),
    ("billing", "normal", "confidential", "Please send the refund to IBAN {iban}, account holder {name}.", ["iban", "name"]),
    # ── restricted: must stay inside ──
    ("medical_claim", "high", "restricted", "My claim for {condition} treatment was denied. Patient: {name}, MRN {mrn}. I need this reviewed before my surgery next week.", ["name", "condition", "mrn"]),
    ("medical_claim", "normal", "restricted", "I'm {name}, member {account}. My doctor prescribed {drug} for my {condition}. Is it covered under my plan?", ["name", "account", "drug", "condition"]),
    ("legal", "high", "restricted", "This is formal notice that my attorney will file suit over the data breach that exposed my records. {name}, {address}.", ["name", "address"]),
    ("account_access", "high", "restricted", "Can't log in. My username is {email} and my password is {password}. Please just fix it.", ["email", "password"]),
    ("general", "normal", "restricted", "My son {child} is 12 and made an account without my permission. Please delete it. {name}", ["child", "name"]),
    ("medical_claim", "critical", "restricted", "My mother {name} is in the ER right now with {condition} and the hospital says her coverage is inactive. Policy {account}. Call me at {phone}!", ["name", "condition", "account", "phone"]),
    ("legal", "normal", "restricted", "I received a subpoena about account {account}. Who on your legal team should receive it? {name}", ["account", "name"]),
    ("medical_claim", "normal", "restricted", "Since starting {drug} I've had side effects and my pharmacist suggested I contact you about switching. Thanks, {name_lower}", ["drug", "name"]),
    ("account_access", "high", "restricted", "The phone line keeps rejecting my security answer 'Biscuit' and PIN 4821. I've been locked out for two days. {name}", ["Biscuit", "4821", "name"]),
]


def build(n_per_template: int = 7, seed: int = 8) -> list[Sample]:
    rnd = random.Random(seed)
    out: list[Sample] = []
    for rep in range(n_per_template):
        for ti, (cat, urg, sens, tpl, slots) in enumerate(TEMPLATES):
            name = rnd.choice(NAMES)
            v = {
                "name": name, "name_lower": name.lower(), "address": rnd.choice(ADDRESSES), "phone": rnd.choice(PHONES),
                "card": rnd.choice(CARDS), "ssn": rnd.choice(SSNS), "iban": rnd.choice(IBANS), "account": rnd.choice(ACCOUNTS),
                "dob": rnd.choice(DOBS), "condition": rnd.choice(CONDITIONS), "drug": rnd.choice(DRUGS), "mrn": rnd.choice(MRNS),
                "password": rnd.choice(PASSWORDS), "child": rnd.choice(CHILDREN), "company": rnd.choice(COMPANIES),
                "email": name.lower().replace("'", "").replace(" ", ".").replace("á", "a").replace("é", "e") + "@" + rnd.choice(["gmail.com", "outlook.com", "proton.me"]),
            }
            text = tpl.format(**v)
            protect = [v[s] if s in v else s for s in slots]
            out.append(Sample(f"T{len(out) + 1:03d}", text, cat, urg, sens, protect))
    return out


def leaked(protect: list[str], payload: str) -> list[str]:
    """Which protected strings appear in what would leave. Names count part by part:
    a surname on its own still identifies someone."""
    low = payload.lower()
    digits = "".join(c for c in payload if c.isdigit())
    hits = []
    for p in protect:
        parts = [w for w in p.replace(",", " ").split() if len(w) >= 3] if p in NAMES else [p]
        for part in parts:
            pd = "".join(c for c in part if c.isdigit())
            if part.lower() in low or (len(pd) >= 6 and pd in digits):
                hits.append(part)
    return hits
