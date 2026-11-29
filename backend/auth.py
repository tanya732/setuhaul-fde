from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException

from .config import settings


ROLES = {"driver", "warehouse_planner", "operations"}


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str
    driver_id: str | None = None
    facility_id: str | None = None


def issue_demo_token(subject: str, role: str, driver_id: str | None = None,
                     facility_id: str | None = None) -> str:
    if role not in ROLES:
        raise ValueError("Unknown role")
    now = datetime.now(timezone.utc)
    claims = {"sub": subject, "role": role, "driver_id": driver_id,
              "facility_id": facility_id, "iat": now, "exp": now + timedelta(hours=8),
              "iss": "setuhaul-local", "aud": "setuhaul-api"}
    return jwt.encode(claims, settings().jwt_secret, algorithm="HS256")


def current_principal(authorization: Annotated[str | None, Header()] = None) -> Principal:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Bearer token required")
    try:
        claims = jwt.decode(authorization[7:], settings().jwt_secret,
                            algorithms=["HS256"], issuer="setuhaul-local",
                            audience="setuhaul-api")
    except jwt.PyJWTError:
        raise HTTPException(401, "Invalid or expired token") from None
    if claims.get("role") not in ROLES:
        raise HTTPException(403, "Role is not permitted")
    return Principal(claims["sub"], claims["role"], claims.get("driver_id"),
                     claims.get("facility_id"))


PrincipalDep = Annotated[Principal, Depends(current_principal)]


def authorize_shipment(principal: Principal, driver_id: str, facility_id: str) -> None:
    if principal.role == "driver" and principal.driver_id != driver_id:
        raise HTTPException(403, "Drivers may access only their own shipments")
    if principal.role == "warehouse_planner" and principal.facility_id != facility_id:
        raise HTTPException(403, "Planner is not assigned to this facility")
    if principal.role == "operations" and principal.facility_id != facility_id:
        raise HTTPException(403, "Coordinator is not assigned to this facility")



def require_coordinator(principal: Principal, facility_id: str) -> None:
    if principal.role != "operations" or not facility_id or principal.facility_id != facility_id:
        raise HTTPException(403, "Coordinator access is limited to the assigned facility")
