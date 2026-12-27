"""Payment rules: what an order costs, what confirming a payment gives, and
that the same payment is never counted twice."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.db import IntegrityError
from django.utils import timezone

from apps.content.models import Campaign
from apps.identity.models import Account
from apps.memberships import services as memberships
from apps.memberships.models import Membership, MembershipEvent, Program
from apps.payments import services
from apps.payments.models import Order, Price, Refund, Transaction, WebhookEvent
from apps.payments.providers import BadSignature, ProviderPayment
from apps.payments.services import CheckoutRefused, PaymentMismatch, PaymentUnavailable
from apps.people.models import ContactPoint, Person

from .fakes import paystack, stripe  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
RETURN = "https://drbaffourjan.com/inner-space/welcome"


@pytest.fixture
def person():
    return Person.objects.create(given_name="Ama", family_name="Mensah")


def inner_space(person):
    return Membership.objects.filter(person=person, program__code=Program.INNER_SPACE).first()


def membership_order(person, currency="GHS"):
    return services.create_order(purpose="MEMBERSHIP", currency=currency, person=person, program_code="INNER_SPACE")


# --- Orders -----------------------------------------------------------------------------


def test_membership_price_comes_from_the_price_list(paystack, person):
    order = membership_order(person)
    assert (order.amount_minor, order.currency, order.provider, order.recipient) == (300_000, "GHS", "PAYSTACK", "DR_JAN")
    assert order.reference.startswith("JIVA-") and order.status == "PENDING"


def test_dollars_go_to_stripe_and_only_when_it_is_set_up(paystack, person, settings):
    with pytest.raises(PaymentUnavailable):
        membership_order(person, "USD")
    settings.STRIPE_SECRET_KEY, settings.STRIPE_WEBHOOK_SECRET = "sk", "whsec"
    assert membership_order(person, "USD").provider == "STRIPE"


def test_membership_needs_a_person_and_a_price(paystack, person):
    with pytest.raises(CheckoutRefused, match="Sign in"):
        services.create_order(purpose="MEMBERSHIP", currency="GHS", program_code="INNER_SPACE")
    Price.objects.update(is_active=False)
    with pytest.raises(CheckoutRefused, match="No INNER_SPACE price"):
        membership_order(person)


def test_lifetime_members_are_not_charged_again(paystack, person):
    memberships.grant(person, "INNER_SPACE", source="OFFICE")
    with pytest.raises(CheckoutRefused, match="lifetime"):
        membership_order(person)


def test_gift_amounts_have_limits(paystack):
    # Each website keeps its own limits: GHS 1 to 50,000 for the Foundation,
    # GHS 10 to 100,000 for offerings to Dr. Jan.
    for purpose, amounts in {"DONATION": (None, 99, 50_000_01), "OFFERING": (None, 9_99, 100_000_01)}.items():
        for amount in amounts:
            with pytest.raises(CheckoutRefused, match="Give between"):
                services.create_order(purpose=purpose, currency="GHS", amount_minor=amount)
    for purpose, amount in (("DONATION", 1_00), ("DONATION", 50_000_00), ("OFFERING", 100_000_00)):
        assert services.create_order(purpose=purpose, currency="GHS", amount_minor=amount).amount_minor == amount
    order = services.create_order(purpose="OFFERING", currency="GHS", amount_minor=5_000,
                                  donor=services.Donor(name="Kofi", email="kofi@example.com"))
    assert (order.recipient, order.email, order.donation_detail.donor_name) == ("DR_JAN", "kofi@example.com", "Kofi")


def test_donations_go_to_active_campaigns_only(paystack):
    Campaign.objects.create(slug="water", title="Water", status="DRAFT")
    with pytest.raises(CheckoutRefused, match="not taking donations"):
        services.create_order(purpose="DONATION", currency="GHS", amount_minor=5_000, campaign_slug="water")
    Campaign.objects.filter(slug="water").update(status="ACTIVE")
    order = services.create_order(purpose="DONATION", currency="GHS", amount_minor=5_000, campaign_slug="water")
    assert (order.campaign.slug, order.recipient) == ("water", "FOUNDATION")


def test_the_receipt_email_defaults_to_the_persons_email(paystack, person):
    ContactPoint.objects.create(person=person, kind="EMAIL", value="ama@example.com")
    assert membership_order(person).email == "ama@example.com"


def test_checkout_sends_our_reference_amount_and_split_to_paystack(paystack, person):
    order = membership_order(person)
    checkout = services.start_checkout(order, RETURN)
    method, url, body = paystack.calls[-1]
    assert body["reference"] == order.reference and body["amount"] == 300_000 and body["split_code"] == "SPL_drjan"
    assert body["email"] == f"{order.reference.lower()}@payments.invalid"  # a phone-only person
    assert body["callback_url"] == RETURN
    assert checkout.url.startswith("https://checkout.paystack.com/") and checkout.extra["public_key"] == "pk_test_fake"


def test_checkout_refuses_other_return_urls(paystack, person):
    order = membership_order(person)
    for url in ("https://evil.example/x", "https://drbaffourjan.com.evil.example/", "javascript:alert(1)", "/relative"):
        with pytest.raises(CheckoutRefused):
            services.start_checkout(order, url)
    services.start_checkout(order, "jiva://payments/done")


def test_a_provider_that_is_down_takes_no_money(paystack, person):
    paystack.down = True
    with pytest.raises(PaymentUnavailable, match="No money was taken"):
        services.start_checkout(membership_order(person), RETURN)


# --- Confirming -------------------------------------------------------------------------


def test_paying_gives_lifetime_inner_space_at_the_price_level(paystack, person):
    order = membership_order(person)
    paystack.paid(order)
    order = services.refresh_order(order)

    assert order.status == "PAID" and order.paid_at is not None
    txn = order.transactions.get()
    assert (txn.provider, txn.amount_minor, txn.fee_minor, txn.channel) == ("PAYSTACK", 300_000, 150, "mobile_money")
    m = inner_space(person)
    assert (m.status, m.level, m.expires_at, m.source) == ("ACTIVE", "ADVANCED", None, "PAYSTACK")
    event = MembershipEvent.objects.get(membership=m)
    assert event.transaction == txn and order.reference in event.note


def test_confirming_twice_changes_nothing(paystack, person):
    order = membership_order(person)
    data = paystack.paid(order)
    services.refresh_order(order)
    services.refresh_order(Order.objects.get(pk=order.pk))  # not pending: no provider call
    services.confirm(services.providers.paystack._payment(data))
    assert Transaction.objects.count() == 1 and MembershipEvent.objects.count() == 1


def test_the_database_refuses_a_second_transaction_for_the_same_payment(paystack, person):
    order = membership_order(person)
    services.confirm(ProviderPayment("PAYSTACK", order.reference, "succeeded", "77", 300_000, "GHS"))
    with pytest.raises(IntegrityError):
        Transaction.objects.create(order=order, provider="PAYSTACK", provider_ref="77", amount_minor=1,
                                   currency="GHS", verified_at=timezone.now())


@pytest.mark.parametrize("amount, currency", [(1_000, "GHS"), (300_000, "USD")])
def test_a_payment_that_does_not_match_its_order_gives_nothing(paystack, person, amount, currency):
    order = membership_order(person)
    with pytest.raises(PaymentMismatch):
        services.confirm(ProviderPayment("PAYSTACK", order.reference, "succeeded", "1", amount, currency))
    assert inner_space(person) is None and not Transaction.objects.exists()
    assert Order.objects.get(pk=order.pk).status == "PENDING"


def test_an_unfinished_payment_leaves_the_order_waiting(paystack, person):
    order = membership_order(person)
    assert services.refresh_order(order).status == "PENDING"  # never started
    paystack.paid(order, status="abandoned")
    assert services.refresh_order(order).status == "PENDING"
    paystack.paid(order, status="failed")
    assert services.refresh_order(order).status == "FAILED"


def test_paying_never_lowers_a_level_and_renews_from_the_current_expiry(paystack, person):
    Price.objects.filter(currency="GHS").update(level="BEGINNER", duration_days=365)
    ends = timezone.now() + timedelta(days=30)
    memberships.grant(person, "INNER_SPACE", source="OFFICE", level="INTERMEDIATE", expires_at=ends)
    order = membership_order(person)
    paystack.paid(order)
    services.refresh_order(order)
    m = inner_space(person)
    assert m.level == "INTERMEDIATE"
    assert abs((m.expires_at - (ends + timedelta(days=365))).total_seconds()) < 5


def test_gifts_give_no_membership(paystack):
    order = services.create_order(purpose="DONATION", currency="GHS", amount_minor=20_000)
    paystack.paid(order)
    assert services.refresh_order(order).status == "PAID"
    assert not Membership.objects.exists()


def test_stripe_checkout_and_confirmation(stripe, person):
    order = membership_order(person, "USD")
    checkout = services.start_checkout(order, RETURN)
    order.refresh_from_db()
    assert order.provider_checkout_id == checkout.checkout_id and checkout.url.startswith("https://checkout.stripe.com/")
    _, _, form, headers = stripe.calls[-1]
    assert form["client_reference_id"] == order.reference and form["line_items[0][price_data][unit_amount]"] == 25_000
    assert form["success_url"] == f"{RETURN}?reference={order.reference}"
    assert headers["Idempotency-Key"] == f"checkout-{order.reference}"

    assert services.refresh_order(order).status == "PENDING"
    stripe.paid(order)
    order = services.refresh_order(order)
    assert order.status == "PAID" and order.transactions.get().provider_ref == checkout.checkout_id
    assert inner_space(person).source == "STRIPE"


# --- Webhooks ---------------------------------------------------------------------------


class Headers(dict):
    def get(self, key, default=""):
        return super().get(key, default)


def test_webhooks_need_the_providers_signature(paystack):
    with pytest.raises(BadSignature):
        services.handle_webhook("PAYSTACK", b'{"event":"charge.success","data":{}}', Headers({"X-Paystack-Signature": "x"}))
    assert not WebhookEvent.objects.exists()


def test_webhooks_for_other_systems_are_kept_and_ignored(paystack, client):
    r = paystack.webhook(client, {"id": 1, "reference": "IS-OLD-SITE", "status": "success", "amount": 1, "currency": "GHS"})
    assert r.status_code == 200
    event = WebhookEvent.objects.get()
    assert event.outcome == "Ignored: not one of our orders" and event.processed_at


def test_a_mismatched_webhook_is_kept_with_its_error_for_staff(paystack, client, person):
    order = membership_order(person)
    data = paystack.paid(order, amount=100)
    assert paystack.webhook(client, data).status_code == 200
    assert "expected GHS 3,000.00" in WebhookEvent.objects.get().error
    assert Order.objects.get(pk=order.pk).status == "PENDING"


# --- Office and refunds -----------------------------------------------------------------


@pytest.fixture
def staff_account(person):
    return Account.objects.create(person=Person.objects.create(given_name="Esi"))


def test_office_payments_give_the_membership_too(staff_account, person):
    price = Price.objects.get(currency="GHS")
    order = services.record_office_payment(
        staff=staff_account, purpose="MEMBERSHIP", provider="CASH", amount_minor=250_000, currency="GHS",
        person=person, price=price, receipt_number="R-0042",
    )
    assert order.status == "PAID" and order.created_by == staff_account
    txn = order.transactions.get()
    assert (txn.provider_ref, txn.recorded_by) == ("R-0042", staff_account)
    assert (inner_space(person).source, inner_space(person).level) == ("OFFICE", "ADVANCED")
    with pytest.raises(CheckoutRefused):
        services.record_office_payment(staff=staff_account, purpose="MEMBERSHIP", provider="PAYSTACK",
                                       amount_minor=1, currency="GHS", person=person, price=price)


def test_refunds_add_up_to_at_most_the_payment(staff_account):
    order = services.record_office_payment(staff=staff_account, purpose="DONATION", provider="MOMO",
                                           amount_minor=10_000, currency="GHS")
    txn = order.transactions.get()
    services.record_refund(txn, amount_minor=4_000, reason="Typo", staff=staff_account)
    assert Transaction.objects.get(pk=txn.pk).status == "PARTLY_REFUNDED"
    with pytest.raises(CheckoutRefused, match="At most GHS 60.00"):
        services.record_refund(txn, amount_minor=7_000, reason="Too much", staff=staff_account)
    services.record_refund(txn, amount_minor=6_000, reason="Rest", staff=staff_account)
    assert Transaction.objects.get(pk=txn.pk).status == "REFUNDED"
    assert Order.objects.get(pk=order.pk).status == "REFUNDED" and Refund.objects.count() == 2


def test_campaign_totals_count_its_currency_less_refunds(staff_account):
    water = Campaign.objects.create(slug="water", title="Water", status="ACTIVE", currency="GHS")
    give = lambda amount, currency="GHS": services.record_office_payment(  # noqa: E731
        staff=staff_account, purpose="DONATION", provider="CASH", amount_minor=amount, currency=currency, campaign=water)
    give(10_000)
    second = give(5_000)
    give(2_000, "USD")  # another currency is not added to a cedi total
    services.record_refund(second.transactions.get(), amount_minor=1_000, reason="x", staff=staff_account)
    assert services.campaign_totals([water])[water.id][:2] == (14_000, 2)


def test_each_donor_is_counted_once(staff_account):
    water = Campaign.objects.create(slug="wells", title="Wells", status="ACTIVE", currency="GHS")
    ama, kofi = Person.objects.create(given_name="Ama"), Person.objects.create(given_name="Kofi")
    give = lambda person=None: services.record_office_payment(  # noqa: E731
        staff=staff_account, purpose="DONATION", provider="CASH", amount_minor=1_000, currency="GHS",
        campaign=water, person=person)
    give(ama), give(ama), give(kofi), give(), give()  # two gifts with no donor on record count separately
    assert services.campaign_totals([water])[water.id] == (5_000, 5, 4)


# --- Payments whose donor never came back -------------------------------------------------


def donation(minutes_ago: int, amount_minor: int = 5_000) -> Order:
    order = services.create_order(purpose="DONATION", currency="GHS", amount_minor=amount_minor, email="a@example.com")
    Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(minutes=minutes_ago))
    return order


def status(order) -> str:
    order.refresh_from_db()
    return order.status


def test_waiting_payments_are_checked_and_one_problem_never_stops_the_rest(paystack):
    wrong, paid, failed, open_ = donation(50), donation(40), donation(30), donation(20)
    paystack.paid(wrong, amount=1)
    paystack.paid(paid)
    paystack.paid(failed, status="failed")
    counts = services.check_waiting()
    assert counts == {"asked": 4, "paid": 1, "ended": 1, "not answered": 0, "need staff": 1}
    assert [status(o) for o in (wrong, paid, failed, open_)] == ["PENDING", "PAID", "FAILED", "PENDING"]
    assert services.check_waiting()["paid"] == 0 and Transaction.objects.count() == 1  # never twice


def test_new_and_old_payments_are_left_alone(paystack):
    new, old = donation(1), donation(4 * 24 * 60)
    paystack.paid(new)
    paystack.paid(old)
    assert services.check_waiting()["asked"] == 0
    assert (status(new), status(old)) == ("PENDING", "PENDING")


def test_a_provider_that_is_down_leaves_payments_waiting(paystack):
    order = donation(10)
    paystack.down = True
    assert services.check_waiting()["not answered"] == 1
    assert status(order) == "PENDING"


def test_the_command_prints_counts_only(paystack, capsys):
    paystack.paid(donation(10))
    call_command("check_payments")
    out = capsys.readouterr().out
    assert "1 paid" in out and "a@example.com" not in out
