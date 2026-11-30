"""Conservative, offline parser for pasted project progress reports."""
from __future__ import annotations
import re

MAX_REPORT_CHARS = 100_000


def parse_progress_report(text: str) -> list[dict]:
    if len(text) > MAX_REPORT_CHARS:
        raise ValueError(f"Report exceeds {MAX_REPORT_CHARS} characters")
    findings: list[dict] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or len(line) < 4:
            continue
        if line.startswith('#'):
            continue
        if line.startswith(('-', '*', '•')):
            line = line[1:].strip()
        elif re.match(r'^\d+[.)]\s+', line):
            line = re.sub(r'^\d+[.)]\s+', '', line)
        else:
            continue
        status = 'unverified'
        confidence = 'low'
        if re.match(r'^\[[xX✓]\]\s*', line):
            status, confidence = 'reported_completed', 'medium'
            line = re.sub(r'^\[[xX✓]\]\s*', '', line)
        elif re.match(r'^\[\s\]\s*', line):
            status, confidence = 'reported_pending', 'medium'
            line = re.sub(r'^\[\s\]\s*', '', line)
        else:
            lowered = line.casefold()
            if any(word in lowered for word in ('مكتمل', 'تم الإنجاز', 'completed', 'done')):
                status, confidence = 'reported_completed', 'low'
            elif any(word in lowered for word in ('متبقي', 'قيد التنفيذ', 'pending', 'remaining', 'in progress')):
                status, confidence = 'reported_pending', 'low'
            elif any(word in lowered for word in ('متعثر', 'محظور', 'blocked', 'مشكلة', 'خطر')):
                status, confidence = 'reported_blocked', 'low'
        if line:
            findings.append({"content": line[:2000], "reported_status": status, "confidence": confidence})
        if len(findings) >= 500:
            break
    return findings
