from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID


class BookingError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Authority:
    authority_ref: UUID
    subject_ref: str
    role: Literal["DRIVER", "PASSENGER", "ADMIN"]


DriverAuthority = Authority


@dataclass(frozen=True)
class TripOffer:
    trip_id: UUID
    driver_ref: str
    origin: str
    destination: str
    departure_at: datetime
    listing_expires_at: datetime
    verified_endpoint_order: bool
    advertised_seats: int | None = None
    source_version: int = 1


@dataclass(frozen=True)
class InventorySnapshot:
    trip_id: UUID
    capacity: int
    version: int


@dataclass(frozen=True)
class RequestInput:
    origin: str
    destination: str
    window_from: datetime
    window_to: datetime
    count: int


@dataclass(frozen=True)
class PassengerRequest:
    request_id: UUID
    passenger_authority: UUID | None
    origin: str | None
    destination: str | None
    window_from: datetime | None
    window_to: datetime | None
    count: int
    state: str


@dataclass(frozen=True)
class MatchProposal:
    request_id: UUID
    trip_id: UUID
    departure_at: datetime
    available_seats: int
    inventory_version: int


@dataclass(frozen=True)
class Reservation:
    reservation_id: UUID
    trip_id: UUID
    request_id: UUID
    count: int
    state: str
    version: int
    created_at: datetime
    expires_at: datetime
    driver_accepted: bool
    passenger_accepted: bool


@dataclass(frozen=True)
class ExecutionReceipt:
    receipt_id: UUID
    trip_id: UUID
    reservation_id: UUID
    outcome: str
    version: int
    recorded_at: datetime


@dataclass(frozen=True)
class SupportDispute:
    dispute_id: UUID
    reservation_id: UUID
    reason: str
    opened_at: datetime


@dataclass(frozen=True)
class Notification:
    event_id: UUID
    event_type: str
    reservation_id: UUID
    aggregate_version: int
    occurred_at: datetime
    payload: dict
