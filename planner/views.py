import logging
from functools import wraps

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, F, Q
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import services
from .forms import AnnouncementForm, EventForm, RegisterForm, ShiftForm
from .models import Announcement, AuditLog, Event, Profile, Role, Shift, Signup, Zone

logger = logging.getLogger(__name__)


def role_required(*roles):
    """Server-side authorization: wrong role -> logged + 403."""
    def deco(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            profile = services.profile_of(request.user)
            if profile.role not in roles or not profile.is_approved:
                services.log_denied(request.user, request.path)
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return login_required(wrapper)
    return deco


def _back(request, default="board"):
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect(default)


def _local(dt):
    return timezone.localtime(dt).strftime("%d %b, %H:%M")


# ---------- shared read model (used by page AND live API) ----------
def shift_rows(user, params):
    now = timezone.now()
    qs = (Shift.objects.select_related("event", "zone")
          .annotate(confirmed=Count("signups", filter=Q(signups__status=Signup.Status.CONFIRMED)))
          .filter(ends_at__gte=now))
    q = (params.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(event__title__icontains=q) | Q(zone__name__icontains=q))
    zone = params.get("zone", "")
    if zone.isdigit():
        qs = qs.filter(zone_id=int(zone))
    if params.get("open") == "1":
        qs = qs.filter(confirmed__lt=F("capacity"))

    mine = {s.shift_id: s.pk for s in Signup.objects.filter(volunteer=user, status=Signup.Status.CONFIRMED)}
    my_shifts = list(Shift.objects.filter(pk__in=mine.keys()))
    rows = []
    for s in qs:
        is_mine = s.pk in mine
        clash = (not is_mine) and any(m.starts_at < s.ends_at and m.ends_at > s.starts_at for m in my_shifts)
        rows.append({
            "id": s.pk, "title": s.title, "event": s.event.title, "zone": s.zone.name,
            "start": _local(s.starts_at), "end": timezone.localtime(s.ends_at).strftime("%H:%M"),
            "capacity": s.capacity, "confirmed": s.confirmed,
            "vacancies": max(s.capacity - s.confirmed, 0), "full": s.confirmed >= s.capacity,
            "mine": is_mine, "signup_id": mine.get(s.pk), "clash": clash,
        })
    return rows


def _recent_announcements(limit=5):
    return [{"message": a.message, "when": _local(a.created_at), "change": a.is_schedule_change}
            for a in Announcement.objects.all()[:limit]]


# ---------- public / auth ----------
def register(request):
    if request.user.is_authenticated:
        return redirect("board")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        messages.info(request, "Account created. An organizer must approve your volunteer role before you can sign up.")
        return redirect("board")
    return render(request, "registration/register.html", {"form": form})


# ---------- volunteer pages ----------
@login_required
def board(request):
    profile = services.profile_of(request.user)
    ctx = {
        "rows": shift_rows(request.user, request.GET),
        "zones": Zone.objects.all(),
        "params": request.GET,
        "announcements": _recent_announcements(),
        "profile": profile,
    }
    return render(request, "planner/board.html", ctx)


def api_shifts(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "login required"}, status=401)
    return JsonResponse({
        "last_updated": timezone.localtime().strftime("%H:%M:%S"),
        "shifts": shift_rows(request.user, request.GET),
        "announcements": _recent_announcements(),
    })


@login_required
@require_POST
def signup(request, shift_id):
    try:
        _, created = services.signup_for_shift(request.user, shift_id)
        messages.success(request, "You are signed up." if created
                         else "You were already signed up - no duplicate was created.")
    except services.ActionError as exc:
        messages.error(request, str(exc))
    return _back(request)


@login_required
@require_POST
def withdraw(request, signup_id):
    try:
        _, changed = services.withdraw_signup(request.user, signup_id)
        messages.success(request, "Signup withdrawn." if changed else "Already withdrawn.")
    except services.ActionError as exc:
        messages.error(request, str(exc))
    return _back(request)


@login_required
def my_shifts(request):
    items = (Signup.objects.filter(volunteer=request.user)
             .select_related("shift", "shift__event", "shift__zone").order_by("-shift__starts_at"))
    return render(request, "planner/my_shifts.html", {"items": items,
                                                       "profile": services.profile_of(request.user)})


# ---------- coordinator pages ----------
COORD = services.COORDINATOR_ROLES
MANAGER = services.MANAGER_ROLES


@role_required(*COORD)
def coordinator(request):
    profile = services.profile_of(request.user)
    shifts = (Shift.objects.select_related("event", "zone")
              .prefetch_related("signups__volunteer", "signups__attendance").order_by("starts_at"))
    if profile.role == Role.ZONE_LEAD:
        shifts = shifts.filter(zone=profile.zone)
    blocks = []
    for s in shifts:
        confirmed, bumped = [], []
        for su in s.signups.all():
            att = getattr(su, "attendance", None)
            item = {"signup": su, "present": att.present if att else None}
            if su.status == Signup.Status.CONFIRMED:
                confirmed.append(item)
            elif su.status == Signup.Status.BUMPED:
                bumped.append(item)
        blocks.append({"shift": s, "confirmed": confirmed, "bumped": bumped,
                       "vacancies": max(s.capacity - len(confirmed), 0)})
    is_manager = profile.role in MANAGER
    ctx = {
        "blocks": blocks,
        "is_manager": is_manager,
        "pending": Profile.objects.filter(role=Role.VOLUNTEER, is_approved=False).select_related("user") if is_manager else [],
        "conflicts": services.find_conflicts(),
        "announce_form": AnnouncementForm(),
        "recent_audit": AuditLog.objects.select_related("actor")[:8],
    }
    return render(request, "planner/coordinator.html", ctx)


@role_required(*MANAGER)
def event_create(request):
    form = EventForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        event = form.save(commit=False)
        event.organizer = request.user
        event.save()
        services.log(request.user, "create_event", "event", event.pk, "none", "created", detail=event.title)
        messages.success(request, "Event created.")
        return redirect("coordinator")
    return render(request, "planner/form.html", {"form": form, "title": "New event"})


@role_required(*MANAGER)
def shift_create(request):
    form = ShiftForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        shift = form.save()
        services.log(request.user, "create_shift", "shift", shift.pk, "none", "created", detail=shift.title)
        messages.success(request, "Shift published.")
        return redirect("coordinator")
    return render(request, "planner/form.html", {"form": form, "title": "Publish shift"})


@role_required(*MANAGER)
@require_POST
def approve(request, profile_id):
    try:
        services.approve_volunteer(request.user, profile_id, approve=True)
        messages.success(request, "Volunteer approved.")
    except services.ActionError as exc:
        messages.error(request, str(exc))
    return redirect("coordinator")


@role_required(*MANAGER)
@require_POST
def update_capacity(request, shift_id):
    try:
        capacity = int(request.POST.get("capacity", ""))
        version = int(request.POST.get("version", ""))
    except ValueError:
        messages.error(request, "Enter a valid capacity.")
        return redirect("coordinator")
    try:
        bumped = services.change_capacity(request.user, shift_id, capacity, version)
        if bumped:
            names = ", ".join(b.volunteer.username for b in bumped)
            messages.warning(request, f"Capacity updated. Needs reassignment (history kept): {names}")
        else:
            messages.success(request, "Capacity updated.")
    except services.ActionError as exc:
        messages.error(request, str(exc))
    return redirect("coordinator")


@role_required(*COORD)
@require_POST
def attendance(request, signup_id):
    try:
        services.mark_attendance(request.user, signup_id, request.POST.get("present") == "1")
        messages.success(request, "Attendance saved.")
    except services.ActionError as exc:
        messages.error(request, str(exc))
    return redirect("coordinator")


@role_required(*COORD)
@require_POST
def announce(request):
    form = AnnouncementForm(request.POST)
    if form.is_valid():
        try:
            services.post_announcement(request.user, form.cleaned_data["event"], form.cleaned_data["message"])
            messages.success(request, "Announcement posted.")
        except services.ActionError as exc:
            messages.error(request, str(exc))
    else:
        messages.error(request, "Choose an event and write a message (max 300 chars).")
    return redirect("coordinator")


@role_required(*COORD)
def audit(request):
    qs = AuditLog.objects.select_related("actor")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(action__icontains=q) | Q(actor__username__icontains=q) | Q(result__icontains=q))
    return render(request, "planner/audit.html", {"logs": qs[:200], "q": q})
