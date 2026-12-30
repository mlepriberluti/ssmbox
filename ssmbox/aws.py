"""AWS SDK session creation, SSO auth handling, EC2 discovery, and Security Group resolution."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import (
    ClientError,
    NoCredentialsError,
    PartialCredentialsError,
    ProfileNotFound,
    SSOTokenLoadError,
    TokenRetrievalError,
    UnauthorizedSSOTokenError,
)
from rich.markup import escape

from ssmbox.config import resolve_default_region
from ssmbox.constants import console
from ssmbox.debug import attach_debug_hooks
from ssmbox.helpers import (
    extract_inline_filters,
    instance_matches,
    normalize_platform,
    parse_tag_filters,
)

# Adaptive retries handle EC2/SSM throttling across large multi-account sweeps.
AWS_CLIENT_CONFIG = BotoConfig(
    retries={"mode": "adaptive", "max_attempts": 5},
)

# EC2 DescribeTags caps filter value lists at 200 items.
TAG_FETCH_CHUNK_SIZE = 150

# Auth error codes on ClientError that justify attempting `aws sso login`.
_AUTH_ERROR_CODES = frozenset({
    "ExpiredToken",
    "ExpiredTokenException",
    "InvalidClientTokenId",
    "UnrecognizedClientException",
    "InvalidToken",
    "RequestExpired",
    "UnauthorizedException",
})

_AUTH_EXCEPTIONS = (
    NoCredentialsError,
    PartialCredentialsError,
    SSOTokenLoadError,
    TokenRetrievalError,
    UnauthorizedSSOTokenError,
)


def is_auth_error(exc: BaseException) -> bool:
    """True when ``exc`` represents missing/expired AWS credentials or SSO tokens."""
    if isinstance(exc, _AUTH_EXCEPTIONS):
        return True
    if isinstance(exc, ClientError):
        code = ((exc.response or {}).get("Error") or {}).get("Code", "")
        return code in _AUTH_ERROR_CODES
    return False


def create_session(profile_name: str | None = None, region_name: str | None = None) -> boto3.Session:
    """Create a ``boto3.Session`` and attach redacted debug hooks when ``--debug`` is active."""
    kwargs: dict[str, Any] = {}
    if profile_name:
        kwargs["profile_name"] = profile_name
    if region_name:
        kwargs["region_name"] = region_name
    session = boto3.Session(**kwargs)
    return attach_debug_hooks(session)


def make_client(session: Any, service: str, region_name: str | None = None) -> Any:
    """Create a boto3 client with adaptive retries (test-friendly for simple stub sessions)."""
    kwargs: dict[str, Any] = {}
    if region_name:
        kwargs["region_name"] = region_name
    try:
        return session.client(service, config=AWS_CLIENT_CONFIG, **kwargs)
    except TypeError:
        return session.client(service, **kwargs)


# Where AWS CLI v2 installs itself. Checked before PATH so a venv awscli v1 does not shadow it.
_AWS_CLI_V2_PATHS = (
    r"C:\Program Files\Amazon\AWSCLIV2\aws.exe",
    r"C:\Program Files (x86)\Amazon\AWSCLIV2\aws.exe",
    "/usr/local/bin/aws",
    "/opt/homebrew/bin/aws",
    "/usr/bin/aws",
)


def aws_cli_banner(path: str) -> str:
    """Return the first line of ``<aws> --version`` (or empty string on failure)."""
    try:
        result = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        banner = (result.stdout + result.stderr).strip()
        return banner.splitlines()[0] if banner else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def find_aws_cli_v2() -> str | None:
    """Path to a genuine AWS CLI v2, or ``None``.

    Skips anything inside the active Python virtualenv so a pip-installed ``awscli`` v1
    shim does not break ``aws sso login``.
    """
    seen: set[str] = set()
    venv_prefix = (
        os.path.normcase(os.path.abspath(sys.prefix))
        if sys.prefix != sys.base_prefix
        else None
    )

    def _candidates() -> Iterator[str | None]:
        yield from _AWS_CLI_V2_PATHS
        for entry in os.environ.get("PATH", "").split(os.pathsep):
            if not entry.strip():
                continue
            if venv_prefix and os.path.normcase(os.path.abspath(entry)).startswith(venv_prefix):
                continue
            yield shutil.which("aws", path=entry)

    for path in _candidates():
        if not path or not os.path.exists(path):
            continue
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            continue
        seen.add(key)
        if "aws-cli/2" in aws_cli_banner(path):
            return path
    return None


def find_shadowing_cli() -> str | None:
    """Return the path of an AWS CLI v1 binary on PATH shadowing v2, or ``None``."""
    first = shutil.which("aws")
    if not first:
        return None
    banner = aws_cli_banner(first)
    if banner and "aws-cli/2" not in banner:
        return first
    return None


_sso_lock = threading.Lock()
_NON_INTERACTIVE = False


def set_non_interactive(enabled: bool) -> None:
    """Disable interactive prompts such as browser ``aws sso login``."""
    global _NON_INTERACTIVE
    _NON_INTERACTIVE = bool(enabled)


def is_non_interactive() -> bool:
    return _NON_INTERACTIVE


def get_profiles() -> list[str]:
    """Return available AWS CLI profile names from ``~/.aws/config`` and ``~/.aws/credentials``."""
    try:
        return list(boto3.session.Session().available_profiles)
    except Exception:
        return []


def try_sso_login(profile: str | None) -> bool:
    """Attempt ``aws sso login --profile <profile>`` using AWS CLI v2."""
    if not profile or _NON_INTERACTIVE:
        return False
    with _sso_lock:
        console.print(
            f"\n[yellow]⚠ Session expired or invalid for profile '{escape(profile)}'. "
            "Attempting SSO login…[/]"
        )
        aws_bin = find_aws_cli_v2()
        if not aws_bin:
            console.print("[red]✗ AWS CLI v2 not found. Cannot perform SSO login.[/]")
            console.print("[yellow]  Install AWS CLI v2 from https://aws.amazon.com/cli/[/]")
            return False
        try:
            subprocess.check_call([aws_bin, "sso", "login", "--profile", profile])
            console.print("[green]✓ SSO login successful![/]")
            return True
        except subprocess.CalledProcessError:
            console.print("[red]✗ SSO login failed.[/]")
            return False
        except FileNotFoundError:
            console.print("[red]✗ 'aws' CLI not found. Cannot perform SSO login.[/]")
            return False


def validate_credentials(
    profile: str | None, region: str | None, *, quiet: bool = False
) -> boto3.Session | None:
    """Validate credentials via STS; attempt SSO refresh once on real auth failures."""
    for attempt in range(2):
        try:
            session = create_session(profile_name=profile, region_name=region)
            sts = make_client(session, "sts", region_name=region)
            identity = sts.get_caller_identity()
            if not quiet:
                console.print(f"[green]✓ Authenticated as:[/] {escape(str(identity['Arn']))}")
            return session
        except ProfileNotFound as exc:
            if quiet:
                print(f"error: AWS profile not found: {exc}", file=sys.stderr)
            else:
                console.print(f"[red]✗ AWS profile not found: {escape(str(exc))}[/]")
            return None
        except Exception as exc:
            if attempt == 0 and is_auth_error(exc) and try_sso_login(profile):
                continue
            if quiet:
                print(f"error: Authentication failed: {exc}", file=sys.stderr)
            else:
                console.print(f"[red]✗ Authentication failed: {escape(str(exc))}[/]")
            return None
    return None


def parse_instance_dict(inst_raw: dict[str, Any], az_map: dict[str, str] | None = None) -> dict[str, Any]:
    """Parse raw EC2 instance dictionary from a boto3 ``describe_instances`` response."""
    az_lookup = az_map or {}
    name = "N/A"
    tags_dict: dict[str, str] = {}
    for tag in inst_raw.get("Tags") or []:
        key = tag.get("Key")
        if key is None:
            continue
        val = "" if tag.get("Value") is None else str(tag.get("Value"))
        tags_dict[str(key)] = val
        if key == "Name" and val:
            name = val

    az_name = (inst_raw.get("Placement") or {}).get("AvailabilityZone", "N/A")

    create_time: Any = None
    for eni in inst_raw.get("NetworkInterfaces") or []:
        att = eni.get("Attachment") or {}
        if att.get("DeviceIndex") == 0:
            create_time = att.get("AttachTime")
            break
    if not create_time and inst_raw.get("NetworkInterfaces"):
        att = inst_raw["NetworkInterfaces"][0].get("Attachment") or {}
        create_time = att.get("AttachTime")
    if hasattr(create_time, "isoformat"):
        create_time = create_time.isoformat()

    launch_time: Any = inst_raw.get("LaunchTime")
    if hasattr(launch_time, "isoformat"):
        launch_time = launch_time.isoformat()

    ec2_platform = ""
    p_attr = inst_raw.get("Platform")
    p_details = inst_raw.get("PlatformDetails")
    if p_attr == "windows":
        ec2_platform = "Windows"
    elif p_details:
        details_lower = str(p_details).lower()
        if "windows" in details_lower:
            ec2_platform = "Windows"
        elif any(
            kw in details_lower
            for kw in ("linux", "unix", "rhel", "suse", "ubuntu", "debian", "centos", "rocky")
        ):
            ec2_platform = "Linux"

    if not ec2_platform:
        for k, v in tags_dict.items():
            k_lower = k.lower()
            v_lower = v.lower()
            if "osfamily" in k_lower or "ossubfamily" in k_lower:
                if "windows" in v_lower or "win" in v_lower:
                    ec2_platform = "Windows"
                    break
                if "linux" in v_lower:
                    ec2_platform = "Linux"
                    break

    if not ec2_platform:
        name_lower = name.lower()
        for kw in ("win", "windows", "rdp", "iis", "mssql", "sqlserver"):
            if kw in name_lower:
                ec2_platform = "Windows"
                break
        if not ec2_platform:
            for kw in ("linux", "ubuntu", "debian", "centos", "redhat", "rhel", "amzn", "rocky"):
                if kw in name_lower:
                    ec2_platform = "Linux"
                    break

    state_obj = inst_raw.get("State", {})
    state_str = state_obj.get("Name", "N/A") if isinstance(state_obj, dict) else str(state_obj)

    return {
        "name": name,
        "id": inst_raw.get("InstanceId", ""),
        "ip": inst_raw.get("PrivateIpAddress", "N/A"),
        "instance_type": inst_raw.get("InstanceType", "N/A"),
        "launch_time": launch_time,
        "create_time": create_time,
        "az_name": az_name,
        "az_id": az_lookup.get(az_name, "N/A"),
        "state": state_str,
        "tags": tags_dict,
        "platform": ec2_platform,
    }


def get_ssm_info(session: Any, region: str, instance_ids: list[str]) -> dict[str, dict[str, str]]:
    """Check SSM agent status, platform, and agent version for a list of instance IDs.

    Queries in chunks of 50 to respect SSM API limits; partial chunk errors leave
    already-resolved chunks intact.
    """
    if not instance_ids:
        return {}
    info_map: dict[str, dict[str, str]] = {
        iid: {"ping": "Unknown", "platform": "", "agent_version": ""}
        for iid in instance_ids
    }
    try:
        ssm_client = make_client(session, "ssm", region_name=region)
        paginator = ssm_client.get_paginator("describe_instance_information")
    except Exception:
        return info_map

    chunk_size = 50
    id_list = list(instance_ids)
    for i in range(0, len(id_list), chunk_size):
        chunk = id_list[i : i + chunk_size]
        try:
            for page in paginator.paginate(Filters=[{"Key": "InstanceIds", "Values": chunk}]):
                for info in page.get("InstanceInformationList", []):
                    iid = info.get("InstanceId")
                    if iid in info_map:
                        info_map[iid]["ping"] = info.get("PingStatus", "Unknown")
                        info_map[iid]["platform"] = info.get("PlatformType", "")
                        info_map[iid]["agent_version"] = info.get("AgentVersion", "")
        except Exception:
            continue
    return info_map


def get_az_id_map(session: Any, region: str) -> dict[str, str]:
    """Return a dict mapping AZ name -> AZ ID (e.g. ``us-east-1a`` -> ``use1-az1``)."""
    try:
        ec2_client = make_client(session, "ec2", region_name=region)
        resp = ec2_client.describe_availability_zones(
            Filters=[{"Name": "region-name", "Values": [region]}]
        )
        return {az["ZoneName"]: az["ZoneId"] for az in resp.get("AvailabilityZones", [])}
    except Exception:
        return {}


def collect_instances(
    session: Any,
    region: str,
    az_map: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Collect all running EC2 instances from a session/region using client pagination."""
    ec2_client = make_client(session, "ec2", region_name=region)
    instances_list: list[dict[str, Any]] = []
    paginator = ec2_client.get_paginator("describe_instances")
    for page in paginator.paginate(
        Filters=[{"Name": "instance-state-name", "Values": ["running"]}]
    ):
        for res in page.get("Reservations", []):
            for inst_raw in res.get("Instances", []):
                instances_list.append(parse_instance_dict(inst_raw, az_map))
    return instances_list


def targeted_live_search(
    config: dict[str, Any],
    search_string: str,
    profile_filter: str | None = None,
    region_filter: str | None = None,
    show_status: bool = True,
    tag_filters: Any = None,
    platform_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Search for running instances live across configured AWS profiles/regions in parallel.

    Incrementally merges any found instances into the local cache.
    """
    configured_profiles = config.get("profiles", [])
    configured_regions = config.get("regions") or [resolve_default_region(config)]

    if profile_filter and profile_filter != "__ALL__":
        profiles = [profile_filter]
    else:
        profiles = list(configured_profiles) if configured_profiles else list(get_profiles())

    regions = [region_filter] if region_filter else list(configured_regions)
    targets = [(p, r) for p in profiles for r in regions]
    if not targets:
        return []

    plain_terms, inline_tags, inline_platform = extract_inline_filters(search_string)
    merged_tags = parse_tag_filters(list(tag_filters or []) + inline_tags)
    merged_platform = platform_filter or inline_platform

    def _search_target(p: str, r: str) -> list[dict[str, Any]]:
        def _execute_query(sess: boto3.Session) -> list[dict[str, Any]]:
            ec2 = make_client(sess, "ec2", region_name=r)
            paginator = ec2.get_paginator("describe_instances")
            filters: list[dict[str, Any]] = [{"Name": "instance-state-name", "Values": ["running"]}]

            if plain_terms and all(
                t.startswith("i-") and len(t) >= 10 and " " not in t for t in plain_terms
            ):
                filters.append({"Name": "instance-id", "Values": [f"*{t}*" for t in plain_terms]})
            for tag_key, tag_val in merged_tags:
                if tag_val is not None:
                    filters.append({"Name": f"tag:{tag_key}", "Values": [tag_val]})
                else:
                    filters.append({"Name": "tag-key", "Values": [tag_key]})

            matched: list[dict[str, Any]] = []
            for page in paginator.paginate(Filters=filters):
                for res in page.get("Reservations", []):
                    for inst_raw in res.get("Instances", []):
                        inst_parsed = parse_instance_dict(inst_raw)
                        if instance_matches(
                            inst_parsed,
                            search_string,
                            tag_filters=tag_filters,
                            platform_filter=merged_platform,
                        ):
                            inst_parsed["profile"] = p
                            inst_parsed["region"] = r
                            matched.append(inst_parsed)

            if matched:
                az_map = get_az_id_map(sess, r)
                ssm_info = get_ssm_info(sess, r, [m["id"] for m in matched])
                for m in matched:
                    if m.get("az_name") in az_map:
                        m["az_id"] = az_map[m["az_name"]]
                    info = ssm_info.get(m["id"], {})
                    m["ssm_ping"] = info.get("ping", "Unknown")
                    plat = normalize_platform(info.get("platform", ""))
                    if plat:
                        m["platform"] = plat
                    if info.get("agent_version"):
                        m["agent_version"] = info["agent_version"]
            return matched

        try:
            session = create_session(profile_name=p, region_name=r)
            return _execute_query(session)
        except Exception as exc:
            if is_auth_error(exc) and try_sso_login(p):
                try:
                    session = create_session(profile_name=p, region_name=r)
                    return _execute_query(session)
                except Exception:
                    return []
            return []

    found_instances: list[dict[str, Any]] = []
    max_workers = min(16, max(1, len(targets)))
    status_msg = (
        f"[cyan]Searching {len(targets)} AWS target(s) live in parallel for '{escape(search_string)}'…[/]"
        if search_string
        else f"[cyan]Searching {len(targets)} AWS target(s) live in parallel…[/]"
    )

    def _run() -> None:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_search_target, p, r) for p, r in targets]
            for fut in as_completed(futures):
                try:
                    res = fut.result()
                    if res:
                        found_instances.extend(res)
                except Exception:
                    pass

    if show_status:
        with console.status(status_msg):
            _run()
    else:
        _run()

    if found_instances:
        try:
            from ssmbox.cache import add_instances_to_cache

            add_instances_to_cache(found_instances)
        except Exception:
            pass

    return found_instances


def check_instance_alive(profile: str, region: str, instance_id: str) -> str | None:
    """Quick check if an instance is still running. Returns state string or None on error."""
    try:
        session = create_session(profile_name=profile, region_name=region)
        ec2 = make_client(session, "ec2", region_name=region)
        resp = ec2.describe_instance_status(
            InstanceIds=[instance_id],
            IncludeAllInstances=True,
        )
        statuses = resp.get("InstanceStatuses", [])
        if not statuses:
            return "terminated"
        return statuses[0].get("InstanceState", {}).get("Name", "unknown")
    except Exception:
        return None


def fetch_live_tags(
    instances: list[dict[str, Any]],
    session_factory: Any = None,
) -> dict[str, dict[str, str]]:
    """Fetch real-time tags from EC2 for instances (chunked <= 150 IDs per API call)."""
    groups: dict[tuple[str, str], list[str]] = {}
    for inst in instances:
        key = (str(inst.get("profile") or ""), str(inst.get("region") or ""))
        groups.setdefault(key, []).append(inst["id"])

    make_sess = session_factory or create_session
    tag_map: dict[str, dict[str, str]] = {}
    for (profile, region), ids in groups.items():
        try:
            session = make_sess(profile_name=profile, region_name=region)
            ec2 = make_client(session, "ec2", region_name=region)
            paginator = ec2.get_paginator("describe_tags")
            for idx in range(0, len(ids), TAG_FETCH_CHUNK_SIZE):
                chunk = ids[idx : idx + TAG_FETCH_CHUNK_SIZE]
                for page in paginator.paginate(
                    Filters=[
                        {"Name": "resource-id", "Values": chunk},
                        {"Name": "resource-type", "Values": ["instance"]},
                    ],
                ):
                    for tag in page.get("Tags", []):
                        rid = tag["ResourceId"]
                        tag_map.setdefault(rid, {})[tag["Key"]] = tag["Value"]
        except Exception as exc:
            console.print(f"[yellow]⚠ Failed to fetch tags for {escape(profile)}/{escape(region)}: {escape(str(exc))}[/]")
    return tag_map


def get_security_group_details(session: Any, region: str, instance_id: str) -> list[dict[str, Any]]:
    """Retrieve security groups for an instance and resolve prefix lists and referenced instances."""
    ec2_client = make_client(session, "ec2", region_name=region)

    try:
        inst_resp = ec2_client.describe_instances(InstanceIds=[instance_id])
    except Exception as exc:
        console.print(f"[red]✗ Failed to describe instance {escape(instance_id)}: {escape(str(exc))}[/]")
        return []

    sg_list: list[dict[str, Any]] = []
    for reservation in inst_resp.get("Reservations", []):
        for inst in reservation.get("Instances", []):
            sg_list = inst.get("SecurityGroups", [])

    sg_ids = [sg["GroupId"] for sg in sg_list]
    if not sg_ids:
        return []

    try:
        sg_resp = ec2_client.describe_security_groups(GroupIds=sg_ids)
    except Exception as exc:
        console.print(f"[red]✗ Failed to describe security groups {sg_ids}: {escape(str(exc))}[/]")
        return []

    prefix_list_cache: dict[str, tuple[str, list[str]]] = {}
    sg_instance_cache: dict[str, list[dict[str, str]]] = {}
    sg_name_cache: dict[str, str] = {}

    def _resolve_pl(pl_id: str) -> tuple[str, list[str]]:
        if pl_id in prefix_list_cache:
            return prefix_list_cache[pl_id]
        try:
            resp = ec2_client.describe_managed_prefix_lists(PrefixListIds=[pl_id])
            pl_name = "Unknown"
            for pl in resp.get("PrefixLists", []):
                pl_name = pl.get("PrefixListName", "Unknown")

            entries: list[str] = []
            paginator = ec2_client.get_paginator("get_managed_prefix_list_entries")
            for page in paginator.paginate(PrefixListId=pl_id):
                for entry in page.get("Entries", []):
                    if "Cidr" in entry:
                        entries.append(entry["Cidr"])
            prefix_list_cache[pl_id] = (pl_name, entries)
            return prefix_list_cache[pl_id]
        except Exception:
            try:
                resp = ec2_client.describe_prefix_lists(PrefixListIds=[pl_id])
                pl_name = "Unknown"
                cidrs: list[str] = []
                for pl in resp.get("PrefixLists", []):
                    pl_name = pl.get("PrefixListName", "Unknown")
                    if pl.get("Cidrs"):
                        cidrs = pl["Cidrs"]
                if not cidrs:
                    entries_resp = ec2_client.get_managed_prefix_list_entries(PrefixListId=pl_id)
                    cidrs = [
                        entry["Cidr"]
                        for entry in entries_resp.get("Entries", [])
                        if "Cidr" in entry
                    ]
                prefix_list_cache[pl_id] = (pl_name, cidrs)
                return prefix_list_cache[pl_id]
            except Exception:
                prefix_list_cache[pl_id] = ("Unknown", [])
                return prefix_list_cache[pl_id]

    def _resolve_sg_name(sg_id: str, default_name: str = "") -> str:
        if sg_id in sg_name_cache:
            return sg_name_cache[sg_id]
        if default_name and default_name not in ("N/A", "None", ""):
            sg_name_cache[sg_id] = default_name
            return default_name
        try:
            resp = ec2_client.describe_security_groups(GroupIds=[sg_id])
            for sg in resp.get("SecurityGroups", []):
                name = sg.get("GroupName", "Unknown")
                sg_name_cache[sg_id] = name
                return name
        except Exception:
            pass
        sg_name_cache[sg_id] = default_name or "Unknown"
        return default_name or "Unknown"

    def _resolve_sg_instances(ref_sg_id: str) -> list[dict[str, str]]:
        if ref_sg_id in sg_instance_cache:
            return sg_instance_cache[ref_sg_id]
        try:
            resp = ec2_client.describe_instances(
                Filters=[
                    {"Name": "instance.group-id", "Values": [ref_sg_id]},
                    {"Name": "instance-state-name", "Values": ["running"]},
                ]
            )
            instances: list[dict[str, str]] = []
            for reservation in resp.get("Reservations", []):
                for inst in reservation.get("Instances", []):
                    name = "N/A"
                    for tag in inst.get("Tags", []):
                        if tag["Key"] == "Name":
                            name = tag["Value"]
                            break
                    instances.append({
                        "id": inst["InstanceId"],
                        "name": name,
                        "ip": inst.get("PrivateIpAddress", "N/A"),
                    })
            sg_instance_cache[ref_sg_id] = instances
            return instances
        except Exception:
            sg_instance_cache[ref_sg_id] = []
            return []

    resolved_sgs: list[dict[str, Any]] = []
    for sg in sg_resp.get("SecurityGroups", []):
        sg_data: dict[str, Any] = {
            "id": sg["GroupId"],
            "name": sg["GroupName"],
            "description": sg.get("Description", ""),
            "vpc_id": sg.get("VpcId", ""),
            "ingress": [],
            "egress": [],
        }

        for rule_type in ("ingress", "egress"):
            permissions = sg.get("IpPermissions" if rule_type == "ingress" else "IpPermissionsEgress", [])
            for perm in permissions:
                proto = perm.get("IpProtocol", "all")
                if proto == "-1":
                    proto = "all"
                from_port = perm.get("FromPort")
                to_port = perm.get("ToPort")

                port_str = "all"
                if from_port is not None:
                    port_str = str(from_port) if from_port == to_port else f"{from_port}-{to_port}"

                for ip_range in perm.get("IpRanges", []):
                    sg_data[rule_type].append({
                        "proto": proto,
                        "ports": port_str,
                        "source_dest": ip_range.get("CidrIp", "N/A"),
                        "resolved": "",
                        "description": ip_range.get("Description", ""),
                    })

                for ipv6_range in perm.get("Ipv6Ranges", []):
                    sg_data[rule_type].append({
                        "proto": proto,
                        "ports": port_str,
                        "source_dest": ipv6_range.get("CidrIpv6", "N/A"),
                        "resolved": "",
                        "description": ipv6_range.get("Description", ""),
                    })

                for pl in perm.get("PrefixListIds", []):
                    pl_id = pl["PrefixListId"]
                    pl_name, cidrs = _resolve_pl(pl_id)
                    cidr_str = ", ".join(cidrs) if cidrs else "no cidrs"
                    sg_data[rule_type].append({
                        "proto": proto,
                        "ports": port_str,
                        "source_dest": pl_id,
                        "resolved": f"[bold magenta]{escape(pl_name)}[/] ({escape(cidr_str)})",
                        "description": pl.get("Description", ""),
                    })

                for pair in perm.get("UserIdGroupPairs", []):
                    ref_sg_id = pair["GroupId"]
                    ref_sg_name = _resolve_sg_name(ref_sg_id, pair.get("GroupName", ""))
                    instances = _resolve_sg_instances(ref_sg_id)
                    inst_details = [f"{escape(inst['name'])} ({escape(inst['ip'])})" for inst in instances]
                    resolved_str = f"[bold cyan]SG:[/] {escape(ref_sg_name)}"
                    if inst_details:
                        resolved_str += "\n[dim]Associated EC2s:[/] " + ", ".join(inst_details)
                    else:
                        resolved_str += "\n[dim]Associated EC2s:[/] [italic]None (running)[/]"

                    sg_data[rule_type].append({
                        "proto": proto,
                        "ports": port_str,
                        "source_dest": ref_sg_id,
                        "resolved": resolved_str,
                        "description": pair.get("Description", ""),
                    })

        resolved_sgs.append(sg_data)

    return resolved_sgs
