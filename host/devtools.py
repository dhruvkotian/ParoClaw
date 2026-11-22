"""Fixed-profile, approval-gated Arduino development operations.

No operation accepts a shell command. Arduino CLI arguments are assembled from
strict allowlists and run without a shell, under bounded timeouts.
"""
from __future__ import annotations

import json
import ipaddress
import os
import re
import selectors
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
ARDUINO = os.environ.get("ARDUINO_CLI", "arduino-cli")
WORKSPACE = Path(os.environ.get("PAROCLAW_FIRMWARE_DIR", ROOT.parent / "firmware")).resolve()
STATE_DIR = Path(os.environ.get("PAROCLAW_DEV_STATE", ROOT / "data" / "development")).resolve()
PENDING_DIR = STATE_DIR / "pending"
APPROVED_DIR = STATE_DIR / "approved"
MAX_QUERY = 80
MAX_RESULTS = 8
MAX_FILE_BYTES = 96 * 1024
MAX_DIFF_BYTES = 32 * 1024
APPROVAL_LOCK = threading.Lock()
JOB_LOCK = threading.Lock()
OTA_JOBS: dict[str, dict[str, Any]] = {}
SKETCH_NAME = "Paroclaw_v2.3ds"
SKETCH_FILE = f"{SKETCH_NAME}.ino"
# Sources the web UI may read or propose a diff against. config.h/secrets are
# deliberately excluded.
READABLE_SOURCES = {SKETCH_FILE, "ToolTypes.h", "SearchCandidate.h",
                    "SensorCatalog.h", "LoraProbe.h"}
PROFILES = {
    "4mb": {
        "fqbn": "esp32:esp32:esp32s3:FlashSize=4M,PSRAM=enabled,PartitionScheme=custom,CDCOnBoot=cdc",
        "partitions": "partitions_4mb.csv", "slot_bytes": 0x180000,
        "label": "ESP32-S3 4 MB flash profile",
    },
    "n16r8": {
        # Matches the USB profile: the DevKit talks over its CH340 UART bridge,
        # so USB CDC on boot must stay off for Serial output to appear.
        "fqbn": "esp32:esp32:esp32s3:FlashSize=16M,PSRAM=opi,PartitionScheme=custom,CDCOnBoot=default",
        "partitions": "partitions_16mb.csv", "slot_bytes": 0x500000,
        "label": "ESP32-S3 DevKit N16/R8 (16 MB flash, 8 MB OPI PSRAM)",
    },
}


def _run(args: list[str], *, timeout: int = 30, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=timeout, check=False,
                          env={**os.environ, "NO_COLOR": "1"})


def _cli_config() -> Path:
    """Use an isolated per-project library directory, sharing only the installed core/cache."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    data = Path(os.environ.get("ARDUINO_DATA_DIR", Path.home() / ".arduino15")).resolve()
    downloads = data / "staging"
    user = WORKSPACE / "libraries"
    config = STATE_DIR / "arduino-cli.yaml"
    config.write_text(
        "directories:\n"
        f"  data: {json.dumps(str(data))}\n"
        f"  downloads: {json.dumps(str(downloads))}\n"
        f"  user: {json.dumps(str(user))}\n"
    )
    return config


def get_target_config() -> dict[str, str]:
    path = STATE_DIR / "target.json"
    try:
        saved = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        saved = {}
    host = str(saved.get("host") or os.environ.get("PAROCLAW_DEVICE_URL", "http://192.168.0.226"))
    host = host.removeprefix("http://").removeprefix("https://").rstrip("/")
    profile = str(saved.get("profile") or os.environ.get("PAROCLAW_DEVICE_PROFILE", "4mb")).lower()
    return {"host": host, "profile": profile if profile in PROFILES else "4mb"}


def set_target_config(host: str, profile: str) -> dict[str, Any]:
    host = host.strip().removeprefix("http://").removeprefix("https://").rstrip("/")
    if profile not in PROFILES:
        return {"ok": False, "result": "Select the 4mb or n16r8 target profile."}
    if ":" in host or "/" in host or not host:
        return {"ok": False, "result": "Enter a LAN IPv4 address (no scheme, port, or path), or a .local hostname."}
    try:
        address = ipaddress.ip_address(host)
        if not isinstance(address, ipaddress.IPv4Address) or not address.is_private or address.is_loopback or address.is_link_local:
            return {"ok": False, "result": "Target must be a private IPv4 LAN address."}
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.local", host, re.I):
            return {"ok": False, "result": "Target must be a private IPv4 LAN address or .local hostname."}
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / "target.json"
    tmp = STATE_DIR / "target.json.tmp"
    tmp.write_text(json.dumps({"host": host, "profile": profile}, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return {"ok": True, "target": {"host": host, "profile": profile},
            "result": f"OTA target saved as {host} ({profile}). This does not flash or probe the device."}


def target_url() -> str:
    return "http://" + get_target_config()["host"]


def registry_search(query: str) -> dict[str, Any]:
    query = query.strip()
    if not query or len(query) > MAX_QUERY or any(ord(c) < 32 for c in query):
        return {"ok": False, "result": "Search query must be 1–80 printable characters."}
    try:
        proc = _run([ARDUINO, "lib", "search", "--json", query], timeout=40)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "result": f"Arduino Registry search failed: {exc}"}
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"ok": False, "result": f"Registry returned invalid JSON: {proc.stderr[-1000:]}"}
    if proc.returncode or payload.get("status") != "success":
        return {"ok": False, "result": (proc.stderr or proc.stdout)[-1500:]}
    results = []
    for lib in payload.get("libraries", [])[:MAX_RESULTS]:
        latest = lib.get("latest") or {}
        results.append({
            "name": lib.get("name", ""), "author": latest.get("author", ""),
            "version": latest.get("version", ""), "sentence": latest.get("sentence", ""),
            "website": latest.get("website", ""), "architectures": latest.get("architectures", []),
            "dependencies": [x.get("name", "") for x in latest.get("dependencies", [])],
            "available_versions": lib.get("available_versions", [])[:20],
        })
    return {"ok": True, "result": json.dumps(results, ensure_ascii=False)}


def propose_library_install(name: str, version: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9 _.-]{1,80}", name) or not re.fullmatch(r"\d+\.\d+\.\d+[A-Za-z0-9.-]*", version):
        return {"ok": False, "result": "Invalid library name or pinned version."}
    # Confirm the exact name/version exists in the Arduino Registry before staging.
    search = registry_search(name)
    if not search.get("ok"):
        return search
    matches = json.loads(search["result"])
    match = next((lib for lib in matches if lib["name"].casefold() == name.casefold()), None)
    if not match or (version != match["version"] and version not in match["available_versions"]):
        return {"ok": False, "result": "That exact library/version was not found in the Arduino Registry search results."}
    return _create_pending("library_install", {"name": match["name"], "version": version,
                                                 "registry": "Arduino Library Registry"})


def _create_pending(kind: str, details: dict[str, Any], content: str = "") -> dict[str, Any]:
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    ident = secrets.token_hex(8)
    record = {"id": ident, "kind": kind, "details": details, "created": int(time.time()), "status": "pending"}
    (PENDING_DIR / f"{ident}.json").write_text(json.dumps(record, indent=2))
    if content:
        (PENDING_DIR / f"{ident}.diff").write_text(content)
    return {"ok": True, "result": f"Created pending {kind} approval {ident}: {json.dumps(details)}. No changes executed; review and approve it in the web UI."}


def list_pending() -> list[dict[str, Any]]:
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    result = []
    for path in sorted(PENDING_DIR.glob("*.json")):
        try:
            item = json.loads(path.read_text())
            if item.get("status") == "pending":
                patch_path = PENDING_DIR / f"{item['id']}.diff"
                item["patch"] = patch_path.read_text()[:MAX_DIFF_BYTES] if patch_path.is_file() else ""
                result.append(item)
        except (OSError, json.JSONDecodeError, KeyError):
            continue
    return result


def read_firmware_source(filename: str, start_line: int = 1, line_count: int = 200) -> dict[str, Any]:
    if filename not in READABLE_SOURCES:
        return {"ok": False, "result": f"Readable sources are limited to: {', '.join(sorted(READABLE_SOURCES))}."}
    if type(start_line) is not int or type(line_count) is not int or start_line < 1 or not 1 <= line_count <= 300:
        return {"ok": False, "result": "Use a positive line number and a line count from 1 to 300."}
    path = WORKSPACE / filename
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return {"ok": False, "result": "Source file exceeds the configured size limit."}
        lines = path.read_text(errors="replace").splitlines()
    except OSError as exc:
        return {"ok": False, "result": f"Firmware workspace unavailable ({WORKSPACE}): {exc}"}
    selected = lines[start_line - 1:start_line - 1 + line_count]
    numbered = "\n".join(f"{n}: {line}" for n, line in enumerate(selected, start_line))
    return {"ok": True, "result": f"{filename} lines {start_line}–{start_line + len(selected) - 1} of {len(lines)}:\n{numbered}"}


def propose_firmware_edit(filename: str, unified_diff: str, summary: str) -> dict[str, Any]:
    if filename not in READABLE_SOURCES:
        return {"ok": False, "result": f"Edits are limited to: {', '.join(sorted(READABLE_SOURCES))}; secrets/config files are not editable."}
    if not isinstance(unified_diff, str) or not unified_diff.startswith("--- a/") or len(unified_diff.encode()) > MAX_DIFF_BYTES:
        return {"ok": False, "result": "Provide a unified diff under 32 KiB beginning with --- a/<file>."}
    # Reject path traversal, multi-file patches, and any target other than filename.
    headers = re.findall(r"^(?:---|\+\+\+) [ab]/([^\s]+)", unified_diff, re.M)
    if len(headers) != 2 or any(Path(x).name != filename or "/" in x or "\\" in x for x in headers):
        return {"ok": False, "result": "Diff must modify exactly the selected single firmware file, with no path components."}
    if not re.fullmatch(r"[\w .,:;()/-]{1,240}", summary):
        return {"ok": False, "result": "Edit summary may contain only plain printable text (max 240 characters)."}
    return _create_pending("firmware_edit", {"filename": filename, "summary": summary}, unified_diff)


def approve_pending(ident: str, progress: Any = None) -> dict[str, Any]:
    # A slow OTA request must not be run twice by double-clicks/retries.
    with APPROVAL_LOCK:
        return _approve_pending_locked(ident, progress)


def _approve_pending_locked(ident: str, progress: Any = None) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{16}", ident):
        return {"ok": False, "result": "Invalid approval ID."}
    path = PENDING_DIR / f"{ident}.json"
    try:
        record = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"ok": False, "result": "Pending approval not found."}
    if record.get("status") != "pending":
        return {"ok": False, "result": "Approval is no longer pending."}
    APPROVED_DIR.mkdir(parents=True, exist_ok=True)
    if record["kind"] == "library_install":
        lib = record["details"]
        proc = _run([ARDUINO, "--config-file", str(_cli_config()), "lib", "install", "--no-deps", "--no-overwrite",
                     f"{lib['name']}@{lib['version']}"], timeout=180)
        if proc.returncode:
            return {"ok": False, "result": f"Pinned Registry install failed: {(proc.stderr or proc.stdout)[-2000:]}"}
        outcome = (proc.stdout or "Install completed")[-2000:]
    elif record["kind"] == "firmware_edit":
        if not WORKSPACE.is_dir():
            return {"ok": False, "result": f"Firmware workspace is not provisioned ({WORKSPACE}). Nothing changed."}
        filename = record["details"]["filename"]
        source = WORKSPACE / filename
        patchfile = PENDING_DIR / f"{ident}.diff"
        if not source.is_file() or source.stat().st_size > MAX_FILE_BYTES:
            return {"ok": False, "result": "Approved source file is missing or too large; nothing changed."}
        patch_tool = shutil.which("patch")
        if not patch_tool:
            return {"ok": False, "result": "The standard patch utility is unavailable; nothing changed."}
        diff_text = patchfile.read_text()
        # The exact basename is enforced again immediately before applying.
        headers = re.findall(r"^(?:---|\+\+\+) [ab]/([^\s]+)", diff_text, re.M)
        if len(headers) != 2 or any(x != filename for x in headers):
            return {"ok": False, "result": "Diff target validation failed; nothing changed."}
        check = subprocess.run([patch_tool, "--batch", "--forward", "--dry-run", "-p1", "--input", str(patchfile)],
                               cwd=WORKSPACE, text=True, capture_output=True, timeout=10, check=False)
        if check.returncode:
            return {"ok": False, "result": f"Patch does not apply cleanly; nothing changed: {(check.stderr or check.stdout)[-1000:]}"}
        backup = APPROVED_DIR / f"{filename}.{int(time.time())}.bak"
        shutil.copy2(source, backup)
        apply = subprocess.run([patch_tool, "--batch", "--forward", "-p1", "--input", str(patchfile)],
                               cwd=WORKSPACE, text=True, capture_output=True, timeout=10, check=False)
        if apply.returncode:
            shutil.copy2(backup, source)
            return {"ok": False, "result": f"Patch failed and original was restored: {(apply.stderr or apply.stdout)[-1000:]}"}
        outcome = f"Approved edit applied to {filename}. Original backup: {backup.name}. Compile before OTA."
    elif record["kind"] == "ota_deploy":
        result = deploy_approved_ota(ident, record, progress=progress)
        if not result.get("ok"):
            return result
        outcome = result["result"]
    else:
        return {"ok": False, "result": "Unsupported pending operation."}
    record["status"] = "approved"
    record["approved"] = int(time.time())
    (APPROVED_DIR / path.name).write_text(json.dumps(record, indent=2))
    path.unlink(missing_ok=True)
    (PENDING_DIR / f"{ident}.diff").unlink(missing_ok=True)
    return {"ok": True, "result": outcome}


def get_ota_job(ident: str) -> dict[str, Any] | None:
    with JOB_LOCK:
        job = OTA_JOBS.get(ident)
        return dict(job) if job else None


def start_ota_approval(ident: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{16}", ident):
        return {"ok": False, "result": "Invalid approval ID."}
    try:
        record = json.loads((PENDING_DIR / f"{ident}.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {"ok": False, "result": "Pending approval not found."}
    if record.get("kind") != "ota_deploy" or record.get("status") != "pending":
        return {"ok": False, "result": "This is not a pending OTA approval."}
    with JOB_LOCK:
        current = OTA_JOBS.get(ident)
        if current:
            return {"ok": True, "job_id": ident, "status": current["status"], "message": current["message"]}
        OTA_JOBS[ident] = {"job_id": ident, "status": "queued", "percent": 0,
                           "stage": "queued", "message": "OTA upload queued", "updated": int(time.time())}
    worker = threading.Thread(target=_run_ota_job, args=(ident,), name=f"paro-ota-{ident}", daemon=True)
    worker.start()
    return {"ok": True, "job_id": ident, "status": "queued", "message": "OTA upload queued"}


def _update_ota_job(ident: str, *, status: str | None = None, percent: int | None = None,
                    stage: str | None = None, message: str | None = None, result: str | None = None) -> None:
    with JOB_LOCK:
        job = OTA_JOBS.setdefault(ident, {"job_id": ident, "percent": 0})
        if status is not None: job["status"] = status
        if percent is not None: job["percent"] = max(0, min(100, int(percent)))
        if stage is not None: job["stage"] = stage
        if message is not None: job["message"] = message[:500]
        if result is not None: job["result"] = result[:3000]
        job["updated"] = int(time.time())


def _run_ota_job(ident: str) -> None:
    _update_ota_job(ident, status="running", stage="preparing", percent=2,
                    message="Verifying build and target configuration")

    def progress(percent: int, stage: str, message: str) -> None:
        _update_ota_job(ident, status="running", percent=percent, stage=stage, message=message)

    try:
        result = approve_pending(ident, progress=progress)
        if result.get("ok"):
            _update_ota_job(ident, status="complete", percent=100, stage="complete",
                            message="OTA operation finished", result=str(result.get("result", "")))
        else:
            _update_ota_job(ident, status="failed", stage="failed",
                            message=str(result.get("result", "OTA operation failed")),
                            result=str(result.get("result", "")))
    except Exception as exc:
        _update_ota_job(ident, status="failed", stage="failed",
                        message=f"OTA operation failed: {type(exc).__name__}",
                        result="Approval failed; inspect the service logs and device before retrying.")


def compile_firmware(profile: str) -> dict[str, Any]:
    if profile not in PROFILES:
        return {"ok": False, "result": "Select one of the fixed profiles: 4mb or n16r8."}
    selected = PROFILES[profile]
    cli = shutil.which(ARDUINO)
    if not cli or not WORKSPACE.is_dir():
        return {"ok": False, "result": f"Build unavailable: Arduino CLI or firmware workspace missing ({WORKSPACE})."}
    required = [SKETCH_FILE, "ToolTypes.h", "SearchCandidate.h", "SensorCatalog.h",
                "LoraProbe.h", "config.h", selected["partitions"]]
    missing = [name for name in required if not (WORKSPACE / name).is_file()]
    if missing:
        return {"ok": False, "result": f"Build workspace missing required files: {', '.join(missing)}"}
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    build_id = secrets.token_hex(8)
    build_root = STATE_DIR / "builds" / build_id
    sketch = build_root / SKETCH_NAME
    sketch.mkdir(parents=True)
    for name in required:
        shutil.copy2(WORKSPACE / name, sketch / ("partitions.csv" if name == selected["partitions"] else name))
    build_path = build_root / "build"
    try:
        proc = _run([cli, "--config-file", str(_cli_config()), "compile", "--fqbn", selected["fqbn"],
                     "--libraries", str(WORKSPACE / "libraries"),
                     "--libraries", str(WORKSPACE / "libraries" / "libraries"),
                     "--build-path", str(build_path), str(sketch)], timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "result": f"Compile failed to run: {exc}"}
    output = (proc.stdout + "\n" + proc.stderr)[-5000:]
    if proc.returncode:
        return {"ok": False, "result": f"Compile failed:\n{output}"}
    bins = list(build_path.glob("*.ino.bin"))
    if not bins:
        return {"ok": False, "result": f"Compile returned success but firmware image was not found.\n{output}"}
    size = bins[0].stat().st_size
    if size > selected["slot_bytes"]:
        return {"ok": False, "result": f"Image is {size} bytes, exceeding the {selected['slot_bytes']}-byte OTA app slot for {profile}.\n{output}"}
    result = {"build_id": build_id, "profile": profile, "profile_label": selected["label"],
              "image_bytes": size, "slot_bytes": selected["slot_bytes"],
              "workspace": str(WORKSPACE), "build_dir": str(build_path), "image": str(bins[0]), "status": "compiled"}
    (build_root / "result.json").write_text(json.dumps(result, indent=2))
    target_profile = get_target_config()["profile"]
    ota_note = ""
    if target_profile == profile:
        _create_pending("ota_deploy", {"build_id": build_id, "profile": profile, "image_bytes": size,
                                        "device": target_url(),
                                        "message": f"Firmware compiled for {selected['label']} and fits its OTA app slot."})
        ota_note = " A separate OTA approval is pending; no firmware has been uploaded."
    else:
        ota_note = f" No OTA approval was created because configured target profile is {target_profile}; only matching-profile images may be deployed."
    return {"ok": True, "result": f"Build {build_id} compiled for {selected['label']}: {size}/{selected['slot_bytes']} bytes.{ota_note}\n{output}"}


def _run_upload_with_progress(args: list[str], progress: Any = None) -> tuple[int, str]:
    """Run Arduino upload while parsing percentage messages from its live output."""
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
                               env={**os.environ, "NO_COLOR": "1"})
    tail = ""
    reported = -1
    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    deadline = time.monotonic() + 180
    try:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(args, 180, output=tail)
            ready = selector.select(timeout=min(1.0, max(0.0, deadline - time.monotonic())))
            if not ready:
                if process.poll() is not None:
                    break
                continue
            # Popen(bufsize=0) exposes a raw FileIO stream, so use os.read rather
            # than read1(), which is only available on buffered streams.
            chunk = os.read(process.stdout.fileno(), 256)
            if not chunk:
                break
            text = chunk.decode("utf-8", errors="replace")
            tail = (tail + text)[-2000:]
            percentages = [int(value) for value in re.findall(r"(?<!\d)(\d{1,3})\s*%", tail)]
            if percentages:
                upload_percent = max(0, min(100, max(percentages)))
                if upload_percent != reported:
                    reported = upload_percent
                    if progress:
                        overall = 8 + int(upload_percent * 0.78)
                        progress(overall, "uploading", f"Uploading firmware: {upload_percent}%")
            elif progress and "uploading" not in tail.lower():
                progress(8, "connecting", "Connecting to ESP32 and authenticating")
        return process.wait(), tail
    except BaseException:
        # Do not abandon an uploader if progress handling fails or times out.
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        raise
    finally:
        selector.close()
        process.stdout.close()


def _espota_script(build_root: Path, build: dict[str, Any]) -> Path | None:
    """Find the selected ESP32 platform's OTA uploader without CLI port discovery."""
    candidates: list[Path] = []
    build_dir = Path(str(build.get("build_dir", build_root / "build")))
    try:
        options = json.loads((build_dir / "build.options.json").read_text())
        folders = str(options.get("hardwareFolders", "")).split(",")
        candidates.extend(Path(folder) / "tools" / "espota.py" for folder in folders if folder)
    except (OSError, json.JSONDecodeError, TypeError):
        pass

    package_root = Path.home() / ".arduino15" / "packages" / "esp32" / "hardware" / "esp32"
    candidates.extend(package_root.glob("*/tools/espota.py"))
    return next((path.resolve() for path in candidates if path.is_file()), None)


def deploy_approved_ota(ident: str, record: dict[str, Any], progress: Any = None) -> dict[str, Any]:
    details = record.get("details", {})
    build_id = details.get("build_id", "")
    if not re.fullmatch(r"[a-f0-9]{16}", build_id):
        return {"ok": False, "result": "Invalid build ID."}
    build_root = STATE_DIR / "builds" / build_id
    try:
        build = json.loads((build_root / "result.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {"ok": False, "result": "Build artifact metadata not found."}
    profile = build.get("profile")
    selected = PROFILES.get(profile)
    target_config = get_target_config()
    if not selected or target_config["profile"] != profile:
        return {"ok": False, "result": "Build profile does not match the configured target hardware; upload cancelled."}
    image = Path(build.get("image", "")).resolve()
    if not image.is_file() or build.get("status") != "compiled" or image.stat().st_size != build.get("image_bytes") or image.stat().st_size > selected["slot_bytes"]:
        return {"ok": False, "result": "Build artifact verification failed; upload cancelled."}
    config = WORKSPACE / "config.h"
    text = config.read_text(errors="replace")
    match = re.search(r'^\s*#define\s+AGENT_OTA_PASSWORD\s+"([^"\r\n]+)"', text, re.M)
    if not match:
        return {"ok": False, "result": "AGENT_OTA_PASSWORD missing from firmware config; upload cancelled."}
    target = target_config["host"]
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", target):
        return {"ok": False, "result": "Configured device address is invalid; upload cancelled."}
    uploader = _espota_script(build_root, build)
    if uploader is None:
        return {"ok": False, "result": "ESP32 OTA uploader espota.py was not found; upload cancelled."}
    # Arduino CLI's network protocol requires discovery metadata for an IP port.
    # Invoke the ESP32 platform uploader directly to use the configured IP.
    if progress:
        progress(8, "connecting", f"Connecting to {target} and authenticating OTA")
    try:
        returncode, upload_output = _run_upload_with_progress(
            [sys.executable, str(uploader), "--progress", "--ip", target, "--port", "3232",
             "--auth", match.group(1), "--file", str(image)],
            progress=progress)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "result": f"OTA upload could not start: {exc}"}
    if returncode:
        return {"ok": False, "result": f"OTA upload failed:\n{upload_output[-2500:]}"}
    import urllib.request
    token = os.environ.get("PAROCLAW_DEVICE_TOKEN", "")
    last_error = "device did not return a healthy response"
    if progress:
        progress(88, "rebooting", "Upload complete; waiting for the ESP32 to reboot")
    # OTA reboot can take longer than a fixed sleep. Poll with short requests,
    # but never re-upload just because this health check is delayed.
    for attempt in range(18):
        if attempt:
            time.sleep(3)
        if progress:
            progress(90 + int(attempt * 9 / 18), "health_check", f"Checking device health ({attempt + 1}/18)")
        try:
            request = urllib.request.Request(target_url() + "/api/v1/status",
                                             headers={"Authorization": "Bearer " + token})
            with urllib.request.urlopen(request, timeout=3) as response:
                health = json.loads(response.read().decode())
            if health.get("ok"):
                return {"ok": True, "result": f"OTA upload completed and device health check passed: {json.dumps(health)[:2500]}"}
            last_error = "device API returned ok=false"
        except Exception as exc:
            last_error = str(exc)
    # Upload already returned success: finalize approval to avoid an accidental
    # duplicate flash. The board should be inspected manually if it stays offline.
    return {"ok": True, "result": f"OTA upload command completed, but authenticated health verification did not succeed after 54 seconds ({last_error}). Do not retry this approval; inspect the device/Serial Monitor and create a new build approval only if needed."}


def reject_pending(ident: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{16}", ident):
        return {"ok": False, "result": "Invalid approval ID."}
    path = PENDING_DIR / f"{ident}.json"
    try:
        record = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {"ok": False, "result": "Pending approval not found."}
    record["status"] = "rejected"
    (APPROVED_DIR / path.name).parent.mkdir(parents=True, exist_ok=True)
    (APPROVED_DIR / path.name).write_text(json.dumps(record, indent=2))
    path.unlink(missing_ok=True)
    (PENDING_DIR / f"{ident}.diff").unlink(missing_ok=True)
    return {"ok": True, "result": f"Rejected approval {ident}; nothing was executed."}


def fixed_profile_status() -> dict[str, Any]:
    cli = shutil.which(ARDUINO)
    core_installed = False
    if cli:
        try:
            result = _run([cli, "core", "list", "--json"], timeout=12)
            data = json.loads(result.stdout or "{}")
            platforms = data.get("platforms", [])
            core_installed = any(p.get("id") == "esp32:esp32" and p.get("installed_version") == "3.3.12" for p in platforms)
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            pass
    return {"workspace": str(WORKSPACE), "workspace_exists": WORKSPACE.is_dir(), "arduino_cli": cli,
            "profiles": {name: {"fqbn": item["fqbn"], "label": item["label"], "ota_slot_bytes": item["slot_bytes"]}
                         for name, item in PROFILES.items()},
            "ota_target_profile": get_target_config()["profile"],
            "ota_target_host": get_target_config()["host"],
            "esp32_core_3_3_12": core_installed,
            "enabled": WORKSPACE.is_dir() and cli is not None and core_installed}
