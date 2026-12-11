"""Optional English versions of salon-entered content (``*_en`` fields)."""

import pytest
from django.urls import reverse
from django.utils import translation

from apps.assistant.knowledge import build_document
from tests.factories import SalonFactory, ServiceFactory, StaffFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def salon():
    salon = SalonFactory(
        slug="iris",
        address="რუსთაველის გამზ. 12",
        city="ქუთაისი",
        address_en="12 Rustaveli Avenue",
        city_en="Kutaisi",
    )
    service = ServiceFactory(
        salon=salon,
        name="მანიკური",
        name_en="Manicure",
        description="კლასიკური მანიკური.",
        description_en="Classic manicure.",
    )
    StaffFactory(
        salon=salon,
        full_name="ანა ბერიძე",
        full_name_en="Ana Beridze",
        title="სტილისტი",
        title_en="Stylist",
        services=[service],
    )
    ServiceFactory(salon=salon, name="პედიკური")  # no English version
    return salon


def test_english_values_used_on_english_pages(salon):
    service = salon.services.get(name="მანიკური")
    with translation.override("en"):
        assert service.display_name == "Manicure"
        assert service.display_description == "Classic manicure."
        assert salon.display_address == "12 Rustaveli Avenue"
    with translation.override("ka"):
        assert service.display_name == "მანიკური"
        assert salon.display_city == "ქუთაისი"


def test_blank_english_value_falls_back_to_georgian(salon):
    service = salon.services.get(name="პედიკური")
    with translation.override("en"):
        assert service.display_name == "პედიკური"
        assert salon.display_name == salon.name


def test_booking_pages_show_the_active_language(client, salon):
    with translation.override("en"):
        page = client.get(reverse("bookings:services", args=[salon.slug]))
    assert "Manicure" in page.content.decode() and "Kutaisi" in page.content.decode()
    assert "მანიკური" not in page.content.decode()

    with translation.override("ka"):
        page = client.get(reverse("bookings:services", args=[salon.slug]))
    assert "მანიკური" in page.content.decode() and "ქუთაისი" in page.content.decode()

    service = salon.services.get(name="მანიკური")
    with translation.override("en"):
        page = client.get(
            reverse("bookings:staff", args=[salon.slug]), {"service": service.pk}
        )
    assert "Ana Beridze" in page.content.decode() and "Stylist" in page.content.decode()


def test_assistant_knowledge_uses_english_content(salon):
    service = salon.services.get(name="მანიკური")
    doc = build_document("service", service.pk)
    assert "Service: Manicure" in doc.content
    assert "Specialists: Ana Beridze" in doc.content
    assert (
        "Address: 12 Rustaveli Avenue, Kutaisi"
        in build_document("salon", salon.pk).content
    )
