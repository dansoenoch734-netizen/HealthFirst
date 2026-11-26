"""
core/views.py

Health First — core views (updated for 15-day rotational Schedule blocks).
"""
import csv
import json
import logging
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import get_template
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from xhtml2pdf import pisa

from webauthn import (
    generate_registration_options,
    verify_registration_response,
    generate_authentication_options,
    verify_authentication_response,
    options_to_json,
)
from webauthn.helpers import bytes_to_base64url, base64url_to_bytes
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from .models import (
    Assignment,
    Attendance,
    CareReport,
    Caregiver,
    Client,
    FinancialTransaction,
    Schedule,
    UserPasskey,
)
from .serializers import ScheduleSerializer
from .utils import verify_attendance_location

logger = logging.getLogger(__name__)

OPEN_ASSIGNMENT_STATUSES = ("Pending", "Active")
SCHEDULE_STATUS_CHOICES = getattr(
    Schedule,
    "STATUS_CHOICES",
    [
        ("Active", "Active"),
        ("Scheduled", "Scheduled"),
        ("Completed", "Completed"),
        ("Cancelled", "Cancelled"),
    ],
)


# =============================================================================
# WebAuthn Configuration (override in settings.py for production)
# =============================================================================
RP_ID = getattr(settings, "WEBAUTHN_RP_ID", "localhost")
RP_NAME = getattr(settings, "WEBAUTHN_RP_NAME", "Health First CMS")
ORIGIN = getattr(settings, "WEBAUTHN_ORIGIN", "http://localhost:8000")


# =============================================================================
# Helpers
# =============================================================================
def _clean_coord(value, *, kind: str) -> Decimal | None:
    """Parse a GPS coordinate from POST/JSON; return None if invalid/out of range."""
    if value in (None, ""):
        return None
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None

    if not dec.is_finite():
        return None

    limit = Decimal("90") if kind == "lat" else Decimal("180")
    if not (-limit <= dec <= limit):
        return None
    return dec.quantize(Decimal("0.000001"))


def _clean_accuracy(value) -> float | None:
    """Parse horizontal GPS accuracy in meters; return None if invalid/negative."""
    if value in (None, ""):
        return None
    try:
        acc = float(value)
        return round(acc, 1) if acc >= 0 else None
    except (ValueError, TypeError):
        return None


def _clean_radius_m(value, default: int = 150) -> int:
    """Parse and clamp client geofence radius in meters."""
    radius = _safe_int(value, default)
    if radius is None:
        return default
    return max(20, min(radius, 5000))


def _clean_captured_time(value):
    """Parse an ISO-8601 device timestamp if valid and on today's local date; else now()."""
    now = timezone.now()
    if not value:
        return now
    parsed = parse_datetime(str(value).strip())
    if parsed is None:
        return now
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    if timezone.localtime(parsed).date() != timezone.localdate():
        return now
    if parsed > now + timedelta(minutes=5):
        return now
    return parsed


def _safe_date(value):
    """Parse 'YYYY-MM-DD' from POST; return None on failure."""
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except (ValueError, TypeError, AttributeError):
        return None


def _safe_time(value):
    """Parse 'HH:MM[:SS]' from POST; return None on failure."""
    if not value:
        return None
    value = value.strip()
    try:
        fmt = "%H:%M" if len(value) <= 5 else "%H:%M:%S"
        return datetime.strptime(value, fmt).time()
    except (ValueError, TypeError):
        return None


def _safe_int(value, default=None):
    """Parse an int from POST; return default on failure."""
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return default


def _valid_choice(value, choices):
    """Return value if it's in choices (list of (val, label) or values), else None."""
    allowed = {c[0] if isinstance(c, (tuple, list)) else c for c in choices}
    return value if value in allowed else None


def _clean_gender(model, value):
    """Validate gender against model.GENDER_CHOICES if it exists."""
    choices = getattr(model, "GENDER_CHOICES", None)
    if choices:
        return _valid_choice(value, choices)
    return (value or "").strip() or None


def _post_str(request, key, default=""):
    return (request.POST.get(key) or default).strip()


def _keep_or_update(request, key, current):
    """Return the stripped POST value, or the current one if blank/missing."""
    new = _post_str(request, key)
    return new if new else current


def _sync_caregiver_status(caregiver: Caregiver) -> None:
    """Single source of truth for caregiver employment_status."""
    if caregiver.employment_status not in ("Available", "Assigned"):
        return
    has_open = Assignment.objects.filter(
        caregiver=caregiver, status__in=OPEN_ASSIGNMENT_STATUSES
    ).exists()
    new_status = "Assigned" if has_open else "Available"
    if caregiver.employment_status != new_status:
        caregiver.employment_status = new_status
        caregiver.save(update_fields=["employment_status"])


def _cancel_open_schedules(assignment: Assignment) -> None:
    """Cancel an assignment's unfinished shifts; never touch completed history."""
    assignment.schedules.exclude(
        status__in=["Cancelled", "Completed"]
    ).update(status="Cancelled")


def _dates_ok(start, end) -> bool:
    return not (start and end and end < start)


# =============================================================================
# DASHBOARD
# =============================================================================
@login_required
def dashboard(request):
    today = timezone.localdate()
    local_now = timezone.localtime()

    total_clients = Client.objects.count()
    assigned_caregivers = Caregiver.objects.filter(
        employment_status="Assigned"
    ).count()
    available_caregivers = Caregiver.objects.filter(
        employment_status="Available"
    ).count()
    active_caregivers = assigned_caregivers + available_caregivers
    active_assignments = Assignment.objects.filter(status="Active").count()

    todays_shifts_qs = Schedule.objects.filter(
        start_date__lte=today,
        end_date__gte=today,
    ).exclude(status="Cancelled")
    todays_shifts = todays_shifts_qs.count()
    completed_today = todays_shifts_qs.filter(status="Completed").count()
    remaining_today = todays_shifts - completed_today

    pending_reports = Attendance.objects.filter(
        check_out_time__isnull=False,
        care_report__isnull=True,
    ).count()

    unassigned_shifts = todays_shifts_qs.exclude(
        assignment__status__in=OPEN_ASSIGNMENT_STATUSES
    ).count()

    cutoff = local_now - timedelta(minutes=30)
    missed_checkins = 0
    if cutoff.date() == today:
        missed_checkins = Schedule.objects.filter(
            start_date__lte=today,
            end_date__gte=today,
            daily_start_time__lt=cutoff.time(),
            status__in=("Active", "Scheduled"),
            attendances__isnull=True,
        ).count()

    upcoming_shifts = (
        Schedule.objects.filter(end_date__gte=today)
        .exclude(status="Cancelled")
        .select_related("assignment__client", "assignment__caregiver")
        .order_by("start_date", "daily_start_time")[:10]
    )

    recent_activity = []

    for report in (
        CareReport.objects.select_related(
            "attendance__schedule__assignment__client"
        ).order_by("-created_at")[:5]
    ):
        recent_activity.append({
            "text": (
                f"Care report submitted for "
                f"{report.attendance.schedule.assignment.client.full_name}"
            ),
            "timestamp": report.created_at,
        })

    for att in (
        Attendance.objects.filter(check_in_time__isnull=False)
        .select_related("schedule__assignment__caregiver")
        .order_by("-check_in_time")[:5]
    ):
        recent_activity.append({
            "text": f"{att.schedule.assignment.caregiver.full_name} checked in",
            "timestamp": att.check_in_time,
        })

    for asg in (
        Assignment.objects.select_related("client", "caregiver")
        .order_by("-created_at")[:3]
    ):
        recent_activity.append({
            "text": (
                f"New assignment: "
                f"{asg.caregiver.full_name} → {asg.client.full_name}"
            ),
            "timestamp": asg.created_at,
        })

    recent_activity.sort(key=lambda x: x["timestamp"], reverse=True)
    recent_activity = recent_activity[:6]

    return render(request, "core/dashboard.html", {
        "today": today,
        "total_clients": total_clients,
        "assigned_caregivers": assigned_caregivers,
        "available_caregivers": available_caregivers,
        "active_caregivers": active_caregivers,
        "active_assignments": active_assignments,
        "todays_shifts": todays_shifts,
        "completed_today": completed_today,
        "remaining_today": remaining_today,
        "pending_reports": pending_reports,
        "unassigned_shifts": unassigned_shifts,
        "missed_checkins": missed_checkins,
        "upcoming_shifts": upcoming_shifts,
        "recent_activity": recent_activity,
    })


# =============================================================================
# CLIENTS
# =============================================================================
@login_required
def clients(request):
    client_list = Client.objects.order_by("-registration_date")
    paginator = Paginator(client_list, 10)

    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(request, "core/clients.html", {"page_obj": page_obj})


@login_required
def add_client(request):
    if request.method == "POST":
        full_name = _post_str(request, "full_name")
        dob = _safe_date(request.POST.get("date_of_birth"))
        gender = _clean_gender(Client, request.POST.get("gender"))

        if not (full_name and dob and gender):
            messages.error(
                request,
                "Full name, a valid date of birth and gender are required.",
            )
            return render(request, "core/add_client.html")

        Client.objects.create(
            full_name=full_name,
            date_of_birth=dob,
            gender=gender,
            phone_number=_post_str(request, "phone_number"),
            residential_address=_post_str(request, "residential_address"),
            residence_lat=_clean_coord(request.POST.get("residence_lat"), kind="lat"),
            residence_lng=_clean_coord(request.POST.get("residence_lng"), kind="lng"),
            geofence_radius_m=_clean_radius_m(request.POST.get("geofence_radius_m"), 150),
            emergency_contact_name=_post_str(request, "emergency_contact_name"),
            emergency_contact_phone=_post_str(request, "emergency_contact_phone"),
            emergency_contact_relationship=_post_str(
                request, "emergency_contact_relationship"
            ),
            medical_conditions=_post_str(request, "medical_conditions"),
            care_requirements=_post_str(request, "care_requirements"),
            service_required=_post_str(request, "service_required"),
        )
        messages.success(request, "Client added successfully.")
        return redirect("clients")
    return render(request, "core/add_client.html")


@login_required
def client_profile(request, client_id):
    client = get_object_or_404(Client, id=client_id)
    return render(request, "core/client_profile.html", {"client": client})


@login_required
def edit_client(request, client_id):
    client = get_object_or_404(Client, id=client_id)
    if request.method == "POST":
        client.full_name = _keep_or_update(request, "full_name", client.full_name)
        client.date_of_birth = (
            _safe_date(request.POST.get("date_of_birth")) or client.date_of_birth
        )
        client.gender = (
            _clean_gender(Client, request.POST.get("gender")) or client.gender
        )
        client.phone_number = _post_str(request, "phone_number")
        client.residential_address = _post_str(request, "residential_address")
        client.residence_lat = _clean_coord(request.POST.get("residence_lat"), kind="lat")
        client.residence_lng = _clean_coord(request.POST.get("residence_lng"), kind="lng")
        client.geofence_radius_m = _clean_radius_m(
            request.POST.get("geofence_radius_m"),
            client.geofence_radius_m or 150,
        )
        client.emergency_contact_name = _post_str(request, "emergency_contact_name")
        client.emergency_contact_phone = _post_str(request, "emergency_contact_phone")
        client.emergency_contact_relationship = _post_str(
            request, "emergency_contact_relationship"
        )
        client.medical_conditions = _post_str(request, "medical_conditions")
        client.care_requirements = _post_str(request, "care_requirements")
        client.service_required = _post_str(request, "service_required")
        client.save()
        messages.success(request, "Client updated successfully.")
        return redirect("client_profile", client_id=client.id)
    return render(request, "core/edit_client.html", {"client": client})


@login_required
@transaction.atomic
def delete_client(request, client_id):
    client = get_object_or_404(Client, id=client_id)
    if request.method == "POST":
        caregiver_ids = set(
            Assignment.objects.filter(client=client)
            .values_list("caregiver_id", flat=True)
        )
        try:
            client.delete()
        except ProtectedError:
            messages.error(
                request,
                "This client has records that prevent deletion.",
            )
            return redirect("client_profile", client_id=client_id)

        for cg in Caregiver.objects.filter(id__in=caregiver_ids):
            _sync_caregiver_status(cg)

        messages.success(request, "Client deleted successfully.")
        return redirect("clients")
    return render(request, "core/delete_client.html", {"client": client})


# =============================================================================
# CAREGIVERS
# =============================================================================
@login_required
def caregivers(request):
    all_caregivers = Caregiver.objects.order_by("-registration_date")
    return render(
        request, "core/caregivers.html", {"caregivers": all_caregivers}
    )


@login_required
def add_caregiver(request):
    if request.method == "POST":
        full_name = _post_str(request, "full_name")
        dob = _safe_date(request.POST.get("date_of_birth"))
        gender = _clean_gender(Caregiver, request.POST.get("gender"))

        if not (full_name and dob and gender):
            messages.error(
                request,
                "Full name, a valid date of birth and gender are required.",
            )
            return render(request, "core/add_caregiver.html")

        status = _valid_choice(
            request.POST.get("employment_status"),
            Caregiver.EMPLOYMENT_STATUS_CHOICES,
        ) or "Available"

        years = max(_safe_int(request.POST.get("years_of_experience"), 0), 0)

        Caregiver.objects.create(
            full_name=full_name,
            date_of_birth=dob,
            gender=gender,
            phone_number=_post_str(request, "phone_number"),
            email=_post_str(request, "email"),
            residential_address=_post_str(request, "residential_address"),
            emergency_contact_name=_post_str(request, "emergency_contact_name"),
            emergency_contact_phone=_post_str(request, "emergency_contact_phone"),
            qualifications=_post_str(request, "qualifications"),
            years_of_experience=years,
            employment_status=status,
        )
        messages.success(request, "Caregiver added successfully.")
        return redirect("caregivers")
    return render(request, "core/add_caregiver.html")


@login_required
def caregiver_profile(request, caregiver_id):
    caregiver = get_object_or_404(Caregiver, id=caregiver_id)
    return render(
        request, "core/caregiver_profile.html", {"caregiver": caregiver}
    )


@login_required
def edit_caregiver(request, caregiver_id):
    caregiver = get_object_or_404(Caregiver, id=caregiver_id)
    if request.method == "POST":
        caregiver.full_name = _keep_or_update(
            request, "full_name", caregiver.full_name
        )
        caregiver.date_of_birth = (
            _safe_date(request.POST.get("date_of_birth"))
            or caregiver.date_of_birth
        )
        caregiver.gender = (
            _clean_gender(Caregiver, request.POST.get("gender"))
            or caregiver.gender
        )
        caregiver.phone_number = _post_str(request, "phone_number")
        caregiver.email = _post_str(request, "email")
        caregiver.residential_address = _post_str(request, "residential_address")
        caregiver.emergency_contact_name = _post_str(
            request, "emergency_contact_name"
        )
        caregiver.emergency_contact_phone = _post_str(
            request, "emergency_contact_phone"
        )
        caregiver.qualifications = _post_str(request, "qualifications")

        years = _safe_int(request.POST.get("years_of_experience"))
        if years is not None:
            caregiver.years_of_experience = max(years, 0)

        new_status = _valid_choice(
            request.POST.get("employment_status"),
            Caregiver.EMPLOYMENT_STATUS_CHOICES,
        )
        if new_status:
            caregiver.employment_status = new_status
        caregiver.save()
        messages.success(request, "Caregiver updated successfully.")
        return redirect("caregiver_profile", caregiver_id=caregiver.id)
    return render(
        request, "core/edit_caregiver.html", {"caregiver": caregiver}
    )


@login_required
def delete_caregiver(request, caregiver_id):
    caregiver = get_object_or_404(Caregiver, id=caregiver_id)
    if request.method == "POST":
        try:
            caregiver.delete()
        except ProtectedError:
            messages.error(
                request,
                "This caregiver has records that prevent deletion.",
            )
            return redirect("caregiver_profile", caregiver_id=caregiver_id)
        messages.success(request, "Caregiver deleted successfully.")
        return redirect("caregivers")
    return render(
        request, "core/delete_caregiver.html", {"caregiver": caregiver}
    )


# =============================================================================
# ASSIGNMENTS
# =============================================================================
@login_required
def assignments(request):
    all_assignments = (
        Assignment.objects.select_related("client", "caregiver")
        .order_by("-created_at")
    )
    return render(
        request, "core/assignments.html", {"assignments": all_assignments}
    )


@login_required
@transaction.atomic
def add_assignment(request):
    all_clients = Client.objects.all()
    available_caregivers = Caregiver.objects.filter(
        employment_status="Available"
    )
    form_ctx = {"clients": all_clients, "caregivers": available_caregivers}

    if request.method == "POST":
        client_id = _safe_int(request.POST.get("client"))
        caregiver_id = _safe_int(request.POST.get("caregiver"))
        status = _valid_choice(
            request.POST.get("status"), Assignment.STATUS_CHOICES
        )
        start_date = _safe_date(request.POST.get("start_date"))
        end_date = _safe_date(request.POST.get("end_date"))

        if not (client_id and caregiver_id and status and start_date):
            messages.error(
                request,
                "Client, caregiver, status and a valid start date are required.",
            )
            return render(request, "core/add_assignment.html", form_ctx)

        if not _dates_ok(start_date, end_date):
            messages.error(request, "End date cannot be before start date.")
            return render(request, "core/add_assignment.html", form_ctx)

        client = get_object_or_404(Client, id=client_id)
        caregiver = get_object_or_404(
            Caregiver.objects.select_for_update(), id=caregiver_id
        )

        if caregiver.employment_status != "Available":
            messages.error(request, "This caregiver is no longer available.")
            return render(request, "core/add_assignment.html", form_ctx)

        Assignment.objects.create(
            client=client,
            caregiver=caregiver,
            service_type=_post_str(request, "service_type"),
            start_date=start_date,
            end_date=end_date,
            status=status,
            notes=_post_str(request, "notes"),
        )
        _sync_caregiver_status(caregiver)

        messages.success(request, "Assignment created successfully.")
        return redirect("assignments")

    return render(request, "core/add_assignment.html", form_ctx)


@login_required
@transaction.atomic
def edit_assignment(request, assignment_id):
    assignment = get_object_or_404(
        Assignment.objects.select_for_update(), id=assignment_id
    )
    clients = Client.objects.all()
    caregivers = Caregiver.objects.filter(
        Q(employment_status="Available") | Q(id=assignment.caregiver_id)
    )
    form_ctx = {
        "assignment": assignment,
        "clients": clients,
        "caregivers": caregivers,
    }

    if request.method == "POST":
        new_client_id = _safe_int(request.POST.get("client"))
        new_caregiver_id = _safe_int(request.POST.get("caregiver"))
        new_status = _valid_choice(
            request.POST.get("status"), Assignment.STATUS_CHOICES
        )

        if not (new_client_id and new_caregiver_id and new_status):
            messages.error(
                request, "Client, caregiver, and status are required."
            )
            return render(request, "core/edit_assignment.html", form_ctx)

        start_date = (
            _safe_date(request.POST.get("start_date")) or assignment.start_date
        )
        end_date = _safe_date(request.POST.get("end_date"))
        if not _dates_ok(start_date, end_date):
            messages.error(request, "End date cannot be before start date.")
            return render(request, "core/edit_assignment.html", form_ctx)

        new_client = get_object_or_404(Client, id=new_client_id)

        old_caregiver = None
        if assignment.caregiver_id != new_caregiver_id:
            new_caregiver = get_object_or_404(
                Caregiver.objects.select_for_update(), id=new_caregiver_id
            )
            if new_caregiver.employment_status != "Available":
                messages.error(
                    request, "That caregiver is no longer available."
                )
                return render(request, "core/edit_assignment.html", form_ctx)
            old_caregiver = assignment.caregiver
            assignment.caregiver = new_caregiver

        assignment.client = new_client
        assignment.service_type = _post_str(request, "service_type")
        assignment.start_date = start_date
        assignment.end_date = end_date
        assignment.status = new_status
        assignment.notes = _post_str(request, "notes")
        assignment.save()

        _sync_caregiver_status(assignment.caregiver)
        if old_caregiver:
            _sync_caregiver_status(old_caregiver)
        if assignment.status == "Cancelled":
            _cancel_open_schedules(assignment)

        messages.success(request, "Assignment updated successfully.")
        return redirect("assignments")

    return render(request, "core/edit_assignment.html", form_ctx)


@login_required
@require_POST
@transaction.atomic
def update_assignment_status(request, assignment_id):
    assignment = get_object_or_404(
        Assignment.objects.select_for_update(), id=assignment_id
    )
    new_status = _valid_choice(
        request.POST.get("status"), Assignment.STATUS_CHOICES
    )

    if not new_status:
        messages.error(request, "Invalid status.")
        return redirect("assignments")

    assignment.status = new_status
    assignment.save(update_fields=["status"])
    if new_status == "Cancelled":
        _cancel_open_schedules(assignment)
    _sync_caregiver_status(assignment.caregiver)

    messages.success(
        request, f"Assignment status updated to {new_status}."
    )
    return redirect("assignments")


@login_required
@transaction.atomic
def cancel_assignment(request, assignment_id):
    assignment = get_object_or_404(
        Assignment.objects.select_for_update(), id=assignment_id
    )

    if request.method == "POST":
        assignment.status = "Cancelled"
        assignment.save(update_fields=["status"])

        _cancel_open_schedules(assignment)
        _sync_caregiver_status(assignment.caregiver)

        messages.success(request, "Assignment cancelled.")
        return redirect("assignments")

    return render(
        request, "core/cancel_assignment.html", {"assignment": assignment}
    )


# =============================================================================
# SCHEDULES
# =============================================================================
@login_required
def schedules(request):
    all_schedules = (
        Schedule.objects.select_related(
            "assignment__client", "assignment__caregiver"
        ).order_by("-start_date", "daily_start_time")
    )
    return render(
        request, "core/schedules.html", {"schedules": all_schedules}
    )


def _open_assignments(include_id=None):
    qs = Assignment.objects.filter(status__in=OPEN_ASSIGNMENT_STATUSES)
    if include_id:
        qs = Assignment.objects.filter(
            Q(status__in=OPEN_ASSIGNMENT_STATUSES) | Q(id=include_id)
        )
    return qs.select_related("client", "caregiver")


@login_required
def add_schedule(request):
    active_assignments = _open_assignments()
    ctx = {"assignments": active_assignments}

    if request.method == "POST":
        assignment_id = _safe_int(request.POST.get("assignment"))
        shift_type = _valid_choice(
            request.POST.get("shift_type"), Schedule.SHIFT_TYPES
        ) or "Live-out"
        start_date = _safe_date(
            request.POST.get("start_date") or request.POST.get("shift_date")
        )
        end_date = _safe_date(request.POST.get("end_date")) or start_date
        daily_start_time = _safe_time(
            request.POST.get("daily_start_time") or request.POST.get("start_time")
        )
        daily_end_time = _safe_time(
            request.POST.get("daily_end_time") or request.POST.get("end_time")
        )

        if not (assignment_id and start_date and daily_start_time and daily_end_time):
            messages.error(
                request,
                "Assignment, start date, start time, and end time are required.",
            )
            return render(request, "core/add_schedule.html", ctx)

        if not _dates_ok(start_date, end_date):
            messages.error(request, "End date cannot be before start date.")
            return render(request, "core/add_schedule.html", ctx)

        if daily_end_time <= daily_start_time:
            messages.error(request, "End time must be after start time.")
            return render(request, "core/add_schedule.html", ctx)

        assignment = get_object_or_404(active_assignments, id=assignment_id)
        Schedule.objects.create(
            assignment=assignment,
            shift_type=shift_type,
            start_date=start_date,
            end_date=end_date,
            daily_start_time=daily_start_time,
            daily_end_time=daily_end_time,
        )
        messages.success(request, "Shift scheduled successfully.")
        return redirect("schedules")

    return render(request, "core/add_schedule.html", ctx)


@login_required
def edit_schedule(request, schedule_id):
    schedule = get_object_or_404(Schedule, id=schedule_id)
    active_assignments = _open_assignments(include_id=schedule.assignment_id)
    ctx = {"schedule": schedule, "assignments": active_assignments}

    if request.method == "POST":
        assignment_id = _safe_int(request.POST.get("assignment"))
        shift_type = _valid_choice(
            request.POST.get("shift_type"), Schedule.SHIFT_TYPES
        ) or schedule.shift_type
        start_date = _safe_date(
            request.POST.get("start_date") or request.POST.get("shift_date")
        )
        end_date = _safe_date(request.POST.get("end_date")) or start_date
        daily_start_time = _safe_time(
            request.POST.get("daily_start_time") or request.POST.get("start_time")
        )
        daily_end_time = _safe_time(
            request.POST.get("daily_end_time") or request.POST.get("end_time")
        )
        new_status = _valid_choice(
            request.POST.get("status"), SCHEDULE_STATUS_CHOICES
        )

        if not (assignment_id and start_date and daily_start_time and daily_end_time):
            messages.error(
                request,
                "Assignment, start date, start time, and end time are required.",
            )
            return render(request, "core/edit_schedule.html", ctx)

        if not _dates_ok(start_date, end_date):
            messages.error(request, "End date cannot be before start date.")
            return render(request, "core/edit_schedule.html", ctx)

        if daily_end_time <= daily_start_time:
            messages.error(request, "End time must be after start time.")
            return render(request, "core/edit_schedule.html", ctx)

        schedule.assignment = get_object_or_404(
            active_assignments, id=assignment_id
        )
        schedule.shift_type = shift_type
        schedule.start_date = start_date
        schedule.end_date = end_date
        schedule.daily_start_time = daily_start_time
        schedule.daily_end_time = daily_end_time
        if new_status:
            schedule.status = new_status
        schedule.save()

        messages.success(request, "Shift updated successfully.")
        return redirect("schedules")

    return render(request, "core/edit_schedule.html", ctx)


@login_required
@require_POST
def cancel_schedule(request, schedule_id):
    schedule = get_object_or_404(Schedule, id=schedule_id)
    if schedule.status == "Completed":
        messages.error(request, "A completed shift cannot be cancelled.")
        return redirect("schedules")
    schedule.status = "Cancelled"
    schedule.save(update_fields=["status"])
    messages.success(request, "Shift has been cancelled.")
    return redirect("schedules")


@login_required
def delete_schedule(request, schedule_id):
    schedule = get_object_or_404(Schedule, id=schedule_id)
    if request.method == "POST":
        try:
            schedule.delete()
        except ProtectedError:
            messages.error(
                request, "This shift has records that prevent deletion."
            )
            return redirect("schedules")
        messages.success(request, "Shift has been permanently deleted.")
        return redirect("schedules")
    return render(
        request, "core/delete_schedule.html", {"schedule": schedule}
    )


# =============================================================================
# ATTENDANCE & GPS
# =============================================================================
@login_required
def attendance_list(request):
    verification = (request.GET.get("verification") or "").strip()
    attendances_qs = (
        Attendance.objects.select_related(
            "schedule__assignment__client",
            "schedule__assignment__caregiver",
        )
        .order_by("-date", "-check_in_time")
    )
    if verification:
        attendances_qs = attendances_qs.filter(check_in_verification_status=verification)

    schedules = list(
        Schedule.objects.select_related(
            "assignment__client",
            "assignment__caregiver",
        )
        .prefetch_related("attendances")
        .order_by("-start_date", "daily_start_time")
    )
    for s in schedules:
        logs = sorted(
            s.attendances.all(),
            key=lambda a: (a.date, a.id),
            reverse=True,
        )
        s.latest_attendance = logs[0] if logs else None

    return render(
        request,
        "core/attendance_list.html",
        {
            "attendances": attendances_qs,
            "logs": attendances_qs,
            "schedules": schedules,
            "selected_verification": verification,
            "verification_choices": Attendance.VERIFICATION_CHOICES,
        },
    )


@login_required
@transaction.atomic
def check_in(request, schedule_id):
    schedule = get_object_or_404(
        Schedule.objects.select_for_update().select_related(
            "assignment__client",
            "assignment__caregiver",
        ),
        id=schedule_id,
    )

    if schedule.status in ("Cancelled", "Completed"):
        messages.error(
            request, "Cannot check in to a cancelled or completed shift."
        )
        return redirect("attendance_list")

    today = timezone.localdate()
    existing = Attendance.objects.filter(
        schedule=schedule, date=today, check_in_time__isnull=False
    ).first()
    if existing:
        messages.error(request, "Already checked in for this shift today.")
        return redirect("attendance_list")

    if request.method == "POST":
        lat = _clean_coord(request.POST.get("latitude"), kind="lat")
        lng = _clean_coord(request.POST.get("longitude"), kind="lng")
        accuracy_m = _clean_accuracy(request.POST.get("accuracy"))
        verification_status, distance_m = verify_attendance_location(
            lat, lng, accuracy_m, schedule.assignment.client
        )

        attendance, _ = Attendance.objects.get_or_create(
            schedule=schedule,
            date=today,
        )
        attendance.check_in_time = timezone.now()
        attendance.check_in_lat = lat
        attendance.check_in_lng = lng
        attendance.check_in_accuracy_m = accuracy_m
        attendance.check_in_distance_m = distance_m
        attendance.check_in_verification_status = verification_status
        attendance.status = "Present"
        attendance.notes = _post_str(request, "notes")
        attendance.save()

        messages.success(
            request,
            f"Checked in caregiver: "
            f"{schedule.assignment.caregiver.full_name} ({verification_status}).",
        )
        return redirect("attendance_list")

    return render(request, "core/check_in.html", {"schedule": schedule})


@login_required
@transaction.atomic
def check_out(request, attendance_id):
    attendance = get_object_or_404(
        Attendance.objects.select_for_update(), id=attendance_id
    )

    if not attendance.check_in_time:
        messages.error(request, "Cannot check out — no check-in recorded.")
        return redirect("attendance_list")

    if attendance.check_out_time:
        messages.error(request, "Already checked out.")
        return redirect("attendance_list")

    if request.method == "POST":
        attendance.check_out_time = timezone.now()
        lat = _clean_coord(request.POST.get("latitude"), kind="lat")
        lng = _clean_coord(request.POST.get("longitude"), kind="lng")
        accuracy_m = _clean_accuracy(request.POST.get("accuracy"))
        if lat is not None and lng is not None:
            attendance.check_out_lat = lat
            attendance.check_out_lng = lng
        if accuracy_m is not None:
            attendance.check_out_accuracy_m = accuracy_m

        new_notes = _post_str(request, "notes")
        if new_notes:
            attendance.notes = (
                f"{attendance.notes}\nCheck-out note: {new_notes}"
                if attendance.notes
                else new_notes
            )

        attendance.save()

        schedule = attendance.schedule
        today = timezone.localdate()
        if not schedule.end_date or today >= schedule.end_date:
            schedule.status = "Completed"
            schedule.save(update_fields=["status"])

        messages.success(request, "Check-out recorded successfully.")
        return redirect("attendance_list")

    return render(
        request, "core/check_out.html", {"attendance": attendance}
    )


# =============================================================================
# CARE REPORTS
# =============================================================================
@login_required
def care_report_list(request):
    condition = (request.GET.get("condition") or "").strip()
    issues_only = request.GET.get("issues_only") == "1"
    query = (request.GET.get("q") or "").strip()

    reports = (
        CareReport.objects.select_related(
            "attendance__schedule__assignment__client",
            "attendance__schedule__assignment__caregiver",
        )
        .order_by("-issues_reported", "-created_at")
    )
    if condition:
        reports = reports.filter(client_condition=condition)
    if issues_only:
        reports = reports.filter(issues_reported=True)
    if query:
        reports = reports.filter(
            Q(attendance__schedule__assignment__client__full_name__icontains=query)
            | Q(attendance__schedule__assignment__caregiver__full_name__icontains=query)
            | Q(tasks_completed__icontains=query)
        )

    pending_reports = (
        Attendance.objects.filter(
            check_out_time__isnull=False,
            care_report__isnull=True,
        ).select_related(
            "schedule__assignment__client",
            "schedule__assignment__caregiver",
        )
    )

    escalation_count = CareReport.objects.filter(issues_reported=True).count()

    return render(request, "core/care_reports.html", {
        "reports": reports,
        "pending_reports": pending_reports,
        "escalation_count": escalation_count,
        "selected_condition": condition,
        "issues_only": issues_only,
        "query": query,
        "condition_choices": CareReport.CONDITION_CHOICES,
    })


@login_required
@transaction.atomic
def create_care_report(request, attendance_id):
    attendance = get_object_or_404(
        Attendance.objects.select_for_update().select_related(
            "schedule__assignment__client",
            "schedule__assignment__caregiver",
        ),
        id=attendance_id,
    )

    if not attendance.check_out_time:
        messages.error(
            request,
            "Cannot file a report — shift has not been checked out.",
        )
        return redirect("care_report_list")

    if CareReport.objects.filter(attendance=attendance).exists():
        messages.warning(
            request,
            "A report has already been submitted for this shift.",
        )
        return redirect("care_report_list")

    if request.method == "POST":
        CareReport.objects.create(
            attendance=attendance,
            tasks_completed=_post_str(request, "tasks_completed"),
            client_condition=_post_str(request, "client_condition"),
            caregiver_notes=_post_str(request, "caregiver_notes"),
            issues_reported=request.POST.get("issues_reported") == "on",
        )
        messages.success(request, "Care report submitted successfully.")
        return redirect("care_report_list")

    return render(
        request, "core/create_care_report.html", {"attendance": attendance}
    )


@login_required
def view_care_report(request, report_id):
    report = get_object_or_404(
        CareReport.objects.select_related(
            "attendance__schedule__assignment__client",
            "attendance__schedule__assignment__caregiver",
        ),
        id=report_id,
    )
    return render(
        request, "core/view_care_report.html", {"report": report}
    )


@login_required
def edit_care_report(request, report_id):
    report = get_object_or_404(CareReport, id=report_id)

    if request.method == "POST":
        report.client_condition = _post_str(request, "client_condition")
        report.tasks_completed = _post_str(request, "tasks_completed")
        report.caregiver_notes = _post_str(request, "caregiver_notes")
        report.issues_reported = request.POST.get("issues_reported") == "on"
        report.save()

        messages.success(request, "Care report updated successfully.")
        return redirect("view_care_report", report_id=report.id)

    return render(
        request, "core/edit_care_report.html", {"report": report}
    )


@login_required
def delete_care_report(request, report_id):
    report = get_object_or_404(CareReport, id=report_id)

    if request.method == "POST":
        report.delete()
        messages.success(request, "Care report deleted successfully.")
        return redirect("care_report_list")

    return render(
        request, "core/delete_care_report.html", {"report": report}
    )


# =============================================================================
# SETTINGS
# =============================================================================
@login_required
def settings_view(request):
    if request.method == "POST":
        user = request.user
        user.first_name = _keep_or_update(request, "first_name", user.first_name)
        user.last_name = _keep_or_update(request, "last_name", user.last_name)
        user.email = _keep_or_update(request, "email", user.email)

        try:
            user.full_clean(exclude=["password", "username"])
            user.save(update_fields=["first_name", "last_name", "email"])
            messages.success(request, "Settings updated successfully.")
        except ValidationError as exc:
            for field, errs in exc.message_dict.items():
                for err in errs:
                    messages.error(request, f"{field}: {err}")
        return redirect("settings")

    return render(request, "core/settings.html")


# =============================================================================
# PDF EXPORT
# =============================================================================
@login_required
def export_report_pdf(request, report_id):
    report = get_object_or_404(
        CareReport.objects.select_related(
            "attendance__schedule__assignment__client",
            "attendance__schedule__assignment__caregiver",
        ),
        id=report_id,
    )

    template = get_template("core/pdf_template.html")
    html = template.render({"report": report})

    client_name = (
        report.attendance.schedule.assignment.client.full_name or "client"
    )
    safe_name = "".join(
        ch if ch.isalnum() or ch in ("_", "-") else "_"
        for ch in client_name
    )
    date_str = (
        report.created_at.strftime("%Y-%m-%d")
        if report.created_at
        else "undated"
    )
    filename = f"CareReport_{safe_name}_{date_str}.pdf"

    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'

    try:
        pisa_status = pisa.CreatePDF(html, dest=response, encoding="utf-8")
    except Exception:
        logger.exception("PDF generation failed for report id=%s", report_id)
        return HttpResponse(
            "We had some errors building your PDF. Please try again.",
            status=500,
        )

    if pisa_status.err:
        logger.error(
            "xhtml2pdf reported errors for report id=%s: %s",
            report_id,
            pisa_status.err,
        )
        return HttpResponse(
            "We had some errors building your PDF. Please try again.",
            status=500,
        )

    return response


# =============================================================================
# WEBAUTHN (PASSKEY) ENDPOINTS
# =============================================================================
@login_required
@require_POST
def passkey_register_begin(request):
    if hasattr(request.user, "passkey"):
        return JsonResponse(
            {"error": "A passkey is already registered for this account."},
            status=400,
        )

    options = generate_registration_options(
        rp_id=RP_ID,
        rp_name=RP_NAME,
        user_id=str(request.user.pk).encode(),
        user_name=request.user.get_username(),
        user_display_name=request.user.get_full_name() or request.user.username,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
    )

    request.session["webauthn_challenge"] = bytes_to_base64url(options.challenge)
    return HttpResponse(
        options_to_json(options), content_type="application/json"
    )


@login_required
@require_POST
def passkey_register_complete(request):
    challenge_b64 = request.session.pop("webauthn_challenge", None)
    if not challenge_b64:
        return JsonResponse(
            {"status": "error", "message": "No active challenge found."},
            status=400,
        )

    try:
        data = json.loads(request.body)

        verification = verify_registration_response(
            credential=data,
            expected_challenge=base64url_to_bytes(challenge_b64),
            expected_origin=ORIGIN,
            expected_rp_id=RP_ID,
            require_user_verification=False,
        )

        UserPasskey.objects.update_or_create(
            user=request.user,
            defaults={
                "credential_id": verification.credential_id.hex(),
                "public_key": verification.credential_public_key,
                "sign_count": verification.sign_count,
            },
        )
        return JsonResponse({"status": "success"})

    except Exception:
        logger.exception("WebAuthn registration failed")
        return JsonResponse(
            {"status": "error", "message": "Registration failed."},
            status=400,
        )


@require_POST
def passkey_login_begin(request):
    options = generate_authentication_options(
        rp_id=RP_ID,
        user_verification=UserVerificationRequirement.PREFERRED,
    )
    request.session["webauthn_auth_challenge"] = bytes_to_base64url(
        options.challenge
    )
    return HttpResponse(
        options_to_json(options), content_type="application/json"
    )


@require_POST
def passkey_login_complete(request):
    generic_error = JsonResponse(
        {"status": "error", "message": "Authentication failed."}, status=400
    )

    challenge_b64 = request.session.pop("webauthn_auth_challenge", None)
    if not challenge_b64:
        return JsonResponse(
            {"status": "error", "message": "No active challenge found."},
            status=400,
        )

    try:
        data = json.loads(request.body)

        credential_id_hex = base64url_to_bytes(data["id"]).hex()
        passkey = (
            UserPasskey.objects.select_related("user")
            .filter(credential_id=credential_id_hex)
            .first()
        )
        if passkey is None or not passkey.user.is_active:
            return generic_error

        verification = verify_authentication_response(
            credential=data,
            expected_challenge=base64url_to_bytes(challenge_b64),
            expected_rp_id=RP_ID,
            expected_origin=ORIGIN,
            credential_public_key=bytes(passkey.public_key),
            credential_current_sign_count=passkey.sign_count,
            require_user_verification=False,
        )

        passkey.sign_count = verification.new_sign_count
        passkey.save(update_fields=["sign_count"])

        login(
            request,
            passkey.user,
            backend="django.contrib.auth.backends.ModelBackend",
        )
        return JsonResponse({
            "status": "success",
            "redirect": getattr(settings, "LOGIN_REDIRECT_URL", "/"),
        })

    except Exception:
        logger.exception("WebAuthn authentication failed")
        return generic_error


@login_required
def security_settings(request):
    has_passkey = hasattr(request.user, "passkey")
    return render(request, "core/security.html", {"has_passkey": has_passkey})


@login_required
@require_POST
def passkey_auth_begin(request):
    if not hasattr(request.user, "passkey"):
        return JsonResponse({"error": "No passkey registered."}, status=400)

    options = generate_authentication_options(
        rp_id=RP_ID,
        allow_credentials=[
            PublicKeyCredentialDescriptor(
                id=bytes.fromhex(request.user.passkey.credential_id)
            )
        ],
        user_verification=UserVerificationRequirement.PREFERRED,
    )

    request.session["webauthn_reauth_challenge"] = bytes_to_base64url(
        options.challenge
    )
    return HttpResponse(
        options_to_json(options), content_type="application/json"
    )


@login_required
@require_POST
def passkey_auth_complete(request):
    challenge_b64 = request.session.pop("webauthn_reauth_challenge", None)
    if not challenge_b64:
        return JsonResponse(
            {"status": "error", "message": "No active challenge."},
            status=400,
        )

    if not hasattr(request.user, "passkey"):
        return JsonResponse(
            {"status": "error", "message": "No passkey registered."},
            status=400,
        )

    try:
        data = json.loads(request.body)
        passkey = request.user.passkey

        verification = verify_authentication_response(
            credential=data,
            expected_challenge=base64url_to_bytes(challenge_b64),
            expected_rp_id=RP_ID,
            expected_origin=ORIGIN,
            credential_public_key=bytes(passkey.public_key),
            credential_current_sign_count=passkey.sign_count,
            require_user_verification=False,
        )

        passkey.sign_count = verification.new_sign_count
        passkey.save(update_fields=["sign_count"])

        return JsonResponse({"status": "success"})

    except Exception:
        logger.exception("WebAuthn re-authentication failed")
        return JsonResponse(
            {"status": "error", "message": "Authentication failed."},
            status=400,
        )


# =============================================================================
# CSV EXPORT
# =============================================================================
@login_required
def export_schedules_csv(request):
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="healthfirst_schedules.csv"'

    writer = csv.writer(response)
    writer.writerow([
        "Start Date",
        "End Date",
        "Shift Type",
        "Start Time",
        "End Time",
        "Client",
        "Caregiver",
        "Service",
        "Status",
    ])

    schedules = Schedule.objects.select_related(
        "assignment__client", "assignment__caregiver"
    ).order_by("-start_date")

    for s in schedules:
        writer.writerow([
            s.start_date,
            s.end_date,
            s.shift_type,
            s.daily_start_time.strftime("%H:%M") if s.daily_start_time else "",
            s.daily_end_time.strftime("%H:%M") if s.daily_end_time else "",
            s.assignment.client.full_name,
            s.assignment.caregiver.full_name,
            s.assignment.service_type,
            s.status,
        ])

    return response


# =============================================================================
# MOBILE API ENDPOINTS
# =============================================================================
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_upcoming_schedules(request):
    """Returns a JSON list of upcoming schedules for the mobile app."""
    schedules = (
        Schedule.objects.select_related(
            "assignment__client",
            "assignment__caregiver",
        )
        .exclude(status="Cancelled")
        .order_by("-start_date", "-daily_start_time")[:10]
    )

    serializer = ScheduleSerializer(schedules, many=True)
    return Response(serializer.data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_current_caregiver(request):
    """Returns the Caregiver profile linked to the authenticated user."""
    caregiver = Caregiver.objects.filter(user=request.user).first()
    if not caregiver:
        return Response(
            {"error": "No caregiver profile linked to this account."},
            status=404,
        )

    return Response({
        "id": caregiver.id,
        "full_name": caregiver.full_name,
        "employment_status": caregiver.employment_status,
        "phone_number": caregiver.phone_number,
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_caregiver_schedules(request, caregiver_id):
    """Returns a JSON list of upcoming schedules for one specific caregiver."""
    today = timezone.localdate()
    schedules = list(
        Schedule.objects.filter(
            assignment__caregiver_id=caregiver_id,
            end_date__gte=today,
        )
        .select_related(
            "assignment__client",
            "assignment__caregiver",
        )
        .exclude(status="Cancelled")
        .order_by("start_date", "daily_start_time")
    )

    today_attendance = {
        att.schedule_id: att
        for att in Attendance.objects.filter(
            schedule__in=schedules,
            date=today,
        )
    }

    data = []
    for s in schedules:
        item = ScheduleSerializer(s).data
        att = today_attendance.get(s.id)
        item["checked_in_today"] = bool(att and att.check_in_time)
        item["checked_out_today"] = bool(att and att.check_out_time)
        data.append(item)

    return Response(data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_check_in(request, schedule_id):
    """Records daily GPS check-in with geofence verification and duplicate lock."""
    schedule = get_object_or_404(
        Schedule.objects.select_related("assignment__client", "assignment__caregiver"),
        id=schedule_id,
    )

    caregiver = schedule.assignment.caregiver
    if caregiver.user_id and caregiver.user_id != request.user.id and not request.user.is_staff:
        return Response(
            {"error": "You are not assigned to this schedule."},
            status=403,
        )

    if schedule.status in ("Cancelled", "Completed"):
        return Response(
            {"error": f"Cannot check in. Shift is {schedule.status}."},
            status=400,
        )

    today = timezone.localdate()
    if schedule.start_date and today < schedule.start_date:
        return Response(
            {"error": f"This shift block does not begin until {schedule.start_date}."},
            status=400,
        )
    if schedule.end_date and today > schedule.end_date:
        return Response(
            {"error": "This shift block has already ended."},
            status=400,
        )

    if Attendance.objects.filter(
        schedule=schedule, date=today, check_in_time__isnull=False
    ).exists():
        return Response(
            {"error": "Duplicate check-in blocked: you have already checked in for this assignment today."},
            status=400,
        )

    if schedule.shift_type == "Live-in" and Attendance.objects.filter(
        schedule=schedule, check_in_time__isnull=False
    ).exists():
        return Response(
            {"error": "Duplicate check-in blocked: check-in is already recorded for this Live-in block."},
            status=400,
        )

    lat = _clean_coord(request.data.get("latitude"), kind="lat")
    lng = _clean_coord(request.data.get("longitude"), kind="lng")
    accuracy_m = _clean_accuracy(request.data.get("accuracy"))
    captured_time = _clean_captured_time(request.data.get("captured_at"))
    notes = (request.data.get("notes") or "").strip()

    client = schedule.assignment.client
    verification_status, distance_m = verify_attendance_location(
        lat, lng, accuracy_m, client
    )

    try:
        attendance, created = Attendance.objects.get_or_create(
            schedule=schedule,
            date=today,
            defaults={
                "check_in_time": captured_time,
                "check_in_lat": lat,
                "check_in_lng": lng,
                "check_in_accuracy_m": accuracy_m,
                "check_in_distance_m": distance_m,
                "check_in_verification_status": verification_status,
                "status": "Present",
                "notes": notes,
            },
        )
        if not created:
            if attendance.check_in_time:
                return Response(
                    {"error": "Duplicate check-in blocked: already checked in today."},
                    status=400,
                )
            attendance.check_in_time = captured_time
            attendance.check_in_lat = lat
            attendance.check_in_lng = lng
            attendance.check_in_accuracy_m = accuracy_m
            attendance.check_in_distance_m = distance_m
            attendance.check_in_verification_status = verification_status
            attendance.status = "Present"
            attendance.notes = notes
            attendance.save()
    except IntegrityError:
        return Response(
            {"error": "Duplicate check-in blocked for this assignment."},
            status=400,
        )

    return Response({
        "status": "success",
        "attendance_id": attendance.id,
        "verification_status": verification_status,
        "distance_m": distance_m,
        "accuracy_m": accuracy_m,
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_check_out(request, schedule_id):
    """Records daily GPS check-out and accuracy, closing the block on final day."""
    schedule = get_object_or_404(
        Schedule.objects.select_related("assignment__caregiver"),
        id=schedule_id,
    )

    caregiver = schedule.assignment.caregiver
    if caregiver.user_id and caregiver.user_id != request.user.id and not request.user.is_staff:
        return Response(
            {"error": "You are not assigned to this schedule."},
            status=403,
        )

    today = timezone.localdate()
    attendance = Attendance.objects.filter(schedule=schedule, date=today).first()
    if not attendance or not attendance.check_in_time:
        return Response(
            {"error": "Cannot check out. No check-in recorded today."},
            status=400,
        )

    if attendance.check_out_time:
        return Response(
            {"error": "You have already checked out for this assignment today."},
            status=400,
        )

    lat = _clean_coord(request.data.get("latitude"), kind="lat")
    lng = _clean_coord(request.data.get("longitude"), kind="lng")
    accuracy_m = _clean_accuracy(request.data.get("accuracy"))
    captured_time = _clean_captured_time(request.data.get("captured_at"))
    notes = (request.data.get("notes") or "").strip()

    attendance.check_out_time = captured_time
    if lat is not None and lng is not None:
        attendance.check_out_lat = lat
        attendance.check_out_lng = lng
    if accuracy_m is not None:
        attendance.check_out_accuracy_m = accuracy_m
    if notes:
        attendance.notes = (
            f"{attendance.notes}\nCheck-out note: {notes}"
            if attendance.notes
            else notes
        )
    attendance.save()

    if not schedule.end_date or today >= schedule.end_date:
        schedule.status = "Completed"
        schedule.save(update_fields=["status"])

    return Response({
        "status": "success",
        "message": "Checked out successfully.",
        "accuracy_m": accuracy_m,
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_caregiver_history(request, caregiver_id):
    """Returns a JSON list of past daily attendance logs for a caregiver."""
    records = (
        Attendance.objects.filter(schedule__assignment__caregiver_id=caregiver_id)
        .select_related("schedule__assignment__client", "care_report")
        .order_by("-date", "-check_in_time")[:30]
    )

    data = [
        {
            "id": r.id,
            "date": str(r.date),
            "client_name": r.schedule.assignment.client.full_name,
            "shift_type": r.schedule.shift_type,
            "check_in_time": timezone.localtime(r.check_in_time).strftime("%I:%M %p") if r.check_in_time else None,
            "check_out_time": timezone.localtime(r.check_out_time).strftime("%I:%M %p") if r.check_out_time else None,
            "has_care_report": hasattr(r, "care_report"),
        }
        for r in records
    ]
    return Response(data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_create_care_report(request, attendance_id):
    """Allows a caregiver to submit a CareReport for a checked-out attendance log."""
    attendance = get_object_or_404(
        Attendance.objects.select_related(
            "schedule__assignment__client",
            "schedule__assignment__caregiver",
        ),
        id=attendance_id,
    )

    caregiver = attendance.schedule.assignment.caregiver
    if caregiver.user_id and caregiver.user_id != request.user.id and not request.user.is_staff:
        return Response(
            {"error": "You are not assigned to this attendance record."},
            status=403,
        )

    if not attendance.check_out_time:
        return Response(
            {"error": "Shift must be checked out before submitting a care report."},
            status=400,
        )

    if CareReport.objects.filter(attendance=attendance).exists():
        return Response(
            {"error": "A care report has already been submitted for this shift."},
            status=400,
        )

    tasks_completed = (request.data.get("tasks_completed") or "").strip()
    client_condition = (request.data.get("client_condition") or "Good").strip()
    caregiver_notes = (request.data.get("caregiver_notes") or "").strip()
    issues_reported = bool(request.data.get("issues_reported", False))

    if not tasks_completed:
        return Response(
            {"error": "Tasks completed is required."},
            status=400,
        )

    report = CareReport.objects.create(
        attendance=attendance,
        tasks_completed=tasks_completed,
        client_condition=client_condition,
        caregiver_notes=caregiver_notes,
        issues_reported=issues_reported,
    )

    return Response(
        {
            "status": "success",
            "report_id": report.id,
            "attendance_id": attendance.id,
        },
        status=201,
    )

    from decimal import Decimal, InvalidOperation
from django.db.models import Sum


def _clean_money(value, default=Decimal("0.00")) -> Decimal | None:
    """Parse a non-negative monetary amount rounded to 2 decimal places."""
    if value in (None, ""):
        return default
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not dec.is_finite() or dec < Decimal("0.00"):
        return None
    return dec.quantize(Decimal("0.01"))


def _compute_channel_summary(qs):
    """Return gross inflow, gross outflow, total charges, and net balance for a queryset."""
    inflow_agg = qs.filter(direction=FinancialTransaction.DIRECTION_INFLOW).aggregate(
        gross=Sum("gross_amount"),
        charges=Sum("charge_amount"),
    )
    outflow_agg = qs.filter(direction=FinancialTransaction.DIRECTION_OUTFLOW).aggregate(
        gross=Sum("gross_amount"),
        charges=Sum("charge_amount"),
    )

    in_gross = inflow_agg["gross"] or Decimal("0.00")
    in_charges = inflow_agg["charges"] or Decimal("0.00")
    out_gross = outflow_agg["gross"] or Decimal("0.00")
    out_charges = outflow_agg["charges"] or Decimal("0.00")

    net_in = in_gross - in_charges
    total_out = out_gross + out_charges
    net_balance = net_in - total_out
    total_charges = in_charges + out_charges

    return {
        "in_gross": in_gross,
        "out_gross": out_gross,
        "total_charges": total_charges,
        "net_balance": net_balance,
    }


@login_required
def finance_dashboard(request):
    currency = (_post_str(request, "currency") if request.method == "POST" else (request.GET.get("currency") or "GHS")).strip().upper()
    direction_filter = (request.GET.get("direction") or "").strip()
    channel_filter = (request.GET.get("channel") or "").strip()
    category_filter = (request.GET.get("category") or "").strip()
    query = (request.GET.get("q") or "").strip()

    if request.method == "POST":
        direction = _valid_choice(
            request.POST.get("direction"),
            FinancialTransaction.DIRECTION_CHOICES,
        )
        channel = _valid_choice(
            request.POST.get("channel"),
            FinancialTransaction.CHANNEL_CHOICES,
        )
        category = _valid_choice(
            request.POST.get("category"),
            FinancialTransaction.CATEGORY_CHOICES,
        )
        gross_amount = _clean_money(request.POST.get("gross_amount"), default=None)
        charge_amount = _clean_money(request.POST.get("charge_amount"), default=Decimal("0.00"))
        tx_date = _safe_date(request.POST.get("transaction_date")) or timezone.localdate()

        if not (direction and channel and category and gross_amount and gross_amount > Decimal("0.00")):
            messages.error(
                request,
                "Direction, channel, category, and a gross amount greater than 0 are required.",
            )
            return redirect(f"/finance/?currency={currency}")

        if charge_amount is None:
            messages.error(request, "Transaction charge must be 0 or greater.")
            return redirect(f"/finance/?currency={currency}")

        client_id = _safe_int(request.POST.get("client"))
        caregiver_id = _safe_int(request.POST.get("caregiver"))

        FinancialTransaction.objects.create(
            direction=direction,
            channel=channel,
            category=category,
            currency=currency or "GHS",
            gross_amount=gross_amount,
            charge_amount=charge_amount,
            reference_id=_post_str(request, "reference_id"),
            client=Client.objects.filter(id=client_id).first() if client_id else None,
            caregiver=Caregiver.objects.filter(id=caregiver_id).first() if caregiver_id else None,
            description=_post_str(request, "description"),
            transaction_date=tx_date,
            recorded_by=request.user,
        )
        messages.success(
            request,
            f"{direction} ({channel}) of {currency} {gross_amount} recorded.",
        )
        return redirect(f"/finance/?currency={currency}")

    base_qs = FinancialTransaction.objects.filter(currency=currency).select_related(
        "client", "caregiver", "recorded_by"
    )

    overall_summary = _compute_channel_summary(base_qs)
    momo_summary = _compute_channel_summary(
        base_qs.filter(channel=FinancialTransaction.CHANNEL_MOMO)
    )
    bank_summary = _compute_channel_summary(
        base_qs.filter(channel=FinancialTransaction.CHANNEL_BANK)
    )

    filtered_qs = base_qs
    if direction_filter:
        filtered_qs = filtered_qs.filter(direction=direction_filter)
    if channel_filter:
        filtered_qs = filtered_qs.filter(channel=channel_filter)
    if category_filter:
        filtered_qs = filtered_qs.filter(category=category_filter)
    if query:
        filtered_qs = filtered_qs.filter(
            Q(reference_id__icontains=query)
            | Q(description__icontains=query)
            | Q(client__full_name__icontains=query)
            | Q(caregiver__full_name__icontains=query)
        )

    paginator = Paginator(filtered_qs, 15)
    page_obj = paginator.get_page(request.GET.get("page"))

    available_currencies = list(
        FinancialTransaction.objects.values_list("currency", flat=True).distinct()
    )
    for code in ("GHS", "USD"):
        if code not in available_currencies:
            available_currencies.append(code)

    return render(
        request,
        "core/finance.html",
        {
            "currency": currency,
            "available_currencies": available_currencies,
            "overall": overall_summary,
            "momo": momo_summary,
            "bank": bank_summary,
            "page_obj": page_obj,
            "clients": Client.objects.order_by("full_name"),
            "caregivers": Caregiver.objects.order_by("full_name"),
            "today": timezone.localdate().isoformat(),
            "direction_choices": FinancialTransaction.DIRECTION_CHOICES,
            "channel_choices": FinancialTransaction.CHANNEL_CHOICES,
            "category_choices": FinancialTransaction.CATEGORY_CHOICES,
            "selected_direction": direction_filter,
            "selected_channel": channel_filter,
            "selected_category": category_filter,
            "query": query,
        },
    )


@login_required
@require_POST
def delete_financial_transaction(request, tx_id):
    tx = get_object_or_404(FinancialTransaction, id=tx_id)
    currency = tx.currency
    tx.delete()
    messages.success(request, "Transaction deleted.")
    return redirect(f"/finance/?currency={currency}")


@login_required
def export_finance_csv(request):
    currency = (request.GET.get("currency") or "GHS").strip().upper()
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="healthfirst_finance_{currency}.csv"'

    writer = csv.writer(response)
    writer.writerow([
        "Date",
        "Direction",
        "Channel",
        "Category",
        "Currency",
        "Gross Amount",
        "Charges",
        "Net Impact",
        "Reference ID",
        "Client",
        "Caregiver",
        "Description",
    ])

    txs = FinancialTransaction.objects.filter(currency=currency).select_related(
        "client", "caregiver"
    )
    for tx in txs:
        writer.writerow([
            tx.transaction_date,
            tx.direction,
            tx.channel,
            tx.category,
            tx.currency,
            tx.gross_amount,
            tx.charge_amount,
            tx.total_impact,
            tx.reference_id,
            tx.client.full_name if tx.client else "",
            tx.caregiver.full_name if tx.caregiver else "",
            tx.description,
        ])

    return response
def _compute_channel_summary(qs):
    """Return operational inflow/outflow, internal transfers, total charges, and net balance."""
    op_qs = qs.exclude(category="Internal Transfer")
    inflow_agg = op_qs.filter(direction=FinancialTransaction.DIRECTION_INFLOW).aggregate(
        gross=Sum("gross_amount"),
        charges=Sum("charge_amount"),
    )
    outflow_agg = op_qs.filter(direction=FinancialTransaction.DIRECTION_OUTFLOW).aggregate(
        gross=Sum("gross_amount"),
        charges=Sum("charge_amount"),
    )
    all_in_agg = qs.filter(direction=FinancialTransaction.DIRECTION_INFLOW).aggregate(
        gross=Sum("gross_amount"),
        charges=Sum("charge_amount"),
    )
    all_out_agg = qs.filter(direction=FinancialTransaction.DIRECTION_OUTFLOW).aggregate(
        gross=Sum("gross_amount"),
        charges=Sum("charge_amount"),
    )

    in_gross = inflow_agg["gross"] or Decimal("0.00")
    out_gross = outflow_agg["gross"] or Decimal("0.00")

    all_in_gross = all_in_agg["gross"] or Decimal("0.00")
    all_in_charges = all_in_agg["charges"] or Decimal("0.00")
    all_out_gross = all_out_agg["gross"] or Decimal("0.00")
    all_out_charges = all_out_agg["charges"] or Decimal("0.00")

    net_balance = (all_in_gross - all_in_charges) - (all_out_gross + all_out_charges)
    total_charges = all_in_charges + all_out_charges

    return {
        "in_gross": in_gross,
        "out_gross": out_gross,
        "total_charges": total_charges,
        "net_balance": net_balance,
    }


@login_required
@require_POST
@transaction.atomic
def internal_channel_transfer(request):
    """Atomically move funds between MoMo and Bank without inflating revenue/expenses."""
    currency = (_post_str(request, "currency") or "GHS").upper()
    from_channel = _valid_choice(request.POST.get("from_channel"), FinancialTransaction.CHANNEL_CHOICES)
    to_channel = _valid_choice(request.POST.get("to_channel"), FinancialTransaction.CHANNEL_CHOICES)
    amount = _clean_money(request.POST.get("amount"), default=None)
    charge_amount = _clean_money(request.POST.get("charge_amount"), default=Decimal("0.00"))
    tx_date = _safe_date(request.POST.get("transaction_date")) or timezone.localdate()
    ref_id = _post_str(request, "reference_id")
    note = _post_str(request, "description")

    if not (from_channel and to_channel and from_channel != to_channel and amount and amount > Decimal("0.00")):
        messages.error(request, "Select two different channels and an amount greater than 0.")
        return redirect(f"/finance/?currency={currency}")

    if charge_amount is None:
        messages.error(request, "Transfer charge must be 0 or greater.")
        return redirect(f"/finance/?currency={currency}")

    desc = f"Internal transfer {from_channel} -> {to_channel}" + (f" ({note})" if note else "")

    FinancialTransaction.objects.create(
        direction=FinancialTransaction.DIRECTION_OUTFLOW,
        channel=from_channel,
        category="Internal Transfer",
        currency=currency,
        gross_amount=amount,
        charge_amount=charge_amount,
        reference_id=ref_id,
        description=desc,
        transaction_date=tx_date,
        recorded_by=request.user,
    )
    FinancialTransaction.objects.create(
        direction=FinancialTransaction.DIRECTION_INFLOW,
        channel=to_channel,
        category="Internal Transfer",
        currency=currency,
        gross_amount=amount,
        charge_amount=Decimal("0.00"),
        reference_id=ref_id,
        description=desc,
        transaction_date=tx_date,
        recorded_by=request.user,
    )

    messages.success(
        request,
        f"Transferred {currency} {amount} from {from_channel} to {to_channel} (Fee: {currency} {charge_amount}).",
    )
    return redirect(f"/finance/?currency={currency}")
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def api_caregiver_payments(request, caregiver_id):
    """Returns payout history recorded for a caregiver."""
    caregiver = get_object_or_404(Caregiver, id=caregiver_id)
    if caregiver.user_id and caregiver.user_id != request.user.id and not request.user.is_staff:
        return Response({"error": "Not authorized to view these payments."}, status=403)

    payouts = FinancialTransaction.objects.filter(
        caregiver=caregiver,
        direction=FinancialTransaction.DIRECTION_OUTFLOW,
    ).order_by("-transaction_date", "-created_at")[:30]

    return Response([
        {
            "id": p.id,
            "date": str(p.transaction_date),
            "channel": p.channel,
            "currency": p.currency,
            "amount": str(p.gross_amount),
            "reference_id": p.reference_id,
            "description": p.description,
        }
        for p in payouts
    ])