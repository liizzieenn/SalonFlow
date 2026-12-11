"""Booking use cases: create, cancel and reschedule bookings safely under concurrency.

Concurrency strategy (two layers):

1. ``create_booking`` runs in ``transaction.atomic`` and takes a row lock on the
   staff member (``SELECT ... FOR UPDATE``) before re-checking availability. Two
   requests for the same staff member are therefore serialised: the second one waits
   for the first to commit and then sees its booking when it re-runs the slot check.
2. The ``booking_no_staff_overlap`` exclusion constraint is the last line of defence
   (e.g. bookings created outside this service); its ``IntegrityError`` is translated
   into :class:`SlotUnavailableError`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.clients.models import Client
from apps.notifications.models import Notification
from apps.notifications.tasks import send_booking_notification
from apps.salons.models import Salon, Service, Staff

from .models import Booking
from .slots import is_slot_available

LANGUAGE_CODES = set(Client.Language.values)


class BookingError(Exception):
    """Base class for booking failures that should be shown to the user."""

    message = _("The booking could not be created.")

    def __str__(self) -> str:
        return str(self.message)


class SlotUnavailableError(BookingError):
    message = _("Sorry, this time slot is no longer available. Please pick another.")


class InvalidSelectionError(BookingError):
    message = _("The selected service or staff member is not available.")


class InvalidStatusChangeError(BookingError):
    message = _("This status change is not allowed.")


class SelfServiceClosedError(BookingError):
    message = _(
        "This booking can no longer be changed online. Please contact the salon."
    )


@dataclass(frozen=True)
class ClientDetails:
    """Contact details entered in the booking form."""

    full_name: str
    phone: str
    email: str = ""
    #: UI language the client booked in; used for their notifications.
    language: str = ""


def get_or_create_client(salon: Salon, details: ClientDetails, user=None) -> Client:
    """Find the salon's client by phone number, or create one.

    Existing clients get their name, email and preferred language refreshed with
    the latest input.
    """
    language = details.language if details.language in LANGUAGE_CODES else ""
    defaults = {"full_name": details.full_name, "email": details.email, "user": user}
    if language:
        defaults["preferred_language"] = language
    client, created = Client.objects.get_or_create(
        salon=salon, phone=details.phone, defaults=defaults
    )
    if not created:
        changed = False
        if language and client.preferred_language != language:
            client.preferred_language = language
            changed = True
        for field in ("full_name", "email"):
            value = getattr(details, field)
            if value and getattr(client, field) != value:
                setattr(client, field, value)
                changed = True
        if user is not None and client.user_id is None:
            client.user = user
            changed = True
        if changed:
            client.save()
    return client


def _candidate_staff(service: Service, staff: Staff | None) -> list[int]:
    if staff is not None:
        if staff.salon_id != service.salon_id:
            raise InvalidSelectionError
        return [staff.pk]
    # "Any staff": deterministic pk order also gives a consistent lock order.
    return list(
        service.staff.filter(is_active=True).order_by("pk").values_list("pk", flat=True)
    )


def _notification_sender(booking_id: int, kind: str):
    """Named on-commit callback (Django logs robust failures by ``__qualname__``)."""

    def send_notification() -> None:
        send_booking_notification.delay(booking_id, kind)

    return send_notification


@transaction.atomic
def create_booking(
    *,
    service: Service,
    start_at: datetime,
    client_details: ClientDetails,
    staff: Staff | None = None,
    notes: str = "",
    user=None,
    now: datetime | None = None,
) -> Booking:
    """Book ``service`` at ``start_at`` with ``staff`` (or any free staff member).

    Raises :class:`SlotUnavailableError` if the slot is taken or outside free time and
    :class:`InvalidSelectionError` for inactive / mismatched service or staff.
    """
    if not service.is_active:
        raise InvalidSelectionError
    salon = service.salon
    now = now or timezone.now()

    chosen: Staff | None = None
    for staff_pk in _candidate_staff(service, staff):
        locked = (
            Staff.objects.select_for_update()
            .select_related("salon")
            .filter(pk=staff_pk, salon=salon, is_active=True)
            .first()
        )
        if locked is not None and is_slot_available(locked, service, start_at, now=now):
            chosen = locked
            break
    if chosen is None:
        raise SlotUnavailableError

    client = get_or_create_client(salon, client_details, user=user)
    booking = Booking(
        salon=salon,
        client=client,
        staff=chosen,
        service=service,
        start_at=start_at,
        status=Booking.Status.CONFIRMED,
        notes=notes,
    )
    try:
        with transaction.atomic():  # savepoint, so the outer transaction stays usable
            booking.save()
    except IntegrityError as exc:
        if "booking_no_staff_overlap" in str(exc):
            raise SlotUnavailableError from exc
        raise
    # Only after commit: the worker must see the row, and a rolled-back booking must
    # not be confirmed. ``robust`` keeps a broker outage from failing the request.
    transaction.on_commit(
        _notification_sender(booking.pk, Notification.Kind.CONFIRMATION), robust=True
    )
    return booking


def cancel_booking(booking: Booking) -> Booking:
    """Cancel a booking, freeing its slot. Idempotent."""
    if booking.status != Booking.Status.CANCELLED:
        booking.status = Booking.Status.CANCELLED
        booking.save(update_fields=["status", "updated_at"])
    return booking


S = Booking.Status

#: Allowed manual status changes. Cancelled is final: reopening could overlap a
#: booking made in the meantime. Completed / no-show only make sense once started.
STATUS_TRANSITIONS: dict[str, set[str]] = {
    S.PENDING: {S.CONFIRMED, S.CANCELLED, S.COMPLETED, S.NO_SHOW},
    S.CONFIRMED: {S.CANCELLED, S.COMPLETED, S.NO_SHOW},
    S.COMPLETED: {S.NO_SHOW},
    S.NO_SHOW: {S.COMPLETED},
    S.CANCELLED: set(),
}
REQUIRES_STARTED = {S.COMPLETED, S.NO_SHOW}
#: Order in which actions are offered (the destructive one last).
ACTION_ORDER = [S.CONFIRMED, S.COMPLETED, S.NO_SHOW, S.CANCELLED]


def allowed_status_changes(booking: Booking, now: datetime | None = None) -> list[str]:
    """Statuses ``booking`` may be moved to right now, in display order."""
    now = now or timezone.now()
    allowed = STATUS_TRANSITIONS[booking.status]
    if booking.start_at > now:
        allowed = allowed - REQUIRES_STARTED
    return [status for status in ACTION_ORDER if status in allowed]


def change_status(
    booking: Booking, new_status: str, *, now: datetime | None = None
) -> Booking:
    """Move a booking to ``new_status`` (from the staff dashboard)."""
    if new_status not in allowed_status_changes(booking, now):
        raise InvalidStatusChangeError
    if new_status == S.CANCELLED:
        return cancel_booking(booking)
    booking.status = new_status
    booking.save(update_fields=["status", "updated_at"])
    return booking


# --- Client self-service (signed link from the confirmation) ---------------------

SELF_MANAGEABLE_STATUSES = (S.PENDING, S.CONFIRMED)
#: Delivery rows that described the old time; cleared when a booking moves so the
#: reminders (and the "moved" notice itself) are sent again for the new time.
RESCHEDULE_RESET_KINDS = (
    Notification.Kind.RESCHEDULED,
    *settings.BOOKING_REMINDER_HOURS.keys(),
)


def self_service_deadline(booking: Booking) -> datetime:
    """Last moment the client may cancel or move ``booking`` online."""
    return booking.start_at - timedelta(hours=booking.salon.self_service_cutoff_hours)


def can_self_manage(booking: Booking, now: datetime | None = None) -> bool:
    """Whether the client may still cancel or reschedule ``booking`` themselves."""
    now = now or timezone.now()
    return booking.status in SELF_MANAGEABLE_STATUSES and now < self_service_deadline(
        booking
    )


def _lock_booking(booking: Booking) -> Booking:
    return (
        Booking.objects.select_for_update(of=("self",))
        .select_related("salon", "service", "staff", "client")
        .get(pk=booking.pk)
    )


@transaction.atomic
def client_cancel_booking(booking: Booking, *, now: datetime | None = None) -> Booking:
    """Cancel from the client's manage link and send them a cancellation notice.

    Raises :class:`SelfServiceClosedError` once the salon's cut-off has passed or the
    booking is no longer active.
    """
    booking = _lock_booking(booking)
    if not can_self_manage(booking, now):
        raise SelfServiceClosedError
    cancel_booking(booking)
    transaction.on_commit(
        _notification_sender(booking.pk, Notification.Kind.CANCELLATION), robust=True
    )
    return booking


@transaction.atomic
def reschedule_booking(
    booking: Booking, start_at: datetime, *, now: datetime | None = None
) -> Booking:
    """Move ``booking`` to ``start_at`` with the same staff member and service.

    Uses the same locking as :func:`create_booking` (staff row first), ignores the
    booking's own current slot when checking availability, and re-arms reminders
    for the new time. Raises :class:`SelfServiceClosedError` after the cut-off and
    :class:`SlotUnavailableError` if the new time is not free.
    """
    now = now or timezone.now()
    staff = (
        Staff.objects.select_for_update()
        .select_related("salon")
        .get(pk=booking.staff_id)
    )
    booking = _lock_booking(booking)
    if not can_self_manage(booking, now):
        raise SelfServiceClosedError
    if start_at == booking.start_at:
        return booking
    if not staff.is_active or not is_slot_available(
        staff, booking.service, start_at, now=now, exclude_booking_id=booking.pk
    ):
        raise SlotUnavailableError

    booking.start_at = start_at
    booking.end_at = start_at + timedelta(minutes=booking.service.duration_minutes)
    try:
        with transaction.atomic():
            booking.save(update_fields=["start_at", "end_at", "updated_at"])
    except IntegrityError as exc:
        if "booking_no_staff_overlap" in str(exc):
            raise SlotUnavailableError from exc
        raise
    Notification.objects.filter(
        booking=booking, kind__in=RESCHEDULE_RESET_KINDS
    ).delete()
    transaction.on_commit(
        _notification_sender(booking.pk, Notification.Kind.RESCHEDULED), robust=True
    )
    return booking
