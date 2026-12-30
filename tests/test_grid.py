"""Grid builder: selection merging, history, and scripted end-to-end runs."""

from __future__ import annotations

import pytest
import questionary as real_questionary

from ssmbox import grid
from ssmbox.config import load_grid_config, load_grid_history, save_grid_history
from ssmbox.constants import GO_BACK


def _srv(instance, name, iid, profile="p", region="r"):
    return {**instance(name, iid), "profile": profile, "region": region}


def test_merge_selection(instance):
    a, b, c = (_srv(instance, n, n) for n in ("a", "b", "c"))
    assert grid.merge_selection([a], [b, c], ["c"]) == [a, c]
    assert grid.merge_selection([a, b], [a, b], ["b"]) == [b]
    assert grid.merge_selection([a], [a], ["a"]) == [a]


def test_grid_history_round_trip_and_config_clamping(instance):
    a, b = _srv(instance, "a", "i-a"), _srv(instance, "b", "i-b")
    save_grid_history([a, b])
    save_grid_history([a])
    save_grid_history([a, b])
    assert len(load_grid_history()) == 2
    found = grid.last_grid()
    assert found is not None
    instances, terminals = found
    assert [i["id"] for i in instances] == ["i-a", "i-b"]
    assert terminals is None

    save_grid_history([a] * 4, terminals=4)
    found2 = grid.last_grid()
    assert found2 is not None and len(found2[0]) == 1 and found2[1] == 4

    cfg = load_grid_config({"grid": {"max_panes": "0", "default_terminals": 99}})
    assert cfg["max_panes"] == 1 and cfg["default_terminals"] == 1
    assert load_grid_config({})["max_panes"] == 12


class ScriptedQuestionary:
    Choice = real_questionary.Choice

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def _prompt(self, kind, message, **kwargs):
        self.prompts.append((kind, message, kwargs))
        answer = self.answers.pop(0)
        value = answer(kwargs) if callable(answer) else answer
        return type("Q", (), {"ask": lambda self_: value})()

    def checkbox(self, message, **kwargs):
        return self._prompt("checkbox", message, **kwargs)

    def select(self, message, **kwargs):
        return self._prompt("select", message, **kwargs)

    def text(self, message, **kwargs):
        return self._prompt("text", message, **kwargs)


def _ticked(kwargs):
    return [c.value for c in kwargs["choices"] if c.checked]


@pytest.fixture
def wired(monkeypatch, sample_cache):
    from ssmbox import aws

    monkeypatch.setattr(aws, "targeted_live_search", lambda *a, **k: [])
    monkeypatch.setattr(grid, "validate_credentials", lambda p, r: object())
    opened = []
    monkeypatch.setattr(grid, "multi_connect", lambda targets, config=None: opened.append(targets))
    queries = []
    monkeypatch.setattr(grid, "prompt_search", lambda *a, **k: queries.pop(0))
    return opened, queries


def test_comma_search_preticks_all_matches_then_search_and_add(monkeypatch, wired):
    opened, queries = wired
    queries.append("api")
    q = ScriptedQuestionary([_ticked, "add", _ticked, "connect"])
    monkeypatch.setattr(grid, "questionary", q)

    assert grid.flow_grid({}, query="web, worker") == "menu"
    first_picker = q.prompts[0][2]
    assert all(c.checked for c in first_picker["choices"])
    assert len(first_picker["choices"]) == 4
    names = sorted(i["name"] for i in opened[0])
    assert names == sorted(["dev-web-01", "stg-web-db-01", "dev-worker-01", "dev-worker-02", "dev-api-01"])


def test_untick_and_single_server_terminal_count(monkeypatch, wired):
    opened, _ = wired
    q = ScriptedQuestionary([
        lambda kw: [c.value for c in kw["choices"] if "worker-02" not in c.title],
        "edit",
        lambda kw: [kw["choices"][0].value],
        "connect",
        "3",
    ])
    monkeypatch.setattr(grid, "questionary", q)
    grid.flow_grid({}, query="worker")
    assert len(opened[0]) == 3
    assert {i["id"] for i in opened[0]} == {"i-0000000000000003"}
    assert grid.last_grid()[1] == 3


def test_connect_disabled_above_max_panes(monkeypatch, wired):
    opened, _ = wired
    menus = []

    def capture_and_back(kwargs):
        menus.append(kwargs["choices"])
        return GO_BACK

    q = ScriptedQuestionary([_ticked, capture_and_back])
    monkeypatch.setattr(grid, "questionary", q)
    grid.flow_grid({"grid": {"max_panes": 2}}, query="web, worker")
    connect = next(c for c in menus[0] if c.value == "connect")
    assert connect.disabled
    assert opened == []
