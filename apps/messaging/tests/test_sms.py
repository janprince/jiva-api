import pytest
from django.core.checks import run_checks

from apps.messaging import sms
from apps.messaging.sms import SMSNotSent


def test_send_posts_one_message_to_arkesel(arkesel):
    sms.send_sms("+233244123456", "Your code is 123456.")
    (call,) = arkesel.calls
    assert call["url"] == "https://sms.arkesel.com/api/v2/sms/send"
    assert call["api_key"] == "test-key" and call["timeout"] == 10
    assert call["body"] == {"sender": "JCF", "message": "Your code is 123456.", "recipients": ["233244123456"]}


def test_send_many_returns_each_numbers_reference(arkesel):
    refs = sms.backend().send_many(["+233244123456", "+233201234567"], "Hello")
    assert refs == {"+233244123456": "ark-1", "+233201234567": "ark-2"}
    assert arkesel.calls[0]["timeout"] == 30


@pytest.mark.parametrize("mode, message", [("refused", "Insufficient balance"), ("unauthorized", "Invalid API key"),
                                           ("down", "Could not reach Arkesel")])
def test_arkesel_problems_become_sms_not_sent(arkesel, mode, message):
    arkesel.mode = mode
    with pytest.raises(SMSNotSent, match=message):
        sms.send_sms("+233244123456", "Hello")


def test_only_ghana_numbers_are_sent(arkesel):
    with pytest.raises(SMSNotSent, match="not a Ghana number"):
        sms.send_sms("+447400123456", "Hello")
    with pytest.raises(SMSNotSent):
        sms.backend().send_many(["+233244123456", "+12025550123"], "Hello")
    assert arkesel.calls == []


def test_no_key_means_not_sent(arkesel, settings):
    settings.ARKESEL_API_KEY = ""
    with pytest.raises(SMSNotSent, match="not set up"):
        sms.send_sms("+233244123456", "Hello")


def test_is_ghana():
    assert sms.is_ghana("+233244123456") and not sms.is_ghana("+447400123456") and not sms.is_ghana("+2330")


@pytest.mark.parametrize("text, expected", [
    ("a" * 160, ("GSM-7", 1)), ("a" * 161, ("GSM-7", 2)), ("a" * 306, ("GSM-7", 2)), ("a" * 307, ("GSM-7", 3)),
    ("€" * 80, ("GSM-7", 1)), ("€" * 81, ("GSM-7", 2)),  # the euro sign counts twice
    ("é" * 160, ("GSM-7", 1)),
    ("’" * 70, ("UCS-2", 1)), ("’" * 71, ("UCS-2", 2)),  # a curly quote makes it Unicode
])
def test_segments(text, expected):
    assert sms.segments(text) == expected


def test_deploy_check_warns_when_texts_are_only_logged(settings):
    settings.DEBUG = False
    settings.SMS_BACKEND = "apps.messaging.sms.ConsoleSMSBackend"
    ids = {m.id for m in run_checks(include_deployment_checks=True)}
    assert "messaging.W001" in ids


def test_tests_cannot_reach_arkesel(settings):
    settings.SMS_BACKEND = "apps.messaging.sms.ArkeselBackend"
    settings.ARKESEL_API_KEY = "real-looking-key"
    with pytest.raises(AssertionError, match="tried to reach Arkesel"):
        sms.send_sms("+233244123456", "Hello")
