from datetime import date, time

import pytest

from apps.legacy import clean


def test_text_removes_invisible_and_repeated_spaces():
    assert clean.text("  America​  ") == "America"
    assert clean.text(None) == ""


@pytest.mark.parametrize("raw, expected", [
    (" America ", ("US", "")), ("U K", ("GB", "")), ("UAE ( Dubai)", ("AE", "")), ("Ghanan", ("GH", "")),
    ("Ghana/ America", ("", "Ghana/ America")), ("", ("", "")),
])
def test_country(raw, expected):
    assert clean.country(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("+233244123456", ("+233244123456", False)),
    ("0244123456", ("+233244123456", False)),
    ("+0244123456", ("+233244123456", True)),      # Ghana local number saved behind a +
    ("+0012025550123", ("+12025550123", True)),     # +00 1… is +1…
    ("+07400123456", ("+447400123456", True)),      # a UK mobile without its country code
    ("+000123", (None, False)),
    ("", (None, False)),
])
def test_phone_repairs_the_common_mistakes(raw, expected):
    assert clean.phone(raw) == expected


def test_email_minor_and_markdown():
    assert clean.email(" Ama@Example.COM ") == "ama@example.com"
    assert clean.email("not an email") is None
    assert clean.minor("18.72") == 1872 and clean.minor("3000") == 300_000
    md = clean.markdown('<p class="ql-align-justify">One <strong>two</strong></p><ul><li>a</li></ul>')
    assert md == "One **two**\n\n- a"
    assert clean.plain("<p>Short <em>summary</em></p>") == "Short summary"


@pytest.mark.parametrize("url, video", [
    ("https://www.youtube.com/watch?v=abc123&t=5", "abc123"), ("https://youtu.be/xyz", "xyz"),
    ("https://youtube.com/shorts/s1", "s1"), ("https://vimeo.com/1", None), ("", None),
])
def test_youtube_id(url, video):
    assert clean.youtube_id(url) == video


def test_slugs_urls_and_accra_time():
    taken = {"intro"}
    assert clean.unique_slug("Intro", taken) == "intro-2" and "intro-2" in taken
    assert clean.public_url("https://files.example/", "/blog/a.jpg") == "https://files.example/blog/a.jpg"
    assert clean.public_url("https://files.example", "https://elsewhere/x.jpg") == "https://elsewhere/x.jpg"
    assert clean.accra(date(2026, 1, 2), time(18, 30)).isoformat() == "2026-01-02T18:30:00+00:00"
