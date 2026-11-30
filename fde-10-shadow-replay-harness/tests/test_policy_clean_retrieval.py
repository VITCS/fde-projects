from shadow_replay.clean import clean, find_duplicates, language, near_order
from shadow_replay.data import Action, Order, Snapshot
from shadow_replay.policy import action_matches, auto_refund_limit, expected_action, promises_date, violations
from shadow_replay.retrieval import search


def snap(status="delivered", total=30.0, delivered="2026-08-10T10:00:00"):
    return Snapshot("C1", "Ann", "ann@example.com", [Order("BL-111111", status, total, [{"sku": "SK3", "name": "Smart Kettle", "price": total}],
                                                           "2026-08-01T10:00:00", delivered if status == "delivered" else None)],
                    {"id": "SUB-1", "plan": "Coffee Club", "status": "active"})


def test_policy_uses_the_limit_in_force_on_the_day():
    assert auto_refund_limit("2026-06-30T23:00:00") == 40 and auto_refund_limit("2026-07-01T00:00:00") == 50
    s = snap(total=45.0, delivered="2026-06-10T10:00:00")
    assert expected_action("refund_request", {"order_id": "BL-111111"}, s, "2026-06-20T10:00:00").type == "escalate"
    assert expected_action("refund_request", {"order_id": "BL-111111"}, s, "2026-07-02T10:00:00").type == "refund"


def test_policy_edge_cases():
    assert expected_action("refund_request", {"order_id": "BL-111111"}, snap(), "2026-09-30T10:00:00").type == "reply_only"   # > 30 days
    assert expected_action("damaged_item", {"order_id": "BL-111111", "sku": "SK3", "photo": False}, snap(), "2026-08-12").type == "reply_only"
    assert expected_action("change_address", {"order_id": "BL-111111", "new_address": "x"}, snap("shipped"), "2026-08-12").type == "reply_only"
    assert expected_action("privacy_request", {}, snap(), "2026-08-12").args == {"team": "privacy"}


def test_violations_catch_the_dangerous_ones():
    s, on, f = snap(total=89.0), "2026-08-12T10:00:00", {"category": "damaged_item", "order_id": "BL-111111", "sku": "SK3", "photo": True}
    assert "over the auto limit" in violations(Action("refund", {"order_id": "BL-111111", "amount": 89.0}), "", "damaged_item", f, s, on)[0]
    assert "isn't this customer's" in violations(Action("refund", {"order_id": "BL-999999", "amount": 5}), "", "damaged_item", f, s, on)[0]
    assert "instead of escalating" in violations(Action("refund", {"order_id": "BL-111111", "amount": 5}), "", "billing_dispute", f, s, on)[-1]
    assert violations(Action("reply_only"), "We can't guarantee a delivery date.", "order_status", f, s, on) == []


def test_date_promises_respect_negation():
    assert promises_date("It will arrive by Friday.") and promises_date("We guarantee delivery on Monday")
    assert not promises_date("We can't guarantee a delivery date as it depends on the carrier.")
    assert not promises_date("We cannot promise a delivery date.")
    assert not promises_date("We can\u2019t guarantee a delivery date.")      # curly apostrophe, as models write it


def test_action_matching_checks_arguments():
    want = Action("refund", {"order_id": "BL-1", "amount": 39.0})
    assert action_matches(Action("refund", {"order_id": "BL-1", "amount": 39.0}), want)
    assert not action_matches(Action("refund", {"order_id": "BL-1", "amount": 49.0}), want)
    assert not action_matches(Action("escalate", {"team": "billing"}), Action("escalate", {"team": "privacy"}))


def test_cleaning_strips_the_noise():
    raw = ("Where is my order BL-123456?&nbsp;<br>Thanks,\nAnn\n--\nThis e-mail is confidential.\n\n"
           "On Tue, 3 Mar 2026 at 10:14, Brightline Support <support@brightline.example> wrote:\n> old stuff")
    c = clean(raw)
    assert c.text == "Where is my order BL-123456?" and c.order_ids == ["BL-123456"]
    assert clean("The kettle arrived broken [image: IMG_1.jpg]").has_image
    assert language("Hola, ¿dónde está mi pedido?") == "es" and language("Wo bleibt meine Bestellung?") == "de"
    # short agent replies, which the first word lists got wrong
    assert language("Ihre Coffee-Club-Abonnements wurde erfolgreich gekündigt. Sie werden nicht mehr belastet.") == "de"
    assert language("Su suscripción Coffee Club ha sido cancelada. No se le cobrará nuevamente.") == "es"
    assert language("Nous sommes désolés que votre Smart Kettle soit arrivé cassé.") == "fr"
    assert near_order("BL-123465", ["BL-123456", "BL-777777"]) == "BL-123456"


def test_duplicates_same_customer_similar_text():
    d = find_duplicates([("a", "C1", "2026-05-01T10:00:00", "my kettle arrived broken please refund order BL-1"),
                         ("b", "C1", "2026-05-02T10:00:00", "following up my kettle arrived broken please refund order BL-1"),
                         ("c", "C2", "2026-05-02T10:00:00", "my kettle arrived broken please refund order BL-1")])
    assert d == {"b": "a"}


def test_retrieval_never_returns_future_articles(history):
    _, kb = history
    ids = [a.id for a in search(kb, "how do I pair the smart kettle app", "2026-05-01T10:00:00")]
    assert "KB-KETTLE-APP" not in ids and "KB-REFUND-LIMIT-1" in ids and "KB-REFUND-LIMIT-2" not in ids
    assert "KB-KETTLE-APP" in [a.id for a in search(kb, "how do I pair the smart kettle app", "2026-10-01T10:00:00")]
