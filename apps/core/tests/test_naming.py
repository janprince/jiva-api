"""
Naming rules for our tables (design doc, section 5 "Naming rules").

Fails when one of our models uses Django's `appname_modelname` default, an
app-name prefix, anything other than plain lower-case words, a SQL reserved
word we have not chosen deliberately, or an automatic many-to-many table.
"""

import re

import pytest
from django.apps import apps

PLAIN = re.compile(r"^[a-z]+(_[a-z]+)*$")
# Reserved in PostgreSQL. `order` is kept on purpose (Django quotes it).
RESERVED = {"user", "group", "table", "select", "check", "default", "grant", "limit", "offset", "end", "all"}
ALLOWED_RESERVED = {"order"}


def our_models():
    return [m for m in apps.get_models(include_auto_created=True) if m.__module__.startswith("apps.")]


@pytest.mark.parametrize("model", our_models(), ids=lambda m: m._meta.label)
def test_table_name_is_plain(model):
    table = model._meta.db_table
    default = f"{model._meta.app_label}_{model._meta.model_name}"
    assert table != default, f"{model._meta.label} must set Meta.db_table explicitly"
    # `media_asset` in the media app is fine: it is the model's own name
    # (MediaAsset), not an app-name prefix added in front of it.
    named_after_model = table.replace("_", "") == model._meta.model_name
    assert named_after_model or not table.startswith(f"{model._meta.app_label}_"), f"{table}: no app-name prefix"
    assert PLAIN.match(table), f"{table}: lower-case words joined by underscores only"
    assert table not in RESERVED or table in ALLOWED_RESERVED, f"{table} is a SQL reserved word"


@pytest.mark.parametrize("model", our_models(), ids=lambda m: m._meta.label)
def test_no_automatic_many_to_many_tables(model):
    for field in model._meta.local_many_to_many:
        assert not field.remote_field.through._meta.auto_created, (
            f"{model._meta.label}.{field.name}: write the link table as its own model"
        )


def test_rules_cover_our_models():
    assert len(our_models()) >= 5
