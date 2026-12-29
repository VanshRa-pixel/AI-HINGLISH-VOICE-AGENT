"""
Loads the 4 company JSON files into memory and exposes typed lookup helpers.
Files are watched for mtime changes and hot-reloaded on access, so the ops
team can edit JSON without restarting the service.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from app.config import settings

_FILES = {
    "company_info": "company_info.json",
    "services": "services.json",
    "staff": "staff.json",
    "policies_faq": "policies_faq.json",
}


class KnowledgeBase:
    def __init__(self, kb_dir: str) -> None:
        self.kb_dir = Path(kb_dir)
        self._lock = threading.Lock()
        self._mtimes: dict[str, float] = {}
        self._cache: dict[str, Any] = {}
        self._load_all()

    def _load_all(self) -> None:
        with self._lock:
            for key, filename in _FILES.items():
                path = self.kb_dir / filename
                if not path.exists():
                    raise FileNotFoundError(f"Knowledge base file missing: {path}")
                mtime = path.stat().st_mtime
                if self._mtimes.get(key) != mtime:
                    with open(path, "r", encoding="utf-8") as f:
                        self._cache[key] = json.load(f)
                    self._mtimes[key] = mtime

    def _get(self, key: str) -> Any:
        self._load_all()  # cheap mtime check; only re-reads changed files
        return self._cache[key]

    # ---------------- Public accessors ----------------
    @property
    def company_info(self) -> dict:
        return self._get("company_info")

    @property
    def services(self) -> list[dict]:
        return self._get("services")["services"]

    @property
    def staff(self) -> list[dict]:
        return self._get("staff")["staff"]

    @property
    def policies_faq(self) -> dict:
        return self._get("policies_faq")

    def get_service(self, service_id: str) -> dict | None:
        return next((s for s in self.services if s["id"] == service_id), None)

    def find_service_by_name(self, name: str) -> dict | None:
        name_lower = name.lower().strip()
        for s in self.services:
            if s["name"].lower() == name_lower or name_lower in s["name"].lower():
                return s
        return None

    def get_staff(self, staff_id: str) -> dict | None:
        return next((s for s in self.staff if s["id"] == staff_id), None)

    def staff_for_service(self, service_id: str) -> list[dict]:
        return [s for s in self.staff if service_id in s.get("services", [])]

    def as_llm_context(self) -> str:
        """Return only explicitly configured organization data; never fabricate defaults."""
        info = self.company_info
        services = self.services
        staff = self.staff
        policies = self.policies_faq.get("policies", {})
        lines = [f"Organization: {info.get('company_name') or 'Not configured'}"]
        if info.get("timezone"):
            lines.append(f"Timezone: {info['timezone']}")
        if services:
            lines.append("Configured services: " + "; ".join(str(item.get("name")) for item in services if item.get("name")))
        if staff:
            lines.append("Configured staff: " + "; ".join(str(item.get("name")) for item in staff if item.get("name")))
        if policies:
            lines.append("Configured policies: " + "; ".join(f"{key}: {value}" for key, value in policies.items()))
        if not services and not staff and not policies:
            lines.append("No verified organization-specific services, staff or policies are configured.")
        return "\n".join(lines)



kb = KnowledgeBase(settings.kb_dir)
