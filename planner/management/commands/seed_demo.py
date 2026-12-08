import os
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from planner.models import Announcement, Event, Profile, Role, Shift, Zone


class Command(BaseCommand):
    help = "Create synthetic demo data (no real personal data). Safe to re-run."

    @transaction.atomic
    def handle(self, *args, **opts):
        password = os.environ.get("DEMO_PASSWORD")
        if not password:
            raise CommandError("Set DEMO_PASSWORD in your .env first (used only for demo users).")

        zones = {n: Zone.objects.get_or_create(name=n)[0] for n in ("Stage Crew", "Help Desk", "Logistics")}

        def make(username, role, approved=True, zone=None, superuser=False):
            user, created = User.objects.get_or_create(username=username)
            if created:
                user.set_password(password)
            user.is_staff = user.is_superuser = superuser
            user.save()
            Profile.objects.update_or_create(user=user, defaults={"role": role, "is_approved": approved, "zone": zone})
            return user

        make("admin1", Role.ADMIN, superuser=True)
        organizer = make("organizer1", Role.ORGANIZER)
        make("lead1", Role.ZONE_LEAD, zone=zones["Stage Crew"])
        for i in (1, 2, 3):
            make(f"vol{i}", Role.VOLUNTEER)
        make("vol_pending", Role.VOLUNTEER, approved=False)

        event, _ = Event.objects.get_or_create(
            title="Community Clean-Up Day", organizer=organizer,
            defaults={"description": "Synthetic demo event", "venue": "Town Park"})
        base = (timezone.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        plan = [
            ("Morning registration", "Help Desk", 0, 3, 2),
            ("Stage setup", "Stage Crew", 1, 4, 1),       # overlaps the shift above
            ("Supplies sorting", "Logistics", 4, 7, 3),
        ]
        for title, zone, start_h, end_h, cap in plan:
            Shift.objects.get_or_create(event=event, title=title, defaults={
                "zone": zones[zone], "starts_at": base + timedelta(hours=start_h),
                "ends_at": base + timedelta(hours=end_h), "capacity": cap})
        Announcement.objects.get_or_create(event=event, message="Welcome! Bring a water bottle.",
                                           defaults={"author": organizer})
        self.stdout.write(self.style.SUCCESS(
            "Seeded. Users: admin1, organizer1, lead1, vol1-vol3, vol_pending (password = DEMO_PASSWORD)."))
