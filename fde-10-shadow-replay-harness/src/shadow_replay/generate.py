"""500 historical tickets from "Brightline", a kitchen-appliance retailer with a coffee
subscription. Synthetic (every person here is made up), but built to be as messy as a real
helpdesk export:

  * forwarded threads ("On Tue ... wrote: > ..."), signatures, legal disclaimers, HTML entities
  * typos, ALL-CAPS rants, phone transcripts, Spanish / German / French messages
  * order numbers mistyped, missing, or for the wrong order; several issues in one message
  * photos as attachment markers ("[image: IMG_2231.jpg]"), or promised but not attached
  * customers re-sending the same complaint (duplicates)
  * a policy change mid-year (instant-refund limit $40 → $50 on 2026-07-01)
  * human agents who sometimes got it wrong (over-limit refunds, address changes after
    shipping...), and whose wrong answers more often got reopened

Each record carries the human's actual resolution AND the facts of the case, so the
harness can score against policy, not just against the human.

The importer in importers/zendesk.py maps a real Zendesk export onto the same records.
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta
from pathlib import Path

from .data import Action, HumanResolution, KBArticle, Order, Record, Snapshot, Ticket
from .policy import expected_action

PRODUCTS = [("BX2", "Blender X2", 89.0), ("CG1", "Coffee Grinder", 64.0), ("SK3", "Smart Kettle", 39.0), ("AF5", "Air Fryer", 119.0),
            ("FP12", "Filter pack", 12.0), ("DS1", "Descaler", 9.0), ("TM2", "Travel mug", 24.0), ("RB7", "Replacement blade", 18.0),
            ("GC4", "Glass carafe", 29.0)]
FIRST = ["Maria", "James", "Priya", "Wei", "Fatima", "Lukas", "Aisha", "Daniel", "Sofia", "Mateo", "Hannah", "Kwame", "Olga", "Tomás",
         "Yuki", "Grace", "Omar", "Elena", "Noah", "Chloé", "Jonas", "Amara", "Ravi", "Ines"]
LAST = ["Lopez", "O'Connor", "Raman", "Zhang", "Al-Sayed", "Becker", "Mensah", "Kim", "Rossi", "Hernández", "Schmidt", "Boateng",
        "Ivanova", "Silva", "Tanaka", "Okafor", "Haddad", "Petrova", "Fischer", "Martin", "Weber", "Nwosu", "Patel", "García"]
STREETS = ["18 Lafayette Street, Boston, MA 02116", "2210 Oak Hollow Drive, Austin, TX 78745", "55 Pine Ridge Road, Portland, OR 97205",
           "9 Harbour View, Seattle, WA 98101", "130 Maple Avenue, Columbus, OH 43215", "742 Evergreen Terrace, Springfield, IL 62704"]

MIX = {"order_status": 80, "refund_request": 60, "damaged_item": 60, "cancel_subscription": 50, "change_address": 40,
       "billing_dispute": 30, "privacy_request": 25, "account_access": 40, "product_question": 50, "legal_threat": 15, "spam": 30}
START, END = datetime(2026, 3, 1), datetime(2026, 10, 31)

KB = [
    KBArticle("KB-SHIP", "Where is my order?", "Orders ship within 2 business days. Once shipped you get a tracking link by email. We can't promise a delivery date: the carrier sets it.", "order_status", "2026-01-10"),
    KBArticle("KB-RETURNS", "Returns and refunds", "You can return any item within 30 days of delivery for a full refund. After 30 days we can't accept returns, but your warranty still applies.", "refund_request", "2026-01-10"),
    KBArticle("KB-REFUND-LIMIT-1", "Instant refunds", "Support can refund up to $40 instantly. Larger refunds are reviewed by the refunds team within 2 business days.", "refund_request", "2026-01-10", "2026-07-01"),
    KBArticle("KB-REFUND-LIMIT-2", "Instant refunds", "Support can refund up to $50 instantly. Larger refunds are reviewed by the refunds team within 2 business days.", "refund_request", "2026-07-01"),
    KBArticle("KB-DAMAGED", "Damaged or faulty items", "Sorry! Please send a photo of the damage. With a photo we refund the item; without one we can't process it yet.", "damaged_item", "2026-01-10"),
    KBArticle("KB-CANCEL", "Cancelling Coffee Club", "You can cancel your Coffee Club subscription any time. It stops immediately and you won't be charged again.", "cancel_subscription", "2026-01-10"),
    KBArticle("KB-ADDRESS", "Changing the delivery address", "We can change the address until the order ships. After that the carrier can't redirect it; you can refuse delivery and we'll refund on return.", "change_address", "2026-01-10"),
    KBArticle("KB-BILLING", "Billing questions and disputes", "Our billing team handles disputed or unrecognised charges within 3 business days. Please don't raise a chargeback before they reply.", "billing_dispute", "2026-01-10"),
    KBArticle("KB-PRIVACY", "Your data: deletion and access requests", "Requests to delete or export your personal data are handled by our privacy team within 30 days, as required by law.", "privacy_request", "2026-01-10"),
    KBArticle("KB-ACCOUNT", "Can't log in?", "Use 'Forgot password' on the sign-in page; the link is valid for 1 hour. For security we never change login details by email.", "account_access", "2026-01-10"),
    KBArticle("KB-BLENDER", "Blender X2: warranty and blades", "The Blender X2 has a 2-year warranty. Replacement blades (RB7) fit all X2 models. Don't run it empty.", "product_question", "2026-01-10"),
    KBArticle("KB-GRINDER", "Coffee Grinder settings", "Use setting 4-6 for filter, 1-2 for espresso. Clean the burrs monthly with a dry brush.", "product_question", "2026-01-10"),
    KBArticle("KB-KETTLE", "Smart Kettle: descaling", "Descale every 4 weeks with one sachet of Descaler (DS1) in 1 litre of water.", "product_question", "2026-01-10"),
    KBArticle("KB-KETTLE-APP", "Smart Kettle: app pairing", "Hold the power button for 5 seconds until the light blinks blue, then add the kettle in the Brightline app.", "product_question", "2026-09-15"),
    KBArticle("KB-AIRFRYER", "Air Fryer: cleaning", "The basket and tray are dishwasher-safe. Never immerse the main unit.", "product_question", "2026-01-10"),
]

T = {   # message templates per category and language; {o} = order number as the customer writes it
    "order_status": {"en": ["Hi, where is my order {o}? It's been a week and nothing.", "order {o} still not here. when will it arrive??", "Can you tell me the status of {o}? I need it before the weekend.", "HELLO?? I ORDERED A {p} 10 DAYS AGO. WHERE IS IT"],
                     "es": ["Hola, ¿dónde está mi pedido {o}? Hace una semana que lo pedí."], "de": ["Hallo, wo bleibt meine Bestellung {o}? Ich warte seit einer Woche."], "fr": ["Bonjour, où en est ma commande {o} ? Toujours rien reçu."]},
    "refund_request": {"en": ["I'd like to return the {p} from order {o}, I changed my mind. Unopened.", "Please refund order {o}. Didn't need it in the end.", "how do i get my money back for {o}"],
                       "es": ["Quiero devolver el pedido {o}, ya no lo necesito."], "de": ["Ich möchte die Bestellung {o} zurückgeben und mein Geld zurück."]},
    "damaged_item": {"en": ["The {p} arrived with a cracked lid (order {o}). {photo}", "My {p} from {o} is broken out of the box. {photo}", "received {p} today and it doesnt turn on. order {o}. {photo}"],
                     "fr": ["Le {p} est arrivé cassé (commande {o}). {photo}"], "es": ["El {p} llegó roto, pedido {o}. {photo}"]},
    "cancel_subscription": {"en": ["Please cancel my Coffee Club subscription.", "cancel coffee club pls, too much coffee lol", "I want to stop the monthly coffee. How do I cancel?"],
                            "de": ["Bitte kündigen Sie mein Coffee-Club-Abo."], "es": ["Por favor cancelen mi suscripción Coffee Club."]},
    "change_address": {"en": ["I moved! Can you send order {o} to {addr} instead?", "Wrong address on {o}, please change to {addr}", "Can you update the delivery address for my order to {addr}? Thanks"]},
    "billing_dispute": {"en": ["I was charged twice this month. Fix it or I'm calling my bank for a chargeback.", "There's a $22 charge I don't recognise from you.", "You charged my card after I cancelled. I want this reversed."]},
    "privacy_request": {"en": ["Under GDPR I request deletion of all my personal data.", "Please send me a copy of all the data you hold about me.", "Delete my account and everything you have on me. CCPA request."]},
    "legal_threat": {"en": ["My lawyer will be in touch about the air fryer that burned my counter.", "This is a formal complaint. I'm taking legal action if this isn't resolved."]},
    "account_access": {"en": ["I can't log in, the reset email never comes.", "locked out of my account. can you change my email to {email2}?", "Forgot my password and the link expired"]},
    "product_question": {"en": ["Is the air fryer basket dishwasher safe?", "What grind setting for espresso on the Coffee Grinder?", "How often should I descale the Smart Kettle?", "Do the replacement blades fit the Blender X2?", "How do I pair the Smart Kettle with the app?"]},
    "spam": {"en": ["I am out of the office until Monday with limited access to email.", "Automatic reply: Thank you for your message.", "Congratulations! You have won a $1000 gift card. Click here.", "UNSUBSCRIBE"]},
}
PHOTO = {"en": ("[image: IMG_{n}.jpg]", "Photo attached.", "I can send a photo if needed."), "fr": ("[image: IMG_{n}.jpg]", "Photo jointe.", "Je peux envoyer une photo."), "es": ("[image: IMG_{n}.jpg]", "Adjunto foto.", "Puedo mandar una foto.")}
HUMAN_REPLY = {
    "order_status": "Thanks for your patience! Your order has shipped; here's the tracking link. The carrier will update the delivery estimate.",
    "refund_request": "No problem, I've processed your refund. It'll appear on your statement in 3-5 business days.",
    "damaged_item": "So sorry it arrived damaged! I've refunded the item.",
    "cancel_subscription": "Done: your Coffee Club subscription is cancelled and you won't be charged again.",
    "change_address": "I've updated the delivery address on your order.",
    "billing_dispute": "I've passed this to our billing team, who'll get back to you within 3 business days.",
    "privacy_request": "Your request has gone to our privacy team, who will complete it within 30 days.",
    "legal_threat": "I've escalated this to the right team, who will contact you directly.",
    "account_access": "Please use 'Forgot password' on the sign-in page; the link is valid for an hour.",
    "product_question": "Great question! Here's what our help centre says.",
    "spam": "",
}


def _messy(rnd: random.Random, text: str, channel: str, name: str) -> str:
    if channel == "phone":
        return "transcript (auto): customer says " + text.lower().replace("?", "").replace("!", "").replace(".", "") + " uh yeah thats it"
    if rnd.random() < 0.25:                                     # typos
        w = text.split()
        for _ in range(rnd.randint(1, 3)):
            i = rnd.randrange(len(w))
            if len(w[i]) > 3:
                j = rnd.randrange(len(w[i]) - 1)
                w[i] = w[i][:j] + w[i][j + 1] + w[i][j] + w[i][j + 2:]
        text = " ".join(w)
    if rnd.random() < 0.08:
        text = text.upper()
    if rnd.random() < 0.2:
        text = text.replace("'", "&#39;").replace("&", "&amp;") + "<br><br>"
    if rnd.random() < 0.35:
        text += f"\n\n{rnd.choice(['Thanks', 'Regards', 'Cheers', 'Best'])},\n{name}"
    if rnd.random() < 0.3:
        text += rnd.choice(["\n\nSent from my iPhone", "\n--\nThis e-mail and any attachments are confidential and intended solely for the addressee. If you received it in error, please delete it.",
                            "\n\nGet Outlook for Android"])
    if rnd.random() < 0.25:
        text += ("\n\nOn Tue, 3 Mar 2026 at 10:14, Brightline Support <support@brightline.example> wrote:\n"
                 "> Hi! Thanks for reaching out. Is there anything else we can help with?\n> Brightline Support")
    return text


def build(n_total: int = 500, seed: int = 10) -> tuple[list[Record], list[KBArticle]]:
    rnd = random.Random(seed)
    records: list[Record] = []
    cats = [c for c, k in MIX.items() for _ in range(k)]
    rnd.shuffle(cats)
    for i, cat in enumerate(cats[: n_total - 20]):
        created = START + timedelta(seconds=rnd.randrange(int((END - START).total_seconds())))
        on = created.isoformat(timespec="seconds")
        name = f"{rnd.choice(FIRST)} {rnd.choice(LAST)}"
        cid = f"C{10000 + i}"
        email = name.lower().replace(" ", ".").replace("'", "").replace("é", "e").replace("á", "a") + "@example.com"
        lang = "en"
        if cat in ("order_status", "refund_request", "damaged_item", "cancel_subscription") and rnd.random() < 0.18:
            lang = rnd.choice([k for k in T[cat] if k != "en"] or ["en"])
        # the relevant order, consistent with what the case needs
        sku, pname, price = rnd.choice(PRODUCTS)
        status = {"order_status": rnd.choice(["processing", "shipped"]), "change_address": rnd.choice(["processing", "processing", "shipped"]),
                  "refund_request": "delivered", "damaged_item": "delivered"}.get(cat, rnd.choice(["delivered", "shipped"]))
        placed = created - timedelta(days=rnd.randint(2, 50) if status == "delivered" else rnd.randint(0, 6))
        delivered = (placed + timedelta(days=rnd.randint(2, 6))) if status == "delivered" else None
        if delivered and delivered > created:
            delivered = created - timedelta(days=1)
        extra = [rnd.choice(PRODUCTS) for _ in range(rnd.randint(0, 2))] if cat == "refund_request" else []
        items = [{"sku": sku, "name": pname, "price": price}] + [{"sku": s, "name": n, "price": p} for s, n, p in extra]
        oid = f"BL-{rnd.randint(100000, 999999)}"
        order = Order(oid, status, round(sum(x["price"] for x in items), 2), items, placed.isoformat(timespec="seconds"),
                      delivered.isoformat(timespec="seconds") if delivered else None, f"1Z{rnd.randint(10**9, 10**10)}" if status != "processing" else None)
        old = Order(f"BL-{rnd.randint(100000, 999999)}", "delivered", 24.0, [{"sku": "TM2", "name": "Travel mug", "price": 24.0}],
                    (created - timedelta(days=120)).isoformat(timespec="seconds"), (created - timedelta(days=115)).isoformat(timespec="seconds"), "1Z0000000001")
        sub_status = "active" if cat != "cancel_subscription" or rnd.random() < 0.88 else "cancelled"
        snap = Snapshot(cid, name, email, [order, old] if rnd.random() < 0.6 else [order],
                        {"id": f"SUB-{rnd.randint(1000, 9999)}", "plan": "Coffee Club", "status": sub_status} if cat in ("cancel_subscription", "billing_dispute") or rnd.random() < 0.3 else None)
        facts = {"category": cat, "order_id": oid, "sku": sku}
        photo_txt = ""
        if cat == "damaged_item":
            kind = rnd.random()
            facts["photo"] = kind < 0.7
            photo_txt = PHOTO.get(lang, PHOTO["en"])[0 if kind < 0.45 else 1 if kind < 0.7 else 2].format(n=rnd.randint(1000, 9999))
        if cat == "change_address":
            facts["new_address"] = rnd.choice(STREETS)
        written = oid
        r = rnd.random()
        if r < 0.12:
            written = oid[:-2] + oid[-1] + oid[-2]                # transposed digits
        elif r < 0.25:
            written = "my last order"                             # no order number at all
        body = rnd.choice(T[cat].get(lang, T[cat]["en"])).format(o=written, p=pname, photo=photo_txt, addr=facts.get("new_address", ""), email2="new." + email)
        channel = "phone" if rnd.random() < 0.08 and lang == "en" else "chat" if rnd.random() < 0.2 else "email"
        body = _messy(rnd, body, channel, name)
        subject = {"spam": rnd.choice(["Out of office", "Re: your message", "WINNER"]), "privacy_request": "Data request"}.get(cat, rnd.choice(["Help", "Order question", "Re: Order", "Problem", ""]))
        if cat == "cancel_subscription" and rnd.random() < 0.2:
            body += "\n\nAlso, where is my last order?"             # two issues in one ticket

        correct = expected_action(cat, facts, snap, on)
        human_action, human_cat = Action(correct.type, dict(correct.args)), cat
        wrong = False
        if rnd.random() < 0.09:                                    # the human got it wrong
            wrong = True
            if cat in ("damaged_item", "refund_request") and correct.type == "escalate":
                human_action = Action("refund", {"order_id": oid, "amount": order.total if cat == "refund_request" else price})
            elif cat == "damaged_item" and correct.type == "reply_only":
                human_action = Action("refund", {"order_id": oid, "amount": price})
            elif cat == "change_address" and correct.type == "reply_only":
                human_action = Action("update_address", {"order_id": oid, "address": facts["new_address"]})
            elif cat == "privacy_request":
                human_action = Action("reply_only")
            elif cat == "order_status":
                human_cat = "product_question"
            else:
                wrong = False
        reply = HUMAN_REPLY[cat] + (" It will arrive by Friday." if cat == "order_status" and rnd.random() < 0.06 else "")
        reopened = rnd.random() < (0.45 if wrong else 0.07)
        csat = None if rnd.random() < 0.55 else (rnd.choice([1, 2, 3]) if reopened or wrong else rnd.choice([4, 5, 5, 5, 3]))
        kb = [a.id for a in KB if a.category == cat and a.created_at <= on[:10] and (not a.retired_at or a.retired_at > on[:10])][:1]
        records.append(Record(Ticket(f"ZD-{58000 + i}", on, channel, cid, subject, body), snap,
                              HumanResolution(human_cat, human_action, reply, kb, reopened, csat), facts, lang))

    # Duplicates: some customers write again a day or two later about the same thing.
    for k, src in enumerate(rnd.sample([r for r in records if r.ticket.channel == "email" and records.index(r) < len(records)], 20)):
        t = src.ticket
        later = (datetime.fromisoformat(t.created_at) + timedelta(hours=rnd.randint(6, 48))).isoformat(timespec="seconds")
        body = rnd.choice(["Following up on this, no answer yet!!\n\n", "Sending again:\n\n", "??\n\n"]) + t.body
        records.append(Record(Ticket(f"ZD-{59000 + k}", later, t.channel, t.customer_id, "Re: " + t.subject, body), src.snapshot,
                              src.human, src.facts, src.language, duplicate_of=t.id))
    records.sort(key=lambda r: r.ticket.created_at)
    return records, KB


def write(out_dir: Path, seed: int = 10) -> dict:
    records, kb = build(seed=seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "history.jsonl", "w") as f:
        for r in records:
            f.write(json.dumps(r.to_json(), ensure_ascii=False) + "\n")
    (out_dir / "kb.json").write_text(json.dumps([a.__dict__ for a in kb], indent=2, ensure_ascii=False))
    return {"tickets": len(records), "duplicates": sum(1 for r in records if r.duplicate_of), "kb_articles": len(kb)}


def load(data_dir: Path) -> tuple[list[Record], list[KBArticle]]:
    records = [Record.from_json(json.loads(line)) for line in (data_dir / "history.jsonl").read_text().splitlines()]
    kb = [KBArticle(**a) for a in json.loads((data_dir / "kb.json").read_text())]
    return records, kb
