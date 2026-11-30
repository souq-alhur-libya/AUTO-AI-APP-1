"""Defensive, non-extracting ZIP inspection for project release review."""
from __future__ import annotations
import base64
import binascii
import hashlib
import io
import re
import stat
import zipfile
from collections import Counter

MAX_ARCHIVE_BYTES = 12 * 1024 * 1024
MAX_ENTRIES = 3000
MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_RATIO = 200
MAX_SCAN_FILE_BYTES = 256 * 1024
_SECRET_NAME = re.compile(r"(^|/)(\.env(?:\.|$)|id_rsa|id_ed25519|credentials(?:\.json)?|secrets?\.(?:json|ya?ml)|.*\.pem$)", re.I)
_SECRET_CONTENT = re.compile(rb"(-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|AKIA[0-9A-Z]{16}|(?:api[_-]?key|secret[_-]?key|password)\s*[:=]\s*['\"]?[^\s'\"]{12,})", re.I)


def _unsafe_path(name: str) -> bool:
    normalized = name.replace("\\", "/")
    parts = normalized.split("/")
    return normalized.startswith("/") or bool(re.match(r"^[A-Za-z]:", normalized)) or ".." in parts or "\x00" in name


def analyze_zip_base64(filename: str, encoded: str) -> dict:
    if len(encoded) > ((MAX_ARCHIVE_BYTES + 2) // 3) * 4 + 8:
        raise ValueError("Encoded archive exceeds the permitted size")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Archive must be valid base64") from exc
    if not raw or len(raw) > MAX_ARCHIVE_BYTES:
        raise ValueError("Archive is empty or exceeds the 12 MiB limit")
    digest = hashlib.sha256(raw).hexdigest()
    findings: list[dict] = []
    entries: list[dict] = []
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        infos = archive.infolist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError("Invalid or corrupt ZIP archive") from exc
    if len(infos) > MAX_ENTRIES:
        raise ValueError("Archive contains too many entries")
    names = [i.filename for i in infos]
    counts = Counter(names)
    total = sum(i.file_size for i in infos)
    if total > MAX_UNCOMPRESSED_BYTES:
        raise ValueError("Archive exceeds the total uncompressed size limit")
    if len(counts) != len(names):
        findings.append({"severity":"high","code":"duplicate_paths","message":"Archive contains duplicate entry paths"})
    for info in infos:
        name = info.filename
        mode = (info.external_attr >> 16) & 0xFFFF
        if _unsafe_path(name):
            findings.append({"severity":"critical","code":"path_traversal","path":name,"message":"Unsafe archive path; extraction must be blocked"})
        if stat.S_ISLNK(mode):
            findings.append({"severity":"high","code":"symbolic_link","path":name,"message":"Symbolic link entry requires manual review"})
        if info.flag_bits & 0x1:
            findings.append({"severity":"medium","code":"encrypted_entry","path":name,"message":"Encrypted entry cannot be inspected"})
        if _SECRET_NAME.search(name):
            findings.append({"severity":"critical","code":"sensitive_filename","path":name,"message":"Potential secret or private-key file in archive"})
        ratio = (info.file_size / max(info.compress_size, 1)) if info.file_size else 1.0
        if ratio > MAX_RATIO:
            findings.append({"severity":"high","code":"compression_ratio","path":name,"message":"Suspicious compression ratio"})
        entries.append({"path":name,"compressed_bytes":info.compress_size,"uncompressed_bytes":info.file_size,"sha256":None})
        if not info.is_dir() and info.file_size <= MAX_SCAN_FILE_BYTES and not (info.flag_bits & 0x1):
            try:
                content = archive.read(info)
            except (RuntimeError, zipfile.BadZipFile, OSError):
                findings.append({"severity":"high","code":"entry_read_error","path":name,"message":"Could not safely read archive entry"})
                continue
            # Hash any small UTF-8 text file, including dotfiles and *.example templates.
            # Binary payloads remain explicitly unverified rather than being misclassified.
            lower_name = name.lower()
            text_suffixes = (".py", ".js", ".ts", ".json", ".yaml", ".yml", ".toml", ".ini", ".txt", ".md", ".sh", ".ps1", ".css", ".html", ".xml", ".csv", ".sql", ".cfg", ".conf")
            is_text_candidate = lower_name.endswith(text_suffixes) or lower_name.rsplit("/", 1)[-1].startswith((".env", ".gitignore", ".dockerignore"))
            if is_text_candidate and b"\x00" not in content:
                try:
                    content.decode("utf-8")
                except UnicodeDecodeError:
                    pass
                else:
                    entries[-1]["sha256"] = hashlib.sha256(content).hexdigest()
                    if _SECRET_CONTENT.search(content):
                        findings.append({"severity":"critical","code":"possible_secret_content","path":name,"message":"Potential credential or private key detected in text file"})
    archive.close()
    critical = sum(f["severity"] == "critical" for f in findings)
    high = sum(f["severity"] == "high" for f in findings)
    return {
        "filename": filename[:180], "archive_sha256": digest, "compressed_bytes": len(raw),
        "entry_count": len(infos), "total_uncompressed_bytes": total,
        "risk_level": "critical" if critical else "high" if high else "review" if findings else "no_findings",
        "extractable_by_policy": not any(f["severity"] in {"critical", "high"} for f in findings),
        "findings": findings, "entries": entries,
        "notice": "فحص ساكن دون استخراج الملفات أو تشغيلها؛ عدم اكتشاف مشكلة لا يثبت خلو الحزمة من المخاطر."
    }
