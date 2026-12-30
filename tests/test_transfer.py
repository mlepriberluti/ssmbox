"""Tests for file transfers: cp path parsing, Windows/Linux S3 & in-band base64."""

from __future__ import annotations

import base64
import os
import subprocess

import pytest

from ssmbox import commands, transfer


@pytest.mark.parametrize(
    "arg,expected",
    [
        ("web-1:/var/log/app.log", ("web-1", "/var/log/app.log", True)),
        ("i-0abc:C:\\Temp\\app.ini", ("i-0abc", "C:\\Temp\\app.ini", True)),
        ("./local.txt", ("", "./local.txt", False)),
        ("/tmp/local.txt", ("", "/tmp/local.txt", False)),
        ("C:\\Users\\Admin\\file.txt", ("", "C:\\Users\\Admin\\file.txt", False)),
        ("D:/configs/nginx.conf", ("", "D:/configs/nginx.conf", False)),
        ("web-1:", ("", "web-1:", False)),
    ],
)
def test_parse_cp_arg_handles_windows_drive_letters(arg, expected):
    assert transfer.parse_cp_arg(arg) == expected


def test_parse_s3_url_and_staging_key():
    assert transfer.parse_s3_url("s3://my-bucket/prefix/sub/") == ("my-bucket", "prefix/sub")
    assert transfer.parse_s3_url("s3://my-bucket") == ("my-bucket", "")
    assert transfer.parse_s3_url("my-bucket/dir") == ("my-bucket", "dir")
    with pytest.raises(ValueError):
        transfer.parse_s3_url("http://not-s3/bucket")
    with pytest.raises(ValueError):
        transfer.parse_s3_url("s3://")

    key = transfer.build_staging_key("staging", "i-1", "../../etc/passwd")
    assert key.startswith("staging/i-1/")
    assert key.endswith("/passwd")
    assert ".." not in key


@pytest.mark.skipif(os.name == "nt", reason="POSIX /bin/sh required")
def test_inband_upload_linux_end_to_end_real_sh(tmp_path, monkeypatch, instance):
    monkeypatch.setattr(transfer, "log_connection", lambda *a, **kw: None)

    src = tmp_path / "payload.bin"
    payload = bytes(range(256)) * 5
    src.write_bytes(payload)
    dst_file = tmp_path / "remote_dest" / "payload.bin"
    seen_cmds = []

    def fake_exec(session, region, inst, cmd_str, **kw):
        seen_cmds.append(cmd_str)
        proc = subprocess.run(["/bin/sh", "-c", cmd_str], capture_output=True, text=True)
        return commands.CommandResult(
            instance_id=inst["id"],
            name=inst["name"],
            status="Success" if proc.returncode == 0 else "Failed",
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )

    monkeypatch.setattr(transfer, "execute_command_single", fake_exec)
    srv = instance("web-1", "i-1", platform="Linux")

    res = transfer.inband_upload(
        None, "us-east-1", srv, str(src), str(dst_file), quiet=True, chunk_chars=256
    )
    assert res.via == "inband"
    assert res.bytes == len(payload)
    assert res.chunks > 1
    assert dst_file.read_bytes() == payload
    assert "/tmp/.ssm_xfer_" in seen_cmds[0]


def test_inband_upload_windows_uses_powershell_and_cleans_up_on_failure(tmp_path, monkeypatch, instance):
    monkeypatch.setattr(transfer, "log_connection", lambda *a, **kw: None)
    src = tmp_path / "app.json"
    src.write_text('{"ok": true}', encoding="utf-8")
    seen = []

    def fake_exec(session, region, inst, cmd_str, **kw):
        seen.append(cmd_str)
        if len(seen) == 2:
            return commands.CommandResult(
                instance_id=inst["id"], name=inst["name"], status="Failed", exit_code=1, stderr="disk full"
            )
        return commands.CommandResult(instance_id=inst["id"], name=inst["name"], status="Success", exit_code=0)

    monkeypatch.setattr(transfer, "execute_command_single", fake_exec)
    srv = instance("win-1", "i-win", platform="Windows")

    with pytest.raises(RuntimeError, match="chunk 1 failed"):
        transfer.inband_upload(None, "us-east-1", srv, str(src), "C:/Temp/app.json", quiet=True)

    assert "WriteAllBytes" in seen[0]
    assert "FromBase64String" in seen[1]
    assert "Remove-Item" in seen[2]


def test_inband_upload_rejects_oversized_file(tmp_path, instance):
    big = tmp_path / "huge.bin"
    big.write_bytes(b"a" * (transfer.INBAND_MAX_UPLOAD_BYTES + 1))
    with pytest.raises(ValueError, match="in-band SSM upload limit"):
        transfer.inband_upload(None, "us-east-1", instance("w", "i-1"), str(big), "/tmp/huge.bin", quiet=True)


def test_inband_download_decodes_and_detects_truncation(tmp_path, monkeypatch, instance):
    monkeypatch.setattr(transfer, "log_connection", lambda *a, **kw: None)
    raw_bytes = b"\x00hello\xffworld\n"
    b64 = base64.b64encode(raw_bytes).decode("ascii")

    monkeypatch.setattr(
        transfer,
        "execute_command_single",
        lambda *a, **kw: commands.CommandResult(
            instance_id="i-1", name="web-1", status="Success", exit_code=0, stdout=b64, truncated=False
        ),
    )
    out_file = tmp_path / "out.bin"
    res = transfer.inband_download(
        None, "us-east-1", instance("web-1", "i-1"), "/etc/app.bin", str(out_file), quiet=True
    )
    assert res.bytes == len(raw_bytes)
    assert out_file.read_bytes() == raw_bytes

    monkeypatch.setattr(
        transfer,
        "execute_command_single",
        lambda *a, **kw: commands.CommandResult(
            instance_id="i-1", name="web-1", status="Success", exit_code=0, stdout="A" * 24000, truncated=True
        ),
    )
    with pytest.raises(RuntimeError, match="inline output limit"):
        transfer.inband_download(
            None, "us-east-1", instance("web-1", "i-1"), "/var/log/big", str(out_file), quiet=True
        )


def test_s3_upload_windows_and_keep_staging(tmp_path, monkeypatch, instance):
    monkeypatch.setattr(transfer, "log_connection", lambda *a, **kw: None)
    src = tmp_path / "config.ini"
    src.write_text("[app]\nport=8080\n", encoding="utf-8")
    s3_events = []

    class FakeS3:
        def upload_file(self, filename, bucket, key, Callback=None):
            s3_events.append(("upload", bucket, key))
            if Callback:
                Callback(os.path.getsize(filename))

        def delete_object(self, Bucket, Key):
            s3_events.append(("delete", Bucket, Key))

    class FakeSess:
        def client(self, svc, **_kw):
            return FakeS3()

    cmds = []

    def fake_exec(sess, region, inst, cmd_str, **kw):
        cmds.append(cmd_str)
        return commands.CommandResult(
            instance_id=inst["id"], name=inst["name"], status="Success", exit_code=0, stdout="SSM_TRANSFER_OK\n"
        )

    monkeypatch.setattr(transfer, "execute_command_single", fake_exec)
    win = instance("win-app-1", "i-win1", platform="Windows")

    res = transfer.s3_upload(FakeSess(), "us-east-1", win, str(src), "C:/App/config.ini", "example-bucket", quiet=True)
    assert res.via == "s3"
    assert res.kept_staging is False
    assert "New-Item -ItemType Directory -Force" in cmds[0]
    assert "Read-S3Object" in cmds[0]
    assert "C:\\App\\config.ini" in cmds[0]
    assert [e[0] for e in s3_events] == ["upload", "delete"]

    s3_events.clear()
    res2 = transfer.s3_upload(
        FakeSess(), "us-east-1", win, str(src), "C:/App/config.ini", "example-bucket", keep_staging=True, quiet=True
    )
    assert res2.kept_staging is True
    assert [e[0] for e in s3_events] == ["upload"]


def test_s3_download_file_reports_progress_and_cleans_up(tmp_path, monkeypatch, instance):
    monkeypatch.setattr(transfer, "log_connection", lambda *a, **kw: None)
    events = []

    class FakeS3:
        def head_object(self, Bucket, Key):
            return {"ContentLength": 11}

        def download_file(self, bucket, key, filename, Callback=None):
            events.append(("download", bucket, key))
            with open(filename, "wb") as handle:
                handle.write(b"hello world")
            if Callback:
                Callback(11)

        def delete_object(self, Bucket, Key):
            events.append(("delete", Bucket, Key))

    class FakeSess:
        def client(self, svc, **_kw):
            return FakeS3()

    monkeypatch.setattr(
        transfer,
        "execute_command_single",
        lambda *a, **kw: commands.CommandResult(
            instance_id="i-1", name="web-1", status="Success", exit_code=0, stdout="SSM_TRANSFER_OK\n"
        ),
    )

    dst = tmp_path / "app.log"
    res = transfer.s3_download_file(
        FakeSess(), "us-east-1", instance("web-1", "i-1"), "/var/log/app.log", str(dst), "example-bucket", quiet=True
    )
    assert res.bytes == 11
    assert res.kept_staging is False
    assert dst.read_bytes() == b"hello world"
    assert [e[0] for e in events] == ["download", "delete"]
