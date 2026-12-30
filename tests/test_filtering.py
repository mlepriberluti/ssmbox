"""Tests for structured --tag and --platform filtering (CLI and inline search tokens)."""

from __future__ import annotations

import pytest

from ssmbox import aws
from ssmbox.cache import load_cache, search_cache, write_cache
from ssmbox.helpers import (
    extract_inline_filters,
    instance_matches,
    parse_platform_filter,
    parse_tag_filters,
)
from ssmbox.search import resolve_terms


def test_parse_tag_filters_variants():
    assert parse_tag_filters(["env=prod", "role=web=api", "Owner"]) == [
        ("env", "prod"),
        ("role", "web=api"),
        ("Owner", None),
    ]
    assert parse_tag_filters(None) == []
    with pytest.raises(ValueError):
        parse_tag_filters(["=missing-key"])
    with pytest.raises(ValueError):
        parse_tag_filters([""])


def test_parse_platform_filter():
    assert parse_platform_filter("linux") == "Linux"
    assert parse_platform_filter("WINDOWS") == "Windows"
    assert parse_platform_filter("win") == "Windows"
    assert parse_platform_filter("") is None
    assert parse_platform_filter(None) is None
    with pytest.raises(ValueError):
        parse_platform_filter("solaris")


def test_extract_inline_filters():
    plain, tags, plat = extract_inline_filters("web-01, tag:Env=prod, tag:Owner, os:windows, api-01")
    assert plain == ["web-01", "api-01"]
    assert tags == ["Env=prod", "Owner"]
    assert plat == "Windows"


def test_instance_matches_and_tag_and_platform_filters(instance):
    linux_prod = instance(
        "web-1", "i-1", platform="Linux",
        tags={"Name": "web-1", "Env": "prod", "Role": "api", "Team": "core"},
    )
    win_prod = instance(
        "win-1", "i-2", platform="Windows",
        tags={"Name": "win-1", "Env": "prod", "Role": "db"},
    )
    linux_dev = instance(
        "web-dev", "i-3", platform="Linux",
        tags={"Name": "web-dev", "Env": "dev", "Role": "api"},
    )

    assert instance_matches(linux_prod, "", tag_filters=["Env=prod", "Role=api"])
    assert not instance_matches(linux_prod, "", tag_filters=["Env=PROD"])
    assert not instance_matches(linux_dev, "", tag_filters=["Env=prod", "Role=api"])
    assert instance_matches(linux_prod, "", tag_filters=["Team"])
    assert not instance_matches(win_prod, "", tag_filters=["Team"])

    assert instance_matches(win_prod, "", platform_filter="windows")
    assert not instance_matches(linux_prod, "", platform_filter="windows")

    assert instance_matches(linux_prod, "web, tag:Env=prod, os:linux")
    assert not instance_matches(linux_dev, "web, tag:Env=prod, os:linux")
    assert not instance_matches(win_prod, "win, os:linux")


def test_resolve_terms_with_tag_and_platform_filters(instance, monkeypatch):
    write_cache({
        "last_updated": "2026-10-01T00:00:00+00:00",
        "instances": {
            "dev": {
                "us-east-1": [
                    instance("api-1", "i-1", platform="Linux", tags={"Name": "api-1", "Env": "prod", "Role": "api"}),
                    instance("api-2", "i-2", platform="Linux", tags={"Name": "api-2", "Env": "dev", "Role": "api"}),
                    instance("win-api", "i-3", platform="Windows", tags={"Name": "win-api", "Env": "prod", "Role": "api"}),
                ]
            }
        },
    })
    monkeypatch.setattr(aws, "targeted_live_search", lambda *a, **kw: [])

    res = resolve_terms({}, "", tag_filters=["Env=prod", "Role=api"], platform_filter="linux")
    assert [i["id"] for i in res.instances] == ["i-1"]

    res2 = resolve_terms({}, "api, tag:Env=prod, os:windows")
    assert [i["id"] for i in res2.instances] == ["i-3"]

    hits = search_cache(load_cache(), "", tag_filters=["Role"], platform_filter="windows")
    assert [i["id"] for i in hits] == ["i-3"]
