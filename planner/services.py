"""All business rules live here so views, tests and the admin share one code path.
Every state change runs inside a transaction and is written to the AuditLog."""
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import (Announcement, Attendance, AuditLog, Profile, Role, Shift, Signup)

logger = logging.getLogger(__name__)

SIGNUP_ROLES = (Role.VOLUNTEER, Role.ZONE_LEAD)
MANAGER_ROLES = (Role.ORGANIZER, Role.ADMIN)
COORDINATOR_ROLES = (Role.ORGANIZER, Role.ZONE_LEAD, Role.ADMIN)


class ActionError(Exception):
    """A business-rule rejection that is safe to show to the user."""


# ---------- helpers ----------
def profile_of(user):
    profile, _ = Profile.objects.get_or_create(
        user=user,
        defaults={
            "role": Role.ADMIN if user.is_superuser else Role.VOLUNTEER,
            "is_approved": bool(user.is_superuser),
        },
    )
    if user.is_superuser and profile.role != Role.ADMIN:
        profile.role, profile.is_approved = Role.ADMIN, True
        profile.save(update_fields=["role", "is_approved", "updated_at"])
    return profile


def role_of(user):
    return profile_of(user).role


def log(actor, action, object_type, object_id=None, old="", new="", result=AuditLog.ACCEPTED, detail=""):
    AuditLog.objects.create(
        actor=actor if getattr(actor, "pk", None) else None,
        action=action, object_type=object_type, object_id=object_id,
        old_state=old, new_state=new, result=result, detail=detail[:300],
    )


def log_denied(user, path):
    log(user, "access_denied", "url", result=AuditLog.REJECTED, detail=f"Blocked access to {path}")
    logger.warning("Permission denied for user=%s path=%s", getattr(user, "pk", None), path)


def _reject(user, action, object_type, object_id, message):
    """Record a rejected action OUTSIDE the failed transaction, then re-raise."""
    log(user, action, object_type, object_id, result=AuditLog.REJECTED, detail=message)
    raise ActionError(message)


# ---------- volunteer actions ----------
def signup_for_shift(user, shift_id):
    """Returns (signup, created). Idempotent: repeating returns the existing signup."""
    try:
        with transaction.atomic():
            return _signup(user, shift_id)
    except ActionError as exc:
        _reject(user, "signup", "shift", shift_id, str(exc))
    except IntegrityError:
        # Racing duplicate caught by the DB constraint -> treat as already signed up.
        existing = Signup.objects.filter(shift_id=shift_id, volunteer=user,
                                         status=Signup.Status.CONFIRMED).first()
        if existing:
            return existing, False
        _reject(user, "signup", "shift", shift_id, "Could not complete signup, please retry.")


def _signup(user, shift_id):
    try:
        shift = Shift.objects.select_for_update().select_related("event").get(pk=shift_id)
    except Shift.DoesNotExist:
        raise ActionError("That shift does not exist.")
    profile = profile_of(user)
    if not profile.is_approved:
        raise ActionError("Your volunteer role is not approved yet. Ask an organizer.")
    if profile.role not in SIGNUP_ROLES:
        raise ActionError("Your role cannot sign up for shifts.")

    existing = Signup.objects.filter(shift=shift, volunteer=user, status=Signup.Status.CONFIRMED).first()
    if existing:
        return existing, False  # idempotent retry

    if shift.ends_at <= timezone.now():
        raise ActionError("This shift has already ended.")

    clash = (Signup.objects
             .filter(volunteer=user, status=Signup.Status.CONFIRMED,
                     shift__starts_at__lt=shift.ends_at, shift__ends_at__gt=shift.starts_at)
             .select_related("shift").first())
    if clash:
        raise ActionError(f"Overlaps with your shift '{clash.shift.title}'.")

    if shift.confirmed_count() >= shift.capacity:
        raise ActionError("This shift is full.")

    signup = Signup.objects.create(shift=shift, volunteer=user, status=Signup.Status.CONFIRMED)
    log(user, "signup", "signup", signup.pk, "none", "confirmed", detail=f"Shift #{shift.pk} {shift.title}")
    return signup, True


def withdraw_signup(user, signup_id):
    """Volunteers withdraw only their own signup. Idempotent."""
    try:
        with transaction.atomic():
            try:
                signup = Signup.objects.select_for_update().select_related("shift").get(pk=signup_id)
            except Signup.DoesNotExist:
                raise ActionError("That signup does not exist.")
            if signup.volunteer_id != user.pk:
                raise ActionError("You can only withdraw your own signup.")
            if signup.status == Signup.Status.WITHDRAWN:
                return signup, False
            old = signup.status
            signup.status = Signup.Status.WITHDRAWN
            signup.save(update_fields=["status", "updated_at"])
            log(user, "withdraw", "signup", signup.pk, old, "withdrawn", detail=f"Shift #{signup.shift_id}")
            return signup, True
    except ActionError as exc:
        _reject(user, "withdraw", "signup", signup_id, str(exc))


# ---------- coordinator actions ----------
def _require_role(user, roles, action):
    profile = profile_of(user)
    if profile.role not in roles or not profile.is_approved:
        _reject(user, action, "permission", None, "You are not allowed to do that.")
    return profile


def approve_volunteer(actor, profile_id, approve=True):
    _require_role(actor, MANAGER_ROLES, "approve_volunteer")
    try:
        with transaction.atomic():
            try:
                target = Profile.objects.select_for_update().get(pk=profile_id)
            except Profile.DoesNotExist:
                raise ActionError("Unknown volunteer.")
            old = "approved" if target.is_approved else "pending"
            target.is_approved = approve
            target.save(update_fields=["is_approved", "updated_at"])
            log(actor, "approve_volunteer", "profile", target.pk, old, "approved" if approve else "pending")
            return target
    except ActionError as exc:
        _reject(actor, "approve_volunteer", "profile", profile_id, str(exc))


def change_capacity(actor, shift_id, new_capacity, expected_version):
    """Change capacity with optimistic locking. If it drops below the confirmed
    count, the most recent signups are moved to BUMPED (never deleted)."""
    _require_role(actor, MANAGER_ROLES, "change_capacity")
    try:
        with transaction.atomic():
            try:
                shift = Shift.objects.select_for_update().select_related("event").get(pk=shift_id)
            except Shift.DoesNotExist:
                raise ActionError("That shift does not exist.")
            if shift.version != expected_version:
                raise ActionError("Conflict: someone else changed this shift. Reload and try again.")
            if new_capacity < 1:
                raise ActionError("Capacity must be at least 1.")
            old_capacity = shift.capacity
            shift.capacity = new_capacity
            shift.version += 1
            shift.save(update_fields=["capacity", "version", "updated_at"])

            confirmed = list(shift.signups.filter(status=Signup.Status.CONFIRMED)
                             .order_by("-created_at", "-id"))
            excess = max(len(confirmed) - new_capacity, 0)
            bumped = confirmed[:excess]
            for signup in bumped:
                signup.status = Signup.Status.BUMPED
                signup.save(update_fields=["status", "updated_at"])
                log(actor, "bump", "signup", signup.pk, "confirmed", "bumped",
                    detail=f"Capacity {old_capacity}->{new_capacity} on shift #{shift.pk}")
            log(actor, "change_capacity", "shift", shift.pk, str(old_capacity), str(new_capacity),
                detail=f"{len(bumped)} volunteer(s) need reassignment")
            Announcement.objects.create(
                event=shift.event, author=actor, is_schedule_change=True,
                message=f"Schedule change: '{shift.title}' capacity {old_capacity} -> {new_capacity}.",
            )
            return bumped
    except ActionError as exc:
        _reject(actor, "change_capacity", "shift", shift_id, str(exc))


def mark_attendance(actor, signup_id, present):
    profile = _require_role(actor, COORDINATOR_ROLES, "attendance")
    try:
        with transaction.atomic():
            try:
                signup = Signup.objects.select_for_update().select_related("shift").get(pk=signup_id)
            except Signup.DoesNotExist:
                raise ActionError("Unknown signup.")
            if profile.role == Role.ZONE_LEAD and signup.shift.zone_id != profile.zone_id:
                raise ActionError("That shift is outside your zone.")
            if signup.status != Signup.Status.CONFIRMED:
                raise ActionError("Only confirmed signups can be marked.")
            record = Attendance.objects.filter(signup=signup).first()
            old = "unmarked" if record is None else ("present" if record.present else "absent")
            if record is None:
                record = Attendance(signup=signup)
            record.present, record.marked_by = present, actor
            record.save()
            log(actor, "attendance", "signup", signup.pk, old, "present" if present else "absent")
            return record
    except ActionError as exc:
        _reject(actor, "attendance", "signup", signup_id, str(exc))


def post_announcement(actor, event, message):
    _require_role(actor, COORDINATOR_ROLES, "announce")
    ann = Announcement.objects.create(event=event, author=actor, message=message)
    log(actor, "announce", "announcement", ann.pk, "none", "posted", detail=message)
    return ann


# ---------- read-side helpers ----------
def find_conflicts():
    """Integrity check: any volunteer holding overlapping confirmed shifts."""
    conflicts = []
    by_user = {}
    qs = Signup.objects.filter(status=Signup.Status.CONFIRMED).select_related("shift", "volunteer")
    for s in qs:
        by_user.setdefault(s.volunteer, []).append(s.shift)
    for user, shifts in by_user.items():
        shifts.sort(key=lambda x: x.starts_at)
        for a, b in zip(shifts, shifts[1:]):
            if b.starts_at < a.ends_at:
                conflicts.append((user, a, b))
    return conflicts
