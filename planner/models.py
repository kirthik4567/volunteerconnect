from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

User = settings.AUTH_USER_MODEL


class Role(models.TextChoices):
    VOLUNTEER = "volunteer", "Volunteer"
    ORGANIZER = "organizer", "Organizer"
    ZONE_LEAD = "zone_lead", "Zone lead"
    ADMIN = "admin", "Administrator"


class TimeStamped(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Zone(TimeStamped):
    name = models.CharField(max_length=80, unique=True)
    description = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Profile(TimeStamped):
    """Role + approval state for a user. Volunteers start unapproved."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.VOLUNTEER)
    zone = models.ForeignKey(Zone, null=True, blank=True, on_delete=models.SET_NULL,
                             help_text="Only used for zone leads")
    is_approved = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.user} ({self.role})"


class Event(TimeStamped):
    title = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    venue = models.CharField(max_length=120, blank=True, help_text="Public venue name only")
    organizer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="events")

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title


class Shift(TimeStamped):
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="shifts")
    zone = models.ForeignKey(Zone, on_delete=models.PROTECT, related_name="shifts")
    title = models.CharField(max_length=120)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    capacity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    # Optimistic-lock counter: bumped on every capacity change.
    version = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["starts_at", "id"]

    def clean(self):
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValidationError("Shift must end after it starts.")

    def confirmed_count(self):
        return self.signups.filter(status=Signup.Status.CONFIRMED).count()

    def __str__(self):
        return f"{self.title} ({self.starts_at:%d %b %H:%M})"


class Signup(TimeStamped):
    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        WITHDRAWN = "withdrawn", "Withdrawn"
        BUMPED = "bumped", "Needs reassignment"

    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="signups")
    volunteer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="signups")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONFIRMED)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            # DB-level guard: one live signup per volunteer per shift.
            models.UniqueConstraint(
                fields=["shift", "volunteer"],
                condition=Q(status="confirmed"),
                name="one_confirmed_signup_per_shift",
            )
        ]

    def __str__(self):
        return f"{self.volunteer} -> {self.shift} [{self.status}]"


class Attendance(TimeStamped):
    signup = models.OneToOneField(Signup, on_delete=models.CASCADE, related_name="attendance")
    present = models.BooleanField(default=False)
    marked_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")

    def __str__(self):
        return f"{self.signup} present={self.present}"


class Announcement(models.Model):
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="announcements")
    author = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    message = models.CharField(max_length=300)
    is_schedule_change = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return self.message[:40]


class AuditLog(models.Model):
    """Append-only history: who did what, when, old -> new state, result."""
    ACCEPTED = "accepted"
    REJECTED = "rejected"

    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=40)
    object_type = models.CharField(max_length=40)
    object_id = models.PositiveIntegerField(null=True, blank=True)
    old_state = models.CharField(max_length=200, blank=True)
    new_state = models.CharField(max_length=200, blank=True)
    result = models.CharField(max_length=10, default=ACCEPTED)
    detail = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.created_at:%H:%M:%S} {self.actor} {self.action} {self.result}"
