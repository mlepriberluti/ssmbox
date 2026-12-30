"""Tests for SSM Parameter Store CRUD helpers."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from botocore.exceptions import ClientError

from ssmbox import params


class FakeSSM:
    def __init__(self):
        self.store = {}
        self.list_pages = []
        self.deleted = []

    def get_parameter(self, Name, WithDecryption=True):
        assert WithDecryption is True
        return {"Parameter": self.store[Name]}

    def get_parameters_by_path(self, Path, Recursive, WithDecryption, NextToken=None):
        idx = int(NextToken or 0)
        page = self.list_pages[idx]
        resp = {"Parameters": page}
        if idx + 1 < len(self.list_pages):
            resp["NextToken"] = str(idx + 1)
        return resp

    def put_parameter(self, Name, Value, Type, Overwrite):
        if Name in self.store and not Overwrite:
            raise ClientError(
                {"Error": {"Code": "ParameterAlreadyExists", "Message": "exists"}},
                "PutParameter",
            )
        ver = self.store[Name]["Version"] + 1 if Name in self.store else 1
        self.store[Name] = {
            "Name": Name,
            "Type": Type,
            "Value": Value,
            "Version": ver,
            "ARN": f"arn:aws:ssm:us-east-1:111111111111:parameter{Name}",
            "LastModifiedDate": datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc),
        }
        return {"Version": ver, "Tier": "Standard"}

    def delete_parameter(self, Name):
        self.deleted.append(Name)
        self.store.pop(Name, None)


class FakeSess:
    def __init__(self, ssm):
        self._ssm = ssm

    def client(self, svc, **_kw):
        assert svc == "ssm"
        return self._ssm


def test_put_get_overwrite_and_delete_parameter():
    ssm = FakeSSM()
    sess = FakeSess(ssm)

    res = params.put_parameter(sess, "us-east-1", "/app/prod/DB_PASS", "s3cr3t", param_type="SecureString")
    assert res.version == 1
    assert res.tier == "Standard"

    with pytest.raises(FileExistsError, match="--overwrite"):
        params.put_parameter(sess, "us-east-1", "/app/prod/DB_PASS", "new", param_type="SecureString", overwrite=False)

    res2 = params.put_parameter(sess, "us-east-1", "/app/prod/DB_PASS", "new", param_type="SecureString", overwrite=True)
    assert res2.version == 2

    fetched = params.get_parameter(sess, "us-east-1", "/app/prod/DB_PASS")
    assert fetched.value == "new"
    assert fetched.param_type == "SecureString"
    assert fetched.last_modified == "2026-12-18 12:00:00"
    assert fetched.to_dict()["version"] == 2

    params.delete_parameter(sess, "us-east-1", "/app/prod/DB_PASS")
    assert ssm.deleted == ["/app/prod/DB_PASS"]


def test_put_parameter_rejects_invalid_type():
    with pytest.raises(ValueError, match="invalid parameter type"):
        params.put_parameter(FakeSess(FakeSSM()), "us-east-1", "/x", "v", param_type="Secret")


def test_list_parameters_paginates_and_sorts():
    ssm = FakeSSM()
    ssm.list_pages = [
        [{"Name": "/app/z", "Type": "String", "Value": "1", "Version": 1}],
        [{"Name": "/app/a", "Type": "SecureString", "Value": "2", "Version": 3}],
    ]
    out = params.list_parameters(FakeSess(ssm), "us-east-1", "/app/", recursive=True)
    assert [p.name for p in out] == ["/app/a", "/app/z"]


def test_flow_parameter_store_scripted(monkeypatch):
    ssm = FakeSSM()
    ssm.store["/app/k"] = {
        "Name": "/app/k", "Type": "String", "Value": "v1", "Version": 1,
        "ARN": "arn:aws:ssm:us-east-1:111111111111:parameter/app/k",
    }
    ssm.list_pages = [[ssm.store["/app/k"]]]
    sess = FakeSess(ssm)

    monkeypatch.setattr(params, "validate_credentials", lambda p, r: sess)
    monkeypatch.setattr(params, "copy_to_clipboard", lambda _v: True)

    select_answers = iter(["dev", "us-east-1", "list", params._parse_param(ssm.store["/app/k"]), "copy", "get", "edit", "put", "String", "delete", "__GO_BACK__"])
    text_answers = iter(["/app/", "/app/k", "v2", "/app/new", "val", "/app/new"])
    confirm_answers = iter([True, True])

    monkeypatch.setattr(params, "prompt_go_back", lambda choices, msg, **kw: next(select_answers))
    monkeypatch.setattr(
        params.questionary, "text", lambda msg, **kw: type("Q", (), {"ask": lambda s: next(text_answers)})()
    )
    monkeypatch.setattr(
        params.questionary, "confirm", lambda msg, **kw: type("Q", (), {"ask": lambda s: next(confirm_answers)})()
    )

    assert params.flow_parameter_store({"profiles": ["dev"], "regions": ["us-east-1"]}) == "menu"
    assert ssm.store["/app/k"]["Value"] == "v2"
    assert "/app/new" in ssm.deleted
