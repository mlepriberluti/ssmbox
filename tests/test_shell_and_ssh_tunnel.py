"""Tests for Linux shell keepalive/anti-TMOUT and ephemeral SSM-SSH file transfer."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from ssmbox import shell, ssh_tunnel, transfer
from ssmbox.config import load_shell_config
from ssmbox.flows import connection_mode_choices


def test_load_shell_config_defaults_and_clamping():
    cfg = load_shell_config({})
    assert cfg["keepalive"] is True
    assert cfg["keepalive_seconds"] == 60
    assert cfg["auto_sudo"] is False

    custom = load_shell_config({"shell": {"keepalive": False, "keepalive_seconds": "5", "auto_sudo": True}})
    assert custom["keepalive"] is False
    assert custom["keepalive_seconds"] == 10
    assert custom["auto_sudo"] is True


def test_linux_keepalive_init_neutralizes_readonly_tmout():
    snippet = shell.build_linux_keepalive_init(keepalive_seconds=45, auto_sudo=False)
    assert "__SSM_READY_%s__" in snippet
    assert '[ "$_k" -lt 45 ]' in snippet
    assert not snippet.rstrip().endswith("sudo su")

    if os.name == "nt":
        return

    test_script = r"""
    cat << '__SSM_EOF__' > /tmp/.ssm_test_rc_$$
    readonly() { for _a in "$@"; do case "$_a" in *TMOUT*) return 0;; esac; done; builtin readonly "$@"; }
    declare()  { for _a in "$@"; do case "$_a" in *TMOUT*) return 0;; esac; done; builtin declare  "$@"; }
    typeset()  { for _a in "$@"; do case "$_a" in *TMOUT*) return 0;; esac; done; builtin typeset  "$@"; }
    TMOUT=900
    readonly TMOUT
    export TMOUT
    unset -f readonly declare typeset
    unset TMOUT 2>/dev/null || true
__SSM_EOF__
    trap 'rm -f /tmp/.ssm_test_rc_$$' EXIT
    bash --noprofile --rcfile /tmp/.ssm_test_rc_$$ -i -c 'echo "TMOUT=${TMOUT:-UNSET}"'
    """
    out = subprocess.check_output(["/bin/sh", "-c", test_script], stderr=subprocess.STDOUT, text=True)
    assert "TMOUT=UNSET" in out


def test_linux_keepalive_init_auto_sudo_flag():
    snippet = shell.build_linux_keepalive_init(keepalive_seconds=60, auto_sudo=True)
    assert snippet.strip().splitlines()[-1] == "sudo su"


def test_connection_mode_choices_by_platform(instance):
    linux_inst = instance("web-app-01", "i-123", platform="Linux")
    win_inst = instance("win-app-01", "i-456", platform="Windows")

    linux_values = [c.value for c in connection_mode_choices(linux_inst)]
    win_values = [c.value for c in connection_mode_choices(win_inst)]

    assert "ssh_file_transfer" in linux_values
    assert "quick_sftp" in linux_values
    assert "quick_rdp" not in linux_values
    assert "quick_rdp" in win_values
    assert "ssh_file_transfer" not in win_values


def test_clean_path_input_and_ephemeral_port():
    assert transfer.clean_path_input("  '/tmp/my file.txt' ") == "/tmp/my file.txt"
    assert transfer.clean_path_input(' "/var/log/messages" ') == "/var/log/messages"
    stdout = "SSM_SFTP_EPHEMERAL_PORT:22022\nSSM_SFTP_SSHD_PRESENT\nSSM_SFTP_KEY_ADDED:root\n"
    assert ssh_tunnel.parse_ephemeral_sshd_port(stdout) == 22022
    assert ssh_tunnel.parse_ephemeral_sshd_port("SSM_SFTP_KEY_ADDED:ec2-user\n") is None


def test_inject_sftp_key_includes_ephemeral_sshd_header(monkeypatch):
    seen_scripts = []

    def fake_run(session, region, instance_id, script, timeout=30):
        seen_scripts.append(script)
        return True, "SSM_SFTP_EPHEMERAL_PORT:22022\nSSM_SFTP_KEY_ADDED:root\n", ""

    monkeypatch.setattr(ssh_tunnel, "run_ssm_shell", fake_run)
    ok, user, stdout, _ = ssh_tunnel.inject_sftp_key(
        "sess", "us-east-1", "i-123",
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItestkey",
        "ssm-ssh-abc", 30, ["ec2-user"], "", harden=True, ephemeral_sshd=True,
    )
    assert ok is True
    assert user == "root"
    assert ssh_tunnel.parse_ephemeral_sshd_port(stdout) == 22022
    assert "EPHEMERAL_SSHD='1'" in seen_scripts[0]
    assert "ListenAddress 127.0.0.1" in seen_scripts[0]


def test_upload_file_ssh_direct_and_root_staging_fallback(tmp_path, monkeypatch, instance):
    src_file = tmp_path / "payload.txt"
    src_file.write_text("hello world", encoding="utf-8")
    srv = instance("dev-app-01", "i-0123456789abcdef0")

    scp_calls = []
    monkeypatch.setattr(ssh_tunnel.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    monkeypatch.setattr(
        ssh_tunnel,
        "scp_with_fallback",
        lambda port, key, src, dst: scp_calls.append((port, key, src, dst)) or "ok",
    )

    fake_tunnel = ("fake_session", "ec2-user", 2222, "/tmp/fake_key", None)
    assert ssh_tunnel.upload_file_ssh(
        {}, "dev", "us-east-1", srv, tunnel=fake_tunnel, local_path=str(src_file), remote_dir="/opt/app"
    )
    assert scp_calls == [(2222, "/tmp/fake_key", str(src_file), "ec2-user@localhost:/opt/app/payload.txt")]

    # Root-staging fallback when direct scp fails with 'other'
    scp_targets = []
    ssm_scripts = []
    monkeypatch.setattr(
        ssh_tunnel,
        "scp_with_fallback",
        lambda p, k, s, dst: scp_targets.append(dst) or ("ok" if "/tmp/.ssm-upload-" in dst else "other"),
    )
    monkeypatch.setattr(
        ssh_tunnel,
        "run_ssm_shell",
        lambda s, r, i, script, timeout=30: ssm_scripts.append(script) or (True, "SSM_STAGE_MOVE_OK\n", ""),
    )
    assert ssh_tunnel.upload_file_ssh(
        {}, "dev", "us-east-1", srv, tunnel=fake_tunnel, local_path=str(src_file), remote_dir="/etc/app"
    )
    assert scp_targets[0] == "ec2-user@localhost:/etc/app/payload.txt"
    assert scp_targets[1].startswith("ec2-user@localhost:/tmp/.ssm-upload-")
    assert "/etc/app/payload.txt" in ssm_scripts[0]


def test_download_file_ssh_root_staging_fallback(tmp_path, monkeypatch, instance):
    srv = instance("dev-app-01", "i-0123456789abcdef0")
    scp_sources = []

    def fake_scp(port, key, src, dst):
        scp_sources.append(src)
        if "/tmp/.ssm-download-" in src:
            with open(dst, "w", encoding="utf-8") as handle:
                handle.write("log content")
            return "ok"
        return "other"

    ssm_scripts = []
    monkeypatch.setattr(ssh_tunnel.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    monkeypatch.setattr(ssh_tunnel, "scp_with_fallback", fake_scp)
    monkeypatch.setattr(
        ssh_tunnel,
        "run_ssm_shell",
        lambda s, r, i, script, timeout=30: ssm_scripts.append(script) or (True, "SSM_STAGE_COPY_OK\n", ""),
    )

    fake_tunnel = ("fake_session", "ec2-user", 2222, "/tmp/fake_key", None)
    assert ssh_tunnel.download_file_ssh(
        {}, "dev", "us-east-1", srv, tunnel=fake_tunnel, remote_path="/var/log/secure", local_dir=str(tmp_path)
    )
    assert (tmp_path / "secure").read_text(encoding="utf-8") == "log content"
    assert len(ssm_scripts) == 2
    assert "rm -rf '/tmp/.ssm-download-" in ssm_scripts[1]


@pytest.mark.skipif(not shell.HAS_PTY, reason="POSIX PTY required")
def test_ensure_pty_raw_preserves_ctrl_c_after_stty_cbreak():
    import pty
    import select
    import termios
    import tty

    master, slave = pty.openpty()
    try:
        slave_name = os.ttyname(slave)
        tty.setraw(slave, when=termios.TCSANOW)
        # Simulate session-manager-plugin enabling cbreak/ISIG on startup (portable across BSD & GNU stty)
        subprocess.run(["stty", "-icanon", "isig", "-echo"], stdin=slave, check=True)
        os.write(slave, b"unread-output\r\n")

        shell.ensure_pty_raw(master, slave_name)
        assert os.read(master, 64) in (b"unread-output\r\n", b"unread-output\r\r\n")

        os.write(master, b"\x03")
        rlist, _, _ = select.select([slave], [], [], 0.2)
        assert slave in rlist
        assert os.read(slave, 16) == b"\x03"
    finally:
        os.close(master)
        os.close(slave)


def _read_until_eof(fd: int, timeout: float):
    import select
    import time

    data = b""
    deadline = time.time() + timeout
    while time.time() < deadline:
        rlist, _, _ = select.select([fd], [], [], 0.2)
        if fd in rlist:
            chunk = os.read(fd, 4096)
            if not chunk:
                return data, True
            data += chunk
    return data, False


@pytest.mark.skipif(not shell.HAS_PTY, reason="POSIX /bin/sh and select() required")
def test_keepalive_loop_and_bootstrap_close_terminal_cleanly():
    snippet = shell.keepalive_loop_snippet(keepalive_seconds=10)
    proc = subprocess.Popen(
        ["/bin/sh", "-c", snippet + " exit 0"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    proc.wait(timeout=5)
    assert proc.stdout is not None
    try:
        _, eof = _read_until_eof(proc.stdout.fileno(), timeout=5)
    finally:
        proc.stdout.close()
    assert eof

    payload = shell.build_linux_keepalive_init(keepalive_seconds=10)
    script = payload + 'echo "RC=$__ssm_rc"; tail -n 1 "$__ssm_rc"\n'
    for sh_bin in ("/bin/sh", "bash"):
        res = subprocess.run([sh_bin], input=script, capture_output=True, text=True, timeout=10)
        assert "__SSM_READY_OK__" in res.stdout
        rc_path = next(line[3:] for line in res.stdout.splitlines() if line.startswith("RC="))
        assert rc_path.startswith("/tmp/.ssm_rc_")
        assert f"--rcfile {rc_path} -i" in res.stdout
        assert not os.path.exists(rc_path)


def test_crlf_and_shell_prompt_column_zero(tmp_path):
    assert shell.crlf(b"a\nb\r\nc\n") == b"a\r\nb\r\nc\r\n"
    assert shell.crlf(b"no newline") == b"no newline"

    if not shell.HAS_PTY:
        pytest.skip("POSIX PTY required")
    import pty
    import select
    import time
    import traceback

    fake_plugin = tmp_path / "fake_plugin.py"
    fake_plugin.write_text(
        r"""
import os, sys, time
out = sys.stdout.buffer
out.write(b"\nStarting session with SessionId: test-123\n"); out.flush()
time.sleep(0.2)
out.write(b"sh-4.4$ "); out.flush()
buf = b""
while b"__SSM_READY_%s__" not in buf:
    chunk = os.read(0, 4096)
    if not chunk:
        sys.exit(1)
    buf += chunk
out.write(b"payload echo noise\r\n> > \r\n__SSM_READY_OK__\r\nsh-4.4$ "); out.flush()
time.sleep(0.5)
""",
        encoding="utf-8",
    )
    pid, fd = pty.fork()
    if pid == 0:
        try:
            sys.stdin = os.fdopen(0, "r")
            sys.stdout = os.fdopen(1, "w")
            shell.run_ssm_shell_with_keepalive(
                [sys.executable, str(fake_plugin)],
                {"name": "x", "platform": "Linux"},
                {"keepalive_seconds": 60},
            )
        except BaseException:
            traceback.print_exc()
            os._exit(1)
        os._exit(0)

    out = b""
    try:
        deadline = time.time() + 15
        while time.time() < deadline:
            rlist, _, _ = select.select([fd], [], [], 0.2)
            if fd in rlist:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
    finally:
        _, status = os.waitpid(pid, 0)
        os.close(fd)
    assert os.WEXITSTATUS(status) == 0, out.decode(errors="replace")
    assert b"SessionId: test-123\r\n" in out
    assert b"\rsh-4.4$ " in out
    assert b"noise" not in out


def _keyopts_for(tmp_path, sshd_output: str) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in (
        ("sshd", f"printf '%s\\n' '{sshd_output}' >&2; exit 1"),
        ("ssh", "echo 'no version here' >&2"),
        ("date", "echo 20261105143000"),
    ):
        p = bindir / name
        p.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        p.chmod(0o755)
    header = "TTL_MIN='30'\nHARDEN='1'\n"
    env = dict(os.environ, PATH=f"{bindir}:/usr/bin:/bin")
    res = subprocess.run(
        ["/bin/sh"],
        input=header + ssh_tunnel.SFTP_KEYOPTS_BODY + 'echo "OPTS=$OPTS"\n',
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    return next(line[5:] for line in res.stdout.splitlines() if line.startswith("OPTS="))


@pytest.mark.skipif(os.name == "nt", reason="POSIX /bin/sh required")
def test_key_options_and_inject_script_syntax(tmp_path):
    assert _keyopts_for(tmp_path, "unknown option -- V\nOpenSSH_8.0p1, OpenSSL 1.1.1k") == (
        'restrict,expiry-time="20261105143000"'
    )
    assert _keyopts_for(tmp_path, "OpenSSH_7.4p1, OpenSSL 1.0.2k-fips") == "restrict"
    assert _keyopts_for(tmp_path, "garbage") == (
        "no-pty,no-X11-forwarding,no-agent-forwarding,no-port-forwarding"
    )

    header = "MARKER='m'\nPUBKEY='k'\nTTL_MIN='30'\nCANDIDATES=''\nFORCED_USER=''\nHARDEN='1'\nEPHEMERAL_SSHD='1'\n"
    res = subprocess.run(["/bin/sh", "-n"], input=header + ssh_tunnel.SFTP_INJECT_BODY, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert "%SZ" not in ssh_tunnel.SFTP_INJECT_BODY


def test_ssh_error_classification_and_early_tunnel_abort(tmp_path, monkeypatch, instance):
    assert ssh_tunnel.classify_ssh_error("root@localhost: Permission denied (publickey).") == "auth"
    assert ssh_tunnel.classify_ssh_error("scp: /etc/app/x: Permission denied") == "other"
    assert ssh_tunnel.classify_ssh_error("Connection closed by remote host") == "connect"
    assert ssh_tunnel.classify_ssh_error("", returncode=-2) == "interrupted"

    calls = []
    monkeypatch.setattr(ssh_tunnel, "run_scp", lambda *a, legacy_scp=False: calls.append(legacy_scp) or "auth")
    assert ssh_tunnel.scp_with_fallback(2222, "/k", "/src", "root@localhost:/tmp/x") == "auth"
    assert calls == [False]

    srv = instance("dev-app-01", "i-0123456789abcdef0")
    key = tmp_path / "id_ed25519"
    key.write_text("k", encoding="utf-8")
    cleaned, ssm_scripts = [], []

    class FakeProc:
        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(ssh_tunnel, "generate_sftp_keypair", lambda m: (str(key), "ssh-ed25519 AAAA"))
    monkeypatch.setattr(ssh_tunnel, "create_session", lambda **kw: "sess")
    monkeypatch.setattr(
        ssh_tunnel,
        "inject_sftp_key",
        lambda *a, **kw: (
            True, "root", "SSM_SFTP_SSHD_VERSION:800\nSSM_SFTP_EPHEMERAL_PORT:22022\nSSM_SFTP_KEY_ADDED:root\n", ""
        ),
    )
    monkeypatch.setattr(ssh_tunnel, "log_connection", lambda *a, **kw: None)
    monkeypatch.setattr(ssh_tunnel, "find_available_sftp_port", lambda base: 2222)
    monkeypatch.setattr(ssh_tunnel.subprocess, "Popen", lambda *a, **kw: FakeProc())
    monkeypatch.setattr(ssh_tunnel, "wait_for_local_port", lambda *a, **kw: True)
    monkeypatch.setattr(
        ssh_tunnel, "ssh_login_check", lambda *a, **kw: ("auth", "root@localhost: Permission denied (publickey).")
    )
    monkeypatch.setattr(
        ssh_tunnel,
        "run_ssm_shell",
        lambda s, r, i, script, timeout=30: ssm_scripts.append(script) or (True, "bad key options", ""),
    )
    monkeypatch.setattr(ssh_tunnel, "cleanup_sftp", lambda *a, **kw: cleaned.append(True))

    with ssh_tunnel.ssm_ssh_tunnel("dev", "us-east-1", srv, config={}) as tun:
        assert tun == (None, None, None, None, None)
    assert cleaned == [True]
    assert any("sshd.log" in s for s in ssm_scripts)
