#!/usr/bin/env python3
"""Install the pinned Stable Audio 3 MLX Foley runtime outside the repository."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT))

from stable_audio_3_mlx import (  # noqa: E402
    DEPENDENCY_VERSIONS,
    INSTALLATION_SCHEMA_VERSION,
    MLX_VERSION,
    MODEL_LICENSE,
    PYTHON_VERSION,
    RUNTIME_REPOSITORY,
    RUNTIME_REVISION,
    WEIGHT_FILES,
    WEIGHT_REPOSITORY,
    WEIGHT_REVISION,
    StableAudio3Error,
    default_cache_root,
    installation_directory,
    load_installation,
    runtime_manifest_sha256,
    sha256_file,
)


MINIMUM_FREE_BYTES = 4 * 1024 ** 3
DEPENDENCIES = (
    *(f"{name}=={version}" for name, version in DEPENDENCY_VERSIONS.items()),
)


def require_command(name: str) -> str:
    command = shutil.which(name)
    if command is None:
        raise StableAudio3Error(f"required command not found: {name}")
    return command


def validate_host(cache_root: Path) -> None:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise StableAudio3Error("Stable Audio 3 MLX requires macOS on Apple Silicon")
    for command in ("git", "hf", "uv"):
        require_command(command)
    parent = cache_root.expanduser()
    while not parent.exists():
        parent = parent.parent
    free_bytes = shutil.disk_usage(parent).free
    if free_bytes < MINIMUM_FREE_BYTES:
        raise StableAudio3Error(
            f"setup requires at least 4 GiB free; found {free_bytes / 1024 ** 3:.1f} GiB"
        )


def run_logged(command: list[str], *, cwd: Path, log_path: Path,
               env: dict[str, str] | None = None) -> str:
    with log_path.open("a", encoding="utf-8") as log:
        log.write("+ " + " ".join(command) + "\n")
        log.flush()
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        log.write(result.stdout)
    if result.returncode != 0:
        raise StableAudio3Error(
            f"command failed with exit code {result.returncode}; see {log_path}"
        )
    return result.stdout.strip()


def clone_runtime(destination: Path, log_path: Path) -> Path:
    checkout = destination / "checkout"
    checkout.mkdir()
    git = require_command("git")
    run_logged([git, "init", "--quiet"], cwd=checkout, log_path=log_path)
    run_logged(
        [git, "remote", "add", "origin", RUNTIME_REPOSITORY],
        cwd=checkout,
        log_path=log_path,
    )
    run_logged(
        [git, "fetch", "--depth=1", "origin", RUNTIME_REVISION],
        cwd=checkout,
        log_path=log_path,
    )
    run_logged(
        [git, "checkout", "--detach", "--force", "FETCH_HEAD"],
        cwd=checkout,
        log_path=log_path,
    )
    revision = run_logged(
        [git, "rev-parse", "HEAD"], cwd=checkout, log_path=log_path
    )
    if revision != RUNTIME_REVISION:
        raise StableAudio3Error(
            f"runtime revision mismatch: expected {RUNTIME_REVISION}, got {revision}"
        )
    source = checkout / "optimized" / "mlx"
    for relative in ("scripts/sa3_mlx.py", "requirements.txt", "models/defs"):
        if not (source / relative).exists():
            raise StableAudio3Error(f"pinned runtime is missing {relative}")
    return source


def download_weights(workspace: Path, log_path: Path) -> Path:
    command = [
        require_command("hf"),
        "download",
        WEIGHT_REPOSITORY,
        "--revision",
        WEIGHT_REVISION,
    ]
    for path in WEIGHT_FILES:
        command.extend(("--include", path))
    command.extend(("--max-workers", "1", "--format", "quiet"))
    env = dict(os.environ)
    env["HF_HUB_DISABLE_XET"] = "1"
    env.pop("HF_HUB_DISABLE_PROGRESS_BARS", None)
    output = run_logged(command, cwd=workspace, log_path=log_path, env=env)
    candidates = [Path(line) for line in output.splitlines() if line.startswith("/")]
    if not candidates:
        raise StableAudio3Error("hf download did not report a snapshot directory")
    snapshot = candidates[-1]
    for relative in WEIGHT_FILES:
        if not (snapshot / relative).is_file():
            raise StableAudio3Error(f"downloaded snapshot is missing {relative}")
    return snapshot


def dependency_versions(python: Path, runtime: Path, log_path: Path) -> dict[str, str]:
    script = (
        "import importlib.metadata, json; "
        "print(json.dumps({name: importlib.metadata.version(name) for name in "
        "['mlx','numpy','sentencepiece','huggingface_hub','soundfile']}))"
    )
    output = run_logged(
        [str(python), "-c", script], cwd=runtime, log_path=log_path
    )
    return json.loads(output.splitlines()[-1])


def copy_runtime_source(source: Path, destination: Path) -> None:
    def ignored(directory: str, names: list[str]) -> set[str]:
        path = Path(directory)
        result = {name for name in names if name == "__pycache__"}
        if path == source:
            result.update(name for name in names if name in {".venv", "output"})
        if path == source / "models":
            result.update(name for name in names if name == "mlx")
        return result

    shutil.copytree(source, destination, ignore=ignored)


def publish_installation(cache_root: Path) -> Path:
    cache_root.mkdir(parents=True, exist_ok=True)
    target = installation_directory(cache_root)
    log_path = cache_root / f"setup-{RUNTIME_REVISION[:12]}.log"
    log_path.write_text("", encoding="utf-8")
    workspace = Path(tempfile.mkdtemp(prefix=".sa3-build-", dir=cache_root))
    staging = Path(tempfile.mkdtemp(prefix=".sa3-install-", dir=cache_root))
    backup = target.with_name(target.name + ".previous")
    try:
        source = clone_runtime(workspace, log_path)
        runtime = staging / "runtime"
        copy_runtime_source(source, runtime)
        uv = require_command("uv")
        run_logged(
            [uv, "venv", "--seed", "--python", PYTHON_VERSION, str(runtime / ".venv")],
            cwd=runtime,
            log_path=log_path,
        )
        python = runtime / ".venv" / "bin" / "python"
        run_logged(
            [uv, "pip", "install", "--python", str(python), *DEPENDENCIES],
            cwd=runtime,
            log_path=log_path,
        )
        snapshot = download_weights(workspace, log_path)
        weights_dir = runtime / "models" / "mlx"
        weights_dir.mkdir(parents=True)
        weights = []
        for relative in WEIGHT_FILES:
            source_weight = (snapshot / relative).resolve()
            target_weight = weights_dir / Path(relative).name
            target_weight.symlink_to(source_weight)
            weights.append({
                "path": target_weight.name,
                "size": source_weight.stat().st_size,
                "sha256": sha256_file(source_weight),
            })
        versions = dependency_versions(python, runtime, log_path)
        python_version = run_logged(
            [str(python), "-c", "import platform; print(platform.python_version())"],
            cwd=runtime,
            log_path=log_path,
        ).splitlines()[-1]
        manifest = {
            "schema_version": INSTALLATION_SCHEMA_VERSION,
            "installed_at": datetime.now(timezone.utc).isoformat(),
            "model_terms_accepted_at": datetime.now(timezone.utc).isoformat(),
            "platform": sys.platform,
            "architecture": platform.machine(),
            "runtime": "runtime",
            "python": "runtime/.venv/bin/python",
            "python_version": python_version,
            "mlx_version": versions["mlx"],
            "dependencies": versions,
            "runtime_repository": RUNTIME_REPOSITORY,
            "runtime_revision": RUNTIME_REVISION,
            "runtime_manifest_sha256": runtime_manifest_sha256(runtime),
            "weight_repository": WEIGHT_REPOSITORY,
            "weight_revision": WEIGHT_REVISION,
            "weight_bundle": "sm-sfx/same-s/t5gemma",
            "weights": weights,
            "model_license": MODEL_LICENSE,
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        if backup.exists():
            shutil.rmtree(backup)
        if target.exists():
            os.replace(target, backup)
        try:
            os.replace(staging, target)
        except BaseException:
            if backup.exists() and not target.exists():
                os.replace(backup, target)
            raise
        if backup.exists():
            shutil.rmtree(backup)
        load_installation(cache_root)
        return target
    except BaseException:
        print(f"Setup log preserved at: {log_path}", file=sys.stderr)
        raise
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Install the pinned Stable Audio 3 MLX sm-sfx runtime."
    )
    parser.add_argument("--accept-model-terms", action="store_true")
    parser.add_argument("--check-installation", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--cache-root", type=Path, default=default_cache_root())
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.check_installation:
        installation = load_installation(args.cache_root)
        print(f"Stable Audio 3 MLX installation valid: {installation.root}")
        return 0
    validate_host(args.cache_root)
    print(f"Runtime revision: {RUNTIME_REVISION}")
    print(f"Weight revision: {WEIGHT_REVISION}")
    print(f"Installation target: {installation_directory(args.cache_root)}")
    if args.validate_only:
        try:
            installation = load_installation(args.cache_root)
        except StableAudio3Error:
            print("Installed runtime: not present or invalid")
        else:
            print(f"Installed runtime valid: {installation.root}")
        print("Offline preflight passed; no files were downloaded or installed.")
        return 0
    if not args.accept_model_terms:
        raise StableAudio3Error(
            "model setup requires explicit acceptance of the Stability AI "
            "Community License: --accept-model-terms"
        )
    installation = publish_installation(args.cache_root.resolve())
    print(f"Stable Audio 3 MLX installation ready: {installation}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except StableAudio3Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc