"""Frappe HR adapter (REST API: /api/resource/<DocType> and /api/method/<path>).

Field names differ between Frappe installs, so the canonical-to-Frappe mapping
is configuration (``field_map`` / ``custom_field_map``), not code.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from onboarding_agent.adapters.base import ActionResult, AdapterError
from onboarding_agent.adapters.interfaces.hr import HRProvider, LeaveBalance
from onboarding_agent.models.core.employee import Employee
from onboarding_agent.utils.speech import spoken_fields

# canonical Employee field -> standard Frappe HRMS Employee field
DEFAULT_FIELD_MAP: dict[str, str] = {
    "name": "employee_name",
    "email": "company_email",
    "role": "designation",
    "location": "branch",
    "employment_type": "employment_type",
    "start_date": "date_of_joining",
    "manager_id": "reports_to",
}

LEAVE_DETAILS_METHOD = "hrms.hr.doctype.leave_application.leave_application.get_leave_details"

# Employee fields a field_map may point at; id comes from Frappe's "name", custom fields have their own map.
MAPPABLE_FIELDS = frozenset(Employee.model_fields) - {"id", "custom_fields"}


class FrappeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str
    field_map: dict[str, str] = Field(default_factory=dict, description="Overrides merged onto DEFAULT_FIELD_MAP")
    custom_field_map: dict[str, str] = {}
    writable_fields: list[str] = []
    value_map: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        description=(
            "Per canonical field, Frappe value -> canonical value, e.g. "
            "{'employment_type': {'Full-time': 'full_time'}}. Unmapped values pass through."
        ),
    )
    timeout_s: float = 10.0

    @model_validator(mode="after")
    def _check_field_map(self) -> FrappeSettings:
        # A misspelt key ("locaton") would leave the real field on its default and map nothing.
        unknown = sorted(set(self.field_map) - MAPPABLE_FIELDS)
        if unknown:
            raise ValueError(
                f"field_map has unknown Employee field(s) {unknown}; valid fields are {sorted(MAPPABLE_FIELDS)}"
            )
        return self

    @model_validator(mode="after")
    def _check_value_map(self) -> FrappeSettings:
        # A misspelt field name here would silently map nothing, so it must fail at load time.
        mapped = set(self.effective_field_map) | set(self.custom_field_map)
        unknown = sorted(set(self.value_map) - mapped)
        if unknown:
            raise ValueError(f"value_map has unknown field(s) {unknown}; mapped fields are {sorted(mapped)}")
        for field, mapping in self.value_map.items():
            # Lookups ignore case, so "Full-time" and "full-time" must not mean different things.
            _check_unambiguous(field, mapping.items(), "Frappe value")
            # Writes map back canonical -> Frappe, which needs exactly one Frappe value per canonical one.
            if field in self.writable_fields:
                _check_unambiguous(field, ((c, f) for f, c in mapping.items()), "canonical value")
        return self

    def to_canonical(self, field: str, value: Any) -> Any:
        """Frappe value -> canonical. Case-insensitive; unmapped values pass through."""
        return _lookup(self.value_map.get(field, {}).items(), value)

    def to_frappe(self, field: str, value: Any) -> Any:
        """Canonical value -> Frappe, for writes. Case-insensitive; unmapped values pass through."""
        return _lookup(((c, f) for f, c in self.value_map.get(field, {}).items()), value)

    @property
    def effective_field_map(self) -> dict[str, str]:
        return {**DEFAULT_FIELD_MAP, **self.field_map}


def _key(value: str) -> str:
    return value.strip().casefold()


def _lookup(pairs: Any, value: Any) -> Any:
    if not isinstance(value, str):
        return value
    table = {_key(src): dst for src, dst in pairs}
    return table.get(_key(value), value)


def _check_unambiguous(field: str, pairs: Any, what: str) -> None:
    seen: dict[str, str] = {}
    for src, dst in pairs:
        previous = seen.setdefault(_key(src), dst)
        if previous != dst:
            raise ValueError(
                f"value_map.{field}: {what} '{src}' maps to both '{previous}' and '{dst}'"
            )


class FrappeHRProvider(HRProvider):
    def __init__(
        self,
        settings: FrappeSettings,
        *,
        api_key: str,
        api_secret: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._client = client or httpx.AsyncClient(
            base_url=settings.base_url.rstrip("/"),
            headers={"Authorization": f"token {api_key}:{api_secret}", "Accept": "application/json"},
            timeout=settings.timeout_s,
        )

    @classmethod
    def from_config(cls, settings: FrappeSettings, credentials: dict[str, str]) -> FrappeHRProvider:
        return cls(
            settings,
            api_key=credentials["api_key"],
            api_secret=credentials["api_secret"],
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- reads ---------------------------------------------------------------

    async def get_employee(self, employee_id: str) -> Employee | None:
        resp = await self._request("GET", self._employee_url(employee_id))
        if resp.status_code == 404:
            return None
        self._raise_for_status(resp, f"fetching employee {employee_id}")
        doing = f"fetching employee {employee_id}"
        doc = self._json(resp, doing).get("data") or {}
        if not isinstance(doc, dict):
            raise AdapterError(f"Frappe HR returned unexpected JSON while {doing}")
        return self._to_employee(doc)

    async def get_leave_balances(self, employee_id: str, as_of: date) -> list[LeaveBalance]:
        resp = await self._request(
            "GET",
            f"/api/method/{LEAVE_DETAILS_METHOD}",
            params={"employee": employee_id, "date": as_of.isoformat()},
        )
        doing = f"fetching leave balances for {employee_id}"
        self._raise_for_status(resp, doing)
        message = self._json(resp, doing).get("message") or {}
        # No allocations (e.g. a new hire before HR allocates leave) is a valid empty answer;
        # anything that isn't the expected shape is an integration failure, not a crash.
        allocations = (message.get("leave_allocation") if isinstance(message, dict) else None) or {}
        if not isinstance(message, dict) or not isinstance(allocations, dict) or not all(
            isinstance(d, dict) for d in allocations.values()
        ):
            raise AdapterError(f"Frappe HR returned unexpected JSON while {doing}")
        return [
            LeaveBalance(
                leave_type=leave_type,
                allocated=float(d.get("total_leaves") or 0),
                taken=float(d.get("leaves_taken") or 0),
                pending_approval=float(d.get("leaves_pending_approval") or 0),
                remaining=float(d.get("remaining_leaves") or 0),
            )
            for leave_type, d in allocations.items()
        ]

    # -- writes --------------------------------------------------------------

    @property
    def writable_fields(self) -> tuple[str, ...]:
        return tuple(self.settings.writable_fields)

    async def update_employee(self, employee_id: str, fields: dict[str, Any]) -> ActionResult:
        if not fields:
            return ActionResult.failed("There was nothing to update.")
        forbidden = sorted(set(fields) - set(self.settings.writable_fields))
        if forbidden:
            return ActionResult.failed(
                f"I'm not allowed to change {spoken_fields(forbidden)} in the HR system; the People Team can."
            )

        mapping = {**self.settings.effective_field_map, **self.settings.custom_field_map}
        payload = {
            mapping.get(k, k): (v.isoformat() if isinstance(v, date) else self.settings.to_frappe(k, v))
            for k, v in fields.items()
        }
        try:
            resp = await self._request("PUT", self._employee_url(employee_id), json=payload)
        except AdapterError:
            return ActionResult.failed("I couldn't reach the HR system, so nothing was changed.", retryable=True)
        if resp.status_code == 404:
            return ActionResult.failed("I couldn't find your record in the HR system.")
        if resp.status_code == 429 or resp.status_code >= 500:
            return ActionResult.failed(
                "The HR system is having trouble right now, so nothing was changed.",
                retryable=True,
                status_code=resp.status_code,
            )
        if resp.is_error:
            return ActionResult.failed(
                "The HR system rejected the update, so nothing was changed.", status_code=resp.status_code
            )
        return ActionResult.completed(f"I've updated {spoken_fields(list(fields))} in the HR system.", updated=sorted(fields))

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _employee_url(employee_id: str) -> str:
        # safe="" also encodes "/", so an id like "../User/x" can't reach another endpoint.
        return f"/api/resource/Employee/{quote(employee_id, safe='')}"

    @staticmethod
    def _json(resp: httpx.Response, doing: str) -> dict[str, Any]:
        """Parse a JSON object body. A proxy error page or login redirect is an integration failure."""
        try:
            body = resp.json()
        except ValueError as exc:
            raise AdapterError(f"Frappe HR returned a non-JSON response while {doing}") from exc
        if not isinstance(body, dict):
            raise AdapterError(f"Frappe HR returned unexpected JSON while {doing}")
        return body

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise AdapterError(f"Frappe HR request failed: {exc!r}") from exc

    @staticmethod
    def _raise_for_status(resp: httpx.Response, doing: str) -> None:
        if resp.is_error:
            raise AdapterError(f"Frappe HR returned {resp.status_code} while {doing}")

    def _to_employee(self, doc: dict[str, Any]) -> Employee:
        fmap = self.settings.effective_field_map
        to_canonical = self.settings.to_canonical
        core = {canonical: to_canonical(canonical, doc.get(f)) for canonical, f in fmap.items()}
        custom = {name: to_canonical(name, doc.get(f)) for name, f in self.settings.custom_field_map.items()}
        try:
            return Employee(id=doc.get("name", ""), custom_fields=custom, **core)
        except ValidationError as exc:
            missing = ", ".join(
                f"{err['loc'][0]} (Frappe field '{fmap.get(str(err['loc'][0]), err['loc'][0])}')"
                for err in exc.errors()
            )
            raise AdapterError(f"Frappe employee {doc.get('name')!r} is missing or has invalid: {missing}") from exc
