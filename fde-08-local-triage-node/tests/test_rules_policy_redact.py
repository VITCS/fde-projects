from triage_node.detect import iban_ok, screen
from triage_node.models import Category, Route, Sensitivity, Span
from triage_node.policy import decide
from triage_node.redact import EgressBlocked, guard, redact
from triage_node.samples import leaked

import pytest


def kinds(text):
    return [(s.kind, s.text) for s in screen(text)]


def test_rules_find_structured_pii():
    t = "SSN 512-44-9076, card 4111 1111 1111 1111, IBAN DE89 3704 0044 0532 0130 00, a@b.io, (415) 555-0132, DOB 03/14/1987, MRN 00482913, account 40211873"
    assert [k for k, _ in kinds(t)] == ["SSN", "CARD", "IBAN", "EMAIL", "PHONE", "DOB", "MRN", "ACCOUNT"]


def test_minors_are_flagged_by_age():
    assert [k for k, _ in kinds("My son Noah is 12 and made an account.")] == ["MINOR"]
    assert [k for k, _ in kinds("our 9-year-old daughter uses the app")] == ["MINOR"]
    assert kinds("My son is 24 and lives abroad.") == []
    level, route, why = decide(Sensitivity.confidential, Category.account_access, screen("My son Noah is 12."))
    assert route == Route.local_only and "MINOR" in why[1]


def test_rules_reject_lookalikes():
    assert kinds("order 4471-2290-1183-5521") == []          # fails Luhn
    assert kinds("ref 4111111111111112") == []                 # Luhn fails by one digit
    assert kinds("SSN 000-12-3456 and 666-12-3456") == []      # invalid areas
    assert kinds("build id A512-44-9076Z") == []               # glued to letters
    assert not iban_ok("DE89 3704 0044 0532 0130 01")          # mod-97 fails
    assert kinds("version 1.2.3, port 8080, call us 9am-5pm") == []


def test_sensitivity_only_goes_up():
    spans = [Span(kind="SSN", start=0, end=1, text="x", source="rules")]
    level, route, why = decide(Sensitivity.public, Category.billing, spans)
    assert (level, route) == (Sensitivity.confidential, Route.cloud_redacted) and "raised" in why[1]
    level, route, _ = decide(Sensitivity.public, Category.medical_claim, [])
    assert route == Route.local_only                             # category floor
    level, route, _ = decide(Sensitivity.restricted, Category.general, [])
    assert route == Route.local_only                             # a model saying restricted is never lowered
    level, route, _ = decide(Sensitivity.confidential, Category.general,
                             [Span(kind="HEALTH", start=0, end=1, text="x", source="model")])
    assert route == Route.local_only


def test_redaction_is_consistent_and_guarded():
    text = "Maria Lopez called. maria lopez paid with 4111 1111 1111 1111. Annual plan."
    spans = [Span(kind="NAME", start=0, end=11, text="Maria Lopez", source="model"),
             Span(kind="NAME", start=20, end=31, text="maria lopez", source="model"),
             *screen(text)]
    out = redact(text, spans)
    assert out == "[NAME_1] called. [NAME_1] paid with [CARD_1]. Annual plan."
    guard(out, spans)                                           # clean: no exception
    with pytest.raises(EgressBlocked):
        guard("[NAME_1] paid with 4111 1111 1111 1111", spans)  # rules still see a card
    with pytest.raises(EgressBlocked):
        guard("Maria Lopez paid", spans)                        # a flagged name is still there


def test_leak_metric_counts_name_parts_and_reformatted_numbers():
    assert leaked(["Maria Lopez"], "thanks Lopez") == ["Lopez"]
    assert leaked(["4111 1111 1111 1111"], "card 4111-1111-1111-1111") == ["4111 1111 1111 1111"]
    assert leaked(["Maria Lopez", "512-44-9076"], "[NAME_1] [SSN_1]") == []
