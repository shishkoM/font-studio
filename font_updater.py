"""Verified updater for the portable Windows Font Studio executable."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REPOSITORY = "https://github.com/shishkoM/font-studio"
API_BASE = "https://api.github.com/repos/shishkoM/font-studio/releases/tags"
DOWNLOAD_BASE = REPOSITORY + "/releases/download"
DEFAULT_CHANNEL = "latest"


def update_channel() -> str:
    if getattr(sys, "frozen", False):
        bundle = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        try:
            channel = (bundle / "assets" / "fontstudio-update-channel.txt").read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            channel = DEFAULT_CHANNEL
    else:
        channel = os.environ.get("FONTSTUDIO_UPDATE_CHANNEL", DEFAULT_CHANNEL).strip()
    return channel if re.fullmatch(r"[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*", channel) and len(channel) <= 50 else DEFAULT_CHANNEL


def channel_urls(channel: str | None = None) -> tuple[str, str]:
    tag = channel or update_channel()
    return f"{API_BASE}/{tag}", f"{DOWNLOAD_BASE}/{tag}/FontStudio.exe"


API, URL = channel_urls()
# Public alias retained for tests and callers using the descriptive constant name.
DOWNLOAD_URL = URL


@dataclass(frozen=True)
class UpdateInfo:
    build: int
    url: str
    sha256: str


def installed_build() -> int:
    if not getattr(sys, "frozen", False):
        return 0
    bundle = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    try:
        value = (bundle / "assets" / "fontstudio-build.txt").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return 0
    return int(value) if value.isdecimal() else 0


def parse_release(
    release: dict, current_build: int, tag_name: str | None = None, download_url: str | None = None
) -> UpdateInfo | None:
    expected_tag = tag_name or update_channel()
    expected_url = download_url or channel_urls(expected_tag)[1]
    if not isinstance(release, dict):
        raise ValueError("Invalid GitHub release metadata.")
    if release.get("tag_name") != expected_tag:
        raise ValueError("Unexpected Font Studio release tag.")
    match = re.search(r"Windows x64 build\s+([0-9]+)", str(release.get("body") or ""), re.I)
    if not match:
        raise ValueError("Release metadata does not contain a build number.")
    build = int(match.group(1))
    if build <= current_build:
        return None
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise ValueError("Release assets metadata is invalid.")
    asset = next((a for a in assets if isinstance(a, dict) and a.get("name") == "FontStudio.exe"), None)
    if asset is None or asset.get("browser_download_url") != expected_url:
        raise ValueError("The expected FontStudio.exe release asset is missing.")
    digest = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", str(asset.get("digest") or ""))
    if not digest:
        raise ValueError("GitHub did not provide a valid SHA-256 digest.")
    return UpdateInfo(build, expected_url, digest.group(1).lower())


def fetch_update(current_build: int) -> UpdateInfo | None:
    api_url, download_url = channel_urls()
    request = urllib.request.Request(
        api_url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "Font-Studio-Updater"},
    )
    with urllib.request.urlopen(request, timeout=12) as response:
        release = json.loads(response.read().decode("utf-8"))
    if not isinstance(release, dict):
        raise ValueError("Invalid GitHub release response.")
    return parse_release(release, current_build, update_channel(), download_url)


def download_update(info: UpdateInfo, target_dir: Path) -> Path:
    target_dir = Path(target_dir).resolve()
    if not target_dir.is_dir():
        raise OSError("The application folder does not exist.")
    folder = Path(tempfile.mkdtemp(prefix=".fontstudio-update-", dir=target_dir))
    path = folder / "FontStudio.new.exe"
    digest = hashlib.sha256()
    total = 0
    try:
        request = urllib.request.Request(info.url, headers={"User-Agent": "Font-Studio-Updater"})
        with urllib.request.urlopen(request, timeout=60) as response, path.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > 512 * 1024 * 1024:
                    raise ValueError("Update file exceeds the permitted size.")
                digest.update(chunk)
                output.write(chunk)
        if total < 1024 * 1024 or digest.hexdigest() != info.sha256:
            raise ValueError("The downloaded update failed SHA-256 verification.")
        with path.open("rb") as stream:
            if stream.read(2) != b"MZ":
                raise ValueError("The downloaded file is not a Windows executable.")
        return path
    except Exception:
        path.unlink(missing_ok=True)
        folder.rmdir()
        raise


def launch_update(downloaded: Path, target: Path, process_id: int, arguments: list[str]) -> None:
    if os.name != "nt":
        raise OSError("Automatic updates are available on Windows only.")
    downloaded = Path(downloaded).resolve()
    target = Path(target).resolve()
    if target.name.lower() != "fontstudio.exe" or not downloaded.is_file():
        raise ValueError("Invalid update paths.")
    script = downloaded.parent / "install-update.ps1"
    script.write_text(r"""
param([int]$ProcessId, [string]$Target, [string]$Downloaded, [string]$ArgsBase64)
$ErrorActionPreference = 'Stop'
$Backup = "$Target.previous"
try {
  Wait-Process -Id $ProcessId -Timeout 180 -ErrorAction SilentlyContinue
  if (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue) { throw 'App did not close.' }
  if (Test-Path $Backup) { Remove-Item $Backup -Force }
  Move-Item $Target $Backup
  try {
    Move-Item $Downloaded $Target
    $argsJson = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($ArgsBase64))
    $launchArgs = @(ConvertFrom-Json -InputObject $argsJson)
    $quotedArgs = foreach ($arg in $launchArgs) { '"' + ([string]$arg).Replace('"', '\"') + '"' }
    $p = Start-Process -FilePath $Target -ArgumentList ($quotedArgs -join ' ') -PassThru
    Start-Sleep -Seconds 20
    $p.Refresh()
    if ($p.HasExited) { throw 'Updated app exited during startup.' }
    Remove-Item $Backup -Force
  } catch {
    if (Test-Path $Target) { Remove-Item $Target -Force }
    if (Test-Path $Backup) { Move-Item $Backup $Target; Start-Process $Target }
    throw
  }
} catch {
  Add-Type -AssemblyName System.Windows.Forms
  [System.Windows.Forms.MessageBox]::Show("Update failed; the previous version was restored." + [Environment]::NewLine + $_.Exception.Message, "Font Studio update")
} finally {
  Remove-Item $Downloaded -Force -ErrorAction SilentlyContinue
  Remove-Item $PSCommandPath -Force -ErrorAction SilentlyContinue
  Remove-Item (Split-Path -Parent $Downloaded) -Force -Recurse -ErrorAction SilentlyContinue
}
""", encoding="utf-8-sig")
    import base64
    args_json = json.dumps(list(arguments), ensure_ascii=False).encode("utf-8")
    args = base64.b64encode(args_json).decode("ascii")
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
         "-File", str(script), "-ProcessId", str(process_id), "-Target", str(target),
         "-Downloaded", str(downloaded), "-ArgsBase64", args],
        cwd=str(target.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        close_fds=True,
    )
