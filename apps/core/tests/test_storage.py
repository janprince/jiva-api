import datetime as dt

import pytest

from apps.core import storage


def test_presign_matches_the_aws_example():
    # AWS's published example for a presigned GET (Signature Version 4, query form).
    url = storage.presign(
        "GET", host="examplebucket.s3.amazonaws.com", path="/test.txt", access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", region="us-east-1", expires=86400,
        now=dt.datetime(2013, 5, 24, tzinfo=dt.UTC))
    assert url.endswith("X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404")


def test_links_are_refused_until_storage_is_set_up(settings):
    settings.R2_ENDPOINT = ""
    with pytest.raises(storage.StorageError):
        storage.download_url("person-files/x.pdf")


def test_keys_are_unguessable_and_keep_the_extension():
    a, b = storage.new_key("person-files/abc", "Scan 1.PDF"), storage.new_key("person-files/abc", "Scan 1.PDF")
    assert a != b and a.startswith("person-files/abc/") and a.endswith(".pdf")
    assert "." not in storage.new_key("x", "no-extension").split("/")[-1]
