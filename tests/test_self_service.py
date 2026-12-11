"""Client self-service: signed manage links, online cancel and reschedule."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone, translation

from apps.bookings.links import (
    booking_pk_from_token,
    manage_path,
    manage_token,
    manage_url,
)
from apps.bookings.models import Booking
from apps.bookings.services import (
    SelfServiceClosedError,
    SlotUnavailableError,
    can_self_manage,
    client_cancel_booking,
    reschedule_booking,
)
from apps.notifications.messages import render
from apps.notifications.models import Notification
from apps.notifications.sms.backends import locmem
from apps.notifications.tasks import deliver
from tests.factories import (
    BookingFactory,
    ClientFactory,
    SalonFactory,
    ServiceFactory,
    StaffFactory,
    WorkingHoursFactory,
)

pytestmark = pytest.mark.django_db
TZ = ZoneInfo("Asia/Tbilisi")
HX = {"HTTP_HX_REQUEST": "true"}
Kind = Notification.Kind


@pytest.fixture(autouse=True)
def clear_outbox():
    locmem.outbox.clear()


@pytest.fixture
def day():
    """A day 3 days ahead: far beyond the 12 h cut-off, inside the booking horizon."""
    return timezone.now().astimezone(TZ).date() + timedelta(days=3)


def at(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), tzinfo=TZ)


@pytest.fixture
def booking(day):
    """Ana works 10–14; Nino has a 60 min haircut (no buffer) at 10:00."""
    salon = SalonFactory(name="Kutaisi Beauty", slug="kutaisi-beauty", phone="+9950")
    service = ServiceFactory(
        salon=salon, name="Haircut", duration_minutes=60, buffer_minutes=0
    )
    staff = StaffFactory(salon=salon, full_name="Ana", services=[service])
    WorkingHoursFactory(
        staff=staff, weekday=day.weekday(), start_time=time(10), end_time=time(14)
    )
    client = ClientFactory(
        salon=salon, full_name="Nino", email="nino@example.com", phone="+995555123456"
    )
    return BookingFactory(
        salon=salon,
        service=service,
        staff=staff,
        client=client,
        start_at=at(day, 10),
        status=Booking.Status.CONFIRMED,
    )


def murl(name, booking, token=None):
    return reverse(
        f"bookings:{name}", args=[booking.salon.slug, token or manage_token(booking)]
    )


# --- links ---------------------------------------------------------------------------


def test_token_round_trip(booking):
    assert booking_pk_from_token(manage_token(booking)) == booking.pk


@pytest.mark.parametrize("token", ["", "1", "1:forged", "abc:def"])
def test_bad_tokens_rejected(token):
    assert booking_pk_from_token(token) is None


def test_token_for_another_booking_cannot_be_forged(booking):
    pk, signature = manage_token(booking).split(":", 1)
    assert booking_pk_from_token(f"{int(pk) + 1}:{signature}") is None


def test_manage_url_is_absolute_and_localised(booking):
    assert manage_url(booking) == "https://salonflow.test" + manage_path(booking)
    assert manage_path(booking).startswith("/en/s/kutaisi-beauty/book/manage/")
    with translation.override("ka"):
        assert manage_path(booking).startswith("/s/kutaisi-beauty/book/manage/")


# --- policy --------------------------------------------------------------------------


def test_can_self_manage_until_cutoff(booking):
    cutoff = booking.start_at - timedelta(hours=12)
    assert can_self_manage(booking, now=cutoff - timedelta(minutes=1))
    assert not can_self_manage(booking, now=cutoff)


def test_cutoff_is_per_salon(booking):
    booking.salon.self_service_cutoff_hours = 0
    booking.salon.save()
    assert can_self_manage(booking, now=booking.start_at - timedelta(minutes=1))


@pytest.mark.parametrize(
    "status",
    [Booking.Status.CANCELLED, Booking.Status.COMPLETED, Booking.Status.NO_SHOW],
)
def test_only_active_bookings_are_manageable(booking, status):
    booking.status = status
    assert not can_self_manage(booking)


# --- cancel --------------------------------------------------------------------------


def test_client_cancel_frees_slot_and_notifies(
    booking, django_capture_on_commit_callbacks
):
    from django.core import mail

    with django_capture_on_commit_callbacks(execute=True):
        client_cancel_booking(booking)
    booking.refresh_from_db()
    assert booking.status == Booking.Status.CANCELLED
    assert mail.outbox[-1].subject == "Your booking at Kutaisi Beauty is cancelled"
    assert "booking cancelled — Haircut" in locmem.outbox[-1].body
    assert set(
        Notification.objects.filter(booking=booking).values_list("kind", flat=True)
    ) == {Kind.CANCELLATION}


def test_client_cancel_after_cutoff_refused(booking):
    with pytest.raises(SelfServiceClosedError):
        client_cancel_booking(booking, now=booking.start_at - timedelta(hours=1))
    booking.refresh_from_db()
    assert booking.status == Booking.Status.CONFIRMED


def test_client_cancel_twice_refused(booking):
    client_cancel_booking(booking)
    with pytest.raises(SelfServiceClosedError):
        client_cancel_booking(booking)


# --- reschedule ----------------------------------------------------------------------


def test_reschedule_moves_booking_and_rearms_reminders(
    booking, day, django_capture_on_commit_callbacks
):
    Notification.objects.create(
        booking=booking, kind=Kind.REMINDER_24H, channel="sms", recipient="x"
    )
    Notification.objects.create(
        booking=booking, kind=Kind.CONFIRMATION, channel="sms", recipient="x"
    )
    with django_capture_on_commit_callbacks(execute=True):
        moved = reschedule_booking(booking, at(day, 12))
    moved.refresh_from_db()
    assert moved.start_at == at(day, 12)
    assert moved.end_at == at(day, 13)
    kinds = set(
        Notification.objects.filter(booking=booking).values_list("kind", flat=True)
    )
    # The old reminder is gone (re-sent for the new time); history of the
    # confirmation is kept; the "moved" notice went out.
    assert kinds == {Kind.CONFIRMATION, Kind.RESCHEDULED}
    assert "booking moved — Haircut, now" in locmem.outbox[-1].body
    assert "12:00" in locmem.outbox[-1].body


def test_reschedule_may_overlap_own_current_slot(booking, day):
    moved = reschedule_booking(booking, at(day, 10, 30))
    assert moved.start_at == at(day, 10, 30)


def test_reschedule_into_other_booking_refused(booking, day):
    BookingFactory(
        salon=booking.salon,
        service=booking.service,
        staff=booking.staff,
        start_at=at(day, 12),
    )
    with pytest.raises(SlotUnavailableError):
        reschedule_booking(booking, at(day, 12, 30))
    booking.refresh_from_db()
    assert booking.start_at == at(day, 10)


def test_reschedule_outside_working_hours_refused(booking, day):
    with pytest.raises(SlotUnavailableError):
        reschedule_booking(booking, at(day, 13, 30))  # would end after 14:00


def test_reschedule_after_cutoff_refused(booking, day):
    with pytest.raises(SelfServiceClosedError):
        reschedule_booking(
            booking, at(day, 12), now=booking.start_at - timedelta(hours=2)
        )


def test_reschedule_to_same_time_is_noop(booking, day):
    assert reschedule_booking(booking, at(day, 10)).start_at == at(day, 10)
    assert not Notification.objects.exists()


# --- notifications -------------------------------------------------------------------


def test_cancellation_notice_only_for_cancelled_bookings(booking):
    assert deliver(booking.pk, Kind.CANCELLATION) == {}
    booking.status = Booking.Status.CANCELLED
    booking.save()
    assert deliver(booking.pk, Kind.RESCHEDULED) == {}
    assert deliver(booking.pk, Kind.CANCELLATION) == {"email": "sent", "sms": "sent"}


def test_notice_texts(booking):
    moved = render(booking, Kind.RESCHEDULED)
    assert moved.subject == "Your booking at Kutaisi Beauty has been moved"
    assert "moved to a new time" in moved.text
    assert manage_url(booking) in moved.sms
    cancelled = render(booking, Kind.CANCELLATION)
    assert "has been cancelled" in cancelled.text
    assert "/manage/" not in cancelled.sms + cancelled.text + cancelled.html


# --- views ---------------------------------------------------------------------------


def test_manage_page_shows_booking_and_actions(client, booking):
    response = client.get(murl("manage", booking))
    html = response.content.decode()
    assert response.status_code == 200
    assert "<html" in html  # full page without HTMX
    assert "Haircut" in html and "Ana" in html and "10:00" in html
    assert "Change time" in html and "Cancel booking" in html
    assert response["Cache-Control"].startswith("max-age=0")


@pytest.mark.parametrize("token", ["1:forged", "nope"])
def test_manage_page_bad_token_404(client, booking, token):
    assert client.get(murl("manage", booking, token)).status_code == 404


def test_manage_token_bound_to_salon(client, booking):
    other = SalonFactory(slug="other-salon")
    path = reverse("bookings:manage", args=[other.slug, manage_token(booking)])
    assert client.get(path).status_code == 404


def test_manage_page_after_cutoff_has_no_actions(client, booking):
    Booking.objects.filter(pk=booking.pk).update(
        start_at=timezone.now() + timedelta(hours=2),
        end_at=timezone.now() + timedelta(hours=3),
    )
    html = client.get(murl("manage", booking)).content.decode()
    assert "Cancel booking" not in html
    assert "no longer be changed online" in html and "+9950" in html


def test_cancel_flow(client, booking):
    confirm_page = client.get(murl("manage_cancel", booking), **HX).content.decode()
    assert "Cancel this booking?" in confirm_page
    booking.refresh_from_db()
    assert booking.status == Booking.Status.CONFIRMED  # GET changes nothing

    response = client.post(murl("manage_cancel", booking), **HX)
    html = response.content.decode()
    assert "Your booking is cancelled." in html
    assert "Book another appointment" in html
    booking.refresh_from_db()
    assert booking.status == Booking.Status.CANCELLED


def test_cancel_post_after_cutoff_shows_error(client, booking):
    Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.COMPLETED)
    html = client.post(murl("manage_cancel", booking), **HX).content.decode()
    assert "can no longer be changed online" in html
    booking.refresh_from_db()
    assert booking.status == Booking.Status.COMPLETED


def test_cancel_requires_csrf(booking):
    from django.test import Client

    strict = Client(enforce_csrf_checks=True)
    assert strict.post(murl("manage_cancel", booking)).status_code == 403


def test_reschedule_dates_and_slots(client, booking, day):
    dates = client.get(murl("manage_dates", booking), **HX).content.decode()
    assert "Choose a new day" in dates and f"date={day:%Y-%m-%d}" in dates

    slots_url = murl("manage_slots", booking) + f"?date={day:%Y-%m-%d}"
    html = client.get(slots_url, **HX).content.decode()
    assert ">10:00<" not in html  # its current time is not offered again
    assert ">10:15<" in html  # overlapping its own slot is fine
    assert ">13:00<" in html and ">13:15<" not in html


def test_reschedule_slots_rejects_out_of_range_date(client, booking):
    url = murl("manage_slots", booking) + "?date=2000-01-01"
    assert client.get(url).status_code == 404


def test_reschedule_post_moves_booking(client, booking, day):
    response = client.post(
        murl("manage_reschedule", booking),
        {"start_at": at(day, 12).isoformat()},
        **HX,
    )
    html = response.content.decode()
    assert "Your booking has been moved." in html and "12:00" in html
    booking.refresh_from_db()
    assert booking.start_at == at(day, 12)


def test_reschedule_post_taken_slot_shows_error(client, booking, day):
    BookingFactory(
        salon=booking.salon,
        service=booking.service,
        staff=booking.staff,
        start_at=at(day, 12),
    )
    html = client.post(
        murl("manage_reschedule", booking),
        {"start_at": at(day, 12).isoformat()},
        **HX,
    ).content.decode()
    assert "no longer available" in html
    booking.refresh_from_db()
    assert booking.start_at == at(day, 10)


@pytest.mark.parametrize("value", ["", "garbage", "2030-01-01T10:00"])
def test_reschedule_post_bad_start_404(client, booking, value):
    response = client.post(murl("manage_reschedule", booking), {"start_at": value})
    assert response.status_code == 404


def test_success_page_links_to_manage_page(client, booking, day):
    response = client.post(
        reverse("bookings:confirm", args=[booking.salon.slug]),
        {
            "service": booking.service.pk,
            "staff": booking.staff.pk,
            "start_at": at(day, 12).isoformat(),
            "full_name": "Eka",
            "phone": "+995555000111",
        },
        **HX,
    )
    new = Booking.objects.get(start_at=at(day, 12))
    assert manage_path(new) in response.content.decode()


def test_manage_page_in_georgian(client, booking):
    with translation.override("ka"):
        path = manage_path(booking)
    html = client.get(path).content.decode()
    assert "თქვენი ჯავშანი" in html and "დროის შეცვლა" in html
