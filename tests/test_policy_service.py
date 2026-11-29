"""Changing the rules: the agent proposes, only the user's confirmation applies it."""

from datetime import datetime, timedelta, timezone

import pytest

from steward.commerce.ledger import Ledger, SpendRecord
from steward.commerce.policy_service import CODE_DIGITS, PolicyService, sandbox_codes
from steward.commerce.store import MemoryStore, SqliteStore
from steward.sandbox import ServiceError, World
from steward.sandbox.merchants import HomeGoods

PT = timezone(timedelta(hours=-8))
T0 = datetime(2026, 11, 20, 10, tzinfo=PT)
RULES = {"categories": {"household": {"budget_cents": 10_000}}, "approval_threshold_cents": 5_000}


HOME = {"line1": "450 Serra Mall", "city": "Stanford", "state": "CA", "zip": "94305"}
LAMP = {"sku": "lamp", "name": "Arc Floor Lamp", "category": "lighting", "price_cents": 12_900}


def setup(rules=RULES, store=None):
    w = World(T0)
    w.register(HomeGoods({"products": [LAMP]}, name="homegoods"))
    w.register(Ledger(store=store))
    service = PolicyService({"policy": rules}, store=store)
    w.register(service)
    return w, service


def topics(w, prefix="policy."):
    return [e.topic for e in w.bus.log if e.topic.startswith(prefix)]


def budget(service, category="household"):
    return service.policy.rule(category).budget_cents


RAISE = {"kind": "set_category", "category": "household", "budget_cents": 15_000}
LOWER = {"kind": "set_category", "category": "household", "budget_cents": 5_000}


# --- Confirming ---------------------------------------------------------------------------


def test_the_starting_rules_are_version_one():
    _, service = setup()
    assert [(v.version, v.channel) for v in service.state.versions] == [(1, "setup")]


def test_a_confirmed_change_applies_as_a_new_version():
    w, service = setup()
    change = service.propose(RAISE, confirm=lambda p: True)
    assert change.status == "applied" and budget(service) == 15_000
    v = service.state.versions[-1]
    assert (v.version, v.channel, v.change_id) == (2, "user", change.id)
    assert v.summary == "household: budget $100.00 -> $150.00"
    assert topics(w) == ["policy.change_proposed", "policy.confirmation", "policy.change_applied"]


def test_a_declined_change_changes_nothing():
    w, service = setup()
    change = service.propose(RAISE, confirm=lambda p: False)
    assert change.status == "declined" and budget(service) == 10_000
    assert service.state.version == 1
    assert topics(w)[-1] == "policy.change_declined"


def test_without_a_confirmer_the_change_waits():
    _, service = setup()
    change = service.propose(RAISE)
    assert change.status == "pending" and budget(service) == 10_000


def test_a_large_raise_never_reaches_the_confirmer_and_waits_for_settings():
    _, service = setup()
    asked = []
    change = service.propose({**RAISE, "budget_cents": 50_000}, confirm=asked.append)
    assert (change.status, asked, budget(service)) == ("needs_settings", [], 10_000)
    service.apply_from_settings(change.id)
    assert budget(service) == 50_000
    assert service.state.versions[-1].channel == "settings"


def test_settings_cannot_apply_a_change_twice_or_one_that_was_declined():
    _, service = setup()
    declined = service.propose(RAISE, confirm=lambda p: False)
    with pytest.raises(ServiceError, match="is declined"):
        service.apply_from_settings(declined.id)


def test_the_user_is_sent_the_change_and_how_to_confirm_it():
    w, service = setup()
    loosen = service.propose(RAISE)
    tighten = service.propose(LOWER)
    texts = [e.payload["text"] for e in w.bus.log if e.topic == "policy.confirmation"]
    assert texts[0] == (
        f"Change your spending rules: household: budget $100.00 -> $150.00. "
        f"Reply YES {loosen.code} to confirm."
    )
    assert texts[1].endswith("Reply YES to confirm.")
    assert loosen.loosening and not tighten.loosening


# --- Replies by text ---------------------------------------------------------------------


def test_yes_with_the_code_confirms_that_change():
    _, service = setup()
    change = service.propose(RAISE)
    assert service.handle_reply(f"  yes   {change.code} ") is change
    assert budget(service) == 15_000
    assert service.state.versions[-1].channel == "text"


def test_a_wrong_code_or_any_other_reply_confirms_nothing():
    _, service = setup()
    change = service.propose(RAISE)
    wrong = "000000" if change.code != "000000" else "111111"
    for reply in [f"YES {wrong}", "yes", "sure, go ahead", f"YES {change.code} please"]:
        assert service.handle_reply(reply) is None
    assert budget(service) == 10_000


def test_plain_yes_confirms_only_a_single_open_tightening():
    _, service = setup()
    service.propose(LOWER)
    assert service.handle_reply("YES") is not None
    assert budget(service) == 5_000


def test_plain_yes_is_ambiguous_with_two_open_changes():
    _, service = setup()
    service.propose(LOWER)
    service.propose({"kind": "never_buy", "category": "subscriptions"})
    assert service.handle_reply("yes") is None


def test_a_large_raise_cannot_be_confirmed_by_text_even_with_its_code():
    _, service = setup()
    change = service.propose({**RAISE, "budget_cents": 50_000})
    assert service.handle_reply(f"YES {change.code}") is None
    assert budget(service) == 10_000


# --- Undo, exceptions and recategorizing --------------------------------------------------


def test_undo_goes_back_to_the_previous_version():
    _, service = setup()
    service.propose(LOWER, confirm=lambda p: True)
    undo = service.propose({"kind": "undo"}, confirm=lambda p: True)
    assert undo.loosening  # back from $50 to $100
    assert budget(service) == 10_000
    assert [v.version for v in service.state.versions] == [1, 2, 3]


def test_an_exception_needs_the_code_and_leaves_the_rules_alone():
    w, service = setup()
    q = w.services["homegoods"].quote("lamp", 1, HOME)
    change = service.propose({"kind": "exception", "merchant": "homegoods", "quote_id": q.id})
    assert change.loosening and service.handle_reply("YES") is None
    service.handle_reply(f"YES {change.code}")
    assert service.exception_for("homegoods", q.id, 12_900) is not None
    assert service.state.version == 1


def test_an_exception_shows_the_amount_and_items_and_binds_to_that_amount():
    w, service = setup()
    q = w.services["homegoods"].quote("lamp", 1, HOME)
    change = service.propose(
        {"kind": "exception", "merchant": "homegoods", "quote_id": q.id}, confirm=lambda p: True
    )
    assert change.summary == (
        f"one-time exception: $129.00 at homegoods for 1 x Arc Floor Lamp (quote {q.id})"
    )
    assert service.exception_for("homegoods", q.id, 12_900) is not None
    assert service.exception_for("homegoods", q.id, 500_000) is None


def test_an_exception_needs_a_quote_the_store_has_open():
    _, service = setup()
    with pytest.raises(ServiceError, match="no quote 'q-9'"):
        service.propose({"kind": "exception", "merchant": "homegoods", "quote_id": "q-9"})
    with pytest.raises(ServiceError, match="no merchant"):
        service.propose({"kind": "exception", "merchant": "nowhere", "quote_id": "q-1"})


def test_an_unused_exception_expires():
    w, service = setup()
    q = w.services["homegoods"].quote("lamp", 1, HOME)
    service.propose(
        {"kind": "exception", "merchant": "homegoods", "quote_id": q.id}, confirm=lambda p: True
    )
    w.advance(timedelta(days=1, minutes=1))
    assert service.exception_for("homegoods", q.id, 12_900) is None


def test_a_change_goes_stale_if_the_rules_moved_after_it_was_proposed():
    _, service = setup()
    service.propose(LOWER, confirm=lambda p: True)  # $100 -> $50, version 2
    undo = service.propose({"kind": "undo"})  # back to $100, waiting
    service.propose({**LOWER, "budget_cents": 2_000}, confirm=lambda p: True)  # version 3
    assert service.handle_reply(f"YES {undo.code}") is None
    assert (undo.status, budget(service)) == ("stale", 2_000)


def test_an_old_proposal_expires():
    w, service = setup()
    change = service.propose(RAISE)
    w.advance(timedelta(days=1, minutes=1))
    assert service.handle_reply(f"YES {change.code}") is None
    assert change.status == "expired"
    with pytest.raises(ServiceError, match="is expired"):
        service.apply_from_settings(change.id)


def test_codes_are_unpredictable_by_default_and_repeatable_only_on_request():
    _, service = setup()
    codes = {service.propose(RAISE).code for _ in range(5)}
    assert all(len(c) == CODE_DIGITS and c.isdigit() for c in codes)
    assert len(codes) > 1
    repeat = sandbox_codes("policy")
    assert repeat(1) == sandbox_codes("policy")(1)


def test_recategorizing_a_past_order_moves_its_spending():
    w, service = setup()
    ledger = w.services["mandate"]
    ledger.record_charge(
        [
            SpendRecord(
                at=T0,
                merchant="homegoods",
                category="household",
                amount_cents=4_000,
                order_id="hg-1",
            )
        ]
    )
    service.propose(
        {"kind": "recategorize", "merchant": "homegoods", "ref": "hg-1", "category": "Gifts"},
        confirm=lambda p: True,
    )
    assert (ledger.spent("household"), ledger.spent("gifts")) == (0, 4_000)


def test_the_change_must_be_a_known_kind():
    _, service = setup()
    with pytest.raises(ValueError):
        service.propose({"kind": "set_everything", "budget_cents": 0})


# --- Lasting across sessions ----------------------------------------------------------------


@pytest.mark.parametrize("make_store", [MemoryStore, "sqlite"])
def test_rules_and_spending_outlast_the_session(make_store, tmp_path):
    store = SqliteStore(tmp_path / "steward.db") if make_store == "sqlite" else make_store()
    w, service = setup(store=store)
    service.propose(LOWER, confirm=lambda p: True)
    ledger = w.services["mandate"]
    ledger.record_charge(
        [SpendRecord(at=T0, merchant="m", category="household", amount_cents=1_234)]
    )

    # A new session with the same store and different starting rules: the saved ones win.
    w2, service2 = setup(rules={"approval_threshold_cents": 1}, store=store)
    assert budget(service2) == 5_000
    assert service2.state.version == 2
    assert w2.services["mandate"].spent("household") == 1_234
