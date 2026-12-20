#!/usr/bin/env python3
"""
YouTube QMS builder.

Downloads everything it needs (Java 21 if missing, Morphe Desktop, Morphe
patches, a stock universal YouTube APK and MicroG-RE), applies Morphe's
default YouTube patch set with the app renamed to "YouTube QMS" and fully
rebranded to QMS (custom QMS icon, header logo and settings strings, signed
as QMS), keeps only the arm64-v8a + armeabi-v7a native libraries, signs the
result and writes a clean release folder.

Standard library only. Python 3.9+.

    python3 build.py            # Linux / macOS
    py -3 build.py              # Windows

The patched app is non-root: the GmsCore support patch gives it its own
package name (app.morphe.android.youtube) and it signs in through
MicroG-RE / GmsCore, which the builder downloads next to it.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import struct
import subprocess
import tempfile
import sys
import tarfile
import time
import zlib
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".cache"
TOOLCHAIN = CACHE / "toolchain"
DOWNLOADS = CACHE / "downloads"

APP_NAME_DEFAULT = "YouTube QMS"
BRAND_NAME = "QMS"  # signer name, certificate CN and in-app branding
BRANDING_DIR = ROOT / "branding"
YOUTUBE_PACKAGE = "com.google.android.youtube"
PATCHED_PACKAGE = "app.morphe.android.youtube"
KEEP_ABIS = ("arm64-v8a", "armeabi-v7a")
# Car head-unit variant (--car): Android 9 / SDK 28, Intel x86_64.
# Newest Morphe-supported YouTube with minSdk <= 28 is 20.26.46
# (minSdk 26); the 21.x bases require minSdk 29 (Android 10+).
CAR_ABIS = ("x86_64",)
CAR_YOUTUBE_VERSION = "20.26.46"
CAR_MAX_MIN_SDK = 28

# Known Google signing certificates for com.google.android.youtube
# (SHA-256 of the X.509 certificate in the APK signing block).
# The stock APK is only patched if one of these is present, so a tampered
# mirror file is rejected instead of being patched and re-signed.
GOOGLE_YOUTUBE_CERTS = {
    # Long-standing YouTube signing key (SHA-1 24bb24c0...).
    "3d7a1223019aa39d9ea0e3436ab7c0896bfb4fb679f4de5fe7c23f326c8f994a",
    # Rotated key seen on newer builds.
    "5aad2bee6db95d17e05a08d7d1e64c10a1511879154483916b6ae6c7fd9cb0c6",
}

# Patches that must end up enabled. All of them are in Morphe's default
# YouTube set; the builder forces them on and fails loudly if a future
# bundle renames/removes one of the core ones.
CORE_PATCHES = [
    "Hide ads",
    "Remove background playback restrictions",
    "SponsorBlock",
    "Return YouTube Dislike",
    "GmsCore support",
    "Custom branding",
]
EXPECTED_PATCHES = CORE_PATCHES + [
    "Hide Shorts components",
    "Hide layout components",
    "Hide player overlay buttons",
    "Navigation bar",
    "Video quality",
    "Playback speed",
    "Seekbar",
    "Swipe controls",
    "Miniplayer",
    "Theme",
    "Spoof video streams",
    "Downloads",
    "Captions",
    "Change start page",
    "Force original audio",
]

ARCHIVE_BASE = (
    "https://archive.org/download/jhc-apks/apks/com.google.android.youtube"
)
USER_AGENT = "youtube-qms-builder/1.0 (+https://github.com/MorpheApp)"


def log(msg: str) -> None:
    print(f"==> {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"warning: {msg}", file=sys.stderr, flush=True)


def die(msg: str) -> "SystemExit":
    print(f"\nerror: {msg}", file=sys.stderr)
    raise SystemExit(1)


# --------------------------------------------------------------------------
# Downloading
# --------------------------------------------------------------------------

def http_get_json(url: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
    )
    token = os.environ.get("GITHUB_TOKEN")
    if token and "api.github.com" in url:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, label: str, expected_sha256: str = "") -> Path:
    """Download url to dest (cached). Verifies the hash when one is known."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        if not expected_sha256 or sha256_file(dest) == expected_sha256:
            log(f"{label}: using cached {dest.name}")
            return dest
        warn(f"{label}: cached file hash mismatch, downloading again")
        dest.unlink()

    log(f"{label}: downloading {url}")
    part = dest.with_suffix(dest.suffix + ".part")
    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=120) as resp:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                next_report = 0
                with part.open("wb") as fh:
                    while True:
                        chunk = resp.read(1024 * 256)
                        if not chunk:
                            break
                        fh.write(chunk)
                        done += len(chunk)
                        if total and done >= next_report:
                            pct = done * 100 // total
                            print(
                                f"\r    {done // (1024 * 1024)} / "
                                f"{total // (1024 * 1024)} MB ({pct}%)",
                                end="",
                                flush=True,
                            )
                            next_report = done + total // 20
                if total:
                    print()
            break
        except (urllib.error.URLError, OSError) as exc:
            last_error = exc
            warn(f"{label}: attempt {attempt} failed ({exc})")
            time.sleep(2 * attempt)
    else:
        part.unlink(missing_ok=True)
        die(f"could not download {label} from {url}: {last_error}")

    if expected_sha256:
        actual = sha256_file(part)
        if actual != expected_sha256:
            part.unlink(missing_ok=True)
            die(
                f"{label}: SHA-256 mismatch\n  expected {expected_sha256}"
                f"\n  got      {actual}"
            )
    part.replace(dest)
    log(f"{label}: saved {dest.name} ({dest.stat().st_size // (1024 * 1024)} MB)")
    return dest


def github_asset(repo: str, tag: str, pattern: "re.Pattern[str]") -> dict:
    """Return {tag, name, url, sha256} for a release asset matching pattern."""
    if tag in ("", "latest"):
        api = f"https://api.github.com/repos/{repo}/releases/latest"
    else:
        api = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
    try:
        release = http_get_json(api)
    except Exception as exc:  # noqa: BLE001
        # Offline / rate-limited: reuse a previously downloaded asset
        # from the cache when one matches (exact tag in the file name
        # when a tag was requested).
        for folder in (TOOLCHAIN, DOWNLOADS):
            if not folder.is_dir():
                continue
            for cand in sorted(folder.iterdir()):
                if not cand.is_file() or not pattern.search(cand.name):
                    continue
                if tag not in ("", "latest") and \
                        tag.lstrip("v") not in cand.name:
                    continue
                warn(f"GitHub query failed ({exc}); using cached "
                     f"{cand.name}")
                return {"tag": tag if tag not in ("", "latest")
                        else cand.stem,
                        "name": cand.name, "url": cand.as_uri(),
                        "sha256": sha256_file(cand)}
        die(f"could not query GitHub release {repo}@{tag}: {exc}")
    for asset in release.get("assets", []):
        if pattern.search(asset["name"]):
            digest = asset.get("digest") or ""
            return {
                "tag": release.get("tag_name", tag),
                "name": asset["name"],
                "url": asset["browser_download_url"],
                "sha256": digest.removeprefix("sha256:"),
            }
    names = ", ".join(a["name"] for a in release.get("assets", []))
    die(f"no asset matching {pattern.pattern!r} in {repo} {release.get('tag_name')}"
        f" (assets: {names})")


# --------------------------------------------------------------------------
# Java 21 bootstrap
# --------------------------------------------------------------------------

def java_major(java: Path) -> int:
    try:
        out = subprocess.run(
            [str(java), "-version"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    text = out.stderr + out.stdout
    m = re.search(r'version "(\d+)(?:\.(\d+))?', text)
    if not m:
        return 0
    major = int(m.group(1))
    if major == 1 and m.group(2):  # old style: 1.8
        return int(m.group(2))
    return major


def find_java() -> Path | None:
    candidates: list[Path] = []
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidates.append(Path(java_home) / "bin" / "java")
        candidates.append(Path(java_home) / "bin" / "java.exe")
    on_path = shutil.which("java")
    if on_path:
        candidates.append(Path(on_path))
    for cand in candidates:
        if cand.exists() and java_major(cand) >= 21:
            return cand
    return None


def ensure_java() -> Path:
    found = find_java()
    if found:
        log(f"Java: using {found} (version {java_major(found)})")
        return found

    system = platform.system().lower()
    machine = platform.machine().lower()
    os_name = {"linux": "linux", "windows": "windows", "darwin": "mac"}.get(system)
    arch = {
        "x86_64": "x64",
        "amd64": "x64",
        "aarch64": "aarch64",
        "arm64": "aarch64",
    }.get(machine)
    if not os_name or not arch:
        die(
            f"Java 21+ not found and no portable JRE mapping for "
            f"{system}/{machine}. Install Temurin/OpenJDK 21+ and re-run."
        )

    jre_dir = TOOLCHAIN / f"jre-{os_name}-{arch}"
    java_bin = jre_dir / "bin" / ("java.exe" if os_name == "windows" else "java")
    # macOS JREs nest under Contents/Home.
    mac_java = jre_dir / "Contents" / "Home" / "bin" / "java"
    for cand in (java_bin, mac_java):
        if cand.exists() and java_major(cand) >= 21:
            log(f"Java: using cached portable JRE {cand}")
            return cand

    ext = "zip" if os_name == "windows" else "tar.gz"
    url = (
        "https://api.adoptium.net/v3/binary/latest/21/ga/"
        f"{os_name}/{arch}/jre/hotspot/normal/eclipse"
    )
    archive = download(url, TOOLCHAIN / f"temurin-jre21-{os_name}-{arch}.{ext}",
                       "Temurin JRE 21")
    log("Java: extracting portable JRE")
    if jre_dir.exists():
        shutil.rmtree(jre_dir)
    jre_dir.mkdir(parents=True)
    if ext == "zip":
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(jre_dir)
    else:
        with tarfile.open(archive, "r:gz") as tf:
            tf.extractall(jre_dir)
    # Flatten the single top-level folder the archive contains.
    children = [p for p in jre_dir.iterdir() if p.is_dir()]
    if len(children) == 1 and not (jre_dir / "bin").exists():
        inner = children[0]
        for child in inner.iterdir():
            shutil.move(str(child), str(jre_dir / child.name))
        inner.rmdir()
    for cand in (java_bin, mac_java):
        if cand.exists():
            if os_name != "windows":
                cand.chmod(0o755)
            if java_major(cand) >= 21:
                log(f"Java: portable JRE ready ({cand})")
                return cand
    die("portable JRE was extracted but bin/java was not found inside it")


# --------------------------------------------------------------------------
# APK inspection (pure stdlib)
# --------------------------------------------------------------------------

def apk_abis(path: Path) -> set[str]:
    abis: set[str] = set()
    with zipfile.ZipFile(path) as zf:
        for name in zf.namelist():
            if name.startswith("lib/") and name.count("/") >= 2:
                abis.add(name.split("/")[1])
    return abis



def apk_min_sdk(path: Path) -> int | None:
    """minSdkVersion from the binary AndroidManifest.xml, or None."""
    try:
        with zipfile.ZipFile(path) as zf:
            data = zf.read("AndroidManifest.xml")
    except Exception:
        return None
    strings: list[str] = []
    off = 8
    while off + 8 <= len(data):
        typ, hsz, sz = struct.unpack_from("<HHI", data, off)
        if sz <= 0:
            break
        if typ == 0x0001:  # string pool
            cnt, _style, flags, so, _sto = struct.unpack_from(
                "<IIIII", data, off + 8)
            utf8 = bool(flags & 0x100)
            strings = []
            for i in range(cnt):
                q = off + so + struct.unpack_from(
                    "<I", data, off + hsz + 4 * i)[0]
                if utf8:
                    def rlen(q):
                        v = data[q]
                        if v & 0x80:
                            return ((v & 0x7F) << 8) | data[q + 1], q + 2
                        return v, q + 1
                    _n, q = rlen(q)
                    bl, q = rlen(q)
                    strings.append(data[q:q + bl].decode("utf-8", "replace"))
                else:
                    ln = struct.unpack_from("<H", data, q)[0]
                    q += 2
                    if ln & 0x8000:
                        ln = ((ln & 0x7FFF) << 16) | struct.unpack_from(
                            "<H", data, q)[0]
                        q += 2
                    strings.append(
                        data[q:q + 2 * ln].decode("utf-16-le", "replace"))
        elif typ == 0x0102 and strings:  # start element
            _ns, name = struct.unpack_from("<II", data, off + 16)
            if strings[name] == "uses-sdk":
                astart, asize, acount = struct.unpack_from(
                    "<HHH", data, off + 24)
                for i in range(acount):
                    ao = off + 16 + astart + i * asize
                    _ans, an, _raw = struct.unpack_from("<III", data, ao)
                    _tsz, _zero, dt, dv = struct.unpack_from(
                        "<HBBI", data, ao + 12)
                    if strings[an] == "minSdkVersion" and dt == 0x10:
                        return dv
        off += sz
    return None


def _lp(data: bytes, offset: int) -> tuple[bytes, int]:
    (length,) = struct.unpack_from("<I", data, offset)
    start = offset + 4
    return data[start:start + length], start + length


def apk_signing_certs(path: Path) -> list[str]:
    """SHA-256 fingerprints of the certificates in the v2/v3 signing block."""
    data = path.read_bytes()
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0:
        return []
    (cd_offset,) = struct.unpack_from("<I", data, eocd + 16)
    if cd_offset < 24 or data[cd_offset - 16:cd_offset] != b"APK Sig Block 42":
        return []
    (block_size,) = struct.unpack_from("<Q", data, cd_offset - 24)
    pos = cd_offset - (block_size + 8) + 8
    end = cd_offset - 24
    certs: list[str] = []
    while pos < end:
        (pair_len,) = struct.unpack_from("<Q", data, pos)
        (pair_id,) = struct.unpack_from("<I", data, pos + 8)
        value = data[pos + 12:pos + 8 + pair_len]
        if pair_id in (0x7109871A, 0xF05368C0):  # v2, v3
            try:
                signer, _ = _lp(value, 0)
                # Some signers wrap the signer in one more length prefix.
                if len(signer) >= 4:
                    (inner_len,) = struct.unpack_from("<I", signer, 0)
                    if inner_len == len(signer) - 4:
                        signer, _ = _lp(signer, 0)
                signed_data, _ = _lp(signer, 0)
                _digests, offset = _lp(signed_data, 0)
                cert_seq, _ = _lp(signed_data, offset)
                co = 0
                while co < len(cert_seq):
                    cert, co = _lp(cert_seq, co)
                    if cert:
                        certs.append(hashlib.sha256(cert).hexdigest())
            except (struct.error, IndexError):
                pass
        pos += 8 + pair_len
    return certs


def verify_stock_apk(path: Path, skip_signature_check: bool,
                     keep_abis: tuple = KEEP_ABIS) -> None:
    if not zipfile.is_zipfile(path):
        die(f"stock APK is not a valid APK/ZIP file: {path}")
    abis = apk_abis(path)
    missing = [a for a in keep_abis if a not in abis]
    if missing:
        die(
            f"stock APK is missing native libraries for {', '.join(missing)} "
            f"(found: {', '.join(sorted(abis)) or 'none'}). "
            "Use the universal (nodpi / all-architectures) APK, not a "
            "single-architecture or split bundle variant."
        )
    certs = apk_signing_certs(path)
    if skip_signature_check:
        warn("skipping Google signature check (--skip-signature-check)")
    elif not GOOGLE_YOUTUBE_CERTS.intersection(certs):
        die(
            "stock APK is not signed with a known Google YouTube "
            f"certificate (found: {certs or 'none'}). Refusing to patch "
            "an unverified file. If you supplied it yourself and trust it, "
            "re-run with --skip-signature-check."
        )
    else:
        log("Stock APK: Google signature verified, "
            f"architectures: {', '.join(sorted(abis))}")


# --------------------------------------------------------------------------
# Morphe
# --------------------------------------------------------------------------

def run(java: Path, args: list[str], label: str) -> subprocess.CompletedProcess:
    cmd = [str(java), *args]
    log(f"{label}: {' '.join(cmd[1:])}")
    proc = subprocess.run(cmd, text=True)
    if proc.returncode != 0:
        die(f"{label} failed with exit code {proc.returncode}")
    return proc


def supported_youtube_version(java: Path, jar: Path, patches: Path) -> str:
    proc = subprocess.run(
        [str(java), "-jar", str(jar), "list-versions",
         "--patches", str(patches), "-f", YOUTUBE_PACKAGE],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        die(f"list-versions failed:\n{proc.stdout}\n{proc.stderr}")
    versions = re.findall(r"^\s*(\d+\.\d+\.\d+)\s*\(", proc.stdout, re.M)
    if not versions:
        die(f"could not parse supported YouTube versions:\n{proc.stdout}")
    log(f"Morphe supported YouTube versions: {', '.join(versions)}")
    return versions[0]


def prepare_options(java: Path, jar: Path, patches: Path,
                    app_name: str) -> tuple[Path, list[str]]:
    """Generate fresh options from the bundle, then rename + force core."""
    options_path = CACHE / "options.json"
    run(java, ["-jar", str(jar), "options-create", "-p", str(patches),
               "-f", YOUTUBE_PACKAGE, "-o", str(options_path)],
        "Generating patch options")
    data = json.loads(options_path.read_text(encoding="utf-8"))
    bundle = data[0]["patches"]

    missing_core = [p for p in CORE_PATCHES if p not in bundle]
    if missing_core:
        die(f"patch bundle is missing core patches: {', '.join(missing_core)}")
    for name in EXPECTED_PATCHES:
        if name in bundle:
            bundle[name]["enabled"] = True
        else:
            warn(f"expected patch not in this bundle (skipped): {name}")

    branding = bundle["Custom branding"]
    branding_options = branding.setdefault("options", {})
    branding_options["customName"] = app_name
    # QMS artwork committed in branding/ (see generate_branding.py).
    icon_dir = BRANDING_DIR / "icon"
    header_dir = BRANDING_DIR / "header"
    if icon_dir.is_dir():
        branding_options["customIcon"] = str(icon_dir)
        branding_options["appIcon"] = "custom"
    else:
        warn(f"branding icon folder missing, keeping default icon: {icon_dir}")
    if "Change header" in bundle and header_dir.is_dir():
        bundle["Change header"]["enabled"] = True
        bundle["Change header"].setdefault("options", {})["custom"] = \
            str(header_dir)
    elif not header_dir.is_dir():
        warn(f"branding header folder missing: {header_dir}")

    options_path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    enabled = sorted(n for n, v in bundle.items() if v.get("enabled"))
    log(f"Patches: {len(enabled)} enabled (Morphe defaults + core forced on), "
        f"app name set to {app_name!r}")
    return options_path, enabled


# --------------------------------------------------------------------------
# Signing key
# --------------------------------------------------------------------------

KEY_ALIAS = "qms"


def ensure_keystore(java: Path, keystore: Path,
                    password_arg: str) -> tuple[str, str | None]:
    """Create the signing keystore on first build; reuse it afterwards.

    Morphe's CLI refuses a --keystore path that does not exist yet, so the
    builder creates a PKCS12 keystore with the JRE's keytool. The generated
    password is kept in a private sidecar file next to the keystore; both
    files together are the signing identity and must stay private.
    Returns (password, alias-or-None-for-CLI-default).
    """
    password_file = keystore.with_name(keystore.name + ".password")
    if keystore.exists():
        if password_arg:
            return password_arg, KEY_ALIAS if password_file.exists() else None
        if password_file.exists():
            return password_file.read_text(encoding="utf-8").strip(), KEY_ALIAS
        return "", None  # user-supplied keystore, let the CLI use defaults

    keytool = java.parent / ("keytool.exe" if java.suffix == ".exe"
                             else "keytool")
    if not keytool.exists():
        found = shutil.which("keytool")
        if not found:
            die("keytool not found next to Java; cannot create signing "
                "keystore. Install a JDK 21+ or supply --keystore.")
        keytool = Path(found)

    password = password_arg or secrets.token_urlsafe(24)
    log(f"Signing: creating keystore {keystore} "
        "(back it up, never share it)")
    proc = subprocess.run(
        [str(keytool), "-genkeypair",
         "-keystore", str(keystore),
         "-storetype", "PKCS12",
         "-alias", KEY_ALIAS,
         "-keyalg", "RSA", "-keysize", "2048",
         "-validity", "10000",
         "-storepass", password, "-keypass", password,
         "-dname", f"CN={BRAND_NAME}"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0 or not keystore.exists():
        die(f"keytool failed to create the keystore:\n"
            f"{proc.stdout}\n{proc.stderr}")
    if not password_arg:
        password_file.write_text(password + "\n", encoding="utf-8")
    for private in (keystore, password_file):
        if private.exists():
            try:
                private.chmod(0o600)
            except OSError:
                pass
    return password, KEY_ALIAS


# --------------------------------------------------------------------------
# QMS rebranding of user-visible strings
# --------------------------------------------------------------------------
#
# The patches add their own settings UI whose strings say "Morphe". Those
# strings live in three places in the patched APK, and all three are
# rewritten here before the APK is re-signed with the QMS key:
#   * assets/morphe/strings/*.json  (translated settings strings; the keys
#     stay untouched, only the displayed values change)
#   * resources.arsc global string pool (the English defaults, including
#     the "Morphe" settings entry itself)
# Hard-coded dex strings (About dialog name/logo, a few toasts) are
# deliberately NOT rewritten: dex string_ids must stay sorted by string
# content, and same-length "Morphe" -> "QMS" edits break that order,
# which makes ART reject the extension dexes and the app crash on
# launch (proven by on-device bisect, 2026-12-20: icon/header-only and
# signer-only builds opened, the full string-rebrand build crashed).
# Internal identifiers users never see (package name
# app.morphe.android.youtube, class/resource names, morphe.software and
# GitHub URLs, license/notice files) are deliberately left alone: changing
# them would break MicroG sign-in, updates and links.

_MORPHE_WORD = re.compile(r"Morphe[a-z]*")


def _rebrand_text(text: str) -> str:
    if "://" in text or ".software" in text:
        return text  # real URLs keep working
    text = text.replace("Morphing time", f"{BRAND_NAME} time")
    return _MORPHE_WORD.sub(BRAND_NAME, text)


def _rebrand_strings_json(data: bytes) -> bytes:
    strings = json.loads(data.decode("utf-8"))
    for key, value in strings.items():
        if isinstance(value, str):
            strings[key] = _rebrand_text(value)
    return json.dumps(strings, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def _encode_utf8_len(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    return bytes([0x80 | (length >> 8), length & 0xFF])


def _decode_utf8_len(data: bytes, offset: int) -> tuple[int, int]:
    first = data[offset]
    if first & 0x80:
        return ((first & 0x7F) << 8) | data[offset + 1], offset + 2
    return first, offset + 1


def _rebrand_resources_arsc(data: bytes) -> bytes:
    """Rewrite the global (value) string pool of resources.arsc in place.

    Each changed string is rewritten inside its own original entry slot:
    offsets, entry sizes, style data and every other chunk stay byte-for-
    byte where they were, only the string bytes (and its length prefixes)
    shrink, with zero padding after the terminator. This is deliberately
    more conservative than rebuilding the pool with fresh offsets.
    """
    if len(data) < 12:
        return data
    _type, header_size, _size = struct.unpack_from("<HHI", data, 0)
    pool = header_size
    pool_type, pool_header, pool_size = struct.unpack_from("<HHI", data, pool)
    if pool_type != 0x0001:  # RES_STRING_POOL_TYPE
        warn("resources.arsc: global string pool not found, skipping")
        return data
    (string_count, _style_count, flags, strings_start,
     styles_start) = struct.unpack_from("<IIIII", data, pool + 8)
    if not flags & 0x100:  # UTF-8 flag
        warn("resources.arsc: string pool is not UTF-8, skipping")
        return data
    offsets_at = pool + pool_header
    offsets = list(struct.unpack_from(f"<{string_count}I", data, offsets_at))
    strings_at = pool + strings_start
    strings_end = pool + (styles_start or pool_size)

    out = bytearray(data)
    changed = 0
    for index, offset in enumerate(offsets):
        start = strings_at + offset
        # Entry slot runs to the next string (or the style data).
        slot_end = (strings_at + offsets[index + 1]
                    if index + 1 < len(offsets) else strings_end)
        pos = start
        _utf16_len, pos = _decode_utf8_len(data, pos)
        byte_len, pos = _decode_utf8_len(data, pos)
        raw = data[pos:pos + byte_len]
        text = raw.decode("utf-8", "replace")
        if "Morphe" not in text:
            continue
        new_text = _rebrand_text(text)
        if new_text == text:
            continue
        new_raw = new_text.encode("utf-8")
        entry = (_encode_utf8_len(len(new_text.encode("utf-16-le")) // 2)
                 + _encode_utf8_len(len(new_raw)) + new_raw + b"\x00")
        if len(entry) > slot_end - start:
            warn("resources.arsc: rebranded string does not fit its "
                 "slot, skipping")
            return data
        out[start:slot_end] = entry.ljust(slot_end - start, b"\x00")
        changed += 1
    log(f"Rebrand: {changed} resource strings renamed to {BRAND_NAME}")
    return bytes(out)


# Launcher-icon artwork replacement.
#
# The Custom branding patch adds several launcher-icon variants
# (original/black/dark/light/play/play_black/custom), each an
# activity-alias, and the app can switch the enabled alias at runtime
# from its icon preference. The manifest enables the custom (QM) alias,
# but a persisted/default preference can re-enable a Morphe "M" variant
# (observed on-device 2026-12-20: launcher + splash kept showing M even
# though the enabled alias resolved to QM artwork). So every variant's
# artwork files are replaced with the QM artwork at the same paths:
# whichever alias Android/the app picks, it displays QM. Only file
# contents change; dex, resources.arsc and the manifest are untouched.
_ICON_VARIANTS = ("black", "dark", "light", "play", "play_black")
# Obfuscated entry names for ic_launcher / ringo2 adaptive icons and
# their PNGs in the current stock YouTube build. Names can change with
# the stock version; missing entries only warn.
_ICON_OBFUSCATED_XML = ("res/BWP.xml", "res/6TY.xml", "res/7x_.xml")
_ICON_OBFUSCATED_PNG = {
    # ic_launcher legacy PNGs -> QM composite at the same size.
    "res/9wU.png": "icon/mipmap-mdpi/qm_launcher_legacy.png",
    "res/ynk.png": "icon/mipmap-hdpi/qm_launcher_legacy.png",
    "res/FSV.png": "icon/mipmap-xhdpi/qm_launcher_legacy.png",
    "res/RJS.png": "icon/mipmap-xxhdpi/qm_launcher_legacy.png",
    "res/o-_.png": "icon/mipmap-xxxhdpi/qm_launcher_legacy.png",
    # adaptiveproduct_youtube{,_2024_q4} background/foreground PNGs.
    "res/b5J.png": "icon/mipmap-mdpi/morphe_adaptive_background_custom.png",
    "res/LYP.png": "icon/mipmap-hdpi/morphe_adaptive_background_custom.png",
    "res/lqg.png": "icon/mipmap-xhdpi/morphe_adaptive_background_custom.png",
    "res/wDF.png": "icon/mipmap-xxhdpi/morphe_adaptive_background_custom.png",
    "res/W_K.png": "icon/mipmap-xxxhdpi/morphe_adaptive_background_custom.png",
    "res/eiq.png": "icon/mipmap-mdpi/morphe_adaptive_background_custom.png",
    "res/rbD.png": "icon/mipmap-hdpi/morphe_adaptive_background_custom.png",
    "res/9fn.png": "icon/mipmap-xhdpi/morphe_adaptive_background_custom.png",
    "res/wAv.png": "icon/mipmap-xxhdpi/morphe_adaptive_background_custom.png",
    "res/jzc.png": "icon/mipmap-xxxhdpi/morphe_adaptive_background_custom.png",
    "res/N5z.png": "icon/mipmap-mdpi/morphe_adaptive_foreground_custom.png",
    "res/wI5.png": "icon/mipmap-hdpi/morphe_adaptive_foreground_custom.png",
    "res/Eo-.png": "icon/mipmap-xhdpi/morphe_adaptive_foreground_custom.png",
    "res/9Gt.png": "icon/mipmap-xxhdpi/morphe_adaptive_foreground_custom.png",
    "res/_nh.png": "icon/mipmap-xxxhdpi/morphe_adaptive_foreground_custom.png",
    "res/fIv.png": "icon/mipmap-mdpi/morphe_adaptive_foreground_custom.png",
    "res/kDT.png": "icon/mipmap-hdpi/morphe_adaptive_foreground_custom.png",
    "res/v1R.png": "icon/mipmap-xhdpi/morphe_adaptive_foreground_custom.png",
    "res/tsU.png": "icon/mipmap-xxhdpi/morphe_adaptive_foreground_custom.png",
    "res/Vd3.png": "icon/mipmap-xxxhdpi/morphe_adaptive_foreground_custom.png",
}


def _adaptive_icon_monochrome_to_foreground(data: bytes) -> bytes:
    """Point an adaptive icon's monochrome layer at its foreground.

    The monochrome (themed-icon) layer is a vector outline; some
    launchers/splash screens render it instead of the foreground
    artwork. Rewriting its resource reference to the foreground PNG
    (same binary-XML layout, only the typed attribute value changes)
    makes every rendering path show the QM artwork.
    """
    if len(data) < 8 or b"adaptive-icon" not in data:
        return data
    values: list[int] = []
    offset = 8
    while offset + 8 <= len(data):
        chunk_type, _header, size = struct.unpack_from("<HHI", data, offset)
        if size <= 0:
            break
        # Start-element chunk with exactly one attribute (the
        # background/foreground/monochrome drawable references, in
        # that order); the typed value sits at +52.
        if chunk_type == 0x0102 and size == 56:
            attr_count = struct.unpack_from("<H", data, offset + 28)[0]
            if attr_count == 1:
                values.append(offset + 52)
        offset += size
    if len(values) != 3:
        warn("icon: unexpected adaptive-icon XML layout, "
             "leaving monochrome layer as-is")
        return data
    foreground = data[values[1]:values[1] + 4]
    out = bytearray(data)
    out[values[2]:values[2] + 4] = foreground
    return bytes(out)


def _rewrite_vector_paths(data: bytes, qm_path: str) -> bytes | None:
    """Replace a binary-XML vector's pathData strings in place.

    The longest pathData string becomes `qm_path`, every other one a
    degenerate point, each space-padded to the exact original byte
    length. File size, string pool, structure and all attributes are
    unchanged; only the drawn shape changes. Returns None if the
    string pool does not parse or no pathData string fits.
    """
    try:
        typ, header_size, pool_size = struct.unpack_from("<HHI", data, 8)
        if typ != 1:
            return None
        count, _styles, _flags, strings_start, _ = struct.unpack_from(
            "<IIIII", data, 16)
        offsets = struct.unpack_from(f"<{count}I", data, 8 + header_size)
        spans = []
        for offset in offsets:
            pos = 8 + strings_start + offset

            def read_len(p: int) -> tuple[int, int]:
                value = data[p]
                if value & 0x80:
                    return ((value & 0x7F) << 8) | data[p + 1], p + 2
                return value, p + 1

            _utf16_len, pos = read_len(pos)
            length, pos = read_len(pos)
            spans.append((pos, length,
                          data[pos:pos + length].decode("utf-8")))
    except (struct.error, IndexError, UnicodeDecodeError):
        return None
    paths = [(pos, length) for pos, length, text in spans
             if length >= 50 and text.startswith("M")
             and all(32 <= ord(c) < 127 for c in text)]
    if not paths or max(length for _pos, length in paths) < len(qm_path):
        return None
    longest = max(paths, key=lambda item: item[1])
    out = bytearray(data)
    for pos, length in paths:
        replacement = qm_path if (pos, length) == longest else "M0,0L0,0"
        out[pos:pos + length] = replacement.encode().ljust(length, b" ")
    return bytes(out)



def _image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) of a PNG or WebP, or None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack_from(">II", data, 16)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8 " and len(data) >= 30:
            w = struct.unpack_from("<H", data, 26)[0] & 0x3FFF
            h = struct.unpack_from("<H", data, 28)[0] & 0x3FFF
            return w, h
        if chunk == b"VP8L" and len(data) >= 25:
            bits = struct.unpack_from("<I", data, 21)[0]
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if chunk == b"VP8X" and len(data) >= 30:
            w = int.from_bytes(data[24:27], "little") + 1
            h = int.from_bytes(data[27:30], "little") + 1
            return w, h
    return None


def _icon_replacements(zin: zipfile.ZipFile) -> dict[str, bytes]:
    """Map of APK entry name -> QM artwork bytes (same path/format)."""
    names = set(zin.namelist())
    out: dict[str, bytes] = {}

    def put(name: str, data: bytes) -> None:
        if name in names and zin.read(name) != data:
            out[name] = data

    custom_xml = "res/mipmap-anydpi/morphe_launcher_custom.xml"
    if custom_xml not in names:
        warn("icon: custom launcher XML missing, skipping icon fix")
        return out
    # Every adaptive-icon XML becomes the QM adaptive icon (it already
    # references the QM background/foreground resources), with the
    # monochrome layer repointed at the foreground artwork so themed
    # icons and the splash screen cannot render a different mark.
    launcher_xml = _adaptive_icon_monochrome_to_foreground(
        zin.read(custom_xml))
    put(custom_xml, launcher_xml)
    for variant in _ICON_VARIANTS:
        put(f"res/mipmap-anydpi/morphe_launcher_{variant}.xml",
            launcher_xml)
    for name in _ICON_OBFUSCATED_XML:
        if name in names and b"adaptive-icon" in zin.read(name):
            put(name, launcher_xml)
        elif name in names:
            warn(f"icon: {name} is not an adaptive-icon, leaving it")
    # Variant foreground/monochrome vectors become the QM monochrome
    # vector; notification play variants become the custom icon.
    mono = "res/drawable/morphe_adaptive_monochrome_custom.xml"
    if mono in names:
        mono_bytes = zin.read(mono)
        for variant in _ICON_VARIANTS:
            put(f"res/drawable/morphe_adaptive_foreground_{variant}.xml",
                mono_bytes)
            put(f"res/drawable/morphe_adaptive_monochrome_{variant}.xml",
                mono_bytes)
            put(f"res/drawable/$morphe_adaptive_foreground_{variant}__0.xml",
                mono_bytes)
    notif = "res/drawable/morphe_notification_icon_custom.xml"
    if notif in names:
        notif_bytes = zin.read(notif)
        for variant in ("play", "play_black"):
            put(f"res/drawable/morphe_notification_icon_{variant}.xml",
                notif_bytes)
    # Settings-list / About M artwork: the QMS settings entry icon
    # (dark/light/bold variants, chosen by the dynamic drawable) and
    # the settings logo are M vectors. Do NOT swap in a foreign vector
    # file: round 8 replaced these files wholesale with the 108dp
    # monochrome vector and entering Settings crashed. Instead rewrite
    # only the pathData strings in place, padded to the exact original
    # byte length, so file size, structure, viewport, colors and every
    # attribute stay identical and only the drawing becomes QM. The
    # settings-screen category icon is a gear, not an M: leave it.
    qm_icon = ("M8.4,6.9 C10.5,6.9 12.2,8.6 12.2,10.7 C12.2,12.8 "
               "10.5,14.5 8.4,14.5 C6.3,14.5 4.6,12.8 4.6,10.7 "
               "C4.6,8.6 6.3,6.9 8.4,6.9 Z M10.2,13.8 L12.6,16.2 "
               "M14.7,20 L14.7,12 L17.6,16.4 L20.4,12 L20.4,20")
    qm_logo = ("M170,161a95,95 0 1,0 .1,0Z M170,194a62,62 0 1,1-.1,0Z "
               "M215,320l55,55-27,27-55-55Z "
               "M300,351V161h38l42,70 42-70h38v190h-38V245l-42,62"
               "-42-62v106Z")
    for name in ("morphe_settings_icon_dark",
                 "morphe_settings_icon_light",
                 "morphe_settings_icon_bold_dark",
                 "morphe_settings_icon_bold_light"):
        entry = f"res/drawable/{name}.xml"
        if entry in names:
            edited = _rewrite_vector_paths(zin.read(entry), qm_icon)
            if edited is not None:
                put(entry, edited)
            else:
                warn(f"icon: could not rewrite {entry}, leaving it")
    entry = "res/drawable/morphe_settings_logo.xml"
    if entry in names:
        edited = _rewrite_vector_paths(zin.read(entry), qm_logo)
        if edited is not None:
            put(entry, edited)
        else:
            warn(f"icon: could not rewrite {entry}, leaving it")
    # Legacy/adaptive PNG artwork from the committed branding assets.
    for entry, asset in _ICON_OBFUSCATED_PNG.items():
        path = BRANDING_DIR / asset
        if entry in names and path.is_file():
            # Same obfuscated-name guard as the header: dimensions
            # must match, otherwise this entry is another resource
            # on this stock version.
            if _image_size(zin.read(entry)) == _image_size(
                    path.read_bytes()):
                put(entry, path.read_bytes())
            else:
                warn(f"icon: {entry} size "
                     f"{_image_size(zin.read(entry))} != asset "
                     f"{_image_size(path.read_bytes())}; leaving it")
    # The custom variant's own PNGs too (they normally arrive via the
    # patch's customIcon folder; replacing them here keeps the artwork
    # in sync when only the branding assets change).
    for dpi in ("mdpi", "hdpi", "xhdpi", "xxhdpi", "xxxhdpi"):
        for kind in ("background", "foreground"):
            entry = (f"res/mipmap-{dpi}/"
                     f"morphe_adaptive_{kind}_custom.png")
            path = (BRANDING_DIR / "icon" / f"mipmap-{dpi}"
                    / f"morphe_adaptive_{kind}_custom.png")
            if entry in names and path.is_file():
                put(entry, path.read_bytes())
        entry = f"res/drawable-{dpi}/morphe_notification_icon_custom.png"
        path = (BRANDING_DIR / "icon" / f"drawable-{dpi}"
                / "morphe_notification_icon_custom.png")
        if entry in names and path.is_file():
            put(entry, path.read_bytes())
    if out:
        log(f"Rebrand: {len(out)} icon artwork files replaced with QM")
    return out


def _hide_rive_artwork(data: bytes) -> bytes | None:
    """Zero every opacity in a .riv file, keeping its structure intact.

    The startup glow animation's artboard name/size, timeline name and
    fill/gradient colors are looked up by the app; replacing the file
    with an empty artboard made it toast "Could not find the timeline /
    background color / artboard size of the Rive animation". So keep
    the original file and only hide the artwork: every Node/Shape
    (core types 2/3) gets opacity (property 18) 0, and every opacity
    keyframe (KeyedProperty 53 == 18, KeyFrameDouble value 70) is
    zeroed. Everything else is byte-identical. Returns None if the
    file does not parse cleanly to EOF.
    """
    if data[:4] != b"RIVE":
        return None

    def varint(buf: bytes, i: int) -> tuple[int, int]:
        result = shift = 0
        while True:
            byte = buf[i]
            i += 1
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return result, i
            shift += 7

    try:
        i = 4
        for _ in range(3):  # major, minor, file id
            _, i = varint(data, i)
        keys = []
        while True:
            key, i = varint(data, i)
            if key == 0:
                break
            keys.append(key)
        # ToC: one uint32 per 4 keys, 2 bits of backing type each
        # (0 uint/bool, 1 string, 2 float, 3 color).
        types: dict[int, int] = {}
        for n in range((len(keys) + 3) // 4):
            word = struct.unpack_from("<I", data, i)[0]
            i += 4
            for j in range(4):
                if n * 4 + j < len(keys):
                    types[keys[n * 4 + j]] = (word >> (2 * j)) & 3
        # Gradient start/end Y (33/35) are float properties that one
        # exporter version omits from the ToC; the runtime knows them.
        types.setdefault(33, 2)
        types.setdefault(35, 2)
        out = bytearray(data)
        inserts: list[int] = []  # offsets needing an opacity=0 property
        opacity_keyframes = False
        while i < len(data):
            type_key, i = varint(data, i)
            if type_key in (25, 26, 31):  # KeyedObject/Property, timeline
                opacity_keyframes = False
            has_opacity = False
            while True:
                prop, i = varint(data, i)
                if prop == 0:
                    if type_key in (2, 3) and not has_opacity:
                        inserts.append(i - 1)  # before the terminator
                    break
                backing = types.get(prop)
                if backing is None:
                    return None
                value_at = i
                if backing == 0:
                    value, i = varint(data, i)
                    if type_key == 26 and prop == 53:
                        opacity_keyframes = value == 18
                elif backing == 1:
                    length, i = varint(data, i)
                    i += length
                else:  # float or color, 4 bytes
                    i += 4
                    if backing == 2 and (
                            (type_key in (2, 3) and prop == 18)
                            or (type_key == 30 and prop == 70
                                and opacity_keyframes)):
                        out[value_at:value_at + 4] = b"\x00\x00\x00\x00"
                if type_key in (2, 3) and prop == 18:
                    has_opacity = True
        if i != len(data):
            return None
    except (IndexError, struct.error):
        return None
    for at in sorted(inserts, reverse=True):
        out[at:at] = b"\x12\x00\x00\x00\x00"  # property 18, float 0.0
    return bytes(out)

def _startup_replacements(zin: zipfile.ZipFile) -> dict[str, bytes]:
    """Replace the in-app startup animation so no Morphe M ever shows.

    The launcher icon and system splash already show the QM icon, but
    the app then plays its own startup animation: Lottie JSON files
    (morphe_startup_animation{,_play}.json) and Rive glow files
    (morphe_startup_animation_glow_*.riv) that draw a glowing M.
    Both Lottie files become a QM-icon fade/scale Lottie (committed
    asset, same 432x432/60fps/42-frame timing). The Rive glow files
    keep their original artboard/timeline/colors (the app looks those
    up and toasts if missing) with every opacity zeroed, so that path
    renders nothing instead of the M. Dex/manifest/arsc untouched.
    """
    names = set(zin.namelist())
    out: dict[str, bytes] = {}
    lottie_path = BRANDING_DIR / "startup" / "qms_startup_animation.json"
    if lottie_path.is_file():
        lottie = lottie_path.read_bytes()
        for name in ("res/raw/morphe_startup_animation.json",
                     "res/raw/morphe_startup_animation_play.json"):
            if name in names and zin.read(name) != lottie:
                out[name] = lottie
    else:
        warn("startup: QM lottie asset missing, leaving animation as-is")
    for name in sorted(names):
        if name.startswith("res/raw/morphe_startup_animation_glow_") \
                and name.endswith(".riv"):
            hidden = _hide_rive_artwork(zin.read(name))
            if hidden is None:
                warn(f"startup: could not parse {name}, leaving glow as-is")
            elif hidden != zin.read(name):
                out[name] = hidden
    if out:
        log(f"Rebrand: {len(out)} startup-animation files replaced "
            "(QM lottie, hidden glow)")
    return out



# Stock header wordmark files (DEFAULT/REGULAR/PREMIUM logo entries),
# obfuscated entry name -> (theme, width, height). Mapped from
# aapt2 dump resources on YouTube 21.35.448; entry names may change
# with a new stock version, in which case the custom header PNGs
# below still apply and the stock logo simply stays.
_HEADER_STOCK = {
    # yt_wordmark_header_dark / _light (PNG)
    "res/yrm.png": ("dark", 122, 48), "res/0CS.png": ("dark", 184, 72),
    "res/iWl.png": ("dark", 244, 96), "res/vDo.png": ("dark", 366, 144),
    "res/uSw.png": ("dark", 488, 192),
    "res/3dV.png": ("light", 122, 48), "res/hiC.png": ("light", 184, 72),
    "res/j28.png": ("light", 244, 96),
    "res/ZI5.png": ("light", 366, 144), "res/tM3.png": ("light", 488, 192),
    # yt_premium_wordmark_header_dark / _light (PNG)
    "res/UUQ.png": ("dark", 129, 48), "res/eqG.png": ("dark", 194, 72),
    "res/MQe.png": ("dark", 258, 96), "res/cXD.png": ("dark", 387, 144),
    "res/Lgq.png": ("dark", 516, 192),
    "res/F0v.png": ("light", 129, 48), "res/Szm.png": ("light", 194, 72),
    "res/BVD.png": ("light", 258, 96), "res/f5q.png": ("light", 387, 144),
    "res/sgg.png": ("light", 516, 192),
    # yt_ringo2_wordmark_header_dark / _light (WebP)
    "res/3FK.webp": ("dark", 122, 48), "res/1zM.webp": ("dark", 183, 72),
    "res/pxX.webp": ("dark", 244, 96), "res/8v1.webp": ("dark", 366, 144),
    "res/VpS.webp": ("dark", 488, 192),
    "res/2Gx.webp": ("light", 122, 48), "res/IrU.webp": ("light", 183, 72),
    "res/vOU.webp": ("light", 244, 96), "res/NDx.webp": ("light", 366, 144),
    "res/4GT.webp": ("light", 488, 192),
    # yt_ringo2_premium_wordmark_header_dark / _light (WebP)
    "res/NwE.webp": ("dark", 129, 48), "res/IXf.webp": ("dark", 194, 72),
    "res/a-o.webp": ("dark", 258, 96), "res/eDF.webp": ("dark", 387, 144),
    "res/HUP.webp": ("dark", 516, 192),
    "res/YwR.webp": ("light", 129, 48), "res/dxH.webp": ("light", 194, 72),
    "res/A_0.webp": ("light", 258, 96), "res/GQi.webp": ("light", 387, 144),
    "res/SOJ.webp": ("light", 516, 192),
}

# "YouTube / QM Premium" lettering as flattened glyph outlines for the
# 516x192 morphe_header vector (MORPHE logo entry), generated from
# Liberation Sans Bold; see branding/generate_branding.py for the
# raster version. Relative-move encoding, integer coordinates.
_HEADER_TEXT_PATH = (
    "m202 69l0 23 -11 0 0 -23 -20 -32 12 0 14 23 13 -23 12 0zm67 2l-1 9 "
    "-5 7 -6 4 -9 2 -9 -2 -7 -4 -4 -7 -2 -9 2 -9 4 -7 7 -4 9 -2 9 1 7 5 "
    "4 6 1 10zm-11 0l-4 -12 -5 -2 -6 1 -5 8 2 15 5 4 7 -1 4 -5 2 -8zm30 "
    "-21l1 29 2 4 5 2 4 -2 4 -6 1 -27 11 0 0 42 -11 0 0 -8 -6 7 -8 2 -8 "
    "-2 -5 -7 -1 -34zm63 -4l0 46 -11 0 0 -46 -18 0 0 -9 47 0 0 9zm35 "
    "4l0 29 3 4 4 2 5 -2 4 -6 0 -27 11 0 1 42 -11 0 -1 -8 -5 7 -8 2 -8 "
    "-2 -5 -7 -1 -34zm78 21l-2 13 -6 7 -12 1 -9 -7 0 7 -11 0 0 -58 11 0 "
    "0 23 8 -7 13 0 6 8 2 13zm-11 0l-4 -13 -5 -1 -4 1 -5 10 3 14 5 3 6 "
    "-1 4 -13zm38 22l-9 -2 -6 -4 -4 -7 -1 -9 1 -10 4 -6 6 -5 9 -1 7 1 7 "
    "5 3 7 1 11 -27 0 2 8 4 4 7 0 3 -5 11 1 -7 9 -11 3zm0 -37l-6 3 -3 7 "
    "17 0 -3 -8 -5 -2zM0,0m213 139l-4 12 -10 7 3 4 7 1 0 5 -6 1 -7 -2 "
    "-5 -9 -12 -5 -5 -14 2 -9 3 -6 7 -4 8 -1 8 1 6 4 4 6 1 9zm-8 0l-4 "
    "-11 -10 -3 -7 6 -1 11 4 8 9 2 7 -4 2 -9zm46 19l1 -32 -10 32 -6 0 "
    "-10 -32 0 32 -7 0 0 -39 11 0 9 29 9 -29 10 0 0 39zm62 -26l-1 6 -5 "
    "5 -17 1 0 14 -8 0 0 -39 24 2 5 4 2 7zm-8 0l-3 -6 -12 0 0 12 12 0 3 "
    "-6zm14 26l0 -30 7 0 1 7 2 -6 5 -1 2 0 0 7 -5 0 -3 3 -1 20zm34 "
    "1l-10 -4 -4 -12 4 -11 10 -4 10 4 3 13 -19 0 4 8 5 0 2 -3 8 1 -5 6 "
    "-8 2zm0 -26l-4 2 -2 5 12 0 -2 -6 -4 -1zm36 25l0 -20 -4 -4 -5 5 0 "
    "19 -8 0 0 -30 7 0 1 6 3 -5 5 -1 5 1 3 5 5 -5 7 -1 6 6 0 24 -7 0 0 "
    "-20 -5 -4 -5 5 0 19zm33 -35l0 -6 7 0 0 6zm0 35l0 -30 7 0 0 30zm23 "
    "-30l0 21 5 4 6 -5 0 -20 8 0 0 30 -7 0 -1 -6 -4 5 -5 2 -6 -2 -3 -5 "
    "-1 -24zm44 30l0 -20 -5 -4 -4 5 -1 19 -7 0 -1 -30 8 0 0 6 4 -5 5 -1 "
    "5 1 3 5 5 -5 6 -1 6 6 1 24 -8 0 0 -20 -4 -4 -5 5 0 19z"
)


def _rewrite_header_vector(data: bytes) -> bytes | None:
    """Turn the morphe_header vector into the QM Premium header.

    Same in-place technique as the settings icon: only pathData
    strings (space-padded to original length) and fillColor typed
    values change; viewport (516x192), dimensions and structure are
    untouched. The longest path becomes the lettering (keeping its
    white/black fill), the next the red play button, the next the
    white triangle, the rest degenerate/transparent.
    """
    try:
        typ, header_size, pool_size = struct.unpack_from("<HHI", data, 8)
        if typ != 1:
            return None
        count, _styles, _flags, strings_start, _ = struct.unpack_from(
            "<IIIII", data, 16)
        offsets = struct.unpack_from(f"<{count}I", data, 8 + header_size)

        def get_string(index: int) -> tuple[str, int, int]:
            pos = 8 + strings_start + offsets[index]

            def read_len(p: int) -> tuple[int, int]:
                value = data[p]
                if value & 0x80:
                    return ((value & 0x7F) << 8) | data[p + 1], p + 2
                return value, p + 1

            _utf16_len, pos = read_len(pos)
            length, pos = read_len(pos)
            return data[pos:pos + length].decode("utf-8"), pos, length

        paths = []  # (pathData pos, length, fillColor typed-value offset)
        offset = 8 + pool_size
        while offset + 8 <= len(data):
            chunk_type, _ch, size = struct.unpack_from("<HHI", data, offset)
            if size <= 0:
                break
            if chunk_type == 0x0102:
                elem, _p, _l = get_string(
                    struct.unpack_from("<I", data, offset + 20)[0])
                if elem == "path":
                    attr_start, attr_size, attr_count = struct.unpack_from(
                        "<HHH", data, offset + 24)
                    fill_off = path_span = None
                    for a in range(attr_count):
                        ao = offset + 16 + attr_start + a * attr_size
                        _ns, an, raw = struct.unpack_from("<III", data, ao)
                        attr_name, _p, _l = get_string(an)
                        if attr_name == "fillColor":
                            fill_off = ao + 12
                        elif attr_name == "pathData":
                            _s, pos, length = get_string(raw)
                            path_span = (pos, length)
                    if fill_off is not None and path_span is not None:
                        paths.append((path_span[0], path_span[1], fill_off))
            offset += size
    except (struct.error, IndexError, UnicodeDecodeError):
        return None
    if len(paths) < 3 or max(p[1] for p in paths) < len(_HEADER_TEXT_PATH):
        return None
    play = ("M47,38h71a32,32 0 0 1 32,32v52a32,32 0 0 1-32,32H47"
            "a32,32 0 0 1-32-32V70a32,32 0 0 1 32-32z")
    triangle = "M68,70l52,26-52,26z"
    ranked = sorted(paths, key=lambda p: -p[1])
    plan = {ranked[0]: (_HEADER_TEXT_PATH, None),
            ranked[1]: (play, 0xFFE62117),
            ranked[2]: (triangle, 0xFFFFFFFF)}
    out = bytearray(data)
    for span in paths:
        pos, length, fill_off = span
        replacement, color = plan.get(span, ("M0,0L0,0", 0x00000000))
        if len(replacement) > length:
            return None
        out[pos:pos + length] = replacement.encode().ljust(length, b" ")
        if color is not None:
            out[fill_off + 3] = 29  # typed value: color
            struct.pack_into("<I", out, fill_off + 4, color)
    return bytes(out)


def _header_replacements(zin: zipfile.ZipFile) -> dict[str, bytes]:
    """Header logo -> 'YouTube QM Premium' for every logo entry.

    The header setting offers DEFAULT/REGULAR/PREMIUM (stock wordmark
    PNG/WebP files), MORPHE (morphe_header vector) and CUSTOM
    (morphe_header_custom PNGs). Replace all of them so the header
    reads YouTube QM Premium whichever entry is selected.
    """
    names = set(zin.namelist())
    out: dict[str, bytes] = {}

    def put(name: str, data: bytes) -> None:
        if name in names and zin.read(name) != data:
            out[name] = data

    stock_dir = BRANDING_DIR / "header" / "stock"
    for entry, (theme, w, h) in _HEADER_STOCK.items():
        ext = entry.rsplit(".", 1)[-1]
        asset = stock_dir / f"header_{theme}_{w}x{h}.{ext}"
        if asset.is_file() and entry in names:
            # Obfuscated names are mapped from one stock version; on a
            # different base the same name may be another resource.
            # Only replace when the existing image has the expected
            # dimensions.
            if _image_size(zin.read(entry)) == (w, h):
                put(entry, asset.read_bytes())
            else:
                warn(f"header: {entry} is "
                     f"{_image_size(zin.read(entry))}, expected "
                     f"{(w, h)}; leaving stock header for this entry")
        elif entry in names:
            warn(f"header: stock asset missing for {entry}")
    for dpi in ("hdpi", "xhdpi", "xxhdpi", "xxxhdpi"):
        for theme in ("dark", "light"):
            entry = f"res/drawable-{dpi}/morphe_header_custom_{theme}.png"
            asset = (BRANDING_DIR / "header" / f"drawable-{dpi}"
                     / f"morphe_header_custom_{theme}.png")
            if asset.is_file():
                put(entry, asset.read_bytes())
    for theme in ("dark", "light"):
        entry = f"res/drawable/morphe_header_{theme}.xml"
        if entry in names:
            edited = _rewrite_header_vector(zin.read(entry))
            if edited is not None:
                put(entry, edited)
            else:
                warn(f"header: could not rewrite {entry}, leaving it")
    if out:
        log(f"Rebrand: {len(out)} header logo files replaced "
            "(YouTube QM Premium)")
    return out


# --------------------------------------------------------------------------
# Optional PIN gate on the settings About (info) button
# --------------------------------------------------------------------------

_PIN_LISTENER_SMALI = '''.class public final Lapp/morphe/extension/shared/settings/search/QmsPinGateListener;
.super Ljava/lang/Object;
.implements Landroid/content/DialogInterface$OnClickListener;

.field private final controller:Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;

.field private final editText:Landroid/widget/EditText;

.method public constructor <init>(Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;Landroid/widget/EditText;)V
    .registers 3
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput-object p1, p0, Lapp/morphe/extension/shared/settings/search/QmsPinGateListener;->controller:Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;
    iput-object p2, p0, Lapp/morphe/extension/shared/settings/search/QmsPinGateListener;->editText:Landroid/widget/EditText;
    return-void
.end method

.method public onClick(Landroid/content/DialogInterface;I)V
    .registers 6
    iget-object v0, p0, Lapp/morphe/extension/shared/settings/search/QmsPinGateListener;->editText:Landroid/widget/EditText;
    invoke-virtual {v0}, Landroid/widget/EditText;->getText()Landroid/text/Editable;
    move-result-object v1
    invoke-interface {v1}, Landroid/text/Editable;->toString()Ljava/lang/String;
    move-result-object v1
    const-string v2, "__QMS_PIN__"
    invoke-virtual {v2, v1}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z
    move-result v1
    if-eqz v1, :wrong_pin
    iget-object v0, p0, Lapp/morphe/extension/shared/settings/search/QmsPinGateListener;->controller:Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;
    invoke-virtual {v0}, Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;->showAboutDialogReal()V
    return-void
    :wrong_pin
    invoke-virtual {v0}, Landroid/view/View;->getContext()Landroid/content/Context;
    move-result-object v0
    const-string v1, "\\u0643\\u0644\\u0645\\u0629 \\u0627\\u0644\\u0645\\u0631\\u0648\\u0631 \\u063a\\u064a\\u0631 \\u0635\\u062d\\u064a\\u062d\\u0629"
    const/4 v2, 0x0
    invoke-static {v0, v1, v2}, Landroid/widget/Toast;->makeText(Landroid/content/Context;Ljava/lang/CharSequence;I)Landroid/widget/Toast;
    move-result-object v0
    invoke-virtual {v0}, Landroid/widget/Toast;->show()V
    return-void
.end method
'''

_PIN_GATE_METHOD = '''.method private showAboutDialog()V
    .registers 7
    iget-object v0, p0, Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;->activity:Landroid/app/Activity;
    new-instance v1, Landroid/widget/EditText;
    invoke-direct {v1, v0}, Landroid/widget/EditText;-><init>(Landroid/content/Context;)V
    const/16 v2, 0x12
    invoke-virtual {v1, v2}, Landroid/widget/EditText;->setInputType(I)V
    const-string v2, "PIN"
    invoke-virtual {v1, v2}, Landroid/widget/EditText;->setHint(Ljava/lang/CharSequence;)V
    new-instance v2, Landroid/app/AlertDialog$Builder;
    invoke-direct {v2, v0}, Landroid/app/AlertDialog$Builder;-><init>(Landroid/content/Context;)V
    const-string v3, "\\u0623\\u062f\\u062e\\u0644 \\u0643\\u0644\\u0645\\u0629 \\u0627\\u0644\\u0645\\u0631\\u0648\\u0631"
    invoke-virtual {v2, v3}, Landroid/app/AlertDialog$Builder;->setTitle(Ljava/lang/CharSequence;)Landroid/app/AlertDialog$Builder;
    invoke-virtual {v2, v1}, Landroid/app/AlertDialog$Builder;->setView(Landroid/view/View;)Landroid/app/AlertDialog$Builder;
    new-instance v3, Lapp/morphe/extension/shared/settings/search/QmsPinGateListener;
    invoke-direct {v3, p0, v1}, Lapp/morphe/extension/shared/settings/search/QmsPinGateListener;-><init>(Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;Landroid/widget/EditText;)V
    const v4, 0x104000a
    invoke-virtual {v2, v4, v3}, Landroid/app/AlertDialog$Builder;->setPositiveButton(ILandroid/content/DialogInterface$OnClickListener;)Landroid/app/AlertDialog$Builder;
    const v4, 0x1040000
    const/4 v5, 0x0
    invoke-virtual {v2, v4, v5}, Landroid/app/AlertDialog$Builder;->setNegativeButton(ILandroid/content/DialogInterface$OnClickListener;)Landroid/app/AlertDialog$Builder;
    invoke-virtual {v2}, Landroid/app/AlertDialog$Builder;->show()Landroid/app/AlertDialog;
    return-void
.end method

'''


def _about_pin_replacement(zin: zipfile.ZipFile, java: Path,
                           pin: str,
                           existing: dict | None = None) -> dict[str, bytes]:
    """Rebuild the one dex holding the settings search controller with a
    PIN prompt in front of the About dialog.

    Proper baksmali/smali round-trip, so dex string order, checksums and
    signatures are regenerated correctly (raw dex string edits crash).
    The PIN is supplied by the builder user (--about-pin) and is only
    embedded in the produced APK, never stored in this builder.
    """
    if not re.fullmatch(r"[0-9]{4,8}", pin or ""):
        die("--about-pin must be 4-8 digits")
    dex_name = None
    for name in zin.namelist():
        if name.endswith(".dex"):
            data = zin.read(name)
            if b"BaseSearchViewController" in data and \
                    b"showAboutDialog" in data:
                dex_name = name
                dex_data = data
                break
    if dex_name is None:
        return _about_pin_preference_replacement(zin, java, pin, existing)
    base = "https://bitbucket.org/JesusFreke/smali/downloads/"
    baksmali = download(base + "baksmali-2.5.2.jar",
                        TOOLCHAIN / "baksmali-2.5.2.jar", "baksmali 2.5.2")
    smali = download(base + "smali-2.5.2.jar",
                     TOOLCHAIN / "smali-2.5.2.jar", "smali 2.5.2")
    with tempfile.TemporaryDirectory(prefix="qms-pin-") as tmp:
        work = Path(tmp)
        (work / "in.dex").write_bytes(dex_data)
        proc = subprocess.run(
            [str(java), "-jar", str(baksmali), "d", str(work / "in.dex"),
             "-o", str(work / "out")], capture_output=True, text=True)
        if proc.returncode != 0:
            die(f"baksmali failed:\\n{proc.stdout}\\n{proc.stderr}")
        ctrl = (work / "out/app/morphe/extension/shared/settings/search/"
                "BaseSearchViewController.smali")
        text = ctrl.read_text(encoding="utf-8")
        old = ".method private showAboutDialog()V"
        if text.count(old) != 1:
            die("About PIN gate: showAboutDialog not found exactly once")
        text = text.replace(
            old, _PIN_GATE_METHOD +
            ".method showAboutDialogReal()V", 1)
        ctrl.write_text(text, encoding="utf-8")
        listener = ctrl.with_name("QmsPinGateListener.smali")
        listener.write_text(
            _PIN_LISTENER_SMALI.replace("__QMS_PIN__", pin),
            encoding="utf-8")
        proc = subprocess.run(
            [str(java), "-jar", str(smali), "a", str(work / "out"),
             "-o", str(work / "out.dex")], capture_output=True, text=True)
        if proc.returncode != 0:
            die(f"smali failed:\\n{proc.stdout}\\n{proc.stderr}")
        new_dex = (work / "out.dex").read_bytes()
    if b"QmsPinGateListener" not in new_dex or \
            b"showAboutDialogReal" not in new_dex:
        die("About PIN gate: rebuilt dex is missing the gate")
    log(f"Rebrand: About PIN gate added to {dex_name} "
        "(baksmali/smali rebuild)")
    return {dex_name: new_dex}



_PIN_PREF_LISTENER_SMALI = _PIN_LISTENER_SMALI.replace(
    "Lapp/morphe/extension/shared/settings/search/QmsPinGateListener;",
    "Lapp/morphe/extension/shared/settings/preference/about/QmsPinGateListener;").replace(
    ".field private final controller:Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;",
    ".field private final controller:Lapp/morphe/extension/shared/settings/preference/about/MorpheAboutPreference;\n\n.field private final preference:Landroid/preference/Preference;").replace(
    ".method public constructor <init>(Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;Landroid/widget/EditText;)V\n    .registers 3",
    ".method public constructor <init>(Lapp/morphe/extension/shared/settings/preference/about/MorpheAboutPreference;Landroid/preference/Preference;Landroid/widget/EditText;)V\n    .registers 4").replace(
    "iput-object p1, p0, Lapp/morphe/extension/shared/settings/preference/about/QmsPinGateListener;->controller:Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;\n    iput-object p2, p0,",
    "iput-object p1, p0, Lapp/morphe/extension/shared/settings/preference/about/QmsPinGateListener;->controller:Lapp/morphe/extension/shared/settings/preference/about/MorpheAboutPreference;\n    iput-object p2, p0, Lapp/morphe/extension/shared/settings/preference/about/QmsPinGateListener;->preference:Landroid/preference/Preference;\n    iput-object p3, p0,").replace(
    "iget-object v0, p0, Lapp/morphe/extension/shared/settings/preference/about/QmsPinGateListener;->controller:Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;\n    invoke-virtual {v0}, Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;->showAboutDialogReal()V",
    "iget-object v0, p0, Lapp/morphe/extension/shared/settings/preference/about/QmsPinGateListener;->controller:Lapp/morphe/extension/shared/settings/preference/about/MorpheAboutPreference;\n    iget-object v1, p0, Lapp/morphe/extension/shared/settings/preference/about/QmsPinGateListener;->preference:Landroid/preference/Preference;\n    invoke-virtual {v0, v1}, Lapp/morphe/extension/shared/settings/preference/about/MorpheAboutPreference;->lambda$new$1Real(Landroid/preference/Preference;)Z")

_PIN_PREF_GATE_METHOD = _PIN_GATE_METHOD.replace(
    ".method private showAboutDialog()V\n    .registers 7\n    iget-object v0, p0, Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;->activity:Landroid/app/Activity;",
    ".method private synthetic lambda$new$1(Landroid/preference/Preference;)Z\n    .registers 7\n    invoke-virtual {p1}, Landroid/preference/Preference;->getContext()Landroid/content/Context;\n    move-result-object v0").replace(
    "new-instance v3, Lapp/morphe/extension/shared/settings/search/QmsPinGateListener;\n    invoke-direct {v3, p0, v1}, Lapp/morphe/extension/shared/settings/search/QmsPinGateListener;-><init>(Lapp/morphe/extension/shared/settings/search/BaseSearchViewController;Landroid/widget/EditText;)V",
    "new-instance v3, Lapp/morphe/extension/shared/settings/preference/about/QmsPinGateListener;\n    invoke-direct {v3, p0, p1, v1}, Lapp/morphe/extension/shared/settings/preference/about/QmsPinGateListener;-><init>(Lapp/morphe/extension/shared/settings/preference/about/MorpheAboutPreference;Landroid/preference/Preference;Landroid/widget/EditText;)V").replace(
    "invoke-virtual {v2}, Landroid/app/AlertDialog$Builder;->show()Landroid/app/AlertDialog;\n    return-void",
    "invoke-virtual {v2}, Landroid/app/AlertDialog$Builder;->show()Landroid/app/AlertDialog;\n    const/4 v0, 0x0\n    return v0")


def _about_pin_preference_replacement(zin, java, pin, existing=None):
    """Older bundles: About is a settings preference, not a toolbar
    info button. Gate MorpheAboutPreference's click lambda instead."""
    dex_name = dex_data = None
    for name in zin.namelist():
        if name.endswith(".dex"):
            data = (existing or {}).get(name) or zin.read(name)
            if b"MorpheAboutPreference" in data and \
                    b"lambda$new$1" in data and b"app-name" in data:
                dex_name, dex_data = name, data
                break
    if dex_name is None:
        die("About PIN gate: settings controller dex not found")
    base = "https://bitbucket.org/JesusFreke/smali/downloads/"
    baksmali = download(base + "baksmali-2.5.2.jar",
                        TOOLCHAIN / "baksmali-2.5.2.jar", "baksmali 2.5.2")
    smali = download(base + "smali-2.5.2.jar",
                     TOOLCHAIN / "smali-2.5.2.jar", "smali 2.5.2")
    with tempfile.TemporaryDirectory(prefix="qms-pin-") as tmp:
        work = Path(tmp)
        (work / "in.dex").write_bytes(dex_data)
        proc = subprocess.run(
            [str(java), "-jar", str(baksmali), "d", str(work / "in.dex"),
             "-o", str(work / "out")], capture_output=True, text=True)
        if proc.returncode != 0:
            die(f"baksmali failed:\n{proc.stdout}\n{proc.stderr}")
        pref = (work / "out/app/morphe/extension/shared/settings/"
                "preference/about/MorpheAboutPreference.smali")
        text = pref.read_text(encoding="utf-8")
        old = ".method private synthetic lambda$new$1" \
              "(Landroid/preference/Preference;)Z"
        if text.count(old) != 1:
            die("About PIN gate: About preference click not found")
        text = text.replace(
            old, _PIN_PREF_GATE_METHOD +
            ".method synthetic lambda$new$1Real"
            "(Landroid/preference/Preference;)Z", 1)
        pref.write_text(text, encoding="utf-8")
        listener = pref.with_name("QmsPinGateListener.smali")
        listener.write_text(
            _PIN_PREF_LISTENER_SMALI.replace("__QMS_PIN__", pin),
            encoding="utf-8")
        proc = subprocess.run(
            [str(java), "-jar", str(smali), "a", str(work / "out"),
             "-o", str(work / "out.dex")], capture_output=True, text=True)
        if proc.returncode != 0:
            die(f"smali failed:\n{proc.stdout}\n{proc.stderr}")
        new_dex = (work / "out.dex").read_bytes()
    if b"QmsPinGateListener" not in new_dex or \
            b"lambda$new$1Real" not in new_dex:
        die("About PIN gate: rebuilt dex is missing the gate")
    log(f"Rebrand: About PIN gate added to {dex_name} "
        "(preference click, baksmali/smali rebuild)")
    return {dex_name: new_dex}



def _about_branding_replacement(zin: zipfile.ZipFile,
                                java: Path) -> dict[str, bytes]:
    """About dialog: title "Morphe" -> QMS, M logo -> QM user logo.

    The About page is HTML built in MorpheAboutPreference: one
    const-string holds the inline SVG M logo and
    <div class="app-name">Morphe</div>. Rewrite only that string in
    smali (logo becomes the QM artwork as a data-URI image from
    branding/about-logo.jpg) and rebuild that one dex with
    baksmali/smali, so dex string order/checksums stay correct.
    Functional Morphe strings (URLs, class names) are untouched.
    """
    logo_path = BRANDING_DIR / "about-logo.jpg"
    if not logo_path.is_file():
        warn("About branding: branding/about-logo.jpg missing, skipping")
        return {}
    dex_name = None
    for name in zin.namelist():
        if name.endswith(".dex"):
            data = zin.read(name)
            if b"MorpheAboutPreference" in data and \
                    b"app-name" in data and b"dialog-header" in data:
                dex_name, dex_data = name, data
                break
    if dex_name is None:
        warn("About branding: About dex not found, skipping")
        return {}
    img = ("<img src='data:image/jpeg;base64,"
           + base64.b64encode(logo_path.read_bytes()).decode()
           + "' style='width:100%;height:100%;object-fit:cover;"
             "border-radius:22%'/>")
    base = "https://bitbucket.org/JesusFreke/smali/downloads/"
    baksmali = download(base + "baksmali-2.5.2.jar",
                        TOOLCHAIN / "baksmali-2.5.2.jar", "baksmali 2.5.2")
    smali = download(base + "smali-2.5.2.jar",
                     TOOLCHAIN / "smali-2.5.2.jar", "smali 2.5.2")
    with tempfile.TemporaryDirectory(prefix="qms-about-") as tmp:
        work = Path(tmp)
        (work / "in.dex").write_bytes(dex_data)
        proc = subprocess.run(
            [str(java), "-jar", str(baksmali), "d", str(work / "in.dex"),
             "-o", str(work / "out")], capture_output=True, text=True)
        if proc.returncode != 0:
            die(f"baksmali failed:\n{proc.stdout}\n{proc.stderr}")
        pref = (work / "out/app/morphe/extension/shared/settings/"
                "preference/about/MorpheAboutPreference.smali")
        if not pref.is_file():
            warn("About branding: MorpheAboutPreference.smali not in "
                 f"{dex_name}, skipping")
            return {}
        text = pref.read_text(encoding="utf-8")
        pattern = re.compile(
            r'(<div class=\\"app-logo\\">)<svg .*?</svg>'
            r'(</div><div><div class=\\"app-name\\">)Morphe(</div>)')
        text, count = pattern.subn(
            lambda m: m.group(1) + img + m.group(2) + BRAND_NAME
            + m.group(3), text, count=1)
        if count != 1:
            # Older bundles (e.g. patches 1.45): logo is an <img>
            # whose src is filled from a remote URL via String.format,
            # and the title is a separate const-string. Swap the img
            # template for the QM data-URI (extra format arg is
            # ignored) and rename the title.
            text, c1 = re.subn(
                r'<img src=\\"%s\\" onerror=\\"[^"]*?\\" />',
                lambda m: img, text, count=1)
            text, c2 = re.subn(
                r'(<div class=\\"app-name\\">)Morphe(</div>)',
                lambda m: m.group(1) + BRAND_NAME + m.group(2),
                text, count=1)
            if c1 != 1 or c2 != 1:
                warn("About branding: About header string not matched, "
                     "skipping")
                return {}
        pref.write_text(text, encoding="utf-8")
        # The shared AboutDialogStyle.LOGO SVG (credits/supporters
        # dialogs) gets the same QM artwork.
        style = pref.with_name("AboutDialogStyle.smali")
        if style.is_file():
            stext = style.read_text(encoding="utf-8")
            stext, scount = re.subn(
                r'(LOGO:Ljava/lang/String; = ")<svg .*?</svg>(")',
                lambda m: m.group(1) + img + m.group(2), stext, count=1)
            if scount == 1:
                style.write_text(stext, encoding="utf-8")
        proc = subprocess.run(
            [str(java), "-jar", str(smali), "a", str(work / "out"),
             "-o", str(work / "out.dex")], capture_output=True, text=True)
        if proc.returncode != 0:
            die(f"smali failed:\n{proc.stdout}\n{proc.stderr}")
        new_dex = (work / "out.dex").read_bytes()
    if b"app-name\\\">QMS</div>" not in new_dex and \
            b'app-name">QMS</div>' not in new_dex:
        die("About branding: rebuilt dex is missing QMS title")
    if b"morphe-mark" in new_dex:
        die("About branding: rebuilt dex still has the M logo SVG")
    log(f"Rebrand: About title/logo -> {BRAND_NAME}/QM in {dex_name} "
        "(baksmali/smali rebuild)")
    return {dex_name: new_dex}


# User-visible "Morphe" strings hard-coded in extension dexes (the
# settings JSON / resources.arsc copies are already rebranded above).
# Exact (smali file suffix, old, new) display-string replacements only:
# package/class/preference-key names, URLs, user-agents, thread names
# and license attributions deliberately stay Morphe (functional/legal).
_DEX_DISPLAY_REBRAND = (
    # Export folder default: Download/Morphe videos -> Download/QMS videos
    ("patches/OfflineVideoExporter.smali",
     '"Morphe videos"', '"QMS videos"'),
    ("patches/OfflineVideoExporter.smali",
     '"Morphe music"', '"QMS music"'),
    # Toasts
    ("patches/PatchesUpdateNoticePatch.smali",
     '"Could not open Morphe Manager"', '"Could not open QMS Manager"'),
    ("settings/YouTubeActivityHook.smali",
     '"Failed to open Morphe settings"', '"Failed to open QMS settings"'),
    # Clipboard label
    ("shared/Utils.smali", '"Morphe"', '"QMS"'),
    # About credits project display name (URL untouched)
    ("about/MorpheCreditsDialog.smali", '"Morphe"', '"QMS"'),
    # Crash-log folder + file headers
    ("patches/CrashLogPatch.smali", '"Morphe"', '"QMS"'),
    ("patches/CrashLogPatch.smali",
     '"Morphe crash log\\n\\n"', '"QMS crash log\\n\\n"'),
    ("patches/CrashLogPatch.smali",
     '"Morphe native crash log\\n\\n"', '"QMS native crash log\\n\\n"'),
    ("patches/CrashLogPatch.smali",
     '"\\nMorphe logs:\\n"', '"\\nQMS logs:\\n"'),
    # Discord rich-presence activity names (visible on the profile)
    ("discordrpc/DiscordRpcPatch$ActivityName.smali",
     '"YouTube Morphe"', '"YouTube QMS"'),
    ("discordrpc/DiscordRpcPatch$ActivityName.smali",
     '"YouTube Music Morphe"', '"YouTube Music QMS"'),
    ("discordrpc/DiscordRpcPatch$ActivityName.smali",
     '"YT Music Morphe"', '"YT Music QMS"'),
    # Vendor tag written into exported audio files
    ("patches/AudioTagWriter.smali", '"Morphe"', '"QMS"'),
)


def _dex_display_rebrand_replacements(
        zin: zipfile.ZipFile, java: Path,
        existing: dict[str, bytes]) -> dict[str, bytes]:
    """Rebrand hard-coded display strings in extension dexes.

    Each affected dex is rebuilt with baksmali/smali (correct string
    order/checksums), starting from any already-replaced bytes in
    ``existing`` so the About branding / PIN gate survive. Only the
    exact display strings in _DEX_DISPLAY_REBRAND change.
    """
    base = "https://bitbucket.org/JesusFreke/smali/downloads/"
    baksmali = download(base + "baksmali-2.5.2.jar",
                        TOOLCHAIN / "baksmali-2.5.2.jar", "baksmali 2.5.2")
    smali = download(base + "smali-2.5.2.jar",
                     TOOLCHAIN / "smali-2.5.2.jar", "smali 2.5.2")
    needles = {old.strip('"').encode()
               for _suffix, old, _new in _DEX_DISPLAY_REBRAND}
    out: dict[str, bytes] = {}
    for name in zin.namelist():
        if not name.endswith(".dex"):
            continue
        dex_data = existing.get(name) or zin.read(name)
        if not any(n in dex_data for n in needles):
            continue
        with tempfile.TemporaryDirectory(prefix="qms-dex-") as tmp:
            work = Path(tmp)
            (work / "in.dex").write_bytes(dex_data)
            proc = subprocess.run(
                [str(java), "-jar", str(baksmali), "d",
                 str(work / "in.dex"), "-o", str(work / "out")],
                capture_output=True, text=True)
            if proc.returncode != 0:
                die(f"baksmali failed:\n{proc.stdout}\n{proc.stderr}")
            changed = 0
            for suffix, old, new in _DEX_DISPLAY_REBRAND:
                for smali_file in (work / "out").rglob("*.smali"):
                    if not str(smali_file).endswith(suffix):
                        continue
                    text = smali_file.read_text(encoding="utf-8")
                    if old in text:
                        smali_file.write_text(
                            text.replace(old, new), encoding="utf-8")
                        changed += text.count(old)
            # Rebuild even when nothing matched: the round-trip drops
            # unused display strings left in the dex string pool.
            proc = subprocess.run(
                [str(java), "-jar", str(smali), "a", str(work / "out"),
                 "-o", str(work / "out.dex")],
                capture_output=True, text=True)
            if proc.returncode != 0:
                die(f"smali failed:\n{proc.stdout}\n{proc.stderr}")
            out[name] = (work / "out.dex").read_bytes()
        log(f"Rebrand: {changed} display strings -> {BRAND_NAME} in "
            f"{name} (baksmali/smali rebuild)")
    return out


# User-visible Morphe links (About tiles fetched from the Morphe API,
# contributors/supporters tiles, the update-manager button, and the
# openLink targets in the update/GmsCore/experimental notices and the
# PoToken helper preference) are removed at Qusayy's request
# (2026-12-20). The About HTML wrapper drops the whole links section
# and the manager update button; the remaining hard-coded link targets
# are neutralised to qms.invalid so nothing tappable leads to Morphe.
# Deliberately kept (internal/functional/legal, never displayed as
# links): api.morphe.software (About/update data fetch), the raw
# CHANGELOG / MicroG app-release fetch URLs, CDN action-bar assets,
# and the GPL NOTICE text with its source URL in the licenses dialog
# (GPLv3 Section 7b requires preserving that notice).
_MORPHE_LINK_NEUTRALISE = (
    ("https://morphe.software/close/", "https://qms.invalid/close/"),
    ("https://morphe.software/credits/", "https://qms.invalid/credits/"),
    ("https://morphe.software/supporters/",
     "https://qms.invalid/supporters/"),
    ("https://morphe.software/manager/", "https://qms.invalid/manager/"),
    ("https://morphe.software/microg", "https://qms.invalid/microg"),
    ("https://morphe.software/donate", "https://qms.invalid/donate"),
    ('"https://morphe.software"', '"https://qms.invalid"'),
    ("https://opencollective.com/morpheapp",
     "https://qms.invalid/support"),
    ("https://github.com/MorpheApp/PotHelper/releases/latest",
     "https://qms.invalid/pothelper"),
    ("https://github.com/morpheapp/morphe-patches/graphs/contributors",
     "https://qms.invalid/contributors"),
)

_ABOUT_NO_LINKS_WRAPPER = """.method private createDialogHtml(Ljava/util/List;Ljava/lang/String;)Ljava/lang/String;
    .registers 6
    invoke-direct {p0, p1, p2}, Lapp/morphe/extension/shared/settings/preference/about/MorpheAboutPreference;->createDialogHtmlReal(Ljava/util/List;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v0
    const-string v1, "(?s)<div class=\\"section\\">.*?(?=<div class=\\"footer\\">|</body>)"
    const-string v2, ""
    invoke-virtual {v0, v1, v2}, Ljava/lang/String;->replaceAll(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v0
    const-string v1, "(?s)<a href=\\"https://morphe\\\\.software/manager/\\"[^>]*>.*?</a>"
    const-string v2, ""
    invoke-virtual {v0, v1, v2}, Ljava/lang/String;->replaceAll(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v0
    return-object v0
.end method

"""


def _strip_morphe_links_replacements(
        zin: zipfile.ZipFile, java: Path,
        existing: dict[str, bytes]) -> dict[str, bytes]:
    """Remove user-visible Morphe links from extension dexes.

    Each affected dex is rebuilt with baksmali/smali (correct string
    order/checksums), starting from any already-replaced bytes in
    ``existing`` so the About branding / PIN gate survive.
    """
    base = "https://bitbucket.org/JesusFreke/smali/downloads/"
    baksmali = download(base + "baksmali-2.5.2.jar",
                        TOOLCHAIN / "baksmali-2.5.2.jar", "baksmali 2.5.2")
    smali = download(base + "smali-2.5.2.jar",
                     TOOLCHAIN / "smali-2.5.2.jar", "smali 2.5.2")
    needles = (b"morphe.software", b"opencollective.com/morpheapp",
               b"github.com/MorpheApp/PotHelper",
               b"github.com/morpheapp/morphe-patches/graphs")
    out: dict[str, bytes] = {}
    for name in zin.namelist():
        if not name.endswith(".dex"):
            continue
        dex_data = existing.get(name) or zin.read(name)
        if not any(n in dex_data for n in needles):
            continue
        with tempfile.TemporaryDirectory(prefix="qms-links-") as tmp:
            work = Path(tmp)
            (work / "in.dex").write_bytes(dex_data)
            proc = subprocess.run(
                [str(java), "-jar", str(baksmali), "d",
                 str(work / "in.dex"), "-o", str(work / "out")],
                capture_output=True, text=True)
            if proc.returncode != 0:
                die(f"baksmali failed:\n{proc.stdout}\n{proc.stderr}")
            changed = 0
            for smali_file in (work / "out").rglob("*.smali"):
                rel = str(smali_file)
                if "/app/morphe/" not in rel:
                    continue
                text = smali_file.read_text(encoding="utf-8")
                new_text = text
                if rel.endswith(
                        "preference/about/MorpheAboutPreference.smali"):
                    old = (".method private createDialogHtml"
                           "(Ljava/util/List;Ljava/lang/String;)"
                           "Ljava/lang/String;")
                    if old in new_text and \
                            "createDialogHtmlReal" not in new_text:
                        new_text = new_text.replace(
                            old, _ABOUT_NO_LINKS_WRAPPER +
                            ".method private createDialogHtmlReal"
                            "(Ljava/util/List;Ljava/lang/String;)"
                            "Ljava/lang/String;", 1)
                        changed += 1
                if rel.endswith("preference/about/LicensesDialog.smali"):
                    new_text = new_text.replace('"Morphe"',
                                                f'"{BRAND_NAME}"')
                for old_url, new_url in _MORPHE_LINK_NEUTRALISE:
                    if old_url in new_text:
                        changed += new_text.count(old_url)
                        new_text = new_text.replace(old_url, new_url)
                if new_text != text:
                    smali_file.write_text(new_text, encoding="utf-8")
            proc = subprocess.run(
                [str(java), "-jar", str(smali), "a", str(work / "out"),
                 "-o", str(work / "out.dex")],
                capture_output=True, text=True)
            if proc.returncode != 0:
                die(f"smali failed:\n{proc.stdout}\n{proc.stderr}")
            out[name] = (work / "out.dex").read_bytes()
        log(f"Rebrand: {changed} Morphe links removed/neutralised in "
            f"{name} (baksmali/smali rebuild)")
    return out


def rebrand_apk(source: Path, dest: Path, java: Path | None = None,
                about_pin: str = "") -> None:
    """Copy the patched APK with QMS strings; result is unsigned.

    Only display-string values are rewritten (settings JSON values and
    the resources.arsc value pool, in place). Dex files are copied
    byte-for-byte: editing dex strings breaks the sorted string_ids
    order and crashes the app on launch. Rewriting the zip drops the
    old signing block, so the caller must re-sign (sign_apk) with the
    same QMS keystore.
    """
    with zipfile.ZipFile(source) as zin, \
            zipfile.ZipFile(dest, "w") as zout:
        icon_files = _icon_replacements(zin)
        icon_files.update(_startup_replacements(zin))
        icon_files.update(_header_replacements(zin))
        if java is not None:
            icon_files.update(_about_branding_replacement(zin, java))
        else:
            warn("About branding needs Java, skipping")
        if about_pin:
            if java is None:
                die('About PIN gate needs Java')
            icon_files.update(_about_pin_replacement(zin, java, about_pin, icon_files))
        if java is not None:
            icon_files.update(_dex_display_rebrand_replacements(
                zin, java, icon_files))
            icon_files.update(_strip_morphe_links_replacements(
                zin, java, icon_files))
        for item in zin.infolist():
            name = item.filename
            if name.startswith("META-INF/") and \
                    name.rsplit(".", 1)[-1].upper() in ("SF", "RSA", "DSA",
                                                         "EC", "MF"):
                continue  # stale v1 signature
            data = icon_files.get(name) or zin.read(name)
            if name.startswith("assets/morphe/strings/") \
                    and name.endswith(".json"):
                data = _rebrand_strings_json(data)
            elif name == "resources.arsc":
                data = _rebrand_resources_arsc(data)
            info = zipfile.ZipInfo(name, date_time=item.date_time)
            info.compress_type = item.compress_type
            info.external_attr = item.external_attr
            info.create_system = item.create_system
            zout.writestr(info, data)
    log(f"Rebrand: wrote unsigned QMS APK ({dest.stat().st_size // (1024*1024)} MB)")


def sign_apk(java: Path, unsigned: Path, dest: Path, keystore: Path,
             password: str, alias: str | None) -> None:
    """Zipalign + sign (v1/v2/v3) with uber-apk-signer, verified after."""
    signer = github_asset("patrickfav/uber-apk-signer", "latest",
                          re.compile(r"^uber-apk-signer-.*\.jar$"))
    jar = download(signer["url"], TOOLCHAIN / signer["name"],
                   f"uber-apk-signer {signer['tag']}", signer["sha256"])
    out_dir = CACHE / "signed"
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    args = [str(java), "-jar", str(jar), "--apks", str(unsigned),
            "--out", str(out_dir), "--ks", str(keystore),
            "--ksAlias", alias or KEY_ALIAS]
    if password:
        args += ["--ksPass", password, "--ksKeyPass", password]
    log("Signing: zipalign + sign as QMS (uber-apk-signer)")
    proc = subprocess.run(args, capture_output=True, text=True)
    signed = sorted(out_dir.glob("*.apk"))
    if proc.returncode != 0 or not signed:
        die(f"uber-apk-signer failed:\n{proc.stdout}\n{proc.stderr}")
    shutil.move(str(signed[0]), str(dest))
    # Independent verify pass.
    proc = subprocess.run(
        [str(java), "-jar", str(jar), "--apks", str(dest), "--onlyVerify"],
        capture_output=True, text=True)
    if proc.returncode != 0:
        die(f"signed APK failed verification:\n{proc.stdout}\n{proc.stderr}")
    log("Signing: verified")


# --------------------------------------------------------------------------
# Stock APK acquisition
# --------------------------------------------------------------------------

def fetch_stock_apk(args: argparse.Namespace, version: str) -> Path:
    if args.apk:
        path = Path(args.apk).expanduser().resolve()
        if not path.exists():
            die(f"--apk file not found: {path}")
        log(f"Stock APK: using supplied file {path}")
        return path

    dest = DOWNLOADS / f"youtube-{version}-all.apk"
    if args.apk_url:
        return download(args.apk_url, dest, f"YouTube {version} (custom URL)")

    url = f"{ARCHIVE_BASE}/com.google.android.youtube-{version}-all.apk"
    try:
        return download(url, dest, f"YouTube {version} universal stock APK")
    except SystemExit:
        pass

    # The archive listing may carry the file under a slightly different name.
    log("Stock APK: checking archive listing for this version")
    try:
        req = urllib.request.Request(ARCHIVE_BASE + "/",
                                     headers={"User-Agent": USER_AGENT})
        listing = urllib.request.urlopen(req, timeout=60).read().decode(
            "utf-8", "replace")
        names = re.findall(r'href="([^"]+\.apk)"', listing)
        for name in names:
            if version in name and "-all" in name:
                return download(f"{ARCHIVE_BASE}/{name}", dest,
                                f"YouTube {version} universal stock APK")
    except Exception as exc:  # noqa: BLE001
        warn(f"archive listing check failed: {exc}")

    die(
        f"could not automatically download stock YouTube {version}.\n"
        "Download the universal APK (nodpi, all architectures, Android 10+) "
        f"for {version} yourself, e.g. from APKMirror:\n"
        f"  https://www.apkmirror.com/apk/google-inc/youtube/"
        f"youtube-{version.replace('.', '-')}-release/\n"
        "then re-run with:  python3 build.py --apk /path/to/youtube.apk"
    )


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Build YouTube QMS: Morphe-patched, non-root, "
                    "universal arm64-v8a + armeabi-v7a APK."
    )
    p.add_argument("--app-name", default=APP_NAME_DEFAULT,
                   help=f'app name shown on the launcher (default: {APP_NAME_DEFAULT!r})')
    p.add_argument("--youtube-version", default="",
                   help="stock YouTube version (default: newest stable "
                        "version the downloaded patches support)")
    p.add_argument("--apk", default="",
                   help="path to a stock universal YouTube APK you already have")
    p.add_argument("--apk-url", default="",
                   help="direct URL of a stock universal YouTube APK")
    p.add_argument("--patches-version", default="latest",
                   help="Morphe patches release tag (default: latest)")
    p.add_argument("--desktop-version", default="latest",
                   help="Morphe Desktop release tag (default: latest)")
    p.add_argument("--microg-version", default="latest",
                   help="MicroG-RE release tag (default: latest)")
    p.add_argument("--no-microg", action="store_true",
                   help="do not download the MicroG-RE companion APK")
    p.add_argument("--output-dir", default=str(ROOT / "release"),
                   help="release folder (default: ./release)")
    p.add_argument("--keystore", default=str(ROOT / "qms-signing.keystore"),
                   help="QMS signing keystore (alias qms, certificate "
                        "CN=QMS), created on first build and reused so "
                        "updates install over previous builds "
                        "(default: ./qms-signing.keystore). Keep it private "
                        "and backed up; never share it.")
    p.add_argument("--keystore-password", default="",
                   help="password for --keystore (default: generated on "
                        "first build and kept in "
                        "qms-signing.keystore.password)")
    p.add_argument("--java-heap", default="4g",
                   help="max Java heap for patching (default: 4g)")
    p.add_argument("--about-pin", default="",
                   help="optional 4-8 digit PIN gating the settings "
                        "About (info) dialog; embedded in the APK only")
    p.add_argument("--car", action="store_true",
                   help="car head-unit variant: Android 9 / SDK 28, "
                        "x86_64 only, YouTube 20.26.46 (newest "
                        "supported base with minSdk <= 28) unless "
                        "--youtube-version is given")
    p.add_argument("--skip-signature-check", action="store_true",
                   help="patch the stock APK even if its signing "
                        "certificate is not a known Google one")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    TOOLCHAIN.mkdir(parents=True, exist_ok=True)
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    java = ensure_java()

    desktop = github_asset("MorpheApp/morphe-desktop", args.desktop_version,
                           re.compile(r"morphe-desktop-.*-all\.jar$"))
    jar = download(desktop["url"], TOOLCHAIN / desktop["name"],
                   f"Morphe Desktop {desktop['tag']}", desktop["sha256"])

    patches_asset = github_asset("MorpheApp/morphe-patches",
                                 args.patches_version,
                                 re.compile(r"^patches-.*\.mpp$"))
    patches = download(patches_asset["url"], TOOLCHAIN / patches_asset["name"],
                       f"Morphe patches {patches_asset['tag']}",
                       patches_asset["sha256"])
    patches_version = patches_asset["tag"].lstrip("v")

    keep_abis = CAR_ABIS if args.car else KEEP_ABIS
    if args.car and not args.youtube_version:
        version = CAR_YOUTUBE_VERSION
    else:
        version = args.youtube_version or supported_youtube_version(
            java, jar, patches)
    log(f"YouTube version: {version}"
        + (" (car variant: x86_64, Android 9 / SDK 28)" if args.car else ""))

    stock = fetch_stock_apk(args, version)
    verify_stock_apk(stock, args.skip_signature_check, keep_abis)
    min_sdk = apk_min_sdk(stock)
    log(f"Stock APK minSdkVersion: {min_sdk}")
    if args.car and (min_sdk is None or min_sdk > CAR_MAX_MIN_SDK):
        die(f"car variant needs minSdk <= {CAR_MAX_MIN_SDK} "
            f"(Android 9), stock APK has minSdk {min_sdk}")

    options_path, enabled = prepare_options(java, jar, patches, args.app_name)

    safe_name = re.sub(r"[^A-Za-z0-9]+", "-", args.app_name).strip("-")
    suffix = "car-x86_64" if args.car else "universal"
    output_apk = output_dir / (
        f"{safe_name}-{version}-qms{patches_version}-{suffix}.apk"
    )
    patched_apk = CACHE / "patched.apk"
    result_path = CACHE / "patch-result.json"
    keystore = Path(args.keystore).expanduser().resolve()
    keystore.parent.mkdir(parents=True, exist_ok=True)
    ks_password, ks_alias = ensure_keystore(
        java, keystore, args.keystore_password)

    patch_args = [
        f"-Xmx{args.java_heap}",
        "-jar", str(jar), "patch",
        "-p", str(patches),
        "--options-file", str(options_path),
        f"--striplibs={','.join(keep_abis)}",
        "--keystore", str(keystore),
        "--signer", BRAND_NAME,
    ]
    if ks_alias:
        patch_args += ["--keystore-entry-alias", ks_alias]
    if ks_password:
        patch_args += ["--keystore-password", ks_password,
                       "--keystore-entry-password", ks_password]
    patch_args += ["-o", str(patched_apk), "-r", str(result_path), str(stock)]
    # Do not log the keystore password.
    log("Patching: applying patches (this takes a few minutes)")
    proc = subprocess.run([str(java), *patch_args], text=True)
    if proc.returncode != 0:
        die(f"Patching failed with exit code {proc.returncode} "
            f"(see {result_path})")

    if not patched_apk.exists():
        die("patching finished but the output APK was not created")

    # ---- QMS rebrand + re-sign ------------------------------------------
    unsigned_apk = CACHE / "qms-unsigned.apk"
    rebrand_apk(patched_apk, unsigned_apk, java, args.about_pin)
    sign_apk(java, unsigned_apk, output_apk, keystore, ks_password, ks_alias)

    # ---- verify the result ---------------------------------------------
    abis = apk_abis(output_apk)
    if abis != set(keep_abis):
        die(f"output APK architectures are {sorted(abis)}, "
            f"expected exactly {sorted(keep_abis)}")
    out_min_sdk = apk_min_sdk(output_apk)
    if args.car and (out_min_sdk is None or out_min_sdk > CAR_MAX_MIN_SDK):
        die(f"output APK minSdk {out_min_sdk} exceeds car limit "
            f"{CAR_MAX_MIN_SDK}")
    certs = apk_signing_certs(output_apk)
    if not certs:
        die("output APK has no signing certificate in its signing block")
    log(f"Output verified: architectures {', '.join(sorted(abis))}, "
        f"signing cert {certs[0][:16]}…")

    # ---- MicroG-RE companion -------------------------------------------
    microg_info = None
    if not args.no_microg:
        microg = github_asset(
            "MorpheApp/MicroG-RE", args.microg_version,
            re.compile(r"^microg-[^-]+\.apk$"),  # universal, with icon
        )
        microg_path = download(
            microg["url"], DOWNLOADS / microg["name"],
            f"MicroG-RE {microg['tag']} (universal)", microg["sha256"])
        microg_out = output_dir / f"MicroG-RE-{microg['tag']}-universal.apk"
        shutil.copyfile(microg_path, microg_out)
        microg_info = {
            "file": microg_out.name,
            "version": microg["tag"],
            "sha256": sha256_file(microg_out),
            "architectures": sorted(apk_abis(microg_out)),
        }

    # ---- release metadata ----------------------------------------------
    shutil.copyfile(options_path, output_dir / "patch-options.json")
    build_info = {
        "app_name": args.app_name,
        "package": PATCHED_PACKAGE,
        "youtube_version": version,
        "morphe_patches": patches_version,
        "morphe_desktop": desktop["tag"],
        "architectures": sorted(abis),
        "variant": "car" if args.car else "phone",
        "min_sdk": out_min_sdk,
        "root_required": False,
        "sign_in": "MicroG-RE / GmsCore",
        "enabled_patch_count": len(enabled),
        "enabled_patches": enabled,
        "output_file": output_apk.name,
        "output_sha256": sha256_file(output_apk),
        "output_size_bytes": output_apk.stat().st_size,
        "signing_certificate_sha256": certs[0],
        "signer": BRAND_NAME,
        "certificate_cn": BRAND_NAME,
        "branding": "QMS icon, header logo and settings strings",
        "microg": microg_info,
    }
    (output_dir / "BUILD-INFO.json").write_text(
        json.dumps(build_info, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")

    sums = [f"{build_info['output_sha256']}  {output_apk.name}"]
    if microg_info:
        sums.append(f"{microg_info['sha256']}  {microg_info['file']}")
    (output_dir / "SHA256SUMS.txt").write_text(
        "\n".join(sums) + "\n", encoding="utf-8")

    install = f"""{args.app_name} {version} (QMS build {patches_version})
{'=' * 60}

Non-root build for arm64-v8a + armeabi-v7a phones (Android 10+).
It installs alongside stock YouTube as {PATCHED_PACKAGE}.

Install order:
  1. Install the MicroG-RE APK in this folder first
     (skip this if MicroG-RE / GmsCore is already installed).
  2. Install {output_apk.name}
  3. Open {args.app_name} and sign in with your Google account
     through MicroG-RE.

Included (QMS default patch set, {len(enabled)} patches):
  ad blocking, background playback, SponsorBlock,
  Return YouTube Dislike, Shorts/layout/player tweaks and more.
  Full list: BUILD-INFO.json / patch-options.json.

Updating: run the builder again and install the new APK over the
old one. Keep the same qms-signing.keystore, otherwise Android will
refuse the update and you will have to uninstall first. Note: this
QMS-signed build cannot install over the older pre-QMS build;
uninstall that one first (MicroG-RE can stay).

Personal use only. Do not redistribute the patched or stock APK.
"""
    (output_dir / "README-INSTALL.txt").write_text(install, encoding="utf-8")

    log("Done. Release folder:")
    for path in sorted(output_dir.iterdir()):
        if path.is_file():
            print(f"    {path.name}  ({path.stat().st_size // (1024 * 1024)} MB)")
    print(f"\nInstall MicroG-RE first, then {output_apk.name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
