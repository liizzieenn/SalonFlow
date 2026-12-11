"""Signed self-service links that let a client manage their own booking.

The token is the booking id signed with ``SECRET_KEY`` (Django's ``signing``), so it
needs no database column and cannot be guessed or altered. Anyone holding the link
can manage that one booking, which is the usual trade-off for "manage your booking"
links in confirmation messages. What a link may do is limited by
:func:`apps.bookings.services.can_self_manage` (status and the salon's cut-off).
"""

from __future__ import annotations

from django.conf import settings
from django.core import signing
from django.urls import reverse

from .models import Booking

SALT = "salonflow.bookings.manage"


def manage_token(booking: Booking) -> str:
    """Opaque, tamper-proof token identifying ``booking`` (``<id>:<signature>``)."""
    return signing.Signer(salt=SALT).sign(str(booking.pk))


def booking_pk_from_token(token: str) -> int | None:
    """The booking id inside ``token``, or ``None`` if it is forged or malformed."""
    try:
        value = signing.Signer(salt=SALT).unsign(token)
    except signing.BadSignature:
        return None
    return int(value) if value.isdigit() else None


def manage_path(booking: Booking) -> str:
    """Path of the manage page, in the currently active language."""
    return reverse("bookings:manage", args=[booking.salon.slug, manage_token(booking)])


def manage_url(booking: Booking) -> str:
    """Absolute manage link for emails and SMS (based on ``SITE_URL``)."""
    return f"{settings.SITE_URL}{manage_path(booking)}"
