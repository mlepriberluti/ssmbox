"""Tests for multi-term search resolution and TermCompleter."""

from __future__ import annotations

from prompt_toolkit.document import Document

from ssmbox import aws
from ssmbox.cache import load_cache, write_cache
from ssmbox.helpers import instance_matches, parse_terms
from ssmbox.search import TermCompleter, cached_names, resolve_terms


def test_parse_terms_splits_trims_and_dedupes():
    assert parse_terms(" web-01, api-01,,worker-01 ,WEB-01 ") == ["web-01", "api-01", "worker-01"]


def test_parse_terms_empty():
    assert parse_terms("") == []
    assert parse_terms(None) == []
    assert parse_terms(" , ,") == []


def test_instance_matches_any_term(instance):
    inst = instance("prod-worker-01", "i-0abc", "10.1.2.3", tags={"Service": "billing"})
    assert instance_matches(inst, "nope, worker")
    assert instance_matches(inst, "10.1.2")
    assert instance_matches(inst, "I-0ABC")
    assert instance_matches(inst, "billing")
    assert not instance_matches(inst, "web, api")
    assert instance_matches(inst, "")


def test_instance_matches_tolerates_missing_fields():
    assert instance_matches({"id": "i-1", "ip": None, "tags": None}, "i-1")


def _fake_live(monkeypatch, hits):
    calls = []

    def fake(config, search_string, profile_filter=None, region_filter=None, show_status=True):
        calls.append(search_string)
        return [h for h in hits if instance_matches(h, search_string)]

    monkeypatch.setattr(aws, "targeted_live_search", fake)
    return calls


def test_resolve_terms_uses_cache_per_term(sample_cache, monkeypatch):
    calls = _fake_live(monkeypatch, [])
    res = resolve_terms({}, "api, worker")
    assert calls == []
    assert len(res.by_term["api"]) == 1
    assert len(res.by_term["worker"]) == 2
    assert {i["id"] for i in res.instances} == {
        "i-0000000000000002",
        "i-0000000000000003",
        "i-0000000000000004",
    }
    assert not res.unambiguous


def test_resolve_terms_live_searches_only_missing_terms(sample_cache, monkeypatch, instance):
    newbox = {**instance("dev-new-01", "i-0000000000000099"), "profile": "dev", "region": "us-east-1"}
    calls = _fake_live(monkeypatch, [newbox])
    res = resolve_terms({}, "api, dev-new, ghost")
    assert calls == ["dev-new,ghost"]
    assert res.live_terms == ["dev-new", "ghost"]
    assert [i["id"] for i in res.by_term["dev-new"]] == ["i-0000000000000099"]
    assert res.missing == ["ghost"]


def test_resolve_terms_dedupes_overlapping_terms(sample_cache, monkeypatch):
    _fake_live(monkeypatch, [])
    res = resolve_terms({}, "web, dev-web")
    ids = [i["id"] for i in res.instances]
    assert len(ids) == len(set(ids))
    assert "i-0000000000000001" in ids


def test_resolve_terms_unambiguous(sample_cache, monkeypatch):
    _fake_live(monkeypatch, [])
    res = resolve_terms({}, "api, worker-01")
    assert res.unambiguous
    assert len(res.instances) == 2


def test_resolve_terms_respects_profile_filter(sample_cache, monkeypatch):
    _fake_live(monkeypatch, [])
    res = resolve_terms({}, "web", profile_filter="staging")
    assert [i["profile"] for i in res.instances] == ["staging"]


def test_resolve_terms_can_skip_live(sample_cache, monkeypatch):
    calls = _fake_live(monkeypatch, [])
    asked = []
    res = resolve_terms({}, "ghost", live_fallback=lambda missing: asked.append(missing) or False)
    assert asked == [["ghost"]]
    assert calls == []
    assert res.instances == []


def test_resolve_terms_empty_query_lists_everything(sample_cache, monkeypatch):
    _fake_live(monkeypatch, [])
    res = resolve_terms({}, "")
    assert res.terms == []
    assert len(res.instances) == 5


def _complete(completer, text):
    return list(completer.get_completions(Document(text, len(text)), None))


def test_completer_offers_history_and_completes_last_term(sample_cache):
    c = TermCompleter(["web", "api"], [("dev-web-01", "dev/us-east-1")])
    assert [x.text for x in _complete(c, "")] == ["web", "api"]

    c_recent = TermCompleter(
        ["web"],
        [("dev-web-01", "dev/us-east-1")],
        recent=[("prod-api-01", "recent connection · prod/eu-west-1"), ("web", "recent connection")],
    )
    assert [x.text for x in _complete(c_recent, "")] == ["prod-api-01", "web"]
    assert [x.text for x in _complete(c_recent, "prod")] == ["prod-api-01"]

    c2 = TermCompleter([], cached_names(load_cache()))
    completions = _complete(c2, "api, work")
    assert [x.text for x in completions] == ["dev-worker-01", "dev-worker-02"]
    assert all(x.start_position == -len("work") for x in completions)


def test_recent_connection_suggestions_reads_shared_history(instance):
    from ssmbox.config import save_history
    from ssmbox.search import recent_connection_suggestions

    save_history("prod", "eu-west-1", instance("prod-db-01", "i-0001"))
    save_history("dev", "us-east-1", instance("N/A", "i-0002"))
    suggestions = recent_connection_suggestions()
    assert suggestions == [
        ("i-0002", "recent connection · dev/us-east-1"),
        ("prod-db-01", "recent connection · prod/eu-west-1"),
    ]

    c3 = TermCompleter(["web", "api"], [])
    assert [x.text for x in _complete(c3, "web, ")] == ["api"]

    c4 = TermCompleter(["ap", "api"], [])
    assert [x.text for x in _complete(c4, "ap")] == ["api"]


def test_cached_names_annotates_duplicate_names(instance):
    write_cache({
        "last_updated": "2026-10-01T00:00:00+00:00",
        "instances": {
            "prod": {
                "us-east-1": [
                    instance("prod-web-asg", "i-1"),
                    instance("prod-web-asg", "i-2"),
                    instance("prod-web-asg", "i-3"),
                ]
            }
        },
    })
    entries = dict(cached_names(load_cache()))
    assert "×3" in entries["prod-web-asg"]
