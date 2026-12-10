"""Offline verification of source CLI and isolated root/split pip installs."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from conftest import REPO_ROOT, clean_offline_env


def _mcp_handshake_cmd(argv, *, cwd, env):
    payload = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        + "\n"
    )
    proc = subprocess.run(
        argv,
        cwd=str(cwd),
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=20,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    assert proc.stderr == "", f"Expected empty stderr, got: {proc.stderr!r}"
    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert [item["id"] for item in responses] == [1, 2]
    assert responses[0]["result"]["protocolVersion"] == "2025-06-18"
    tools = responses[1]["result"]["tools"]
    assert len(tools) == 30
    return tools


def _find_site_packages(prefix_dir):
    hits = list(Path(prefix_dir).rglob("agent_knowledge_local"))
    assert hits, f"Could not find installed agent_knowledge_local under {prefix_dir}"
    return hits[0].parent


def test_source_cli_smoke_offline(tmp_path):
    env = clean_offline_env(
        {
            "PYTHONPATH": os.pathsep.join(
                [str(REPO_ROOT / "packages" / "shared-contracts"), str(REPO_ROOT / "packages" / "local-execution")]
            )
        }
    )
    for subcmd in (["--help"], ["schedule", "--help"], ["coordinate", "--help"]):
        res = subprocess.run(
            [sys.executable, "-m", "agent_knowledge_local", *subcmd],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        assert res.returncode == 0, res.stderr

    methods_res = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--state", str(tmp_path / "m.sqlite"), "methods"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert methods_res.returncode == 0, methods_res.stderr
    assert len(json.loads(methods_res.stdout)) == 30


@pytest.mark.parametrize(
    ("variant", "targets"),
    [
        ("root", [str(REPO_ROOT)]),
        (
            "split",
            [
                str(REPO_ROOT / "packages" / "shared-contracts"),
                str(REPO_ROOT / "packages" / "local-execution"),
            ],
        ),
    ],
)
def test_isolated_offline_pip_installs(tmp_path, variant, targets):
    assert importlib.util.find_spec("setuptools") is not None, (
        "setuptools>=68 is an explicit build prerequisite for offline --no-build-isolation installs"
    )
    prefix = tmp_path / f"prefix-{variant}"
    install_res = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-build-isolation",
            "--no-deps",
            "--prefix",
            str(prefix),
            *targets,
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        env=clean_offline_env(),
        timeout=60,
    )
    assert install_res.returncode == 0, install_res.stderr

    site_packages = _find_site_packages(prefix)
    isolated_env = clean_offline_env(
        {
            "PYTHONNOUSERSITE": "1",
            "PYTHONPATH": str(site_packages),
        }
    )

    _mcp_handshake_cmd(
        [sys.executable, "-m", "agent_knowledge_local", "--state", str(tmp_path / f"{variant}.sqlite"), "mcp"],
        cwd=tmp_path,
        env=isolated_env,
    )

    scripts_dir = prefix / ("Scripts" if os.name == "nt" else "bin")
    exe_name = "ak-local.exe" if os.name == "nt" else "ak-local"
    exe_path = scripts_dir / exe_name
    assert exe_path.is_file(), f"Missing console entrypoint at {exe_path}"
    help_res = subprocess.run(
        [str(exe_path), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=isolated_env,
        timeout=15,
    )
    assert help_res.returncode == 0, help_res.stderr
