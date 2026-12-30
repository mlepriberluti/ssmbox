"""Tests for built-in documentation (`ssmbox docs` & legacy `--docs`/`--examples`)."""

from __future__ import annotations

import pytest

from ssmbox import cli, completion, docs


def test_every_doc_section_has_summary_and_examples():
    assert len(docs.DOC_SECTIONS) >= 10
    slugs = [s.slug for s in docs.DOC_SECTIONS]
    assert len(slugs) == len(set(slugs))
    for section in docs.DOC_SECTIONS:
        assert section.title
        assert section.summary
        assert len(section.examples) >= 2


def test_get_doc_section_exact_and_prefix():
    assert docs.get_doc_section("run").slug == "run"
    assert docs.get_doc_section("RUN").slug == "run"
    assert docs.get_doc_section("forw").slug == "forward"
    assert docs.get_doc_section("nonexistent") is None


def test_cli_docs_subcommand_and_legacy_aliases_need_no_aws(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["docs"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "Complete Guide & Sample Commands" in out
    assert "ssmbox run" in out

    with pytest.raises(SystemExit) as exc2:
        cli.main(["--docs", "list"])
    assert exc2.value.code == 0
    out2 = capsys.readouterr().out
    for slug in docs.DOC_TOPIC_SLUGS:
        assert slug in out2

    with pytest.raises(SystemExit) as exc3:
        cli.main(["--examples", "cp"])
    assert exc3.value.code == 0
    out3 = capsys.readouterr().out
    assert "--via inband" in out3
    assert "--keep-staging" in out3

    with pytest.raises(SystemExit) as exc4:
        cli.main(["docs", "bogus-topic"])
    assert exc4.value.code == 2
    assert "Unknown documentation topic" in capsys.readouterr().out


def test_docs_topics_are_completable():
    topics = completion.complete_candidates("docs", "")
    assert "all" in topics
    assert "list" in topics
    assert "run" in topics
    assert completion.complete_candidates("docs", "par") == ["param"]
    assert "docs" in completion.complete_candidates("subcommands", "d")
    assert "doctor" in completion.complete_candidates("subcommands", "d")
