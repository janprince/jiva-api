import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from apps.people.models import ContactPoint, Person

pytestmark = pytest.mark.django_db
EMAIL, PHONE = ContactPoint.Kind.EMAIL, ContactPoint.Kind.PHONE


def test_phone_numbers_are_stored_in_international_form():
    p = Person.objects.create(given_name="Ama")
    point = ContactPoint.objects.create(person=p, kind=PHONE, value="024 412 3456")
    assert point.value == "+233244123456"


def test_emails_are_stored_lower_case():
    p = Person.objects.create()
    point = ContactPoint.objects.create(person=p, kind=EMAIL, value="  Ama@Example.COM ")
    assert point.value == "ama@example.com"


def test_invalid_phone_is_rejected():
    with pytest.raises(ValidationError):
        ContactPoint.objects.create(person=Person.objects.create(), kind=PHONE, value="12")


def test_two_people_may_share_a_phone_that_nobody_signs_in_with():
    for _ in range(2):
        ContactPoint.objects.create(person=Person.objects.create(), kind=PHONE, value="0244123456")


def test_a_sign_in_phone_belongs_to_one_person_only():
    ContactPoint.objects.create(person=Person.objects.create(), kind=PHONE, value="0244123456", can_sign_in=True)
    with pytest.raises(IntegrityError):
        ContactPoint.objects.create(person=Person.objects.create(), kind=PHONE, value="+233244123456", can_sign_in=True)


def test_one_primary_phone_per_person():
    p = Person.objects.create()
    ContactPoint.objects.create(person=p, kind=PHONE, value="0244123456", is_primary=True)
    with pytest.raises(IntegrityError):
        ContactPoint.objects.create(person=p, kind=PHONE, value="0244123457", is_primary=True)


def test_name_falls_back_to_given_and_family_name():
    assert Person(given_name="Ama", family_name="Mensah").name == "Ama Mensah"
    assert Person(given_name="Ama", display_name="Sister Ama").name == "Sister Ama"
