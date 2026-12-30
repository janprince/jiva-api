"""The API docs page draws itself with scripts, so it is blank if they 404.
Tests run with DEBUG off, as in production, where Django serves no static files."""

import re


def test_docs_page_files_are_served(client):
    page = client.get("/v1/docs", secure=True)
    assert page.status_code == 200
    files = re.findall(r'(?:src|href)="(/static/[^"]+)"', page.content.decode())
    assert any(f.endswith(".js") for f in files)
    for file in files:
        assert client.get(file, secure=True).status_code == 200, file
